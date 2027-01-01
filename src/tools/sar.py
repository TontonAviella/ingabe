import asyncio
from typing import Any, Dict, Optional

from pydantic import BaseModel, Field

from src.services import sar_water
from src.tools.pyd import IngabeToolCallMetaArgs


def _parse_bbox(bbox_str: str) -> tuple[float, float, float, float]:
    parts = [float(x.strip()) for x in bbox_str.split(",")]
    if len(parts) != 4:
        raise ValueError(f"bbox must have 4 values, got {len(parts)}")
    return (parts[0], parts[1], parts[2], parts[3])


def _none_if_empty(s: Optional[str]) -> Optional[str]:
    return s.strip() if s and s.strip() else None


def _enrich_with_displayable_geojson(
    result: Dict[str, Any],
    bbox: tuple[float, float, float, float],
    style_hint: str,
    title: str,
) -> Dict[str, Any]:
    """Move the result's top-level 'geojson' into a displayable_geojson payload.

    SAR water/flood services return a top-level 'geojson' FeatureCollection. Sage
    needs that shape repackaged as displayable_geojson so it can dispatch
    display_geojson_layer. We pop the raw geojson off the top level to keep LLM
    context lean — the same data lives inside displayable_geojson.geojson.
    """
    if not isinstance(result, dict) or result.get("status") != "success":
        return result
    fc = result.get("geojson")
    if not isinstance(fc, dict) or not fc.get("features"):
        return result
    bbox_str = f"{bbox[0]},{bbox[1]},{bbox[2]},{bbox[3]}"
    result["displayable_geojson"] = {
        "geojson": fc,
        "style_hint": style_hint,
        "title": title,
        "bbox": bbox_str,
    }
    result.pop("geojson", None)
    return result


class PredictNdviFromSarArgs(BaseModel):
    bbox: str = Field(..., description="Bounding box as 'minLon,minLat,maxLon,maxLat'.")
    target_date: str = Field(
        "",
        description="Target date YYYY-MM-DD, OR empty string '' to use the most recent SAR scene.",
    )


class DetectFloodExtentArgs(BaseModel):
    bbox: str = Field(..., description="Bounding box as 'minLon,minLat,maxLon,maxLat'.")
    date_before: str = Field(..., description="Pre-flood date YYYY-MM-DD.")
    date_after: str = Field(..., description="Post-flood date YYYY-MM-DD.")


# It did not pass our own test, so whoever reads the figure is told.
_RADAR_GREEN_TESTED = ("In our own test on Rwandan land this estimate was about 0.07 off, more than the 0.05 we allow. Say so with the figure, "
                       "and do not use it for a decision or a comparison.")


async def predict_ndvi_from_sar(
    args: PredictNdviFromSarArgs, meta: IngabeToolCallMetaArgs
) -> dict:
    """Predict NDVI from Sentinel-1 SAR backscatter using ML model."""
    from src.services.sar_ndvi import get_sar_ndvi_predictor

    svc = get_sar_ndvi_predictor()
    bbox = _parse_bbox(args.bbox)
    told = await asyncio.get_running_loop().run_in_executor(
        None, lambda: svc.predict_ndvi(bbox, _none_if_empty(args.target_date))
    )
    return {**told, "tested": _RADAR_GREEN_TESTED} if "predicted_ndvi" in told else told


async def detect_flood_extent(
    args: DetectFloodExtentArgs, meta: IngabeToolCallMetaArgs
) -> dict:
    """Find new open water by comparing two radar passes of one orbit, before and after a flood. Returns its area and, in 'displayable_geojson', its outlines: call display_geojson_layer with style_hint='flood_extent' to draw them. Water under a standing crop, papyrus or trees is not seen: say so when none is found."""
    bbox = _parse_bbox(args.bbox)
    result = await asyncio.get_running_loop().run_in_executor(
        None, sar_water.detect_flood, bbox, args.date_before, args.date_after
    )
    return _enrich_with_displayable_geojson(
        result, bbox,
        style_hint="flood_extent",
        title=f"New open water, {result.get('before_date')} to {result.get('after_date')}",
    )
