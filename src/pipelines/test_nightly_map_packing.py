"""The night job that packs new drone maps: what it did is told, and a map that could not be packed fails the run, which
is what raises the alarm."""

from __future__ import annotations

import pytest

pytest.importorskip("dagster")

from dagster import DagsterInstance, materialize  # noqa: E402

from src.pipelines import rwanda_assets  # noqa: E402
from src.services import map_repacking  # noqa: E402


@pytest.mark.parametrize("failed", [[], ["cog/layer/L1.cog.tif"]])
def test_a_map_that_could_not_be_packed_fails_the_night(monkeypatch, failed):
    calm = []

    async def tonight(say):
        say("packed  1.00 GB -> 0.40 GB")
        return map_repacking.Packing(switched=["cog/layer/L2.cog.tif"], failed=failed, before=10**9, after=4 * 10**8)

    monkeypatch.setattr(map_repacking, "tonight", tonight)
    monkeypatch.setattr(rwanda_assets.os, "nice", calm.append)
    with DagsterInstance.ephemeral() as instance:
        night = materialize([rwanda_assets.nightly_map_packing], instance=instance, raise_on_error=False)
    assert calm == [15]  # everything else on the machine goes first
    assert night.success is not bool(failed)
    if not failed:
        told = night.output_for_node("nightly_map_packing")
        assert (told["packed"], told["waiting"], told["gb_before"], told["gb_after"]) == (1, 0, 1.0, 0.4)
