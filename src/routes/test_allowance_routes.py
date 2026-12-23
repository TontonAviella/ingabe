"""Every way to ask Sage or to upload stops, in plain words, once a person used what they may (src/services/allowances.py)."""

from pathlib import Path

import pytest

from src.services import allowances
from src.utils import get_async_s3_client, get_bucket_name

FIXTURE = Path(__file__).parent.parent.parent / "test_fixtures" / "barcelona_beaches.fgb"


async def _new_map(auth_client) -> str:
    response = await auth_client.post("/api/maps/create", json={"title": "Allowance"})
    assert response.status_code == 200, response.text
    return response.json()["id"]


@pytest.mark.anyio
async def test_a_question_over_the_days_limit_is_refused_and_keeps_nothing_busy(auth_client, monkeypatch):
    async def used(_user_id):
        raise allowances.Used("You can ask again tomorrow.")

    map_id = await _new_map(auth_client)
    monkeypatch.setattr(allowances, "check_question", used)
    ask = {"message": {"role": "user", "content": "How is this field?"}, "selected_feature": None}
    for _ in range(2):  # the second time too: it says why, not that another request is at work
        refused = await auth_client.post(f"/api/maps/conversations/NEW/maps/{map_id}/send", json=ask)
        assert (refused.status_code, refused.json()["detail"]) == (429, "You can ask again tomorrow.")


@pytest.mark.anyio
async def test_no_way_to_upload_goes_around_the_limit_and_a_refused_file_is_not_kept(auth_client, monkeypatch):
    asked = []

    async def used(_user_id, size, *, s3_key=None):
        asked.append((size, s3_key))
        raise allowances.Used("Ask Ingabe for more room.")

    data = FIXTURE.read_bytes()
    map_id = await _new_map(auth_client)
    started = await auth_client.post(f"/api/maps/{map_id}/upload-multipart-init",
                                     params={"filename": FIXTURE.name, "file_size": len(data)})
    assert started.status_code == 200, started.text
    begun = started.json()
    s3, bucket = await get_async_s3_client(), get_bucket_name()
    await s3.put_object(Bucket=bucket, Key=begun["s3_key"], Body=data)

    monkeypatch.setattr(allowances, "check_upload", used)
    refused = [
        await auth_client.post(f"/api/maps/{map_id}/upload-multipart-init", params={"filename": "a.tif", "file_size": 7}),
        await auth_client.post(f"/api/maps/{map_id}/upload-presign", params={"filename": "a.tif"}),
        await auth_client.post(f"/api/maps/{map_id}/layers", files={"file": (FIXTURE.name, data, "application/octet-stream")}),
        await auth_client.post(f"/api/maps/{begun['dag_child_map_id']}/upload-complete", json={
            "s3_key": begun["s3_key"], "layer_id": begun["layer_id"], "filename": FIXTURE.name}),
    ]
    assert [(r.status_code, r.json()["detail"]) for r in refused] == [(413, "Ask Ingabe for more room.")] * 4
    assert asked == [(7, None), (0, None), (len(data), None), (len(data), begun["s3_key"])]
    with pytest.raises(Exception, match="404|Not Found|NoSuchKey"):
        await s3.head_object(Bucket=bucket, Key=begun["s3_key"])
