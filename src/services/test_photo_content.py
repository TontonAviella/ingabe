import asyncio
from contextlib import asynccontextmanager

from botocore.exceptions import ClientError

from src.services import photo_content, stored_files
from src.services.test_farm_records import _FakeS3


class _S3WithHead(_FakeS3):
    async def head_object(self, Bucket, Key):
        if Key not in self.objects:
            raise self.exceptions.NoSuchKey()
        return {}


def test_same_bytes_hash_the_same_whatever_the_name(tmp_path):
    a, b, c = tmp_path / "farm.tif", tmp_path / "renamed copy.tif", tmp_path / "other.tif"
    a.write_bytes(b"orthophoto" * 1000)
    b.write_bytes(b"orthophoto" * 1000)
    c.write_bytes(b"orthophoto" * 999 + b"x")
    assert stored_files.file_sha256(str(a)) == stored_files.file_sha256(str(b)) != stored_files.file_sha256(str(c))


def test_index_keys_differ_by_target_crs():
    assert photo_content.index_key("ab", "EPSG:3857") == "photo_content/v1/ab-epsg_3857.json"
    assert photo_content.index_key("ab", "") != photo_content.index_key("ab", "EPSG:3857")


def test_remembered_photo_is_found_only_while_it_is_stored():
    s3 = _S3WithHead()

    async def run():
        assert await photo_content.find(s3, "b", "sha", "EPSG:3857") is None
        s3.objects["cog/layer/L1.cog.tif"] = b"cog"
        await photo_content.remember(s3, "b", "sha", "EPSG:3857", "cog/layer/L1.cog.tif", "EPSG:3857")
        assert await photo_content.find(s3, "b", "sha", "EPSG:3857") == {
            "cog_key": "cog/layer/L1.cog.tif", "cog_srs": "EPSG:3857"}
        assert await photo_content.find(s3, "b", "sha", "EPSG:4326") is None  # other target CRS: other photo
        del s3.objects["cog/layer/L1.cog.tif"]
        assert await photo_content.find(s3, "b", "sha", "EPSG:3857") is None  # photo gone: optimise again

    asyncio.run(run())


class _S3WithDelete(_S3WithHead):
    async def list_objects_v2(self, Bucket, Prefix):
        return {"Contents": [{"Key": k} for k in self.objects if k.startswith(Prefix)]}

    async def delete_object(self, Bucket, Key):
        self.objects.pop(Key, None)


class _Layers:
    """map_layers as seen by a worker connection: how many layers still point at a photo."""

    def __init__(self, using: int):
        self.using = using

    async def fetchval(self, sql, cog_key):
        return self.using

    async def execute(self, _sql, _lock):
        return None

    @asynccontextmanager
    async def transaction(self):
        yield


def test_a_photo_and_its_analyses_go_with_its_last_layer():
    """Copies share one optimised photo: it, its index entry and its found plots stay while any layer uses it and
    are deleted with the last one; another photo's index entry for the same bytes is left alone (audit R1-23)."""
    from src.services import drone_plots, field_flights

    cog = "cog/layer/L1.cog.tif"
    meta = {"cog_key": cog, "content_sha256": "sha"}

    async def run():
        s3 = _S3WithDelete()
        s3.objects[cog] = b"cog"
        s3.objects[drone_plots.stored_plots_key(cog)] = b"{}"
        s3.objects[field_flights.file_day_key(cog)] = b"{}"
        await photo_content.remember(s3, "b", "sha", "EPSG:3857", cog, "EPSG:3857")
        await photo_content.remember(s3, "b", "sha", "EPSG:4326", "cog/layer/L2.cog.tif", "EPSG:4326")

        assert await photo_content.forget_if_unused(_Layers(using=1), s3, "b", meta) == []  # a copy still uses it
        assert cog in s3.objects

        deleted = await photo_content.forget_if_unused(_Layers(using=0), s3, "b", meta)
        assert set(deleted) == {cog, drone_plots.stored_plots_key(cog), field_flights.file_day_key(cog),
                                photo_content.index_key("sha", "EPSG:3857")}
        assert photo_content.index_key("sha", "EPSG:4326") in s3.objects  # the other CRS's photo is not this one
        assert await photo_content.forget_if_unused(_Layers(using=0), s3, "b", {}) == []  # no photo: nothing to do

    asyncio.run(run())


class _Store:
    """Object storage with sizes and copies, and the layers that point into it, writing down each step."""

    def __init__(self, objects: dict[str, bytes], layers: dict[str, str]):
        self.objects, self.layers, self.steps, self.cut_copies = objects, layers, [], False
        self.while_waiting = lambda: None  # what somebody else does before this upload may decide about the file

    async def head_object(self, Bucket, Key):
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "404"}}, "HeadObject")
        return {"ContentLength": len(self.objects[Key])}

    async def copy(self, source, bucket, key):
        self.steps.append("copy")
        self.objects[key] = self.objects[source["Key"]][: 3 if self.cut_copies else None]

    async def delete_object(self, Bucket, Key):
        self.steps.append("delete")
        del self.objects[Key]

    def transaction(self):
        return self

    async def execute(self, sql, *keys):
        if "pg_advisory_xact_lock" in sql:
            self.while_waiting()
            return
        kept, uploaded = keys
        self.steps.append("point")
        self.layers.update({layer: kept for layer, key in self.layers.items() if key == uploaded})

    def __call__(self, _span):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False


PHOTO = b"orthophoto" * 100
SHA = "f" * 64


def _keep(store, monkeypatch, key, size=len(PHOTO), sha=SHA):
    monkeypatch.setattr(photo_content, "async_conn", store)
    return asyncio.run(photo_content.keep_one_original(store, "b", key, sha, size))


def test_two_people_with_the_same_photo_share_one_original_that_names_neither(monkeypatch):
    anna, ben = "uploads/anna/P1/L1.tif", "uploads/ben/P2/L2.TIF"
    store = _Store({anna: PHOTO, ben: PHOTO}, {"L1": anna, "L1 copied": anna, "L2": ben})
    kept = _keep(store, monkeypatch, anna)
    assert store.steps == ["copy", "point", "point", "delete"]  # the upload goes last, once nothing needs it
    assert _keep(store, monkeypatch, ben) == kept == f"originals/{SHA}.tif"
    assert store.objects == {kept: PHOTO}
    assert set(store.layers.values()) == {kept}
    assert _keep(store, monkeypatch, kept) == kept and store.objects == {kept: PHOTO}  # optimised again: nothing to do


def test_a_map_given_to_somebody_while_its_upload_is_put_away_keeps_its_original(monkeypatch):
    upload = "uploads/anna/P1/L1.tif"
    store = _Store({upload: PHOTO}, {"L1": upload})
    point = store.execute

    async def execute(sql, *keys):
        await point(sql, *keys)
        if store.steps.count("point") == 1:  # the copy was being made: this step waited for it, but did not see it
            store.layers["L2 given"] = upload

    store.execute = execute
    kept = _keep(store, monkeypatch, upload)
    assert store.layers == {"L1": kept, "L2 given": kept} and store.objects == {kept: PHOTO}


def test_another_photo_keeps_its_own_original(monkeypatch):
    one, other = "uploads/anna/P1/L1.tif", "uploads/anna/P1/L2.tif"
    store = _Store({one: PHOTO, other: PHOTO[:-1] + b"x"}, {"L1": one, "L2": other})
    assert _keep(store, monkeypatch, one) != _keep(store, monkeypatch, other, sha="e" * 64)
    assert len(store.objects) == 2


def test_an_upload_that_is_not_the_file_that_was_read_stays(monkeypatch):
    packed = "uploads/anna/P1/L1.gz"
    store = _Store({packed: b"gz"}, {"L1": packed})
    assert _keep(store, monkeypatch, packed) == packed
    assert store.steps == [] and store.layers == {"L1": packed}


def test_a_copy_cut_short_never_replaces_the_upload(monkeypatch):
    upload = "uploads/anna/P1/L1.tif"
    store = _Store({upload: PHOTO}, {"L1": upload})
    store.cut_copies = True
    assert _keep(store, monkeypatch, upload) == upload
    assert store.objects[upload] == PHOTO and store.layers == {"L1": upload}
    store.cut_copies = False  # the next upload of the photo puts the short copy right
    kept = _keep(store, monkeypatch, upload)
    assert store.objects == {kept: PHOTO}


def test_an_original_whose_last_layer_goes_at_the_same_moment_is_stored_again(monkeypatch):
    """The same map uploaded again while the earlier one is removed: 13 of 600 lost their original (2027-01-01)."""
    kept = photo_content.original_key(SHA, ".tif")
    store = _Store({kept: PHOTO, "uploads/ben/P2/L2.tif": PHOTO}, {"L2": "uploads/ben/P2/L2.tif"})
    setattr(store, "while_waiting", lambda: store.objects.pop(kept, None))
    assert _keep(store, monkeypatch, "uploads/ben/P2/L2.tif") == kept
    assert store.layers == {"L2": kept} and store.objects == {kept: PHOTO}
