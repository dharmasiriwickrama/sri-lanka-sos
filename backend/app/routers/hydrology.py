"""Live Sri Lanka River Water Levels, Flood Stage Outlook, Major/Medium Reservoirs, and Mahaweli WMS Predictions."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import math
import re
import time
from typing import Any
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse

from app.config import settings
from app.db_duckdb import query_dicts
from app.services.flood_calibration import (
    apply_polder_mask_to_geojson,
    check_polder_protection,
    classify_gn_builtup_exposure,
    compute_ground_truth_calibration,
    get_calibrated_stage_hand_cap,
    get_prepared_hand_flood_footprint,
    get_reach_hand_offset,
    load_expressways_geojson,
)
from app.services.flood_footprints import compute_realistic_flood_footprints
from pipeline.glofas_ingest import ingest_glofas_7day_discharge, load_glofas_7day_cache
from pipeline.hydrology_ingest import run_all_hydrology_ingestion

SLST = timezone(timedelta(hours=5, minutes=30))
_GN_MASTER_CACHE: dict[str, Any] = {"mtime": None, "df": None}
_BASIN_SUMMARY_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_BASIN_MODELS_TTL_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}


def _read_cached_json(path: Path) -> dict[str, Any]:
    key = str(path)
    mt = path.stat().st_mtime
    hit = _BASIN_SUMMARY_CACHE.get(key)
    if hit is not None and hit[0] == mt:
        return hit[1]
    with open(path, "r", encoding="utf-8") as fh:
        obj = json.load(fh)
    _BASIN_SUMMARY_CACHE[key] = (mt, obj)
    return obj


def _load_gn_master_df():
    """Cached lightweight 14,043-GN table with 30m FABDEM elevation, slope, HAND & ESA WorldCover built-up % (<4 MB RAM)."""
    import pandas as pd
    import pyarrow.parquet as pq

    p = settings.analytics_dir / "sri_lanka_gn_master.parquet"
    if not p.exists():
        return None
    mt = p.stat().st_mtime
    if _GN_MASTER_CACHE["mtime"] == mt and _GN_MASTER_CACHE["df"] is not None:
        return _GN_MASTER_CACHE["df"]
    avail = set(pq.read_schema(p).names)
    cols = [
        c
        for c in (
            "gn_code",
            "name",
            "ds_division",
            "district",
            "lat",
            "lon",
            "elev_m",
            "slope_deg",
            "hand_30m_m",
            "esa_builtup_pct",
            "population",
            "area_km2",
        )
        if c in avail
    ]
    df = pd.read_parquet(p, columns=cols)
    _GN_MASTER_CACHE["mtime"] = mt
    _GN_MASTER_CACHE["df"] = df
    return df


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * r * math.asin(min(1.0, math.sqrt(a)))


def _fmt_eta_clock_slst(
    now_utc: datetime,
    h_min: float,
    h_max: float,
    is_live_alert: bool,
    origin_label: str = "gauge",
) -> str:
    if not is_live_alert:
        return f"After {origin_label} overbank"
    if h_min <= 0.25 and h_max <= 1.25:
        return "Now (Imminent)"
    now_sl = now_utc.astimezone(SLST)
    t1 = (now_sl + timedelta(hours=h_min)).strftime("%I:%M %p").lstrip("0")
    t2 = (now_sl + timedelta(hours=h_max)).strftime("%I:%M %p").lstrip("0")
    return f"~{t1} – {t2} SLST"


def _compute_ahead_flooding_gns(
    bbox_wgs84: list[float],
    matched_gauge: dict[str, Any] | None,
    reach_key: str,
    reach_name: str,
    stage_key: str,
    is_live_alert: bool,
    limit: int = 15,
    include_non_residential: bool = False,
    hand_offset_m: float = 0.0,
    meta_out: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Identify inhabited lowland floodplain GN divisions ahead in a 30m HAND reach with arrival ETAs.

    Applies all 3 spatial false-positive reductions:
      1. Built-Up & Residential Exposure filtering/ranking (ESA WorldCover built-up % + population density).
      2. Engineered Flood-Bund / Polder masking at Minor Flood (Colombo/Kelani, Matara/Nilwala, Galle/Gin),
         with explicit 'Bund Overtop Risk' tagging at Major/Critical Flood.
      3. Per-reach Empirical-Bayes ground-truth HAND offset calibration ([-0.8m, +0.8m]) from verified field reports.
    """
    import numpy as np
    import pandas as pd

    if meta_out is not None:
        meta_out.setdefault("filtered_paddy_wetland_count", 0)
        meta_out.setdefault("protected_by_bund_count", 0)
        meta_out.setdefault("protected_bund_names", [])
        meta_out.setdefault("hand_offset_m", round(float(hand_offset_m), 2))
        meta_out.setdefault("effective_hand_cap_m", None)

    df = _load_gn_master_df()
    if df is None or df.empty or len(bbox_wgs84) != 4:
        return []

    west, south, east, north = [float(x) for x in bbox_wgs84]
    sub = df[(df["lon"] >= west) & (df["lon"] <= east) & (df["lat"] >= south) & (df["lat"] <= north)].copy()
    if sub.empty:
        return []

    elev = pd.to_numeric(sub["elev_m"], errors="coerce").fillna(50.0).to_numpy(dtype=float)
    slope = pd.to_numeric(sub["slope_deg"], errors="coerce").fillna(3.0).to_numpy(dtype=float)
    if "hand_30m_m" in sub.columns:
        h30 = pd.to_numeric(sub["hand_30m_m"], errors="coerce").to_numpy(dtype=float)
        val_floor = float(np.percentile(elev, 12)) if len(elev) else 0.0
        hand = np.where(np.isfinite(h30), np.clip(h30, 0.0, 500.0), np.clip(elev - val_floor, 0.0, 500.0))
    else:
        val_floor = float(np.percentile(elev, 12)) if len(elev) else 0.0
        hand = np.clip(elev - val_floor, 0.0, 500.0)

    sub["eff_hand"] = hand
    sub["eff_slope"] = slope
    sub["eff_elev"] = elev
    sub["eff_builtup"] = pd.to_numeric(sub["esa_builtup_pct"], errors="coerce").fillna(0.0) if "esa_builtup_pct" in sub.columns else 0.0
    sub["eff_pop"] = pd.to_numeric(sub["population"], errors="coerce").fillna(0.0) if "population" in sub.columns else 0.0
    sub["eff_area"] = pd.to_numeric(sub["area_km2"], errors="coerce").fillna(1.0) if "area_km2" in sub.columns else 1.0

    cal_offset = max(-0.8, min(0.8, float(hand_offset_m or 0.0)))
    hand_cap, rating_src = get_calibrated_stage_hand_cap(reach_key, stage_key, matched_gauge, cal_offset)
    if meta_out is not None:
        meta_out["effective_hand_cap_m"] = hand_cap
        meta_out["rating_curve_source"] = rating_src

    floodable = sub[(sub["eff_hand"] <= hand_cap) & (sub["eff_slope"] <= 8.5)]
    if len(floodable) < 4:
        # Steep highland gorge reaches: take lowest-HAND valley-floor GNs
        q25 = float(np.percentile(hand, 25)) if len(hand) else hand_cap
        floodable = sub[sub["eff_hand"] <= max(hand_cap, q25)]
    if floodable.empty:
        return []

    # Gate candidate GNs against the actual connected 30m HAND flood polygons (+~350m STRtree dwithin tolerance)
    # so unrelated coastal/inland GNs inside the square bbox (e.g. Bambalapitiya, Galle Fort) are excluded.
    prep_footprint = get_prepared_hand_flood_footprint(_BASINS_DATA_DIR, reach_key, stage_key)
    if prep_footprint is not None:
        lons_arr = floodable["lon"].to_numpy(dtype=float)
        lats_arr = floodable["lat"].to_numpy(dtype=float)
        if hasattr(prep_footprint, "filter_coords"):
            in_hand = prep_footprint.filter_coords(lons_arr, lats_arr)
        else:
            from shapely.geometry import Point

            in_hand = [bool(prep_footprint.contains(Point(float(lo), float(la)))) for lo, la in zip(lons_arr, lats_arr)]
        in_fp_mask = [
            bool(hit) or bool(check_polder_protection(float(lon_v), float(lat_v), stage_key)["is_protected_at_stage"])
            for hit, lon_v, lat_v in zip(in_hand, lons_arr, lats_arr)
        ]
        fp_floodable = floodable[in_fp_mask]
        if len(fp_floodable) >= 2:
            floodable = fp_floodable

    g_lat = float(matched_gauge["lat"]) if (matched_gauge and matched_gauge.get("lat") is not None) else (south + north) / 2.0
    g_lon = float(matched_gauge["lon"]) if (matched_gauge and matched_gauge.get("lon") is not None) else (west + east) / 2.0
    g_name = str(matched_gauge.get("gauge") or "").strip() if matched_gauge else ""
    clean_reach = reach_name.replace(", Sri Lanka", "").strip()
    if g_name:
        local_origin = g_name if "gauge" in g_name.lower() else f"{g_name} Gauge"
    else:
        local_origin = f"{clean_reach} (Basin Center)"

    live_status = str(matched_gauge.get("current_stage") or "Normal") if matched_gauge else "Normal"
    proj_stage = str(matched_gauge.get("projected_stage_24h") or "Normal") if matched_gauge else "Normal"
    routed_rise = float(matched_gauge.get("upstream_routed_rise_m") or 0.0) if matched_gauge else 0.0
    rate_hr = float(matched_gauge.get("rate_of_rise_m_per_hr") or 0.0) if matched_gauge else 0.0
    wl_m = float(matched_gauge["water_level_m"]) if (matched_gauge and matched_gauge.get("water_level_m") is not None) else None
    alert_m = float(matched_gauge["alert_level_m"]) if (matched_gauge and matched_gauge.get("alert_level_m") is not None) else None

    r_eta_min = matched_gauge.get("routing_eta_min_hr") if matched_gauge else None
    r_eta_max = matched_gauge.get("routing_eta_max_hr") if matched_gauge else None
    routing_sum = str(matched_gauge.get("routing_eta_summary") or "") if matched_gauge else ""
    if (r_eta_min is None or r_eta_max is None) and routing_sum:
        m_lag = re.search(r"~(\d+)-(\d+)h", routing_sum)
        if m_lag:
            r_eta_min, r_eta_max = int(m_lag.group(1)), int(m_lag.group(2))
    upstream_origin = ""
    if routing_sum:
        m_up = re.match(r"^Upstream\s+([^(\->]+)", routing_sum)
        if m_up:
            up_clean = m_up.group(1).strip()
            if up_clean:
                upstream_origin = up_clean if "gauge" in up_clean.lower() else f"{up_clean} Gauge"

    # Flood-wave celerity: faster in steep foothills (~6.0 km/h) vs flat coastal floodplains (~4.2 km/h)
    celerity_kmh = 6.0 if float(np.median(elev)) > 80.0 else 4.2
    now_utc = datetime.now(timezone.utc)

    residential_items: list[dict[str, Any]] = []
    paddy_items: list[dict[str, Any]] = []
    protected_bund_count = 0
    protected_bund_names: set[str] = set()

    for row in floodable.itertuples(index=False):
        rlat, rlon = float(row.lat), float(row.lon)

        # Upgrade 2: Engineered Flood-Bund / Protected Polder check
        polder_info = check_polder_protection(rlon, rlat, stage_key)
        if polder_info["is_protected_at_stage"]:
            protected_bund_count += 1
            if polder_info["polder_name"]:
                protected_bund_names.add(str(polder_info["polder_name"]))
            continue

        # Upgrade 1: ESA WorldCover Built-Up & Residential Exposure scoring
        exp = classify_gn_builtup_exposure(float(row.eff_builtup), float(row.eff_pop), float(row.eff_area))

        dkm = round(_haversine_km(g_lat, g_lon, rlat, rlon), 1)
        hm = round(float(row.eff_hand), 1)
        hand_lag_h = max(0.0, hm - 1.5) * 0.35

        if is_live_alert and live_status in ("Alert", "Minor Flood", "Major Flood"):
            if dkm <= 3.0 and hm <= 2.5:
                h_min, h_max = 0.0, 1.0
                eta_lbl = "Flooding Now (0–1h)"
            else:
                spread_h = dkm / celerity_kmh + hand_lag_h
                h_min = round(max(0.5, spread_h * 0.85), 1)
                h_max = round(max(h_min + 1.0, spread_h * 1.25 + 0.7), 1)
                eta_lbl = f"~{h_min:g}–{h_max:g}h"
            eta_origin_loc = local_origin
            eta_origin_lbl = f"From {local_origin} ({dkm} km away)"
            basis = f"Active {live_status} Overbank Spread"
        elif is_live_alert and routed_rise >= 0.20 and r_eta_min is not None and r_eta_max is not None:
            h_min = round(max(0.5, float(r_eta_min) + dkm / (celerity_kmh * 1.25)), 1)
            h_max = round(max(h_min + 1.5, float(r_eta_max) + dkm / (celerity_kmh * 0.9) + hand_lag_h), 1)
            eta_lbl = f"~{h_min:g}–{h_max:g}h"
            up_src = upstream_origin or "Upstream Gauge"
            eta_origin_loc = f"{up_src} → {local_origin}"
            eta_origin_lbl = f"From {up_src} → {local_origin} ({dkm} km)"
            basis = f"Routed Wave (+{routed_rise:.2f}m) from {up_src}"
        elif is_live_alert and proj_stage in ("Alert", "Minor Flood", "Major Flood"):
            if rate_hr >= 0.02 and wl_m is not None and alert_m is not None and alert_m > wl_m:
                base_h = max(1.0, min(20.0, (alert_m - wl_m) / rate_hr))
            else:
                base_h = 6.0
            h_min = round(base_h + dkm / (celerity_kmh * 1.2), 1)
            h_max = round(min(24.0, base_h + 4.0 + dkm / celerity_kmh + hand_lag_h), 1)
            eta_lbl = f"~{h_min:g}–{h_max:g}h"
            eta_origin_loc = local_origin
            eta_origin_lbl = f"From {local_origin} ({dkm} km away)"
            basis = f"24h Projected {proj_stage} at {local_origin}"
        else:
            h_min = round(max(0.5, dkm / (celerity_kmh * 1.2) + hand_lag_h * 0.7), 1)
            h_max = round(h_min + 1.5 + dkm / (celerity_kmh * 2.5), 1)
            eta_lbl = f"~{h_min:g}–{h_max:g}h"
            eta_origin_loc = local_origin
            eta_origin_lbl = f"From {local_origin} ({dkm} km away)"
            basis = f"Est. From {local_origin} Overbank"

        item = {
            "gn_code": str(row.gn_code),
            "gn_division": str(row.name),
            "ds_division": str(row.ds_division),
            "district": str(row.district),
            "lat": round(rlat, 5),
            "lon": round(rlon, 5),
            "hand_30m_m": hm,
            "elev_m": round(float(row.eff_elev), 1),
            "slope_deg": round(float(row.eff_slope), 1),
            "distance_from_gauge_km": dkm,
            "eta_hours_min": h_min,
            "eta_hours_max": h_max,
            "eta_label": eta_lbl,
            "eta_clock_slst": _fmt_eta_clock_slst(now_utc, h_min, h_max, is_live_alert, local_origin),
            "eta_origin_location": eta_origin_loc,
            "eta_origin_label": eta_origin_lbl,
            "arrival_basis": basis,
            "reach_key": reach_key,
            "reach_name": clean_reach,
            "gauge": g_name,
            # Built-Up Residential Exposure metadata
            "builtup_pct": exp["builtup_pct"],
            "population": exp["population"],
            "pop_density_km2": exp["pop_density_km2"],
            "exposure_class": exp["exposure_class"],
            "exposure_tier_rank": exp["exposure_tier_rank"],
            "residential_exposure_score": exp["residential_exposure_score"],
            # Engineered Flood-Bund status
            "bund_status": "Bund Overtop Risk" if polder_info["is_bund_overtop_risk"] else "Unprotected Floodplain",
            "polder_name": polder_info["polder_name"],
            "bund_crest_m": polder_info["bund_crest_m"],
            # Ground-truth HAND calibration metadata
            "hand_calibration_offset_m": round(cal_offset, 2),
        }
        if exp["is_paddy_or_low_exposure"]:
            paddy_items.append(item)
        else:
            residential_items.append(item)

    def _rank_key(x: dict[str, Any]) -> tuple[Any, ...]:
        # Group into 2-hour ETA urgency bands so imminent GNs always come first, then rank Urban/Built-Up ahead of paddy/wetland
        eta_band = int(float(x["eta_hours_min"]) // 2.0)
        return (
            eta_band,
            int(x["exposure_tier_rank"]),
            -float(x["residential_exposure_score"]),
            float(x["eta_hours_min"]),
            float(x["hand_30m_m"]),
            float(x["distance_from_gauge_km"]),
        )

    residential_items.sort(key=_rank_key)
    paddy_items.sort(key=_rank_key)

    filtered_paddy_count = 0
    if include_non_residential:
        combined = residential_items + paddy_items
        combined.sort(key=_rank_key)
        selected = combined[:limit]
    else:
        if len(residential_items) >= 4:
            selected = residential_items[:limit]
            filtered_paddy_count = len(paddy_items)
        else:
            # Rural safety net: keep all residential GNs first and backfill up to 4 valley-floor GNs so rural river communities are never missed
            need = max(0, 4 - len(residential_items))
            selected = (residential_items + paddy_items[:need])[:limit]
            filtered_paddy_count = max(0, len(paddy_items) - need)

    if meta_out is not None:
        meta_out["filtered_paddy_wetland_count"] = int(meta_out.get("filtered_paddy_wetland_count", 0)) + filtered_paddy_count
        meta_out["protected_by_bund_count"] = int(meta_out.get("protected_by_bund_count", 0)) + protected_bund_count
        existing_names = set(meta_out.get("protected_bund_names") or [])
        meta_out["protected_bund_names"] = sorted(existing_names | protected_bund_names)

    return selected

router = APIRouter(prefix="/hydrology", tags=["Live Rivers, Floods & Reservoirs"])


@router.get("/rivers")
def live_river_levels(
    basin: str | None = Query(default=None),
    geojson: bool = Query(default=False),
) -> dict[str, Any]:
    """Live river gauge water levels (Irrigation Dept ArcGIS + RiverNet telemetry) & 24h flood stage outlook."""
    if basin:
        rows = query_dicts(
            "SELECT * FROM river_gauges_live WHERE LOWER(basin) LIKE LOWER(?) ORDER BY pct_of_minor_flood DESC NULLS LAST",
            [f"%{basin.strip()}%"],
        )
    else:
        rows = query_dicts("SELECT * FROM river_gauges_live ORDER BY pct_of_minor_flood DESC NULLS LAST")

    if geojson:
        features = [
            {
                "type": "Feature",
                "properties": r,
                "geometry": {"type": "Point", "coordinates": [float(r["lon"]), float(r["lat"])]},
            }
            for r in rows
            if r.get("lat") is not None and r.get("lon") is not None
        ]
        return {"type": "FeatureCollection", "count": len(features), "features": features}

    return {
        "sources": [
            "Sri Lanka Irrigation Dept Manual River Gauges (ArcGIS gauges_2_view/FeatureServer/0)",
            "RiverNet.lk Automated Telemetry (polled gracefully)",
        ],
        "disclaimer": (
            "24h projected river stage combines live Irrigation Dept gauge levels with catchment forecast rainfall. "
            "Not an official Department of Irrigation or DMC flood warning."
        ),
        "count": len(rows),
        "items": rows,
    }


@router.get("/reservoirs")
def live_reservoirs(
    source: str = Query(default="all", pattern="^(all|mahaweli|irrigation)$"),
) -> dict[str, Any]:
    """Live Major & Medium reservoirs (Irrigation Dept + Mahaweli Authority WMS Daily PDF) with 24h/72h predictions."""
    mahaweli = (
        query_dicts("SELECT * FROM mahaweli_reservoirs_live ORDER BY storage_pct DESC NULLS LAST")
        if source in ("all", "mahaweli")
        else []
    )
    irrigation = (
        query_dicts("SELECT * FROM irrigation_reservoirs_live ORDER BY storage_pct DESC NULLS LAST")
        if source in ("all", "irrigation")
        else []
    )
    return {
        "mahaweli_count": len(mahaweli),
        "irrigation_count": len(irrigation),
        "mahaweli_report_date": mahaweli[0]["report_date"] if mahaweli else None,
        "mahaweli_reservoirs": mahaweli,
        "irrigation_reservoirs": irrigation,
        "disclaimer": (
            "24h/72h reservoir storage & spill projections combine official daily WMS/Irrigation reports with "
            "catchment rainfall forecasts. Always verify official spill gate openings with MASL & Irrigation Dept."
        ),
    }


@router.get("/high-resolution-sources")
def high_resolution_live_sources() -> dict[str, Any]:
    """Curated catalog of the highest-resolution live open/government data sources for Sri Lanka predictions."""
    return {
        "sources": [
            {
                "domain": "Live River Water Levels & Flood Thresholds",
                "source": "Sri Lanka Irrigation Dept ArcGIS (gauges_2_view) + RiverNet.lk",
                "resolution": "Station-level (exact gauge coordinates)",
                "latency": "Hourly / Manual Daily",
                "status": "Integrated Live",
            },
            {
                "domain": "Reservoir Storage & Spill Discharge",
                "source": "Mahaweli Authority WMS Daily PDF (48 dams) + Irrigation Dept Live Sheet",
                "resolution": "Per-reservoir (MCM, MSL, m³/s)",
                "latency": "Daily (09:00 SLST)",
                "status": "Integrated Live",
            },
            {
                "domain": "High-Res Weather & Rainfall Forecast",
                "source": "ECMWF IFS (9 km) / NOAA GFS (13-25 km) / ICON via Open-Meteo + NASA GPM IMERG Early (10 km, 30-min)",
                "resolution": "9–11 km hourly",
                "latency": "Hourly (NWP) / 4h (IMERG Early)",
                "status": "Integrated Live",
            },
            {
                "domain": "Sudden Fires & Thermal Anomalies",
                "source": "NASA FIRMS VIIRS S-NPP & NOAA-20 (375 m) + Sentinel-2 dNBR (10–20 m)",
                "resolution": "375 m (live) / 10 m (burn scar)",
                "latency": "~3 hours",
                "status": "Integrated Live",
            },
            {
                "domain": "All-Weather Flood Extent & Surface Change",
                "source": "ESA Copernicus Sentinel-1 GRD SAR (VV/VH)",
                "resolution": "10 m (cloud-penetrating)",
                "latency": "6–12 days revisit",
                "status": "STAC Catalog Configured",
            },
            {
                "domain": "Nighttime Power Outages (Proxy)",
                "source": "NASA VIIRS Black Marble VNP46A1 / VNP46A2",
                "resolution": "500 m",
                "latency": "Daily (~01:30 LT, clear sky)",
                "status": "GEE Extractor Ready",
            },
            {
                "domain": "Global River Discharge Forecast (7-day)",
                "source": "ECMWF Copernicus GloFAS v4 (0.05° / ~5 km Ensemble River Discharge + 31-Yr Return Periods)",
                "resolution": "~5 km snapped mainstem river reach",
                "latency": "Daily 7-day ensemble (cached 6h)",
                "status": "Integrated Live",
            },
        ]
    }


@router.get("/flood-footprints")
def live_flood_footprints() -> dict[str, Any]:
    """Terrain-derived (HAND + 14,043 GN DEM/slope + 40 live river gauges) organic floodplain inundation footprints
    with observation timestamp, hydrograph trend (Rising/Peaking/Receding), depth & severity, flood source,
    and full administrative & river-basin context.
    """
    try:
        return compute_realistic_flood_footprints()
    except Exception:
        return {"type": "FeatureCollection", "count": 0, "features": []}


@router.post("/refresh")
def refresh_hydrology() -> dict[str, Any]:
    """Manually refresh Irrigation Dept river gauges, Major/Medium reservoirs, and Mahaweli WMS PDF."""
    return run_all_hydrology_ingestion()


_BASINS_DATA_DIR = Path(__file__).resolve().parents[2] / "data" / "basins"

# Continuous Full-River Corridor definitions stitching gauge-specific 30m HAND reaches end-to-end
_RIVER_CORRIDORS: list[dict[str, Any]] = [
    {
        "corridor_key": "kalu_ganga",
        "river_name": "Kalu Ganga",
        "name": "Kalu Ganga — Full River Corridor (Kalutara Mouth → Ratnapura & Kuda Ganga)",
        "route_summary": "Kalutara / Putupaula → Horana → Bulathsinhala / Millakanda / Magura → Ellagawa / Kiriella → Ratnapura",
        "reach_keys": [
            "kalutara_lower_kalu",
            "horana_kaluganga",
            "bulathsinhala_kalawellawa_kuda_ganga",
            "ellagawa_kiriella_kaluganga",
            "ratnapura_kaluganga",
        ],
    },
    {
        "corridor_key": "kelani_ganga",
        "river_name": "Kelani Ganga",
        "name": "Kelani Ganga — Full River Corridor (Colombo Mouth → Norwood)",
        "route_summary": "Colombo / Nagalagam St → Kaduwela / Hanwella / Glencourse → Deraniyagala / Kitulgala → Holombuwa → Norwood",
        "reach_keys": [
            "colombo_kelani",
            "hanwella_avissawella_kelani",
            "kitulgala_deraniyagala_kelani",
            "kegalle_kelani_maha",
            "nuwara_eliya_upper_kelani",
        ],
    },
    {
        "corridor_key": "mahaweli_ganga",
        "river_name": "Mahaweli Ganga",
        "name": "Mahaweli Ganga — Full River Corridor (Nawalapitiya → Trincomalee Delta)",
        "route_summary": "Nawalapitiya / Gampola → Peradeniya / Kandy → Badulla / Thaldena → Mahiyanganaya / Weraganthota → Manampitiya → Somawathiya → Trincomalee",
        "reach_keys": [
            "nawalapitiya_gampola_mahaweli",
            "kandy_mahaweli",
            "badulla_uma_badulu",
            "mahiyanganaya_weragantota_mahaweli",
            "polonnaruwa_mahaweli",
            "somawathiya_mahaweli_lower",
            "trincomalee_yan_mahaweli",
        ],
    },
    {
        "corridor_key": "nilwala_ganga",
        "river_name": "Nilwala Ganga",
        "name": "Nilwala Ganga — Full River Corridor (Matara Mouth → Akuressa & Urawa)",
        "route_summary": "Matara / Thalgahagoda → Panadugama → Akuressa / Pitabeddara → Urawa",
        "reach_keys": ["matara_nilwala", "akuressa_pitabeddara_nilwala"],
    },
    {
        "corridor_key": "gin_ganga",
        "river_name": "Gin Ganga",
        "name": "Gin Ganga — Full River Corridor (Galle / Baddegama → Thawalama)",
        "route_summary": "Galle / Wakwella / Baddegama → Nagoda / Hiniduma → Thawalama",
        "reach_keys": ["galle_gin", "thawalama_nagoda_gin"],
    },
    {
        "corridor_key": "maha_oya",
        "river_name": "Maha Oya",
        "name": "Maha Oya — Full River Corridor (Negombo Mouth → Giriulla & Alawwa)",
        "route_summary": "Negombo / Kochchikade / Badalgama → Pannala → Giriulla / Alawwa",
        "reach_keys": ["negombo_maha_oya", "giriulla_alawwa_maha_oya"],
    },
    {
        "corridor_key": "deduru_oya",
        "river_name": "Deduru Oya",
        "name": "Deduru Oya — River Corridor (Chilaw / Puttalam → Kurunegala)",
        "route_summary": "Chilaw / Puttalam Coast → Moragaswewa / Kurunegala",
        "reach_keys": ["puttalam_chilaw_deduru", "kurunegala_deduru_oya"],
    },
    {
        "corridor_key": "malwathu_oya",
        "river_name": "Malwathu Oya",
        "name": "Malwathu Oya / Aruvi Aru — River Corridor (Mannar → Anuradhapura → Vavuniya)",
        "route_summary": "Mannar / Aruvi Aru → Thanthirimale / Anuradhapura → Vavuniya",
        "reach_keys": ["mannar_aruvi_aru", "anuradhapura_malwathu_oya", "vavuniya_malwathu_upper"],
    },
]

_STAGE_SEVERITY_RANK = {"Normal": 0, "Alert": 1, "Minor Flood": 2, "Major Flood": 3, "Critical Flood": 4}


def _build_river_corridors(
    basins_out: list[dict[str, Any]],
    glofas_map: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Aggregate gauge-specific reaches into continuous Full River Corridors (zero extra RAM on Render)."""
    by_key = {b["basin_key"]: b for b in basins_out}
    glofas_by_key = glofas_map or {}
    corridors: list[dict[str, Any]] = []
    for spec in _RIVER_CORRIDORS:
        reaches = [by_key[k] for k in spec["reach_keys"] if k in by_key]
        if not reaches:
            continue
        west = min(r["bbox_wgs84"][0] for r in reaches)
        south = min(r["bbox_wgs84"][1] for r in reaches)
        east = max(r["bbox_wgs84"][2] for r in reaches)
        north = max(r["bbox_wgs84"][3] for r in reaches)

        worst_status = max(
            (str(r.get("live_status") or "Normal") for r in reaches),
            key=lambda s: _STAGE_SEVERITY_RANK.get(s, 0),
        )
        active_reaches = [r for r in reaches if r.get("active_hand_scenario")]
        alert_reaches = [r for r in reaches if r.get("is_flood_alert_active")]
        corridor_ahead_gns: list[dict[str, Any]] = []
        seen_gn_codes: set[str] = set()
        for r in alert_reaches:
            for gn_it in r.get("ahead_flooding_gns") or []:
                gc = str(gn_it.get("gn_code") or "")
                if gc and gc not in seen_gn_codes:
                    seen_gn_codes.add(gc)
                    corridor_ahead_gns.append(gn_it)
        corridor_ahead_gns.sort(key=lambda x: (x["eta_hours_min"], x["hand_30m_m"], x["distance_from_gauge_km"]))
        gauges = []
        seen_gauges: set[str] = set()
        for r in reaches:
            gname = str(r.get("live_gauge_matched") or r.get("reference_gauge") or "")
            act_sc = (r.get("active_hand_scenario") or {}).get("scenario")
            proj_sc = (r.get("projected_24h_hand_scenario") or {}).get("scenario")
            alert_sc = act_sc or proj_sc or ("minor_flood_2m" if r.get("is_flood_alert_active") else None)
            gauges.append(
                {
                    "reach_key": r["basin_key"],
                    "reach_name": r["name"].replace(", Sri Lanka", ""),
                    "gauge": gname,
                    "water_level_m": r.get("live_water_level_m"),
                    "live_status": r.get("live_status", "Normal"),
                    "hydrograph_trend": r.get("hydrograph_trend", "Steady"),
                    "active_stage_key": act_sc,
                    "alert_stage_key": alert_sc,
                    "is_flood_alert_active": bool(r.get("is_flood_alert_active")),
                    "routing_eta_summary": r.get("routing_eta_summary", ""),
                    "duplicate_gauge": gname in seen_gauges,
                }
            )
            seen_gauges.add(gname)

        combined_scenarios: dict[str, dict[str, Any]] = {}
        for sk in ("minor_flood_2m", "major_flood_4m", "critical_flood_6m"):
            tot_area = 0.0
            tot_roads = 0.0
            tot_bldgs = 0
            tot_dmg = 0.0
            tot_facs = 0
            for r in reaches:
                sc = next((s for s in (r.get("all_scenarios") or []) if s.get("scenario") == sk), None)
                if sc:
                    tot_area += float(sc.get("inundated_area_km2") or 0.0)
                    tot_roads += float(sc.get("roads_inundated_km") or 0.0)
                    tot_bldgs += int(sc.get("buildings_flooded") or 0)
                    tot_dmg += float(sc.get("estimated_damage_usd") or 0.0)
                tot_facs += len(r.get("critical_facilities_by_scenario", {}).get(sk, []))
            combined_scenarios[sk] = {
                "scenario": sk,
                "inundated_area_km2": round(tot_area, 2),
                "roads_inundated_km": round(tot_roads, 2),
                "buildings_flooded": tot_bldgs,
                "estimated_damage_usd": round(tot_dmg, 0),
                "critical_facilities_count": tot_facs,
            }

        corridors.append(
            {
                "corridor_key": spec["corridor_key"],
                "river_name": spec["river_name"],
                "name": spec["name"],
                "route_summary": spec["route_summary"],
                "reach_keys": [r["basin_key"] for r in reaches],
                "total_reaches": len(reaches),
                "active_reaches_count": len(active_reaches),
                "has_active_alert": len(alert_reaches) > 0,
                "ahead_gns_count": len(corridor_ahead_gns),
                "ahead_flooding_gns": corridor_ahead_gns[:20],
                "live_worst_status": worst_status,
                "bbox_wgs84": [round(west, 4), round(south, 4), round(east, 4), round(north, 4)],
                "gauges": gauges,
                "glofas_7day": glofas_by_key.get(spec["corridor_key"]),
                "combined_scenarios": combined_scenarios,
            }
        )
    return corridors


def _is_real_flood_alert(matched: dict[str, Any] | None) -> bool:
    """True ONLY when overbank flooding is active or genuinely imminent (prevents baseflow/receding/sensor-spike false alarms)."""
    if not matched:
        return False
    if str(matched.get("sensor_qc_flag") or "") == "suspected_sensor_spike":
        return False
    live_st = str(matched.get("current_stage") or "Normal")
    proj_st = str(matched.get("projected_stage_24h") or "Normal")
    trend = str(matched.get("hydrograph_trend") or "Steady")
    routed_r = float(matched.get("upstream_routed_rise_m") or 0.0)
    wl = float(matched["water_level_m"]) if matched.get("water_level_m") is not None else None
    alert_m = float(matched["alert_level_m"]) if matched.get("alert_level_m") else None
    minor_m = float(matched["minor_flood_m"]) if matched.get("minor_flood_m") else None

    # 1. Actual live overbank flooding right now
    if live_st in ("Minor Flood", "Major Flood", "Critical Flood"):
        return True
    # 2. Live Alert stage AND actively rising/peaking (or projected to reach Minor/Major Flood)
    if live_st == "Alert" and (trend in ("Rising", "Peaking") or proj_st in ("Minor Flood", "Major Flood")):
        return True
    # 3. 24h forecast genuinely crosses Minor/Major Flood (overbank inundation)
    if proj_st in ("Minor Flood", "Major Flood"):
        return True
    # 4. Upstream flood wave will ACTUALLY push local gauge to Alert AND >=85% of Minor Flood
    if routed_r >= 0.25 and wl is not None and alert_m is not None:
        arriving_lvl = wl + routed_r
        if arriving_lvl >= alert_m and (minor_m is None or arriving_lvl >= 0.85 * minor_m):
            return True
    return False


def _match_live_gauge(gauge_label: str, live_gauges: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Fuzzy-match a basin's reference gauge name against live Irrigation Dept / Navy gauges."""
    stop = {"ganga", "river", "basin", "catchment", "reservoir", "drainage", "lagoon", "street", "upper", "lower"}
    tokens = [
        t.strip().lower()
        for t in gauge_label.replace("/", " ").replace("(", " ").replace(")", " ").split()
        if len(t.strip()) >= 4 and t.strip().lower() not in stop
    ]
    # Prefer exact station name match first, then basin match
    for g in live_gauges:
        st = str(g.get("gauge") or "").lower()
        if any(tok in st for tok in tokens):
            return g
    for g in live_gauges:
        bs = str(g.get("basin") or "").lower()
        if any(tok in bs for tok in tokens):
            return g
    return None


@router.get("/basin-models")
def live_30m_basin_models() -> dict[str, Any]:
    """Serve pre-computed 30m HAND + Sentinel-1 ML basin models dynamically coupled to live river gauges.

    Runs in <15 MB RAM on Render Free Tier with zero GEE/OSM rate limits; refreshed monthly or on-demand
    by the GitHub Actions workflow `.github/workflows/update-flood-basins.yml`.
    """
    now_mono = time.monotonic()
    if _BASIN_MODELS_TTL_CACHE["data"] is not None and (now_mono - float(_BASIN_MODELS_TTL_CACHE["ts"])) < 45.0:
        return _BASIN_MODELS_TTL_CACHE["data"]

    index_path = _BASINS_DATA_DIR / "index.json"
    if not index_path.exists():
        return {"count": 0, "updated_at_utc": None, "basins": []}

    index_data = _read_cached_json(index_path)

    try:
        live_gauges = query_dicts("SELECT * FROM river_gauges_live")
    except Exception:
        live_gauges = []
    try:
        navy_incidents = query_dicts("SELECT * FROM navy_flood_incidents_live")
    except Exception:
        navy_incidents = []
    basin_ground_map: dict[str, dict[str, Any]] = {}
    try:
        for bgr in query_dicts("SELECT * FROM basin_ground_rainfall_live"):
            bk_g = str(bgr.get("basin") or "").strip().lower()
            if bk_g:
                basin_ground_map[bk_g] = bgr
    except Exception:
        pass

    cal_bundle = compute_ground_truth_calibration(180)
    cal_by_reach = cal_bundle.get("by_reach") or {}

    basins_out: list[dict[str, Any]] = []
    for item in index_data.get("basins", []):
        bkey = item["basin_key"]
        summary_path = _BASINS_DATA_DIR / bkey / "basin_summary.json"
        if not summary_path.exists():
            continue
        bundle = _read_cached_json(summary_path)

        ref_gauge_cfg = bundle.get("river_gauge", {})
        baseflow = float(ref_gauge_cfg.get("baseflow_m", 2.0))
        matched = _match_live_gauge(str(ref_gauge_cfg.get("name", "")), live_gauges)

        # Always prefer the live gauge's real official DMC Alert threshold (e.g. Ellagawa = 10.0m)
        live_alert_m = float(matched["alert_level_m"]) if (matched and matched.get("alert_level_m")) else None
        dmc_alert = live_alert_m if live_alert_m is not None else float(ref_gauge_cfg.get("dmc_alert_m", baseflow + 1.5))

        live_level_m = float(matched["water_level_m"]) if (matched and matched.get("water_level_m") is not None) else None
        live_stage_str = str(matched.get("current_stage") or "Normal") if matched else "Normal"
        live_rise_m = round(max(0.0, live_level_m - dmc_alert), 2) if live_level_m is not None else 0.0
        proj_24h_m = float(matched["projected_level_24h_m"]) if (matched and matched.get("projected_level_24h_m") is not None) else None
        proj_stage_str = str(matched.get("projected_stage_24h") or "Normal") if matched else "Normal"
        proj_rise_m = round(max(0.0, proj_24h_m - dmc_alert), 2) if proj_24h_m is not None else 0.0

        # Count active Navy flood incidents inside this basin's bounding box
        west, south, east, north = bundle["bbox_wgs84"]
        basin_incidents = [
            inc
            for inc in navy_incidents
            if inc.get("lat") is not None
            and inc.get("lon") is not None
            and west <= float(inc["lon"]) <= east
            and south <= float(inc["lat"]) <= north
        ]

        # Dynamically activate HAND scenario ONLY when the live gauge actually reaches Alert/Minor/Major flood stage
        scenarios = bundle.get("exposure_risk_summary", {}).get("river_stage_scenarios", [])
        active_scenario = None
        if live_stage_str in ("Alert", "Minor Flood", "Major Flood") and live_rise_m >= 0.0 and scenarios:
            active_scenario = min(scenarios, key=lambda s: abs(float(s["stage_rise_m"]) - max(0.3, live_rise_m)))
        projected_24h_scenario = None
        if proj_stage_str in ("Alert", "Minor Flood", "Major Flood") and proj_rise_m >= 0.0 and scenarios:
            projected_24h_scenario = min(scenarios, key=lambda s: abs(float(s["stage_rise_m"]) - max(0.3, proj_rise_m)))

        # Match unified live ground rain summary for this river basin (NBRO + Met Dept ARGs + Synoptic)
        matched_basin_name = str(matched.get("basin") or "").strip().lower() if matched else ""
        bg_row = basin_ground_map.get(matched_basin_name)
        if bg_row is None:
            bname_low = str(bundle.get("name") or "").lower()
            for k_bg, v_bg in basin_ground_map.items():
                if k_bg != "other" and k_bg.split()[0] in bname_low:
                    bg_row = v_bg
                    break

        routed_rise_m = float(matched.get("upstream_routed_rise_m") or 0.0) if matched else 0.0
        is_alert_active = _is_real_flood_alert(matched)
        alert_stage_key = (
            (active_scenario or {}).get("scenario")
            or (projected_24h_scenario or {}).get("scenario")
            or "minor_flood_2m"
        )
        reach_cal = cal_by_reach.get(bkey) or {
            "reach_key": bkey,
            "calibration_status": "collecting_data",
            "verified_reports": 0,
            "calibration_signals": 0,
            "hand_offset_m": 0.0,
            "effective_minor_hand_cap_m": 4.0,
            "effective_major_hand_cap_m": 6.5,
        }
        ahead_meta: dict[str, Any] = {}
        ahead_gns = (
            _compute_ahead_flooding_gns(
                bundle["bbox_wgs84"],
                matched,
                bkey,
                bundle["name"],
                alert_stage_key,
                is_live_alert=True,
                limit=12,
                include_non_residential=False,
                hand_offset_m=float(reach_cal.get("hand_offset_m") or 0.0),
                meta_out=ahead_meta,
            )
            if is_alert_active
            else []
        )

        basins_out.append(
            {
                "basin_key": bkey,
                "name": bundle["name"],
                "bbox_wgs84": bundle["bbox_wgs84"],
                "grid_resolution_m": bundle["grid_resolution_m"],
                "reference_gauge": ref_gauge_cfg.get("name"),
                "live_gauge_matched": matched.get("gauge") if matched else None,
                "live_water_level_m": live_level_m,
                "live_rise_above_baseflow_m": live_rise_m,
                "projected_level_24h_m": proj_24h_m,
                "projected_stage_24h": proj_stage_str,
                "hydrograph_trend": matched.get("hydrograph_trend", "Steady") if matched else "Steady",
                "delta_24h_m": matched.get("delta_24h_m", 0.0) if matched else 0.0,
                "rate_of_rise_m_per_hr": matched.get("rate_of_rise_m_per_hr", 0.0) if matched else 0.0,
                "live_station_rain_mm": matched.get("station_rain_mm") if matched else None,
                "basin_ground_rain_p90_mm": float(bg_row["p90_rain_24h_mm"]) if bg_row else None,
                "basin_ground_rain_max_mm": float(bg_row["max_rain_24h_mm"]) if bg_row else None,
                "basin_ground_gauges": int(bg_row["active_gauges"]) if bg_row else 0,
                "basin_wettest_station": str(bg_row["wettest_station"]) if bg_row else None,
                "navy_open_gates_in_district": matched.get("navy_open_gates_in_district", 0) if matched else 0,
                "active_navy_incidents_in_basin": len(basin_incidents),
                "upstream_routed_rise_m": routed_rise_m,
                "routing_eta_min_hr": matched.get("routing_eta_min_hr") if matched else None,
                "routing_eta_max_hr": matched.get("routing_eta_max_hr") if matched else None,
                "routing_eta_summary": matched.get("routing_eta_summary", "") if matched else "",
                "live_status": live_stage_str,
                "is_flood_alert_active": is_alert_active,
                "ahead_flooding_gns": ahead_gns,
                "ahead_filter_summary": ahead_meta,
                "ground_truth_calibration": reach_cal,
                "active_hand_scenario": active_scenario,
                "projected_24h_hand_scenario": projected_24h_scenario,
                "all_scenarios": scenarios,
                "critical_facilities_by_scenario": bundle.get("exposure_risk_summary", {}).get("critical_facilities_by_scenario", {}),
                "fluvial_calibration": bundle.get("fluvial_calibration", {}),
                "ml_validation_metrics": bundle.get("ml_validation_metrics", {}),
                "available_stage_geojsons": bundle.get("available_stage_geojsons", {}),
                "exported_at_utc": bundle.get("exported_at_utc"),
            }
        )

    glofas_bundle = load_glofas_7day_cache()
    glofas_corridors = glofas_bundle.get("corridors") or {}
    corridors_out = _build_river_corridors(basins_out, glofas_corridors)

    result_payload = {
        "count": len(basins_out),
        "corridors_count": len(corridors_out),
        "updated_at_utc": index_data.get("updated_at_utc"),
        "glofas_updated_at_utc": glofas_bundle.get("updated_at_utc"),
        "methodology": (
            "30m Bare-Earth FABDEM v1.2 HAND + Engineered Flood Bunds + Leopold-Maddock Scaling + "
            "10-Yr Sentinel-1/JRC CSI Calibration + Ocean/Lagoon Mask + Live Gauge Wave Routing + ECMWF GloFAS v4 7-Day Ensemble"
        ),
        "river_corridors": corridors_out,
        "basins": basins_out,
    }
    _BASIN_MODELS_TTL_CACHE["ts"] = time.monotonic()
    _BASIN_MODELS_TTL_CACHE["data"] = result_payload
    return result_payload


@router.get("/glofas-7day")
def glofas_7day_discharge() -> dict[str, Any]:
    """ECMWF Copernicus GloFAS v4 7-day ensemble river discharge forecasts & 31-year return-period outlooks."""
    bundle = load_glofas_7day_cache()
    if not bundle.get("corridors"):
        ingest_glofas_7day_discharge(force=True)
        bundle = load_glofas_7day_cache()
    corridors = list((bundle.get("corridors") or {}).values())
    corridors.sort(key=lambda c: float(c.get("pct_of_q2") or 0.0), reverse=True)
    return {
        "product_type": "ecmwf_glofas_v4_7day_ensemble_discharge",
        "is_official_warning": False,
        "source": bundle.get("source"),
        "return_period_baseline": bundle.get("return_period_baseline"),
        "updated_at_utc": bundle.get("updated_at_utc"),
        "corridors_count": len(corridors),
        "elevated_corridors_count": sum(1 for c in corridors if c.get("return_period_outlook") != "Normal"),
        "items": corridors,
        "disclaimer": (
            "ECMWF Copernicus GloFAS v4 (~5 km) ensemble discharge forecast benchmarked against 1995-2025 annual maxima. "
            "Provides 3-7 day basin-scale lead time; pair with live Sri Lanka Irrigation Dept gauges for localized cloudbursts."
        ),
    }


@router.get("/expressways")
def sri_lanka_elevated_expressways() -> JSONResponse:
    """Serve lightweight WGS84 Sri Lanka elevated expressway mainlines (OSM highway=motorway E01–E04/E06).

    Explicitly excludes interchange ramps (highway=motorway_link) and connecting town access roads so
    low-lying interchange approaches remain visible as inundated during floods.
    """
    return JSONResponse(
        content=load_expressways_geojson(),
        headers={"Cache-Control": "public, max-age=86400, s-maxage=604800"},
    )


@router.get("/basin-models/{basin_key}/geojson")
def basin_model_stage_geojson(
    basin_key: str,
    stage: str = Query(default="major_flood_4m", pattern="^(minor_flood_2m|major_flood_4m|critical_flood_6m)$"),
) -> JSONResponse:
    """Return simplified WGS84 30m HAND flood inundation polygon for a basin and river stage (CDN-cached 24h).

    Applies engineered flood-bund protected-polder masking for Colombo/Kelani, Matara/Nilwala, and Galle/Gin
    at Minor Flood while preserving full overtopping inundation polygons at Major/Critical Flood.
    """
    safe_key = "".join(c for c in basin_key if c.isalnum() or c in ("_", "-"))
    gj_path = _BASINS_DATA_DIR / safe_key / f"fluvial_extent_{stage}.geojson"
    if not gj_path.exists():
        raise HTTPException(status_code=404, detail=f"GeoJSON not found for basin '{safe_key}' stage '{stage}'")
    with open(gj_path, "r", encoding="utf-8") as fh:
        payload = json.load(fh)
    payload = apply_polder_mask_to_geojson(safe_key, stage, payload, source_mtime=gj_path.stat().st_mtime)
    return JSONResponse(
        content=payload,
        headers={"Cache-Control": "public, max-age=3600, s-maxage=86400"},
    )


@router.get("/basin-models/{basin_key}/affected-gns")
def basin_model_affected_gns(
    basin_key: str,
    stage: str = Query(default="minor_flood_2m", pattern="^(minor_flood_2m|major_flood_4m|critical_flood_6m)$"),
    limit: int = Query(default=40, ge=5, le=120),
    include_non_residential: bool = Query(default=False),
) -> dict[str, Any]:
    """Return inhabited flood-prone GN divisions ahead in a 30m HAND basin reach with estimated arrival time (ETA)."""
    safe_key = "".join(c for c in basin_key if c.isalnum() or c in ("_", "-"))
    summary_path = _BASINS_DATA_DIR / safe_key / "basin_summary.json"
    if not summary_path.exists():
        raise HTTPException(status_code=404, detail=f"Basin '{safe_key}' not found")
    with open(summary_path, "r", encoding="utf-8") as fh:
        bundle = json.load(fh)
    try:
        live_gauges = query_dicts("SELECT * FROM river_gauges_live")
    except Exception:
        live_gauges = []
    matched = _match_live_gauge(str(bundle.get("river_gauge", {}).get("name", "")), live_gauges)
    live_st = str(matched.get("current_stage") or "Normal") if matched else "Normal"
    is_alert = _is_real_flood_alert(matched)
    reach_cal = get_reach_hand_offset(safe_key)

    meta: dict[str, Any] = {}
    gns = _compute_ahead_flooding_gns(
        bundle["bbox_wgs84"],
        matched,
        safe_key,
        bundle["name"],
        stage,
        is_live_alert=is_alert,
        limit=limit,
        include_non_residential=include_non_residential,
        hand_offset_m=float(reach_cal.get("hand_offset_m") or 0.0),
        meta_out=meta,
    )
    return {
        "basin_key": safe_key,
        "name": bundle["name"],
        "stage": stage,
        "is_live_alert": is_alert,
        "live_status": live_st,
        "routing_eta_summary": matched.get("routing_eta_summary", "") if matched else "",
        "residential_only_filter": not include_non_residential,
        "filter_summary": {
            "filtered_paddy_wetland_count": int(meta.get("filtered_paddy_wetland_count", 0)),
            "protected_by_bund_count": int(meta.get("protected_by_bund_count", 0)),
            "protected_bund_names": meta.get("protected_bund_names", []),
            "hand_offset_m": float(reach_cal.get("hand_offset_m") or 0.0),
            "effective_hand_cap_m": meta.get("effective_hand_cap_m"),
            "rating_curve_source": meta.get("rating_curve_source"),
            "calibration_status": reach_cal.get("calibration_status", "collecting_data"),
        },
        "count": len(gns),
        "items": gns,
    }


@router.get("/river-corridors/{corridor_key}/affected-gns")
def river_corridor_affected_gns(
    corridor_key: str,
    stage: str = Query(default="major_flood_4m", pattern="^(minor_flood_2m|major_flood_4m|critical_flood_6m|live_per_reach)$"),
    limit: int = Query(default=60, ge=5, le=150),
    include_non_residential: bool = Query(default=False),
) -> dict[str, Any]:
    """Return inhabited flood-prone GN divisions ahead along an entire Full River Corridor with arrival time ETAs."""
    spec = next((c for c in _RIVER_CORRIDORS if c["corridor_key"] == corridor_key), None)
    if not spec:
        raise HTTPException(status_code=404, detail=f"River corridor '{corridor_key}' not found")
    try:
        live_gauges = query_dicts("SELECT * FROM river_gauges_live")
    except Exception:
        live_gauges = []

    cal_by_reach = compute_ground_truth_calibration(180).get("by_reach") or {}
    all_gns: list[dict[str, Any]] = []
    seen_codes: set[str] = set()
    any_alert = False
    agg_meta: dict[str, Any] = {
        "filtered_paddy_wetland_count": 0,
        "protected_by_bund_count": 0,
        "protected_bund_names": [],
    }
    calibrated_offsets: dict[str, float] = {}

    for rkey in spec["reach_keys"]:
        sp = _BASINS_DATA_DIR / rkey / "basin_summary.json"
        if not sp.exists():
            continue
        with open(sp, "r", encoding="utf-8") as fh:
            bundle = json.load(fh)
        matched = _match_live_gauge(str(bundle.get("river_gauge", {}).get("name", "")), live_gauges)
        live_st = str(matched.get("current_stage") or "Normal") if matched else "Normal"
        proj_st = str(matched.get("projected_stage_24h") or "Normal") if matched else "Normal"
        is_alert = _is_real_flood_alert(matched)
        if is_alert:
            any_alert = True
        if stage == "live_per_reach" and not is_alert:
            continue
        if stage == "live_per_reach":
            if "Critical" in live_st or "Critical" in proj_st:
                eff_stage = "critical_flood_6m"
            elif "Major" in live_st or "Major" in proj_st:
                eff_stage = "major_flood_4m"
            else:
                eff_stage = "minor_flood_2m"
        else:
            eff_stage = stage

        rcal = cal_by_reach.get(rkey) or {}
        roff = float(rcal.get("hand_offset_m") or 0.0)
        if rcal.get("calibration_status") == "calibrated":
            calibrated_offsets[rkey] = roff

        reach_gns = _compute_ahead_flooding_gns(
            bundle["bbox_wgs84"],
            matched,
            rkey,
            bundle["name"],
            eff_stage,
            is_live_alert=is_alert,
            limit=20,
            include_non_residential=include_non_residential,
            hand_offset_m=roff,
            meta_out=agg_meta,
        )
        for gn_it in reach_gns:
            if gn_it["gn_code"] not in seen_codes:
                seen_codes.add(gn_it["gn_code"])
                all_gns.append(gn_it)

    all_gns.sort(
        key=lambda x: (
            int(float(x["eta_hours_min"]) // 2.0),
            int(x.get("exposure_tier_rank", 1)),
            -float(x.get("residential_exposure_score", 0.0)),
            float(x["eta_hours_min"]),
            float(x["hand_30m_m"]),
            float(x["distance_from_gauge_km"]),
        )
    )
    return {
        "corridor_key": corridor_key,
        "river_name": spec["river_name"],
        "name": spec["name"],
        "stage": stage,
        "has_active_alert": any_alert,
        "residential_only_filter": not include_non_residential,
        "filter_summary": {
            "filtered_paddy_wetland_count": int(agg_meta.get("filtered_paddy_wetland_count", 0)),
            "protected_by_bund_count": int(agg_meta.get("protected_by_bund_count", 0)),
            "protected_bund_names": agg_meta.get("protected_bund_names", []),
            "calibrated_reaches_applied": calibrated_offsets,
        },
        "count": len(all_gns[:limit]),
        "items": all_gns[:limit],
    }


@router.get("/navy-floodms")
def live_navy_floodms() -> dict[str, Any]:
    """Live Sri Lanka Navy FloodMS (floodms.navy.lk) 18-basin 7-day river hydrograph trends,
    reservoirs with open spill gates, and active crowdsourced flood incidents.
    """
    now_utc = datetime.now(timezone.utc)
    try:
        trends = query_dicts("SELECT * FROM navy_river_trends_live ORDER BY delta_24h_m DESC NULLS LAST")
    except Exception:
        trends = []
    try:
        reservoirs = query_dicts(
            "SELECT * FROM navy_reservoirs_live WHERE open_gates > 0 OR LOWER(risk_level) = 'overflow' "
            "ORDER BY observed_at DESC, open_gates DESC, water_level_pct DESC NULLS LAST LIMIT 60"
        )
    except Exception:
        reservoirs = []
    try:
        incidents = query_dicts("SELECT * FROM navy_flood_incidents_live ORDER BY observed_at DESC")
    except Exception:
        incidents = []

    fresh_open_gates = []
    for r in reservoirs:
        if int(r.get("open_gates") or 0) <= 0:
            continue
        obs_s = str(r.get("observed_at") or "")
        if not obs_s:
            continue
        try:
            obs_dt = datetime.fromisoformat(obs_s.replace("Z", "+00:00"))
            if obs_dt.tzinfo is None:
                obs_dt = obs_dt.replace(tzinfo=timezone.utc)
            if (now_utc - obs_dt).total_seconds() <= 36 * 3600:
                fresh_open_gates.append(r)
        except Exception:
            continue
    rising_stations = [t for t in trends if t.get("hydrograph_trend") in ("Rising", "Peaking")]

    return {
        "source": "Sri Lanka Navy Flood Management System (https://floodms.navy.lk/)",
        "river_stations_count": len(trends),
        "rising_or_peaking_count": len(rising_stations),
        "fresh_open_gate_reservoirs_count": len(fresh_open_gates),
        "active_incidents_count": len(incidents),
        "river_trends": trends,
        "spillway_reservoirs": fresh_open_gates,
        "active_incidents": incidents,
    }
