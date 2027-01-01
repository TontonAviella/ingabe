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

"""Open-Meteo multi-model weather forecast engine.

Fuses 4 weather models via the free Open-Meteo API:
  Physics-based NWP:
    ECMWF IFS  (9km)  — European Centre, 4D-Var data assimilation
    GFS        (13km) — NOAA/NCEP, semi-Lagrangian dynamics
    ICON       (11km) — DWD (German Weather Service), icosahedral grid
  AI-based:
    GraphCast  (28km) — Google DeepMind, graph neural network

Returns daily forecasts with per-model values, consensus statistics,
agricultural risk assessment, and natural-language briefing.
"""

from __future__ import annotations

import logging
import urllib.request
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from src.services import web_tls

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Open-Meteo multi-model configuration
# ---------------------------------------------------------------------------

_OPENMETEO_API = "https://api.open-meteo.com/v1/forecast"
_OPENMETEO_MODELS = ["ecmwf_ifs025", "gfs_global", "icon_global", "gfs_graphcast025"]
_OPENMETEO_RESOLUTIONS = {"ecmwf_ifs025": 9, "gfs_global": 13, "icon_global": 11, "gfs_graphcast025": 28}
_OPENMETEO_LABELS = {
    "ecmwf_ifs025": "ECMWF IFS",
    "gfs_global": "GFS",
    "icon_global": "ICON",
    "gfs_graphcast025": "GraphCast",
}


# ---------------------------------------------------------------------------
# Terrain correction — Rwanda elevation range 1000-4500m
# 9km model grid cells average over huge elevation variation
# ---------------------------------------------------------------------------

_LAPSE_RATE_C_PER_KM = -6.5  # standard atmospheric lapse rate


def _fetch_field_elevation(lat: float, lon: float) -> Optional[float]:
    """Get actual field elevation from SRTM 90m via Open-Meteo."""
    import json as _json

    url = f"https://api.open-meteo.com/v1/elevation?latitude={lat}&longitude={lon}"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "mundi.ai/1.0"})
        with urllib.request.urlopen(req, timeout=5, context=web_tls.context()) as resp:
            data = _json.loads(resp.read().decode())
        elevs = data.get("elevation", [])
        return elevs[0] if elevs else None
    except Exception:
        return None


def apply_terrain_correction(
    daily: List[Dict[str, Any]],
    model_elev_m: Optional[float],
    field_elev_m: Optional[float],
) -> Dict[str, Any]:
    """Correct forecast for elevation difference between model grid and actual field.

    Temperature: standard lapse rate (-6.5 C/km).
    Precipitation: orographic enhancement for Rwanda highlands.
    Model grid cell at 1800m, actual field at 2400m = 600m difference =
      temperature -3.9 C, precipitation +10%.
    """
    if model_elev_m is None or field_elev_m is None:
        return {"applied": False, "reason": "elevation data unavailable"}

    elev_diff_m = field_elev_m - model_elev_m
    if abs(elev_diff_m) < 50:
        return {
            "applied": False,
            "reason": f"elevation difference only {elev_diff_m:.0f}m — no correction needed",
            "model_elevation_m": round(model_elev_m),
            "field_elevation_m": round(field_elev_m),
        }

    elev_diff_km = elev_diff_m / 1000.0
    temp_correction = _LAPSE_RATE_C_PER_KM * elev_diff_km

    # Orographic precipitation: higher terrain = more orographic lift in Rwanda
    # Conservative: +8% per 500m above grid cell, capped at 1.4x
    if elev_diff_m > 0:
        precip_factor = 1.0 + 0.08 * (elev_diff_m / 500.0)
        precip_factor = min(1.4, precip_factor)
    else:
        precip_factor = 1.0 + 0.05 * (elev_diff_m / 500.0)
        precip_factor = max(0.7, precip_factor)

    for day in daily:
        # Correct temperatures
        for temp_key in ("temperature_max", "temperature_min", "temperature_mean"):
            var = day.get(temp_key)
            if not var or "mean" not in var:
                continue
            var["mean"] = round(var["mean"] + temp_correction, 1)
            if "models" in var:
                for m in var["models"]:
                    var["models"][m] = round(var["models"][m] + temp_correction, 1)
            for bound in ("p10", "p90"):
                if bound in var:
                    var[bound] = round(var[bound] + temp_correction, 1)

        # Correct precipitation
        precip = day.get("precipitation_mm")
        if precip and "mean" in precip:
            precip["mean"] = round(precip["mean"] * precip_factor, 1)
            if "models" in precip:
                for m in precip["models"]:
                    precip["models"][m] = round(precip["models"][m] * precip_factor, 1)
            for bound in ("p10", "p90"):
                if bound in precip:
                    precip[bound] = round(precip[bound] * precip_factor, 1)
            precip["spread"] = round(precip.get("spread", 0) * precip_factor, 1)

    return {
        "applied": True,
        "model_elevation_m": round(model_elev_m),
        "field_elevation_m": round(field_elev_m),
        "elevation_difference_m": round(elev_diff_m),
        "temperature_correction_c": round(temp_correction, 1),
        "precipitation_factor": round(precip_factor, 2),
    }


def _today_there(data: Dict[str, Any]) -> date:
    """Today where the forecast is for. Its days are local ones, and in Rwanda London's day is yesterday until 02:00."""
    return (datetime.now(timezone.utc) + timedelta(seconds=data.get("utc_offset_seconds") or 0)).date()


def fetch_openmeteo_multimodel(
    lat: float, lon: float, forecast_days: int = 10,
) -> Dict[str, Any]:
    """Fetch multi-model forecast from Open-Meteo — 3 physics-based NWP + 1 AI model.

    Fuses ECMWF IFS (9km), GFS (13km), ICON (11km), and GraphCast (28km).
    Returns daily forecasts with per-model values and consensus statistics
    (mean, spread).  Model agreement = confidence; disagreement = uncertainty.
    """
    import json as _json

    capped_days = min(forecast_days, 16)
    params = (
        f"latitude={lat}&longitude={lon}"
        f"&daily=temperature_2m_max,temperature_2m_min,temperature_2m_mean,"
        f"precipitation_sum,wind_speed_10m_max,et0_fao_evapotranspiration"
        f"&hourly=soil_moisture_0_to_7cm,relative_humidity_2m"
        f"&models={','.join(_OPENMETEO_MODELS)}"
        f"&forecast_days={capped_days}"
        f"&past_days=7"
        f"&timezone=auto"
    )
    url = f"{_OPENMETEO_API}?{params}"

    try:
        req = urllib.request.Request(url, headers={"User-Agent": "mundi.ai/1.0"})
        with urllib.request.urlopen(req, timeout=15, context=web_tls.context()) as resp:
            data = _json.loads(resp.read().decode())
    except Exception as e:
        logger.error("Open-Meteo request failed: %s", e)
        return {"daily": [], "error": str(e)}

    daily_data = data.get("daily", {})
    times = daily_data.get("time", [])
    if not times:
        return {"daily": [], "error": "No daily data returned"}

    # Variables we care about and their suffixes per model
    vars_config = {
        "temperature_max": "temperature_2m_max",
        "temperature_min": "temperature_2m_min",
        "temperature_mean": "temperature_2m_mean",
        "precipitation_mm": "precipitation_sum",
        "wind_speed_max_kmh": "wind_speed_10m_max",
        "et0_mm": "et0_fao_evapotranspiration",
    }

    daily = []
    for i, date_str in enumerate(times):
        day: Dict[str, Any] = {"date": date_str}

        for out_key, api_var in vars_config.items():
            model_vals = {}
            for model in _OPENMETEO_MODELS:
                # Multi-model keys: var_model (e.g. temperature_2m_max_ecmwf_ifs025)
                col = f"{api_var}_{model}"
                arr = daily_data.get(col, [])
                if i < len(arr) and arr[i] is not None:
                    model_vals[model] = arr[i]

            if not model_vals:
                continue

            values = list(model_vals.values())
            mean_val = sum(values) / len(values)
            spread = max(values) - min(values) if len(values) > 1 else 0.0

            day[out_key] = {
                "mean": round(mean_val, 1),
                "spread": round(spread, 1),
                "models": {
                    _OPENMETEO_LABELS.get(m, m): round(v, 1)
                    for m, v in model_vals.items()
                },
                "n_models": len(model_vals),
            }

            # Add p10/p90 estimates from model spread for ensemble compatibility
            if len(values) >= 2:
                std = (sum((v - mean_val) ** 2 for v in values) / len(values)) ** 0.5
                if out_key == "precipitation_mm":
                    day[out_key]["p10"] = round(max(0.0, mean_val - 1.282 * std), 1)
                    day[out_key]["p90"] = round(mean_val + 1.282 * std, 1)
                else:
                    day[out_key]["p10"] = round(mean_val - 1.282 * std, 1)
                    day[out_key]["p90"] = round(mean_val + 1.282 * std, 1)

        daily.append(day)

    # Extract soil moisture from hourly (daily average of first model available)
    hourly = data.get("hourly", {})
    hourly_times = hourly.get("time", [])
    sm_key = None
    for model in _OPENMETEO_MODELS:
        k = f"soil_moisture_0_to_7cm_{model}"
        if k in hourly:
            sm_key = k
            break
    if sm_key is None and "soil_moisture_0_to_7cm" in hourly:
        sm_key = "soil_moisture_0_to_7cm"

    if sm_key and hourly_times:
        # Aggregate hourly soil moisture to daily
        sm_by_date: Dict[str, List[float]] = {}
        for j, ht in enumerate(hourly_times):
            d = ht[:10]
            vals = hourly.get(sm_key, [])
            if j < len(vals) and vals[j] is not None:
                sm_by_date.setdefault(d, []).append(vals[j])

        for day in daily:
            sm_vals = sm_by_date.get(day["date"], [])
            if sm_vals:
                day["soil_moisture_0_7cm_m3m3"] = round(sum(sm_vals) / len(sm_vals), 3)

    # Split past vs forecast days
    today_str = _today_there(data).isoformat()
    forecast_daily = [d for d in daily if d["date"] >= today_str]
    recent_daily = [d for d in daily if d["date"] < today_str]

    # Bias correction: compare recent hindcasts vs observed, then correct forecast
    from src.services.forecast_fusion import (
        apply_bias_correction,
        compute_bias_corrections,
    )

    corrections = compute_bias_corrections(recent_daily, lat, lon)
    if corrections:
        apply_bias_correction(forecast_daily, corrections)
        logger.info(
            "Bias correction applied: %d observed days, models=%s",
            corrections.get("observed_days", 0),
            list(corrections.get("weights", {}).keys()),
        )

    # Terrain correction — adjust for elevation difference between model grid and field
    model_elev = data.get("elevation")
    field_elev = _fetch_field_elevation(lat, lon)
    terrain_info = apply_terrain_correction(forecast_daily, model_elev, field_elev)
    if terrain_info.get("applied"):
        apply_terrain_correction(recent_daily, model_elev, field_elev)
        logger.info(
            "Terrain correction: field=%dm vs model=%dm (diff=%dm), temp %+.1fC, precip x%.2f",
            terrain_info["field_elevation_m"],
            terrain_info["model_elevation_m"],
            terrain_info["elevation_difference_m"],
            terrain_info["temperature_correction_c"],
            terrain_info["precipitation_factor"],
        )

    # Risk assessment on forecast days only
    assess_daily_risk(forecast_daily)
    risk_summary = assess_period_risk(forecast_daily)

    # Recent rainfall context for the insurer
    recent_precip = []
    for d in recent_daily:
        p = d.get("precipitation_mm", {})
        if p:
            recent_precip.append(p.get("mean", 0))
    if recent_precip:
        risk_summary["recent_7day_rainfall_mm"] = round(sum(recent_precip), 1)
        risk_summary["recent_avg_daily_mm"] = round(sum(recent_precip) / len(recent_precip), 1)

    return {
        "model": "MULTI",
        "type": "NWP + AI fusion",
        "models_used": [_OPENMETEO_LABELS.get(m, m) for m in _OPENMETEO_MODELS],
        "source": "Multi-model ensemble — ECMWF IFS (9km) + GFS (13km) + ICON (11km) + GraphCast (28km)",
        "resolution_km": 9,
        "location": {"lat": data.get("latitude", lat), "lon": data.get("longitude", lon)},
        "elevation_m": data.get("elevation"),
        "field_elevation_m": field_elev,
        "timezone": data.get("timezone"),
        "risk_summary": risk_summary,
        "terrain_correction": terrain_info,
        "bias_correction": {
            "applied": bool(corrections),
            "observed_days": corrections.get("observed_days", 0) if corrections else 0,
            "weights": corrections.get("weights", {}) if corrections else {},
        },
        "recent": recent_daily,
        "daily": forecast_daily,
    }


# ---------------------------------------------------------------------------
# Insurance risk assessment layer
# ---------------------------------------------------------------------------

# Rwanda Season A (Sep-Jan) and Season B (Feb-Jun) rainfall thresholds (mm/day)
_HEAVY_RAIN_THRESHOLD = 20.0   # flood/erosion risk
_DRY_DAY_THRESHOLD = 2.0       # drought risk below this
# A day is called dry when every model says so. Against 100 days in 30 districts (15 September to 23 December 2026, with three of the
# four models) such a day was dry 8 times in 10, one to four days ahead. A limit on the models' average finds more of the dry days, but
# is right only 6 or 7 times in 10: a dry spell is told only when it is likely, and the words say what is missed.
DRY_DAYS_NOTE = ("A day counts as dry only when every model says so. Such days are usually dry, but most dry days are not foreseen: "
                 "about 4 in 10 were, one day ahead, and 2 in 10 three days ahead.")


def _model_confidence(day_var: Dict[str, Any]) -> str:
    """Translate model agreement into confidence language.

    4 models agree (spread < 20% of mean) → HIGH
    2-3 agree (spread 20-60% of mean)     → MODERATE
    Models diverge (spread > 60% of mean) → LOW
    """
    spread = day_var.get("spread", 0)
    mean = abs(day_var.get("mean", 0))
    n = day_var.get("n_models", 1)
    if n < 2:
        return "SINGLE_MODEL"
    if mean < 0.1:
        # Near-zero mean — use absolute spread
        return "HIGH" if spread < 1.0 else "MODERATE" if spread < 5.0 else "LOW"
    ratio = spread / mean
    if ratio < 0.2:
        return "HIGH"
    elif ratio < 0.6:
        return "MODERATE"
    return "LOW"


def assess_daily_risk(daily: List[Dict[str, Any]]) -> None:
    """Add risk assessment fields to each daily forecast in-place."""
    for day in daily:
        risk = {}

        # --- Precipitation risk ---
        precip = day.get("precipitation_mm", {})
        if precip:
            p_mean = precip.get("mean", 0)
            p_spread = precip.get("spread", 0)
            p_models = precip.get("models", {})
            p_vals = list(p_models.values()) if p_models else [p_mean]
            p_max = max(p_vals) if p_vals else p_mean

            confidence = _model_confidence(precip)

            # Excess rainfall risk
            if p_max >= _HEAVY_RAIN_THRESHOLD:
                risk["excess_rainfall"] = "HIGH"
                risk["excess_rainfall_detail"] = (
                    f"At least one model predicts {p_max:.0f}mm — "
                    f"flood/erosion risk. Confidence: {confidence}."
                )
            elif p_mean >= _HEAVY_RAIN_THRESHOLD * 0.5:
                risk["excess_rainfall"] = "MODERATE"
                risk["excess_rainfall_detail"] = (
                    f"Consensus {p_mean:.0f}mm, worst-case {p_max:.0f}mm. "
                    f"Confidence: {confidence}."
                )
            else:
                risk["excess_rainfall"] = "LOW"

            # Dry day flag
            if p_mean < _DRY_DAY_THRESHOLD and all(v < _DRY_DAY_THRESHOLD for v in p_vals):
                risk["dry_day"] = True
            else:
                risk["dry_day"] = False

            risk["precipitation_confidence"] = confidence

        # --- Temperature risk ---
        tmax = day.get("temperature_max", {})
        tmin = day.get("temperature_min", {})
        if tmax and tmin:
            tmax_mean = tmax.get("mean", 25)
            tmin_mean = tmin.get("mean", 15)

            if tmax_mean > 32:
                risk["heat_stress"] = "HIGH"
                risk["heat_stress_detail"] = f"Max temperature {tmax_mean:.0f}°C — crop heat stress likely."
            elif tmax_mean > 28:
                risk["heat_stress"] = "MODERATE"
            else:
                risk["heat_stress"] = "LOW"

            if tmin_mean < 10:
                risk["cold_stress"] = "HIGH"
                risk["cold_stress_detail"] = f"Min temperature {tmin_mean:.0f}°C — cold damage risk."
            elif tmin_mean < 13:
                risk["cold_stress"] = "MODERATE"
            else:
                risk["cold_stress"] = "LOW"

        # --- Soil moisture risk ---
        sm = day.get("soil_moisture_0_7cm_m3m3")
        if sm is not None:
            if sm < 0.15:
                risk["soil_drought"] = "HIGH"
                risk["soil_drought_detail"] = f"Soil moisture {sm:.2f} m³/m³ — wilting point risk."
            elif sm < 0.25:
                risk["soil_drought"] = "MODERATE"
            else:
                risk["soil_drought"] = "LOW"

            if sm > 0.50:
                risk["waterlogging"] = "HIGH"
            elif sm > 0.45:
                risk["waterlogging"] = "MODERATE"
            else:
                risk["waterlogging"] = "LOW"

        day["risk"] = risk


def assess_period_risk(daily: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Compute period-level risk summary across all forecast days."""
    if not daily:
        return {}

    n_days = len(daily)

    # Count risk days
    dry_days = sum(1 for d in daily if d.get("risk", {}).get("dry_day", False))
    excess_rain_days = sum(
        1 for d in daily
        if d.get("risk", {}).get("excess_rainfall") in ("HIGH", "MODERATE")
    )
    heat_stress_days = sum(
        1 for d in daily
        if d.get("risk", {}).get("heat_stress") in ("HIGH", "MODERATE")
    )

    # Total precipitation across period
    rain = [d["precipitation_mm"] for d in daily if d.get("precipitation_mm")]
    total_precip = sum(day["mean"] for day in rain)
    # a day no model gave rain for is not a dry one: the total says how many days it is of
    total_words = f"{total_precip:.0f}mm" + (f" over the {len(rain)} days that have a rain figure" if len(rain) < n_days else "")

    # Consecutive dry days (longest streak)
    max_consec_dry = 0
    current_streak = 0
    for d in daily:
        if d.get("risk", {}).get("dry_day", False):
            current_streak += 1
            max_consec_dry = max(max_consec_dry, current_streak)
        else:
            current_streak = 0

    # Overall confidence — temperature confidence is typically HIGH in tropics,
    # precipitation is where models disagree.  Report both separately so the
    # insurer knows what to trust and what to hedge.
    precip_confs = [_model_confidence(day) for day in rain]
    fewest_models = min((day.get("n_models", 1) for day in rain), default=0)
    precip_high_pct = sum(1 for c in precip_confs if c == "HIGH") / max(len(precip_confs), 1)
    precip_mod_pct = sum(1 for c in precip_confs if c in ("HIGH", "MODERATE")) / max(len(precip_confs), 1)

    # Drought risk assessment
    if max_consec_dry >= 5:
        drought_risk = "HIGH"
        drought_detail = (
            f"{max_consec_dry} consecutive dry days predicted "
            f"({dry_days}/{len(rain)} total dry days). "
            f"Crop water stress likely without irrigation."
        )
    elif max_consec_dry >= 3 or dry_days > len(rain) * 0.5:
        drought_risk = "MODERATE"
        drought_detail = (
            f"{dry_days}/{len(rain)} dry days, longest streak {max_consec_dry} days."
        )
    else:
        drought_risk = "LOW"
        drought_detail = f"{dry_days}/{len(rain)} days look dry to every model."

    # Flood risk
    if excess_rain_days >= 3:
        flood_risk = "HIGH"
        flood_detail = (
            f"{excess_rain_days} days with heavy rainfall risk. "
            f"Total period precipitation: {total_words}."
        )
    elif excess_rain_days >= 1:
        flood_risk = "MODERATE"
        flood_detail = (
            f"{excess_rain_days} day(s) with elevated rainfall. "
            f"Total: {total_words}."
        )
    else:
        flood_risk = "LOW"
        flood_detail = f"No heavy rainfall expected. Total: {total_words}."

    # --- Build the briefing ---
    # Determine the headline risk
    risk_levels = {"HIGH": 3, "MODERATE": 2, "LOW": 1}
    top_risk_name = "drought" if risk_levels.get(drought_risk, 0) >= risk_levels.get(flood_risk, 0) else "flood"
    top_risk_level = drought_risk if top_risk_name == "drought" else flood_risk
    all_low = drought_risk == "LOW" and flood_risk == "LOW" and heat_stress_days == 0

    # Sentence 1: headline
    if all_low:
        headline = (
            f"Looking at the next {n_days} days, no significant weather risks. "
            f"Expect {total_words} of rain in all."
        )
    elif top_risk_name == "flood":
        if flood_risk == "HIGH":
            headline = (
                f"Watch for heavy rain — {excess_rain_days} of the next {n_days} days "
                f"could bring intense rainfall, with {total_words} expected in all."
            )
        else:
            headline = (
                f"Some elevated rainfall ahead — {excess_rain_days} day(s) with heavier "
                f"rain in the next {n_days} days, {total_words} in all."
            )
    else:  # drought
        if drought_risk == "HIGH":
            headline = (
                f"Dry spell ahead — {max_consec_dry} consecutive days with little to no rain. "
                f"Crops without irrigation could face water stress."
            )
        else:
            headline = (
                f"A dry stretch — {dry_days} of the next {n_days} days look dry, "
                f"longest stretch {max_consec_dry} days."
            )

    # Add heat if relevant
    if heat_stress_days > 0:
        headline += f" Also, {heat_stress_days} day(s) with temperatures high enough to stress crops."

    # Sentence 2: what we're confident about, what we're not
    if fewest_models < 2:
        confidence_sentence = "For some days only one model gave the rain, so nothing shows how sure its amount is."
    elif precip_high_pct > 0.6:
        confidence_sentence = f"The {fewest_models} or more models asked agree closely on the rain of most days."
    elif precip_mod_pct > 0.5:
        confidence_sentence = (
            "On rainfall, the models mostly agree on "
            "which days are wet vs dry, but differ somewhat on exact amounts."
        )
    else:
        confidence_sentence = (
            "On rainfall, the models differ widely on how much comes: "
            "take the amounts as a rough guide."
        )

    briefing = f"{headline} {confidence_sentence}"

    return {
        "forecast_period_days": n_days,
        "total_precipitation_mm": round(total_precip, 1) if rain else None,
        "days_with_a_rain_figure": len(rain),
        "dry_days": dry_days,
        "dry_days_note": DRY_DAYS_NOTE,
        "consecutive_dry_days_max": max_consec_dry,
        "excess_rain_days": excess_rain_days,
        "heat_stress_days": heat_stress_days,
        "drought_risk": drought_risk,
        "flood_risk": flood_risk,
        "briefing": briefing,
    }


def _has_data(result: Dict[str, Any]) -> bool:
    """Check if a forecast result actually contains useful data."""
    # Single model
    daily = result.get("daily", [])
    if daily:
        return True
    # ALL models
    models = result.get("models", {})
    for m_data in models.values():
        if m_data.get("daily"):
            return True
    return False


# The farm advice above, and the neutral wording other industries get instead (masts care about
# heat and dry spells, not crops). Applied per request to a copy; the cached forecast keeps the farm wording.
_FARM_TO_NEUTRAL = (
    (" — crop heat stress likely.", " — very hot."),
    (" Crop water stress likely without irrigation.", ""),
    (" Crops without irrigation could face water stress.", ""),
    ("with temperatures high enough to stress crops", "with high temperatures"),
)


def without_farm_advice(value: Any) -> Any:
    """A deep copy of a forecast with every crop sentence replaced by neutral weather wording."""
    if isinstance(value, str):
        for farm, neutral in _FARM_TO_NEUTRAL:
            value = value.replace(farm, neutral)
        return value
    if isinstance(value, dict):
        return {k: without_farm_advice(v) for k, v in value.items()}
    if isinstance(value, list):
        return [without_farm_advice(v) for v in value]
    return value
