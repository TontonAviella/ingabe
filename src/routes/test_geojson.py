import pytest
import os
import json
from contextlib import asynccontextmanager
from pathlib import Path

from src.routes import layer_router
from src.structures import async_conn
from src.utils import generate_id


@pytest.fixture
async def test_map_with_layer(auth_client):
    map_response = await auth_client.post(
        "/api/maps/create",
        json={
            "title": "Geoprocessing Test Map",
        },
    )
    assert map_response.status_code == 200, f"Failed to create map: {map_response.text}"
    map_id = map_response.json()["id"]

    file_path = str(
        Path(__file__).parent.parent.parent / "test_fixtures" / "UScounties.gpkg"
    )

    if not os.path.exists(file_path):
        pytest.skip(f"Test file {file_path} not found")

    with open(file_path, "rb") as f:
        files = {"file": ("UScounties.gpkg", f)}
        data = {"layer_name": "UScounties"}

        layer_response = await auth_client.post(
            f"/api/maps/{map_id}/layers", files=files, data=data
        )

        assert layer_response.status_code == 200, (
            f"Failed to upload layer: {layer_response.text}"
        )
        layer_id = layer_response.json()["id"]

    return {"map_id": map_id, "layer_id": layer_id}


@pytest.fixture
async def test_map_with_airports_layer(auth_client):
    map_response = await auth_client.post(
        "/api/maps/create",
        json={
            "title": "Airports Test Map",
        },
    )
    assert map_response.status_code == 200, f"Failed to create map: {map_response.text}"
    map_id = map_response.json()["id"]

    file_path = str(
        Path(__file__).parent.parent.parent / "test_fixtures" / "airports.fgb"
    )

    if not os.path.exists(file_path):
        pytest.skip(f"Test file {file_path} not found")

    with open(file_path, "rb") as f:
        files = {"file": ("airports.fgb", f)}
        data = {"layer_name": "Alaska Airports"}

        layer_response = await auth_client.post(
            f"/api/maps/{map_id}/layers", files=files, data=data
        )

        assert layer_response.status_code == 200, (
            f"Failed to upload layer: {layer_response.text}"
        )
        layer_id = layer_response.json()["id"]

    return {"map_id": map_id, "layer_id": layer_id}


@pytest.mark.anyio
async def test_layer_geojson_endpoint(test_map_with_airports_layer, auth_client):
    layer_id = test_map_with_airports_layer["layer_id"]

    response = await auth_client.get(f"/api/layer/{layer_id}.geojson")

    assert response.status_code == 200, f"GeoJSON request failed: {response.text}"
    assert response.headers["Content-Type"] == "application/geo+json"

    geojson_data = json.loads(response.content)

    assert "type" in geojson_data
    assert geojson_data["type"] == "FeatureCollection"
    assert "features" in geojson_data

    assert len(geojson_data["features"]) == 76, (
        f"Expected 76 features, got {len(geojson_data['features'])}"
    )

    longitudes = []
    latitudes = []

    for feature in geojson_data["features"]:
        assert "geometry" in feature
        assert "coordinates" in feature["geometry"]

        coordinates = feature["geometry"]["coordinates"]

        longitudes.append(coordinates[0])
        latitudes.append(coordinates[1])

        assert -180 <= coordinates[0] <= -130, (
            f"Longitude {coordinates[0]} not in Alaska range"
        )

        assert 51 <= coordinates[1] <= 72, (
            f"Latitude {coordinates[1]} not in Alaska range"
        )

    assert -180 <= min(longitudes) <= -130, (
        f"Minimum longitude {min(longitudes)} outside Alaska range"
    )
    assert -180 <= max(longitudes) <= -130, (
        f"Maximum longitude {max(longitudes)} outside Alaska range"
    )
    assert 51 <= min(latitudes) <= 72, (
        f"Minimum latitude {min(latitudes)} outside Alaska range"
    )
    assert 51 <= max(latitudes) <= 72, (
        f"Maximum latitude {max(latitudes)} outside Alaska range"
    )

    sample_feature = geojson_data["features"][0]
    assert "properties" in sample_feature
    assert "NAME" in sample_feature["properties"], "NAME property missing from feature"


@pytest.mark.anyio
async def test_a_layer_s_geojson_is_kept_only_by_the_viewer_s_browser(test_map_with_airports_layer, auth_client):
    # A layer's GeoJSON needs the viewer's sign-in: a CDN such as Cloudflare keeping it would hand the layer to the
    # next request for the same address, signed in or not.
    layer_id = test_map_with_airports_layer["layer_id"]
    response = await auth_client.get(f"/api/layer/{layer_id}.geojson")
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "private, max-age=86400"


@pytest.mark.anyio
async def test_a_postgis_layer_s_geojson_is_kept_only_by_the_viewer_s_browser(auth_client, monkeypatch):
    # A PostGIS layer's GeoJSON is read from the project's own database with the viewer's sign-in: a CDN such as
    # Cloudflare keeping it would hand the layer to the next request for the same address, signed in or not.
    created = await auth_client.post("/api/maps/create", json={"title": "PostGIS GeoJSON"})
    assert created.status_code == 200, created.text
    map_id = created.json()["id"]
    connection_id, layer_id = generate_id(prefix="C"), generate_id(prefix="L")
    async with async_conn("test_geojson") as conn:
        row = await conn.fetchrow("SELECT owner_uuid, project_id FROM user_mundiai_maps WHERE id = $1", map_id)
        assert row is not None, map_id
        await conn.execute(
            "INSERT INTO project_postgres_connections (id, project_id, user_id, connection_uri, connection_name) "
            "VALUES ($1, $2, $3, 'postgresql://example.invalid/db', 'Cooperative database')",
            connection_id, row["project_id"], row["owner_uuid"],
        )
        await conn.execute(
            "INSERT INTO map_layers (layer_id, owner_uuid, name, type, source_map_id, postgis_connection_id, "
            "postgis_query) VALUES ($1, $2, 'Cooperative plots', 'postgis', $3, $4, 'SELECT 1')",
            layer_id, row["owner_uuid"], map_id, connection_id,
        )
        await conn.execute(
            "UPDATE user_mundiai_maps SET layers = array_append(COALESCE(layers, '{}'), $1) WHERE id = $2",
            layer_id, map_id,
        )

    class _Database:  # the project's own database, which the tests do not have
        async def fetch(self, _query):
            return [{"fc": {"type": "FeatureCollection", "features": []}}]

    @asynccontextmanager
    async def _pooled(_connection_uri):
        yield _Database()

    monkeypatch.setattr(layer_router, "get_pooled_connection", _pooled)
    response = await auth_client.get(f"/api/layer/{layer_id}.geojson")
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "private, max-age=300"
