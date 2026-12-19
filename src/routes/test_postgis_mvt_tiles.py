# Copyright (C) 2025 Ingabe Ltd.
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <http://www.gnu.org/licenses/>.

"""Unit tests for PostGIS MVT tile generation (fetch_mvt_tile) and the vector tile route that keeps its tiles.

Tests cover error handling, column validation, and what the route keeps
without requiring a live PostGIS database — all external dependencies
are mocked.
"""

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from fnmatch import fnmatchcase
from unittest.mock import AsyncMock, MagicMock

import asyncpg
import pytest
from starlette.requests import Request

from src.database.models import MapLayer
from src.postgis_tiles import fetch_mvt_tile, _validate_column_name
from src.routes import layer_router
from src.tile_cache import EMPTY_MVT_TTL, LAYER_FMTS, MVT_FMT, TileCache, layer_version


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_layer(**overrides) -> MapLayer:
    """Build a minimal MapLayer suitable for MVT tests."""
    defaults = {
        "layer_id": "LtestMVT001",
        "name": "test_layer",
        "type": "postgis",
        "postgis_connection_id": "Ctest001",
        "postgis_query": 'SELECT id, geom, name FROM "public"."parcels"',
        "postgis_attribute_column_list": ["name"],
    }
    defaults.update(overrides)
    layer = MagicMock(spec=MapLayer)
    for k, v in defaults.items():
        setattr(layer, k, v)
    return layer


# ---------------------------------------------------------------------------
# Column name validation
# ---------------------------------------------------------------------------


class TestColumnNameValidation:
    """Tests for _validate_column_name (SQL injection defence)."""

    def test_valid_identifier(self):
        assert _validate_column_name("population") == '"population"'

    def test_valid_identifier_with_underscore(self):
        assert _validate_column_name("crop_type") == '"crop_type"'

    def test_rejects_semicolon(self):
        with pytest.raises(ValueError, match="Invalid column name"):
            _validate_column_name("name; DROP TABLE--")

    def test_rejects_single_quote(self):
        with pytest.raises(ValueError, match="Invalid column name"):
            _validate_column_name("name'")

    def test_rejects_space(self):
        with pytest.raises(ValueError, match="Invalid column name"):
            _validate_column_name("col name")

    def test_rejects_leading_digit(self):
        with pytest.raises(ValueError, match="Invalid column name"):
            _validate_column_name("1col")

    def test_rejects_empty_string(self):
        with pytest.raises(ValueError, match="Invalid column name"):
            _validate_column_name("")


# ---------------------------------------------------------------------------
# fetch_mvt_tile error paths
# ---------------------------------------------------------------------------


class TestFetchMvtTile:
    """Tests for fetch_mvt_tile error handling."""

    @pytest.fixture
    def mock_conn(self):
        """AsyncMock asyncpg connection with transaction support."""
        conn = AsyncMock(spec=asyncpg.Connection)
        # Make transaction() return an async context manager
        tx = AsyncMock()
        tx.__aenter__ = AsyncMock(return_value=tx)
        tx.__aexit__ = AsyncMock(return_value=False)
        conn.transaction.return_value = tx
        return conn

    async def test_non_postgis_layer_rejected(self, mock_conn):
        """Layers that aren't type=postgis should be rejected with 400."""
        layer = _make_layer(type="vector")
        with pytest.raises(Exception) as exc_info:
            await fetch_mvt_tile(layer, mock_conn, 10, 512, 512)
        assert exc_info.value.status_code == 400
        assert "not a PostGIS type" in exc_info.value.detail

    async def test_missing_attribute_columns_rejected(self, mock_conn):
        """Layers with no attribute columns should be rejected with 400."""
        layer = _make_layer(postgis_attribute_column_list=None)
        with pytest.raises(Exception) as exc_info:
            await fetch_mvt_tile(layer, mock_conn, 10, 512, 512)
        assert exc_info.value.status_code == 400
        assert "no attribute columns" in exc_info.value.detail

    async def test_unsafe_column_name_rejected(self, mock_conn):
        """Column names with SQL injection attempts should be rejected."""
        layer = _make_layer(
            postgis_attribute_column_list=["name", "val; DROP TABLE users--"]
        )
        with pytest.raises(Exception) as exc_info:
            await fetch_mvt_tile(layer, mock_conn, 10, 512, 512)
        assert exc_info.value.status_code == 400
        assert "unsafe column name" in exc_info.value.detail

    async def test_query_timeout_returns_504(self, mock_conn):
        """QueryCanceledError (statement_timeout) should map to 504."""
        mock_conn.fetchval = AsyncMock(side_effect=asyncpg.QueryCanceledError("statement timeout"))
        with pytest.raises(Exception) as exc_info:
            await fetch_mvt_tile(_make_layer(), mock_conn, 10, 512, 512)
        assert exc_info.value.status_code == 504
        assert "timed out" in exc_info.value.detail

    async def test_non_integer_id_returns_422(self, mock_conn):
        """ST_AsMVT rejects non-integer id columns. PostgresError should map
        to 422 with a user-actionable message, not bubble up as a 500."""
        mock_conn.fetchval = AsyncMock(
            side_effect=asyncpg.exceptions.InternalServerError(
                "mvt_agg_transfn: Could not find column 'id' of integer type"
            )
        )
        with pytest.raises(Exception) as exc_info:
            await fetch_mvt_tile(_make_layer(), mock_conn, 10, 512, 512)
        assert exc_info.value.status_code == 422
        assert "cannot be rendered as vector tiles" in exc_info.value.detail
        assert "integer type" in exc_info.value.detail

    async def test_generic_postgres_error_returns_422(self, mock_conn):
        """Any other PostgresError (e.g. undefined column) should also map
        to 422 rather than crashing with a 500."""
        mock_conn.fetchval = AsyncMock(
            side_effect=asyncpg.exceptions.UndefinedColumnError(
                'column "nonexistent" does not exist'
            )
        )
        with pytest.raises(Exception) as exc_info:
            await fetch_mvt_tile(_make_layer(), mock_conn, 10, 512, 512)
        assert exc_info.value.status_code == 422
        assert "cannot be rendered as vector tiles" in exc_info.value.detail

    async def test_successful_fetch_returns_bytes(self, mock_conn):
        """Happy path: valid query returns MVT bytes."""
        fake_mvt = b"\x1a\x00"  # minimal protobuf-like bytes
        mock_conn.fetchval = AsyncMock(return_value=fake_mvt)
        result = await fetch_mvt_tile(_make_layer(), mock_conn, 10, 512, 512)
        assert result == fake_mvt

    async def test_empty_tile_returns_none(self, mock_conn):
        """When PostGIS returns None (no features in tile), result is None."""
        mock_conn.fetchval = AsyncMock(return_value=None)
        result = await fetch_mvt_tile(_make_layer(), mock_conn, 10, 512, 512)
        assert result is None



# ---------------------------------------------------------------------------
# The vector tile route keeps the tiles fetch_mvt_tile draws
# ---------------------------------------------------------------------------


class KeptTiles:
    """The tile cache's get, put and invalidate_layer, in memory, keyed as the real one keys them (TileCache._key and
    _pattern, with whatever names the key the route passes): each tile with the time it is kept for (None: the
    cache's usual time)."""

    def __init__(self):
        self.kept: dict[str, tuple[bytes, int | None]] = {}

    async def get(self, layer_id, z, x, y, fmt=MVT_FMT, **name):
        kept = self.kept.get(TileCache._key(layer_id, z, x, y, fmt, **name))
        return None if kept is None else kept[0]

    async def put(self, layer_id, z, x, y, tile, ttl=None, fmt=MVT_FMT, **name):
        self.kept[TileCache._key(layer_id, z, x, y, fmt, **name)] = (tile, ttl)

    async def invalidate_layer(self, layer_id):
        patterns = [TileCache._pattern(layer_id, fmt) for fmt in LAYER_FMTS]
        for key in [key for key in self.kept if any(fnmatchcase(key, pattern) for pattern in patterns)]:
            del self.kept[key]


EDITED = datetime(2026, 12, 19, 7, 0, tzinfo=timezone.utc)


def _vector_layer(edited=EDITED):
    return MapLayer(layer_id="LvectorTile1", type="postgis", postgis_connection_id="Ctest001", last_edited=edited)


@pytest.fixture
def vector_route(monkeypatch):
    """The vector tile route with its database, PostGIS and tile cache replaced. Returns the kept tiles, the tiles
    PostGIS was asked for, and `reply`: what PostGIS answers next."""
    kept, asked, reply = KeptTiles(), [], {"tile": b"\x1a\x00"}

    class Database:
        async def fetchrow(self, *_):
            return {"connection_uri": "postgresql://postgis.test/parcels"}

    @asynccontextmanager
    async def database(*_):
        yield Database()

    @asynccontextmanager
    async def postgis(*_):
        yield object()

    async def draw(layer, conn, z, x, y):
        asked.append((z, x, y))
        return reply["tile"]

    monkeypatch.setattr(layer_router, "tile_cache", kept)
    monkeypatch.setattr(layer_router, "async_conn", database)
    monkeypatch.setattr(layer_router, "get_pooled_connection", postgis)
    monkeypatch.setattr(layer_router, "fetch_mvt_tile", draw)
    return kept, asked, reply


async def _view(layer, z=10, x=512, y=512):
    """The route's reply to a map asking for tile z/x/y of `layer`, the viewer staying on the page."""

    async def receive():
        await asyncio.Event().wait()
        return {"type": "http.disconnect"}

    return await layer_router.get_layer_mvt_tile(z, x, y, Request({"type": "http", "headers": []}, receive), layer=layer)


class TestVectorTileRoute:
    async def test_a_tile_is_kept_and_the_next_view_is_served_from_it(self, vector_route):
        kept, asked, _ = vector_route

        first = await _view(_vector_layer())
        again = await _view(_vector_layer())

        assert first.body == again.body == b"\x1a\x00"
        assert asked == [(10, 512, 512)], "the second view comes from the cache, PostGIS is not asked again"
        assert kept.kept == {
            TileCache._key("LvectorTile1", 10, 512, 512, MVT_FMT, version=layer_version(EDITED)): (b"\x1a\x00", None)
        }

    async def test_an_empty_tile_is_kept_only_for_a_short_while(self, vector_route):
        """A square with no features is drawn as an empty tile: kept 5 minutes, as fetch_mvt_tile kept it."""
        kept, _, reply = vector_route
        reply["tile"] = b""

        assert (await _view(_vector_layer())).body == b""
        assert list(kept.kept.values()) == [(b"", EMPTY_MVT_TTL)]

    async def test_a_tile_postgis_returns_nothing_for_is_not_kept(self, vector_route):
        kept, _, reply = vector_route
        reply["tile"] = None

        assert (await _view(_vector_layer())).body == b""
        assert kept.kept == {}

    async def test_a_tile_drawn_before_the_layer_changed_is_not_served_after_the_change(self, vector_route,
                                                                                          monkeypatch):
        """As for raster tiles: a view still drawing from the layer as it was when a change clears its kept tiles
        keeps its tile after that; the next view, of the changed layer, gets the tile drawn from it as it is now."""
        kept, _, _ = vector_route
        before, after = _vector_layer(), _vector_layer(EDITED + timedelta(minutes=1))
        drawing, changed = asyncio.Event(), asyncio.Event()

        async def draw(layer, conn, z, x, y):
            if layer is before:
                drawing.set()
                await changed.wait()
                return b"\x1a\x01old"
            return b"\x1a\x01new"

        monkeypatch.setattr(layer_router, "fetch_mvt_tile", draw)
        first = asyncio.create_task(_view(before))
        await drawing.wait()
        await kept.invalidate_layer("LvectorTile1")  # the change clears the layer's kept tiles...
        changed.set()  # ...while the first view is still drawing from the layer as it was
        assert (await first).body == b"\x1a\x01old"

        assert (await _view(after)).body == b"\x1a\x01new"
