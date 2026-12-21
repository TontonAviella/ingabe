"""A layer taken off a map can be put back where it was (src/services/layer_service.py)."""

from src.services.layer_service import put_on


def test_a_layer_goes_back_to_its_place_and_a_new_one_goes_on_top():
    before = ["photo", "fields", "dots"]  # the version of the map before "fields" was taken off
    assert put_on(["photo", "dots"], "fields", before) == before
    assert put_on(["fields", "dots"], "photo", before) == before  # the lowest goes back under everything
    assert put_on(["photo", "dots", "new"], "fields", before) == ["photo", "fields", "dots", "new"]
    assert put_on(["dots"], "fields", before) == ["fields", "dots"]  # what lay under it is gone too
    assert put_on(["photo", None], "roads", before) == ["photo", "roads"]  # it was never here; an old NULL goes
    assert put_on([], "photo", None) == ["photo"]
