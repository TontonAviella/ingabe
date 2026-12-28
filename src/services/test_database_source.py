"""The squares a map asks for of a layer drawn from a database (map_service.database_source)."""

import pytest

from src.services.admin_boundaries import reads_only_borders
from src.services.map_service import database_source

BOX = [29.754, -2.388, 29.776, -2.342]
ONE_CELL = "SELECT cell_id AS id, cell_name, geom\nFROM rwanda_cell_boundaries\nWHERE cell_name = 'Gahondo'"


def test_a_border_is_asked_for_only_where_it_lies():
    """A cell far from the farm was asked for over 500 times in a minute with the hills on (2026-12-28)."""
    source = database_source("/api/layer/L1/{z}/{x}/{y}.mvt", ONE_CELL, BOX)
    assert source == {"type": "vector", "tiles": ["/api/layer/L1/{z}/{x}/{y}.mvt"], "minzoom": 0, "maxzoom": 14, "bounds": BOX}


@pytest.mark.parametrize("query, box", [
    ("SELECT id, geom FROM farm_visits", BOX),  # more visits may come, outside the box of today's
    (ONE_CELL, None),
    (ONE_CELL, [29.7, -2.3]),
    (None, BOX),
])
def test_any_other_layer_is_asked_for_everywhere(query, box):
    source = database_source("/t", query, box)
    assert "bounds" not in source and source["maxzoom"] == 18


@pytest.mark.parametrize("query, only", [
    (ONE_CELL, True),
    ('select d.geom from public."rwanda_district_boundaries" d join (VALUES (\'Huye\', 0.6)) AS v(name, ndvi) ON d.district = v.name', True),
    ("SELECT s.geom FROM rwanda_sector_boundaries s JOIN rwanda_district_boundaries d ON ST_Within(s.geom, d.geom)", True),
    ("SELECT v.geom FROM rwanda_cell_boundaries c JOIN farm_visits v ON ST_Within(v.geom, c.geom)", False),
    ("SELECT v.geom FROM rwanda_cell_boundaries c, farm_visits v WHERE ST_Within(v.geom, c.geom)", False),
    ("SELECT v.geom FROM rwanda_cell_boundaries, farm_visits v", False),
    ("SELECT v.geom FROM rwanda_cell_boundaries c JOIN rwanda_sector_boundaries s ON s.id = c.sid, farm_visits v", False),
    ("SELECT v.geom FROM (SELECT * FROM rwanda_cell_boundaries WHERE id IN (1, 2)) c, farm_visits v", False),
    ("SELECT v.geom FROM (farm_visits v JOIN rwanda_cell_boundaries c ON c.id = v.cell)", False),
    ("SELECT v.geom FROM rwanda_cell_boundaries c JOIN /* all */ farm_visits v ON true", False),
    ("SELECT v.geom FROM rwanda_cell_boundaries c -- all\n, farm_visits v", False),
    ("SELECT ROW_NUMBER() OVER (ORDER BY cell_name, sector) AS id, geom FROM rwanda_cell_boundaries WHERE id IN (1, 2) ORDER BY cell_name, sector", True),
    ("WITH near AS (SELECT geom FROM farm_visits) SELECT geom FROM near", False),
    ("SELECT 1 AS id, ST_MakePoint(29.5, -2.2) AS geom", False),
    ("", False),
])
def test_only_rwandas_borders_are_known_to_stay(query, only):
    assert reads_only_borders(query) is only
