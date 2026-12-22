import pytest

from src.dependencies.base_map import OpenStreetMapProvider, get_base_map_provider
from src.routes import basemap_routes


@pytest.mark.anyio
async def test_get_available_basemaps(auth_client, expected_basemaps):
    """Test that the /api/basemaps/available endpoint returns expected basemaps."""
    response = await auth_client.get("/api/basemaps/available")
    assert response.status_code == 200

    data = response.json()
    assert "styles" in data
    assert isinstance(data["styles"], list)
    for style in expected_basemaps["available_styles"]:
        assert style in data["styles"]


@pytest.mark.anyio
async def test_create_map_and_update_basemap(auth_client, expected_basemaps):
    """Test creating a map and updating its basemap setting."""
    # First create a map
    create_payload = {
        "title": "Basemap Test Map",
    }
    create_response = await auth_client.post("/api/maps/create", json=create_payload)
    assert create_response.status_code == 200
    map_data = create_response.json()
    map_id = map_data["id"]

    # Update the map's basemap to the second available style
    second_style = expected_basemaps["available_styles"][1]
    update_payload = {"basemap": second_style}
    update_response = await auth_client.patch(
        f"/api/maps/{map_id}", json=update_payload
    )
    assert update_response.status_code == 200

    update_data = update_response.json()
    assert "message" in update_data
    assert update_data["map_id"] == map_id
    assert update_data["basemap"] == second_style

    # Get the style.json and verify it uses the correct basemap
    style_response = await auth_client.get(f"/api/maps/{map_id}/style.json")
    assert style_response.status_code == 200

    style_data = style_response.json()
    assert "metadata" in style_data
    assert "current_basemap" in style_data["metadata"]
    assert style_data["metadata"]["current_basemap"] == second_style
    # Just verify it's a valid MapLibre style
    assert "version" in style_data
    assert "sources" in style_data
    assert "layers" in style_data


@pytest.mark.anyio
async def test_create_map_and_update_basemap_to_openstreetmap(
    auth_client, expected_basemaps
):
    """Test creating a map and updating its basemap to first available style."""
    # First create a map
    create_payload = {
        "title": "First Style Test Map",
    }
    create_response = await auth_client.post("/api/maps/create", json=create_payload)
    assert create_response.status_code == 200
    map_data = create_response.json()
    map_id = map_data["id"]

    # Update the map's basemap to first style
    first_style = expected_basemaps["first_style"]
    update_payload = {"basemap": first_style}
    update_response = await auth_client.patch(
        f"/api/maps/{map_id}", json=update_payload
    )
    assert update_response.status_code == 200

    update_data = update_response.json()
    assert update_data["basemap"] == first_style

    # Get the style.json and verify it uses the first style basemap
    style_response = await auth_client.get(f"/api/maps/{map_id}/style.json")
    assert style_response.status_code == 200

    style_data = style_response.json()
    assert style_data["metadata"]["current_basemap"] == first_style
    assert style_data["name"] == expected_basemaps["default_style_name"]


@pytest.mark.anyio
async def test_map_style_defaults_to_first_available_basemap(
    auth_client, expected_basemaps
):
    """Test that a new map without a basemap setting uses the first available basemap."""
    # Create a map
    create_payload = {
        "title": "Default Basemap Test",
        "description": "Test default basemap behavior",
    }
    create_response = await auth_client.post("/api/maps/create", json=create_payload)
    assert create_response.status_code == 200
    map_data = create_response.json()
    map_id = map_data["id"]

    # Get the style.json without setting a basemap
    style_response = await auth_client.get(f"/api/maps/{map_id}/style.json")
    assert style_response.status_code == 200

    style_data = style_response.json()
    # Should default to first available basemap
    first_style = expected_basemaps["first_style"]
    assert (
        style_data["metadata"]["current_basemap"] is None
        or style_data["metadata"]["current_basemap"] == first_style
    )
    assert style_data["name"] == expected_basemaps["default_style_name"]


@pytest.mark.anyio
async def test_update_basemap_with_invalid_name(auth_client, expected_basemaps):
    """Test updating basemap with an invalid basemap name still works (provider handles it)."""
    # Create a map first
    create_payload = {
        "title": "Invalid Basemap Test",
        "description": "Test invalid basemap handling",
    }
    create_response = await auth_client.post("/api/maps/create", json=create_payload)
    assert create_response.status_code == 200
    map_data = create_response.json()
    map_id = map_data["id"]

    # Update with invalid basemap name
    update_payload = {"basemap": "nonexistent"}
    update_response = await auth_client.patch(
        f"/api/maps/{map_id}", json=update_payload
    )
    assert update_response.status_code == 200

    update_data = update_response.json()
    assert update_data["basemap"] == "nonexistent"

    # Get style should still work (provider handles invalid names)
    style_response = await auth_client.get(f"/api/maps/{map_id}/style.json")
    assert style_response.status_code == 200

    style_data = style_response.json()
    # Invalid basemap should stay as requested but provider falls back to openstreetmap
    assert style_data["metadata"]["current_basemap"] == "nonexistent"
    assert style_data["name"] == "OpenStreetMap"


@pytest.mark.anyio
async def test_update_nonexistent_map_basemap(auth_client):
    """Test updating basemap on a nonexistent map returns 404."""
    update_payload = {"basemap": "openfreemap"}
    update_response = await auth_client.patch(
        "/api/maps/nonexistent123", json=update_payload
    )
    assert update_response.status_code == 404


@pytest.mark.anyio
async def test_update_map_empty_payload(auth_client):
    """Test updating map with empty payload returns appropriate message."""
    # Create a map first
    create_payload = {
        "title": "Empty Update Test",
        "description": "Test empty update payload",
    }
    create_response = await auth_client.post("/api/maps/create", json=create_payload)
    assert create_response.status_code == 200
    map_data = create_response.json()
    map_id = map_data["id"]

    # Send empty update
    update_payload = {}
    update_response = await auth_client.patch(
        f"/api/maps/{map_id}", json=update_payload
    )
    assert update_response.status_code == 200

    update_data = update_response.json()
    assert "message" in update_data
    assert "No basemap update provided" in update_data["message"]


@pytest.mark.anyio
async def test_render_basemap_openstreetmap(auth_client, expected_basemaps):
    """Test rendering first available basemap."""
    first_style = expected_basemaps["first_style"]
    response = await auth_client.get(
        "/api/basemaps/render.png",
        params={"basemap": first_style},
    )
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"

    content = response.content
    assert len(content) > 1000
    assert content.startswith(b"\x89PNG")


@pytest.mark.anyio
async def test_render_basemap_openfreemap(auth_client, expected_basemaps):
    """Test rendering second available basemap."""
    second_style = expected_basemaps["available_styles"][1]
    response = await auth_client.get(
        "/api/basemaps/render.png",
        params={"basemap": second_style},
    )
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"

    content = response.content
    assert len(content) > 1000
    assert content.startswith(b"\x89PNG")


@pytest.mark.anyio
async def test_render_basemap_invalid_basemap_name(auth_client):
    """Test rendering with invalid basemap name returns 400."""
    response = await auth_client.get(
        "/api/basemaps/render.png",
        params={"basemap": "nonexistent"},
    )
    assert response.status_code == 400
    error_data = response.json()
    assert "Invalid basemap" in error_data["detail"]
    assert "Available options:" in error_data["detail"]


class _NoPreviewKept:
    """Object storage with no basemap preview kept yet."""

    async def head_object(self, **kwargs):
        raise RuntimeError("no preview kept")


@pytest.mark.anyio
async def test_the_stand_in_for_a_basemap_preview_that_cannot_be_drawn_is_kept_by_no_one(monkeypatch):
    # /api/basemaps/ is public data, so a reply that says nothing is kept by a CDN such as Cloudflare for an hour
    # (CacheControlMiddleware, src/wsgi.py): the blank stand-in would outlast the failure. no-cache is left as said.
    async def no_previews():
        return _NoPreviewKept()

    async def cannot_draw(**kwargs):
        raise RuntimeError("renderer down")

    monkeypatch.setattr(basemap_routes, "get_async_s3_client", no_previews)
    monkeypatch.setattr(basemap_routes, "get_bucket_name", lambda: "basemap-test")
    monkeypatch.setattr(basemap_routes, "render_map_internal", cannot_draw)

    reply = await basemap_routes.render_basemap(basemap="openstreetmap", base_map=get_base_map_provider())

    assert reply.media_type == "image/png"
    assert reply.headers.get("cache-control") == "no-cache"


async def test_every_background_offered_has_its_name_and_draws_itself():
    """What the picker shows is a word a person reads, and nothing offered needs a key: a background whose maker began to
    stamp "API KEY REQUIRED" on every tile stood in the list until 2026-12-21, and maps may still have it saved."""
    provider = OpenStreetMapProvider()
    offered = provider.get_available_styles()
    assert set(provider.get_style_display_names()) == set(offered)
    assert not any(name.startswith("carto") for name in offered)
    for old in ("carto_dark", "carto_voyager"):
        assert (await provider.get_base_style(old))["name"] == "OpenStreetMap"
