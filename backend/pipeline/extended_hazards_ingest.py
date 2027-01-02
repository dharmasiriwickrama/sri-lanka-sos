"""Extended Multi-Hazard Ingestion Pipelines for LankaWeather (7 Live Hazards):
1. Lightning & Severe Thunderstorms (Open-Meteo CAPE + CIN initiation gate + Lifted Index + convective showers + WMO 95/96/99)
2. Urban Flash Flood / Drainage Overflow (Urban SCS-CN antecedent soil-moisture runoff + 1h/3h peak intensity + urban density + low-HAND GNs)
3. Reservoir Spillway & Dam Release Risk (Verified districts, exact dam coords, receiving river basin & downstream river flood impact)
4. Coastal High Waves, Rip Currents & Storm Surge (Open-Meteo Marine API across 12 SL coastal sectors)
5. Coastal Erosion & Marine Oil-Spill / Algal Bloom Watch (Wave energy flux 0.49*Hs^2*Tp + SST + shipping corridor)
6. Dengue / Vector-Borne Climate Outbreak Risk at DS-Division Level (~331 DS divisions with IDW + elevation lapse rate + pop density)
7. Geomagnetic / Space Weather Storms (NOAA SWPC live Kp-index, IMF Bz, GOES X-ray flux -> G/R scales)
"""
from __future__ import annotations

import json
import logging
import math
import random
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
import numpy as np
import pandas as pd
from scipy.spatial import cKDTree

from app.config import settings
from app.db_duckdb import get_duckdb, query_dicts
from app.db_sqlite import SessionLocal
from app.geodata import SRI_LANKA_DISTRICTS
from app.models import Dataset, ProcessingJob

logger = logging.getLogger("lankaweather.pipeline.extended_hazards")

OPEN_METEO_FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
OPEN_METEO_MARINE_URL = "https://marine-api.open-meteo.com/v1/marine"
NOAA_SWPC_KP_URL = "https://services.swpc.noaa.gov/products/noaa-planetary-k-index.json"
NOAA_SWPC_XRAY_URL = "https://services.swpc.noaa.gov/json/goes/primary/xrays-6-hour.json"
NOAA_SWPC_MAG_URL = "https://services.swpc.noaa.gov/json/rtsw/rtsw_mag_1m.json"
AVIATION_ISIGMET_URL = "https://aviationweather.gov/api/data/isigmet"
AVIATION_METAR_URL = "https://aviationweather.gov/api/data/metar"
AVIATION_TAF_URL = "https://aviationweather.gov/api/data/taf"

# Official Sri Lanka Aviation Met Watch Stations (Dept. of Meteorology / AASL)
SL_AIRPORT_STATIONS: dict[str, dict[str, Any]] = {
    "VCBI": {"name": "Katunayake (BIA)", "lat": 7.1808, "lon": 79.8841, "districts": {"Gampaha", "Colombo"}},
    "VCCC": {"name": "Ratmalana", "lat": 6.8220, "lon": 79.8862, "districts": {"Colombo", "Kalutara"}},
    "VCRI": {"name": "Mattala (MRIA)", "lat": 6.2845, "lon": 81.1241, "districts": {"Hambantota", "Monaragala"}},
}

SL_COASTAL_SECTORS: list[dict[str, Any]] = [
    {"sector": "Colombo Port / West", "district": "Colombo", "coast": "West", "lat": 6.94, "lon": 79.80, "shipping_lane": "High (Main E-W Lane / Port)"},
    {"sector": "Negombo Lagoon / West", "district": "Gampaha", "coast": "West", "lat": 7.21, "lon": 79.79, "shipping_lane": "Moderate (Approach)"},
    {"sector": "Kalutara / Beruwala", "district": "Kalutara", "coast": "West", "lat": 6.56, "lon": 79.91, "shipping_lane": "High (Coastal Lane)"},
    {"sector": "Galle / Unawatuna", "district": "Galle", "coast": "South", "lat": 6.00, "lon": 80.22, "shipping_lane": "Very High (Main E-W TSS)"},
    {"sector": "Matara / Dondra Head", "district": "Matara", "coast": "South", "lat": 5.90, "lon": 80.59, "shipping_lane": "Very High (Dondra TSS)"},
    {"sector": "Hambantota / Tangalle", "district": "Hambantota", "coast": "South", "lat": 6.10, "lon": 81.14, "shipping_lane": "Very High (Port / E-W Lane)"},
    {"sector": "Pottuvil / Arugam Bay", "district": "Ampara", "coast": "East", "lat": 6.84, "lon": 81.88, "shipping_lane": "Low"},
    {"sector": "Batticaloa / Pasikudah", "district": "Batticaloa", "coast": "East", "lat": 7.75, "lon": 81.75, "shipping_lane": "Low"},
    {"sector": "Trincomalee Harbour", "district": "Trincomalee", "coast": "East", "lat": 8.56, "lon": 81.28, "shipping_lane": "Moderate (Natural Harbour)"},
    {"sector": "Mullaitivu Coast", "district": "Mullaitivu", "coast": "Northeast", "lat": 9.28, "lon": 80.85, "shipping_lane": "Low"},
    {"sector": "Jaffna / Point Pedro", "district": "Jaffna", "coast": "North", "lat": 9.84, "lon": 80.25, "shipping_lane": "Moderate (Palk Strait)"},
    {"sector": "Mannar / Kalpitiya", "district": "Puttalam", "coast": "Northwest", "lat": 8.24, "lon": 79.70, "shipping_lane": "Moderate (Gulf of Mannar)"},
]

DISTRICT_COORD_MAP: dict[str, tuple[float, float]] = {
    d["name"].lower(): (float(d["lat"]), float(d["lon"])) for d in SRI_LANKA_DISTRICTS
}

DISTRICT_ALIASES: dict[str, str] = {
    "anuradapura": "Anuradhapura",
    "moneragala": "Monaragala",
    "nuwaraeliya": "Nuwara Eliya",
    "mullativu": "Mullaitivu",
    "hambanthota": "Hambantota",
    "polonnaruva": "Polonnaruwa",
}

# Verified major Sri Lanka reservoir -> (correct_district, receiving_river_basin, lat, lon)
RESERVOIR_EXACT_REGISTRY: dict[str, tuple[str, str, float, float]] = {
    "victoria": ("Kandy", "Mahaweli Ganga", 7.241, 80.785),
    "randenigala": ("Kandy", "Mahaweli Ganga", 7.202, 80.923),
    "rantambe": ("Kandy", "Mahaweli Ganga", 7.203, 80.950),
    "polgolla": ("Kandy", "Mahaweli Ganga", 7.322, 80.646),
    "kotmale": ("Nuwara Eliya", "Mahaweli Ganga", 7.063, 80.597),
    "upper kotmale": ("Nuwara Eliya", "Mahaweli Ganga", 6.949, 80.659),
    "castlereigh": ("Nuwara Eliya", "Kelani Ganga", 6.871, 80.562),
    "moussakele": ("Nuwara Eliya", "Kelani Ganga", 6.842, 80.545),
    "samanalawewa": ("Ratnapura", "Walawe Ganga", 6.678, 80.799),
    "udawalawa": ("Ratnapura", "Walawe Ganga", 6.439, 80.842),
    "chandrikawewa": ("Ratnapura", "Walawe Ganga", 6.322, 80.854),
    "bowatenna": ("Matale", "Mahaweli Ganga", 7.667, 80.669),
    "moragahakanda": ("Matale", "Mahaweli Ganga", 7.694, 80.777),
    "kaluganga": ("Matale", "Mahaweli Ganga", 7.619, 80.822),
    "kandalama": ("Matale", "Kala Oya", 7.893, 80.708),
    "dambuluoya": ("Matale", "Kala Oya", 7.878, 80.648),
    "maduruoya": ("Ampara", "Maduru Oya", 7.648, 81.209),
    "ulhitiya": ("Badulla", "Mahaweli Ganga", 7.456, 81.053),
    "loggaloya": ("Badulla", "Mahaweli Ganga", 7.241, 81.028),
    "hepolaoya": ("Badulla", "Mahaweli Ganga", 7.291, 81.031),
    "mapakada": ("Badulla", "Mahaweli Ganga", 7.259, 81.012),
    "sorabora": ("Badulla", "Mahaweli Ganga", 7.367, 81.012),
    "dambarawa": ("Badulla", "Mahaweli Ganga", 7.326, 81.019),
    "nagadeepa": ("Badulla", "Mahaweli Ganga", 7.203, 81.045),
    "senanayaka sam": ("Ampara", "Gal Oya", 7.204, 81.531),
    "namal oya": ("Ampara", "Gal Oya", 7.272, 81.559),
    "ekgal oya": ("Ampara", "Gal Oya", 7.246, 81.694),
    "ambalan oya": ("Ampara", "Gal Oya", 7.256, 81.662),
    "kalawewa": ("Anuradhapura", "Kala Oya", 8.015, 80.531),
    "rajangana": ("Anuradhapura", "Kala Oya", 8.136, 80.228),
    "rajanganaya": ("Anuradhapura", "Kala Oya", 8.136, 80.228),
    "nachchaduwa": ("Anuradhapura", "Malwathu Oya", 8.257, 80.478),
    "nuwara wewa": ("Anuradhapura", "Malwathu Oya", 8.338, 80.427),
    "nuwarawewa": ("Anuradhapura", "Malwathu Oya", 8.338, 80.427),
    "tissawewa": ("Anuradhapura", "Malwathu Oya", 8.339, 80.386),
    "mahakandarawa": ("Anuradhapura", "Malwathu Oya", 8.382, 80.543),
    "huruluwewa": ("Anuradhapura", "Yan Oya", 8.211, 80.722),
    "yan oya": ("Anuradhapura", "Yan Oya", 8.765, 80.822),
    "padaviya": ("Anuradhapura", "Ma Oya", 8.828, 80.774),
    "minneriya": ("Polonnaruwa", "Mahaweli Ganga", 8.032, 80.892),
    "kaudulla": ("Polonnaruwa", "Mahaweli Ganga", 8.158, 80.918),
    "giritale": ("Polonnaruwa", "Mahaweli Ganga", 7.997, 80.922),
    "pss": ("Polonnaruwa", "Mahaweli Ganga", 7.916, 80.985),
    "kantale": ("Trincomalee", "Mahaweli Ganga", 8.356, 80.983),
    "lunugamwehera": ("Hambantota", "Kirindi Oya", 6.357, 81.204),
    "ridiyagama": ("Hambantota", "Walawe Ganga", 6.215, 80.985),
    "deduru oya": ("Kurunegala", "Deduru Oya", 7.721, 80.273),
    "inginimitiya": ("Puttalam", "Mee Oya", 7.943, 80.163),
    "tabbowa": ("Puttalam", "Mee Oya", 8.075, 79.946),
}

# Fallback district -> primary river basin
DISTRICT_PRIMARY_BASIN: dict[str, str] = {
    "Kandy": "Mahaweli Ganga",
    "Nuwara Eliya": "Mahaweli Ganga",
    "Matale": "Mahaweli Ganga",
    "Badulla": "Mahaweli Ganga",
    "Polonnaruwa": "Mahaweli Ganga",
    "Trincomalee": "Mahaweli Ganga",
    "Ratnapura": "Walawe Ganga",
    "Ampara": "Gal Oya",
    "Anuradhapura": "Malwathu Oya",
    "Hambantota": "Kirindi Oya",
    "Monaragala": "Menik Ganga",
    "Kurunegala": "Deduru Oya",
    "Puttalam": "Mee Oya",
    "Matara": "Nilwala Ganga",
    "Galle": "Gin Ganga",
    "Kalutara": "Kalu Ganga",
    "Colombo": "Kelani Ganga",
    "Gampaha": "Aththanagalu Oya",
    "Batticaloa": "Maduru Oya",
}


def _normalize_district(raw: str | None) -> str:
    if not raw:
        return "Unknown"
    s = str(raw).strip()
    if not s or s.isdigit():
        return "Unknown"
    return DISTRICT_ALIASES.get(s.lower(), s.title())


def _upsert_dataset(
    db,
    slug: str,
    name: str,
    category: str,
    provider: str,
    resolution_m: int,
    temporal_res: str,
    freshness: str,
    now: datetime,
    meta: dict[str, Any],
) -> None:
    ds = db.query(Dataset).filter_by(slug=slug).first()
    if ds is None:
        db.add(
            Dataset(
                slug=slug,
                name=name,
                category=category,
                provider=provider,
                license="Open Data",
                native_resolution_m=resolution_m,
                temporal_resolution=temporal_res,
                crs="EPSG:4326",
                last_observed_at=now,
                last_updated_at=now,
                freshness_status=freshness,
                metadata_json=json.dumps(meta),
            )
        )
    else:
        ds.last_observed_at = now
        ds.last_updated_at = now
        ds.freshness_status = freshness
        ds.metadata_json = json.dumps(meta)


def _save_duckdb_table(table_name: str, parquet_name: str, rows: list[dict[str, Any]], schema_cols: list[str]) -> None:
    settings.analytics_dir.mkdir(parents=True, exist_ok=True)
    p = settings.analytics_dir / parquet_name
    df = pd.DataFrame(rows, columns=schema_cols)
    df.to_parquet(p, index=False)
    with get_duckdb(read_only=False) as conn:
        conn.execute(f"CREATE OR REPLACE TABLE {table_name} AS SELECT * FROM read_parquet('{p.as_posix()}')")


def _point_in_polygon(lon: float, lat: float, ring: list[list[float]]) -> bool:
    """Pure-Python ray-casting point-in-polygon check for SIGMET storm polygons (zero extra RAM/deps)."""
    if len(ring) < 3:
        return False
    inside = False
    n = len(ring)
    j = n - 1
    for i in range(n):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]
        if ((yi > lat) != (yj > lat)) and (lon < (xj - xi) * (lat - yi) / ((yj - yi) or 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def _extract_sigmet_rings(coords_raw: Any) -> list[list[list[float]]]:
    """Normalize NOAA AviationWeather ISIGMET coords into list of [[lon, lat], ...] closed rings."""
    rings: list[list[list[float]]] = []
    if not coords_raw or not isinstance(coords_raw, list):
        return rings
    # Format A: [{"lat": .., "lon": ..}, ...]
    if isinstance(coords_raw[0], dict):
        ring = [
            [float(pt["lon"]), float(pt["lat"])]
            for pt in coords_raw
            if pt.get("lat") is not None and pt.get("lon") is not None
        ]
        if len(ring) >= 3:
            if ring[0] != ring[-1]:
                ring.append(ring[0])
            rings.append(ring)
    # Format B: [[{"lat": .., "lon": ..}, ...], ...]
    elif isinstance(coords_raw[0], list):
        for sub in coords_raw:
            rings.extend(_extract_sigmet_rings(sub))
    return rings


_SL_LAND_POLY_CACHE: dict[str, Any] = {"loaded": False, "poly": None}


def _get_sl_land_polygon() -> Any:
    """Load and cache Sri Lanka terrestrial coastline polygon for exact SIGMET land-vs-offshore checks."""
    if _SL_LAND_POLY_CACHE["loaded"]:
        return _SL_LAND_POLY_CACHE["poly"]
    _SL_LAND_POLY_CACHE["loaded"] = True
    try:
        from shapely.geometry import shape
        from shapely.ops import unary_union

        p_mask = settings.static_dir / "sri_lanka_land_mask.geojson"
        if p_mask.exists():
            gj = json.loads(p_mask.read_text(encoding="utf-8"))
            geoms = [shape(f["geometry"]) for f in (gj.get("features") or []) if f.get("geometry")]
            if geoms:
                _SL_LAND_POLY_CACHE["poly"] = unary_union(geoms)
    except Exception:
        _SL_LAND_POLY_CACHE["poly"] = None
    return _SL_LAND_POLY_CACHE["poly"]


def _assess_sigmet_sri_lanka_impact(rings: list[list[list[float]]]) -> dict[str, Any]:
    """Determine whether a Colombo FIR (VCCF) SIGMET polygon actually impacts Sri Lanka land/coast (<=30 km)
    or is strictly an offshore Indian Ocean aviation hazard with no ground impact."""
    if not rings:
        return {
            "affects_sri_lanka_land": False,
            "distance_to_sl_km": None,
            "bearing_from_sl": "",
            "affected_districts": [],
            "impact_scope": "Offshore Aviation Only (No Land Impact)",
        }

    sl_poly = _get_sl_land_polygon()
    min_dist_km: float | None = None
    cent_lat, cent_lon = 7.87, 80.77
    affected_dists: list[str] = []

    try:
        from shapely.geometry import Point, Polygon
        from shapely.ops import unary_union

        sig_polys = []
        for ring in rings:
            if len(ring) >= 4:
                pg = Polygon(ring)
                if not pg.is_valid:
                    pg = pg.buffer(0)
                if not pg.is_empty:
                    sig_polys.append(pg)
        if sig_polys:
            sig_union = unary_union(sig_polys)
            c = sig_union.centroid
            cent_lon, cent_lat = float(c.x), float(c.y)
            if sl_poly is not None:
                if sig_union.intersects(sl_poly):
                    min_dist_km = 0.0
                else:
                    # 1 deg ~ 111.1 km at Sri Lanka's equatorial latitude (~6-9 deg N)
                    min_dist_km = round(float(sig_union.distance(sl_poly)) * 111.1, 1)
            else:
                # Fallback box check (Sri Lanka land ~5.92-9.85N, 79.52-81.88E)
                bx0, by0, bx1, by1 = sig_union.bounds
                dx = max(0.0, 79.52 - bx1, bx0 - 81.88)
                dy = max(0.0, 5.92 - by1, by0 - 9.85)
                min_dist_km = round(math.hypot(dx, dy) * 111.1, 1)

            for d in SRI_LANKA_DISTRICTS:
                pt = Point(float(d["lon"]), float(d["lat"]))
                if sig_union.contains(pt) or (float(sig_union.distance(pt)) * 111.1 <= 30.0):
                    affected_dists.append(str(d["name"]))
    except Exception:
        # Pure-Python fallback
        all_lons = [p[0] for r in rings for p in r]
        all_lats = [p[1] for r in rings for p in r]
        if all_lons and all_lats:
            cent_lon = sum(all_lons) / len(all_lons)
            cent_lat = sum(all_lats) / len(all_lats)
            dx = max(0.0, 79.52 - max(all_lons), min(all_lons) - 81.88)
            dy = max(0.0, 5.92 - max(all_lats), min(all_lats) - 9.85)
            min_dist_km = round(math.hypot(dx, dy) * 111.1, 1)

    # Cardinal direction from Sri Lanka center (7.87N, 80.77E)
    ang = math.degrees(math.atan2(cent_lon - 80.77, cent_lat - 7.87)) % 360.0
    dirs8 = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
    bearing = dirs8[int((ang + 22.5) // 45) % 8]

    affects_land = bool((min_dist_km is not None and min_dist_km <= 30.0) or len(affected_dists) > 0)
    if affects_land:
        scope = "Sri Lanka Land / Coastal"
    elif min_dist_km is not None:
        scope = f"Offshore Aviation Only (~{int(round(min_dist_km))} km {bearing} of SL — No Land Impact)"
    else:
        scope = "Offshore Aviation Only (No Land Impact)"

    return {
        "affects_sri_lanka_land": affects_land,
        "distance_to_sl_km": min_dist_km,
        "bearing_from_sl": bearing,
        "affected_districts": affected_dists,
        "impact_scope": scope,
    }


def _fetch_sri_lanka_sigmets_and_metars(now: datetime) -> dict[str, Any]:
    """Fetch live official Colombo FIR (VCCF) SIGMETs + VCBI/VCCC/VCRI airport METARs & TAFs from NOAA AviationWeather."""
    import re

    slst_tz = timezone(timedelta(hours=5, minutes=30))
    active_sigmets: list[dict[str, Any]] = []
    metars_out: list[dict[str, Any]] = []
    tafs_out: list[dict[str, Any]] = []

    # 1. International SIGMETs covering Colombo FIR (VCCF) or Sri Lanka bounding area (5.0-10.8N, 78.5-83.0E)
    try:
        r_sig = httpx.get(AVIATION_ISIGMET_URL, params={"format": "json"}, timeout=12.0)
        if r_sig.status_code == 200 and r_sig.text.strip():
            raw_list = r_sig.json()
            if isinstance(raw_list, list):
                for item in raw_list:
                    fir_id = str(item.get("firId") or "").upper()
                    fir_name = str(item.get("firName") or "").upper()
                    rings = _extract_sigmet_rings(item.get("coords"))
                    overlaps_sl = False
                    for ring in rings:
                        lons = [p[0] for p in ring]
                        lats = [p[1] for p in ring]
                        if not (max(lons) < 78.5 or min(lons) > 83.0 or max(lats) < 5.0 or min(lats) > 10.8):
                            overlaps_sl = True
                            break
                    if not ("VCCF" in fir_id or "COLOMBO" in fir_name or overlaps_sl):
                        continue

                    hazard = str(item.get("hazard") or "SIGMET").upper()
                    qualifier = str(item.get("qualifier") or "").upper()
                    top_ft = item.get("top")
                    top_fl = f"FL{int(round(float(top_ft) / 100.0))}" if top_ft else ""
                    mv_dir = str(item.get("dir") or "").strip()
                    mv_spd = str(item.get("spd") or "").strip()
                    chng = str(item.get("chng") or "").strip()
                    vf = item.get("validTimeFrom")
                    vt = item.get("validTimeTo")
                    vf_iso = datetime.fromtimestamp(float(vf), tz=timezone.utc).isoformat() if vf else None
                    vt_iso = datetime.fromtimestamp(float(vt), tz=timezone.utc).isoformat() if vt else None
                    vt_slst_str = (
                        datetime.fromtimestamp(float(vt), tz=slst_tz).strftime("%I:%M %p SLST").lstrip("0")
                        if vt
                        else ""
                    )
                    parts = [p for p in [qualifier, hazard] if p]
                    label = " ".join(parts) or "SIGMET"
                    details = [label]
                    if top_fl:
                        details.append(f"Top {top_fl}")
                    if mv_dir and mv_spd:
                        details.append(f"MOV {mv_dir} {mv_spd}kt")
                    if chng:
                        details.append(chng)
                    summary = " • ".join(details)
                    sl_impact = _assess_sigmet_sri_lanka_impact(rings)
                    active_sigmets.append(
                        {
                            "series_id": str(item.get("seriesId") or ""),
                            "fir_id": fir_id or "VCCF",
                            "fir_name": str(item.get("firName") or "Colombo FIR (VCCF)"),
                            "hazard": hazard,
                            "qualifier": qualifier,
                            "is_thunderstorm": ("TS" in hazard or "TS" in qualifier or "TC" in hazard),
                            "affects_sri_lanka_land": sl_impact["affects_sri_lanka_land"],
                            "distance_to_sl_km": sl_impact["distance_to_sl_km"],
                            "bearing_from_sl": sl_impact["bearing_from_sl"],
                            "affected_districts": sl_impact["affected_districts"],
                            "impact_scope": sl_impact["impact_scope"],
                            "top_ft": int(top_ft) if top_ft else None,
                            "top_fl": top_fl,
                            "move_dir": mv_dir,
                            "move_spd_kt": mv_spd,
                            "trend": chng,
                            "valid_from_utc": vf_iso,
                            "valid_to_utc": vt_iso,
                            "valid_to_slst": vt_slst_str,
                            "summary": summary,
                            "rings": rings,
                            "raw_sigmet": str(item.get("rawSigmet") or ""),
                        }
                    )
    except Exception as exc:
        logger.warning("NOAA ISIGMET (VCCF) fetch skipped: %s", exc)

    # 2. Live Sri Lanka Airport METARs (Katunayake VCBI, Ratmalana VCCC, Mattala VCRI)
    try:
        r_met = httpx.get(AVIATION_METAR_URL, params={"ids": "VCBI,VCCC,VCRI", "format": "json"}, timeout=12.0)
        if r_met.status_code == 200 and r_met.text.strip():
            m_list = r_met.json()
            if isinstance(m_list, list):
                for m in m_list:
                    icao = str(m.get("icaoId") or "").upper()
                    raw_ob = str(m.get("rawOb") or "")
                    st_info = SL_AIRPORT_STATIONS.get(icao, {"name": icao, "lat": 7.18, "lon": 79.88, "districts": set()})
                    has_ts = bool(re.search(r"\b(\+|-)?TS(RA|GR|GS|PL)?\b|\bSQ\b", raw_ob))
                    has_vcts_cb = bool(re.search(r"\bVCTS\b|\b\w+CB\b|\bCB\b", raw_ob))
                    has_heavy_rain = bool(re.search(r"\+((TS|SH)?RA)\b", raw_ob))
                    has_rain = has_heavy_rain or bool(re.search(r"\b(TS|SH)?RA\b", raw_ob))
                    w_status = "Active Thunderstorm (METAR)" if has_ts else "Storm Clouds Nearby (CB/VCTS)" if has_vcts_cb else "Clear / No Storm"
                    metars_out.append(
                        {
                            "icao": icao,
                            "station_name": st_info["name"],
                            "lat": st_info["lat"],
                            "lon": st_info["lon"],
                            "districts": sorted(st_info["districts"]),
                            "temp_c": m.get("temp"),
                            "heavy_rain_observed": has_heavy_rain,
                            "rain_observed": has_rain,
                            "dewp_c": m.get("dewp"),
                            "wind_spd_kt": m.get("wspd"),
                            "wind_gust_kt": m.get("wgst"),
                            "ts_observed": has_ts,
                            "cb_or_vcts_observed": has_vcts_cb,
                            "storm_status": w_status,
                            "observed_at": m.get("reportTime") or now.isoformat(),
                            "raw_metar": raw_ob,
                        }
                    )
    except Exception as exc:
        logger.warning("NOAA Sri Lanka METAR fetch skipped: %s", exc)

    # 3. Official Sri Lanka Airport TAFs (human Dept. of Meteorology 24-30h forecast)
    try:
        r_taf = httpx.get(AVIATION_TAF_URL, params={"ids": "VCBI,VCCC,VCRI", "format": "json"}, timeout=12.0)
        if r_taf.status_code == 200 and r_taf.text.strip():
            t_list = r_taf.json()
            if isinstance(t_list, list):
                for t in t_list:
                    icao = str(t.get("icaoId") or "").upper()
                    raw_taf = str(t.get("rawTAF") or "")
                    st_info = SL_AIRPORT_STATIONS.get(icao, {"name": icao})
                    ts_fcst = bool(re.search(r"\b(\+|-)?TS(RA|GR)?\b|\bCB\b", raw_taf))
                    tafs_out.append(
                        {
                            "icao": icao,
                            "station_name": st_info["name"],
                            "ts_forecast": ts_fcst,
                            "status": "Thunderstorms in Official TAF" if ts_fcst else "No TS in Official TAF",
                            "raw_taf": raw_taf,
                        }
                    )
    except Exception as exc:
        logger.warning("NOAA Sri Lanka TAF fetch skipped: %s", exc)

    av_payload = {
        "source": "NOAA AviationWeather.gov (Colombo FIR VCCF SIGMETs + Dept. of Meteorology VCBI/VCCC/VCRI METAR & TAF)",
        "fetched_at": now.isoformat(),
        "sigmet_count": len(active_sigmets),
        "land_sigmet_count": sum(1 for s in active_sigmets if s.get("affects_sri_lanka_land")),
        "offshore_sigmet_count": sum(1 for s in active_sigmets if not s.get("affects_sri_lanka_land")),
        "ts_sigmet_count": sum(1 for s in active_sigmets if s["is_thunderstorm"]),
        "land_ts_sigmet_count": sum(1 for s in active_sigmets if s["is_thunderstorm"] and s.get("affects_sri_lanka_land")),
        "active_sigmets": active_sigmets,
        "metars": metars_out,
        "tafs": tafs_out,
    }
    try:
        settings.analytics_dir.mkdir(parents=True, exist_ok=True)
        (settings.analytics_dir / "sri_lanka_sigmet_metar_live.json").write_text(
            json.dumps(av_payload, indent=2), encoding="utf-8"
        )
    except Exception as exc:
        logger.warning("Could not write SIGMET/METAR cache JSON: %s", exc)
    return av_payload


def _fmt_hour_12h(iso_hr: str, today_date_str: str) -> str:
    """Format 'YYYY-MM-DDTHH:00' into human-friendly Sri Lanka 12-hour time like '2 PM' or 'Tmrw 3 PM'."""
    try:
        date_part, time_part = iso_hr.split("T")
        hr_i = int(time_part.split(":")[0])
        suffix = "AM" if hr_i < 12 else "PM"
        hr_12 = 12 if hr_i % 12 == 0 else hr_i % 12
        prefix = "Tmrw " if date_part != today_date_str else ""
        return f"{prefix}{hr_12} {suffix}"
    except Exception:
        return iso_hr


def _score_hourly_cg_lightning(
    cape: float,
    cin: float,
    li: float,
    showers: float,
    precip: float,
    deep_cld: float,
    gust: float,
    dew_pt: float,
    wcode: int,
    pop: float,
    oro_boost: float = 1.0,
) -> tuple[int, str, float, bool, bool]:
    """Coincident hourly Cloud-to-Ground (CG) lightning & thunderstorm core physics scorer.
    Returns: (score_0_100, risk_level, est_cg_flashes_km2_hr, has_mod_core, has_strong_core).
    """
    storm_wmo = wcode in (95, 96, 99)
    eff_conv = max(showers, precip * 0.70)
    abs_cin = abs(cin)
    cin_gate = math.exp(-max(0.0, abs_cin - 25.0) / 65.0)
    moist_f = max(0.45, min(1.05, 0.65 + (dew_pt - 20.0) * 0.06))
    ice_f = max(0.35, min(1.05, 0.35 + (deep_cld / 100.0) * 0.70))
    pop_f = max(0.45, min(1.05, 0.45 + (pop / 100.0) * 0.60))
    romps_flux = (cape / 1000.0) * eff_conv

    has_strong = storm_wmo or (
        eff_conv >= 2.5
        and deep_cld >= 55.0
        and cape >= 1400.0
        and li <= -3.0
        and abs_cin <= 45.0
        and pop >= 45.0
    )
    has_mod = has_strong or (
        eff_conv >= 1.0
        and deep_cld >= 40.0
        and cape >= 950.0
        and abs_cin <= 65.0
        and pop >= 35.0
    )

    est_cg = round(min(15.0, 0.22 * romps_flux * cin_gate * ice_f), 2) if (storm_wmo or has_mod) else 0.0
    if storm_wmo:
        est_cg = max(2.5, est_cg)

    gust_b = min(15.0, max(0.0, (gust - 35.0) * 0.65))
    raw = (
        min(34.0, cape / 75.0)
        + min(18.0, max(0.0, (-li) * 3.5))
        + min(33.0, math.log1p(romps_flux * 1.2) * 11.0)
        + gust_b
    ) * cin_gate * moist_f * ice_f * pop_f * (oro_boost if has_mod else 1.0)

    if not has_mod:
        raw = min(32.0, raw * 0.42)
    elif not has_strong:
        raw = min(64.0, raw)
    if storm_wmo:
        raw = max(78.0, raw + 18.0)
        if wcode in (96, 99) or gust >= 45.0 or eff_conv >= 5.0:
            raw = max(86.0, raw)

    score = int(max(0, min(100, round(raw))))
    if score >= 85 or (storm_wmo and (wcode in (96, 99) or gust >= 45.0 or eff_conv >= 5.0)):
        lvl = "Extreme"
    elif score >= 68 or storm_wmo:
        lvl = "High"
    elif has_mod and score >= 40:
        lvl = "Moderate"
    else:
        lvl = "Low"
    return score, lvl, est_cg, has_mod, has_strong


def _practical_lightning_advice(risk_level: str, peak_window: str, gust_kmh: float, rain_mm: float, imminent: bool) -> str:
    """Plain-language Sri Lanka public safety guidance (no meteorological jargon)."""
    if risk_level == "Extreme":
        return (
            "Severe lightning & squalls — move indoors NOW, unplug routers/TVs, avoid trees, paddy fields & beaches."
            if imminent
            else f"Severe storm expected ({peak_window}) — shelter indoors ahead of peak, unplug electronics, gusts ~{int(round(gust_kmh))} km/h."
        )
    if risk_level == "High":
        return (
            f"High lightning risk ({peak_window}) — move inside a solid building, pause farming/fishing/outdoor sports."
            if imminent
            else f"High thunderstorm risk ({peak_window}) — plan indoor shelter before peak; expect ~{rain_mm:.0f} mm/h bursts & {int(round(gust_kmh))} km/h gusts."
        )
    if risk_level == "Moderate":
        return f"Isolated thundershowers possible ({peak_window}) — watch dark clouds; follow 30-30 rule (if thunder <30s after flash, go indoors)."
    return "Low lightning risk — no deep storm core expected; safe for normal outdoor activities."


# 55 supplemental high-density Urban & Foothill Watershed grid points (combined with 25 district centroids = 80-pt rain grid)
_SL_URBAN_WATERSHED_POINTS: list[tuple[str, float, float]] = [
    ("Colombo North / Mattakkuliya", 6.968, 79.878),
    ("Kolonnawa / Wellampitiya", 6.934, 79.905),
    ("Kaduwela / Malabe", 6.927, 79.985),
    ("Dehiwala / Attidiya / Moratuwa", 6.828, 79.882),
    ("Homagama / Padukka", 6.844, 80.036),
    ("Wattala / Kelaniya / Ja-Ela", 7.035, 79.898),
    ("Negombo / Katunayake", 7.205, 79.845),
    ("Minuwangoda / Mirigama", 7.210, 80.048),
    ("Horana / Bandaragama", 6.716, 80.063),
    ("Panadura / Wadduwa", 6.713, 79.907),
    ("Matugama / Bulathsinhala", 6.578, 80.145),
    ("Akurana / Katugastota", 7.364, 80.617),
    ("Peradeniya / Gampola", 7.210, 80.580),
    ("Nawalapitiya", 7.054, 80.535),
    ("Teldeniya / Kundasale", 7.298, 80.745),
    ("Dambulla", 7.867, 80.651),
    ("Hatton / Ginigathhena", 6.912, 80.556),
    ("Maskeliya / Norwood", 6.835, 80.578),
    ("Avissawella / Deraniyagala", 6.932, 80.268),
    ("Mawanella / Rambukkana", 7.253, 80.445),
    ("Kitulgala / Yatiyanthota", 7.001, 80.382),
    ("Pelmadulla / Kahawatta", 6.605, 80.548),
    ("Balangoda", 6.648, 80.698),
    ("Embilipitiya", 6.343, 80.849),
    ("Kiriella / Ellagawa", 6.742, 80.258),
    ("Baddegama / Wakwella", 6.178, 80.185),
    ("Elpitiya / Pitigala", 6.292, 80.160),
    ("Hiniduma / Thawalama", 6.322, 80.332),
    ("Weligama / Kamburupitiya", 6.028, 80.492),
    ("Akuressa / Deniyaya", 6.220, 80.525),
    ("Tangalle / Beliatta", 6.030, 80.765),
    ("Tissamaharama", 6.280, 81.287),
    ("Kuliyapitiya / Pannala", 7.420, 80.032),
    ("Giriulla / Alawwa", 7.310, 80.195),
    ("Nikaweratiya / Maho", 7.752, 80.180),
    ("Chilaw / Wennappuwa", 7.450, 79.825),
    ("Kalpitiya", 8.230, 79.760),
    ("Kekirawa / Medawachchiya", 8.180, 80.580),
    ("Hingurakgoda / Somawathiya", 8.060, 81.040),
    ("Bandarawela / Welimada", 6.865, 80.952),
    ("Mahiyanganaya / Passara", 7.210, 81.060),
    ("Wellawaya / Bibile", 6.950, 81.160),
    ("Kalmunai / Akkaraipattu", 7.350, 81.830),
    ("Kattankudy / Valaichchenai", 7.810, 81.610),
    ("Kantale / Kinniya", 8.420, 81.090),
    ("Point Pedro / Chavakachcheri", 9.740, 80.180),
    ("Elephant Pass / Pooneryn", 9.520, 80.260),
    ("Murunkan / Talaimannar", 8.950, 80.010),
    ("Oddusuddan / Puthukkudiyiruppu", 9.250, 80.660),
    ("Cheddikulam", 8.660, 80.300),
]


def _format_3h_window_slst(times_24: list[str], start_i: int) -> str:
    """Format a 3-hour SLST peak rainfall window cleanly (e.g. '2 PM – 5 PM')."""
    if not times_24 or start_i >= len(times_24):
        return "Next 24h"
    try:
        t0 = datetime.fromisoformat(times_24[start_i])
        t1 = t0 + timedelta(hours=3)
        s0 = t0.strftime("%I %p").lstrip("0")
        s1 = t1.strftime("%I %p").lstrip("0")
        return f"{s0} – {s1}"
    except Exception:
        return "Next 24h"


def _fetch_urban_rain_grid_extra(now_hr_prefix: str) -> list[dict[str, Any]]:
    """Fetch 50 supplemental urban & foothill watershed rainfall points in 1 fast batch call (~0.8s)."""
    out: list[dict[str, Any]] = []
    try:
        lats = ",".join(str(p[1]) for p in _SL_URBAN_WATERSHED_POINTS)
        lons = ",".join(str(p[2]) for p in _SL_URBAN_WATERSHED_POINTS)
        r = httpx.get(
            OPEN_METEO_FORECAST_URL,
            params={
                "latitude": lats,
                "longitude": lons,
                "hourly": "precipitation",
                "forecast_days": 2,
                "timezone": "Asia/Colombo",
            },
            timeout=16.0,
        )
        r.raise_for_status()
        payload = r.json()
        recs = payload if isinstance(payload, list) else [payload]
        for (label, lat_v, lon_v), rec in zip(_SL_URBAN_WATERSHED_POINTS, recs):
            hr = rec.get("hourly", {})
            h_times = list(hr.get("time") or [])
            s_idx = 0
            for idx_t, t_str in enumerate(h_times):
                if str(t_str).startswith(now_hr_prefix):
                    s_idx = idx_t
                    break
            e_idx = min(len(h_times), s_idx + 24) if h_times else 24
            t24 = [str(t) for t in h_times[s_idx:e_idx]]
            p24 = [float(v) if v is not None else 0.0 for v in list(hr.get("precipitation") or [])[s_idx:e_idx]]
            if not p24:
                continue
            r1 = round(max(p24), 1)
            best_i = 0
            best_3h = 0.0
            for i in range(max(1, len(p24) - 2)):
                s3 = sum(p24[i : i + 3])
                if s3 > best_3h:
                    best_3h = s3
                    best_i = i
            out.append(
                {
                    "label": label,
                    "lat": lat_v,
                    "lon": lon_v,
                    "r1": r1,
                    "r3": round(best_3h, 1),
                    "now3": round(sum(p24[:3]), 1),
                    "peak_window": _format_3h_window_slst(t24, best_i) if best_3h >= 4.0 else "Dry / Light",
                }
            )
    except Exception as exc:
        logger.warning("Supplemental 50-pt urban rain grid fetch skipped (falling back to 25 districts): %s", exc)
    return out


def _load_meteo_live_lightning_strikes() -> dict[str, Any]:
    """Load real-time Sri Lanka Met Dept lightning strike detections saved by ground_rainfall_ingest."""
    p = settings.analytics_dir / "meteo_lightning_strikes_live.json"
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"count_60m": 0, "land_strikes_60m": 0, "cg_strikes_60m": 0, "land_cg_strikes_60m": 0, "count_6h": 0, "strikes": []}


def _open_meteo_get_with_retry(url: str, params: dict[str, Any], timeout: float = 25.0, retries: int = 3) -> Any:
    """Call Open-Meteo with HTTP 429 Retry-After handling and jittered backoff."""
    last_exc: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            r = httpx.get(url, params=params, timeout=timeout)
            if r.status_code == 429:
                ra = r.headers.get("Retry-After")
                wait_s = min(20.0, float(ra)) if (ra and ra.isdigit()) else (4.0 * attempt + random.uniform(0.5, 2.0))
                logger.warning("Open-Meteo HTTP 429 (attempt %d/%d); backing off %.1fs", attempt, retries, wait_s)
                if attempt < retries:
                    time.sleep(wait_s)
                    continue
            r.raise_for_status()
            return r.json()
        except Exception as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(3.0 * attempt + random.uniform(0.5, 1.5))
    raise RuntimeError(f"Open-Meteo request failed after {retries} attempts: {last_exc}")


def _fetch_metno_convective_fallback() -> list[dict[str, Any]]:
    """Free zero-429 MET Norway failover for 25 districts when Open-Meteo rate-limits Render's shared IP."""
    slst_tz = timezone(timedelta(hours=5, minutes=30))
    headers = {
        "User-Agent": "SriLankaSOS/2.0 (https://sri-lanka-sos.dharmasiriwickrama.workers.dev)",
        "Accept": "application/json",
    }

    def _one(d: dict[str, Any]) -> dict[str, Any]:
        r = httpx.get(
            "https://api.met.no/weatherapi/locationforecast/2.0/compact",
            params={"lat": round(float(d["lat"]), 4), "lon": round(float(d["lon"]), 4)},
            headers=headers,
            timeout=15.0,
        )
        r.raise_for_status()
        ts_list = ((r.json().get("properties") or {}).get("timeseries") or [])[:30]
        times, wcodes, pops, capes, cins, lis = [], [], [], [], [], []
        precs, showers, mid_c, high_c, gusts, dews, fzls = [], [], [], [], [], [], []
        for entry in ts_list:
            dt_sl = datetime.fromisoformat(str(entry["time"]).replace("Z", "+00:00")).astimezone(slst_tz)
            det = (entry.get("data") or {}).get("instant", {}).get("details") or {}
            n1 = (entry.get("data") or {}).get("next_1_hours") or {}
            n6 = (entry.get("data") or {}).get("next_6_hours") or {}
            sym = str((n1.get("summary") or n6.get("summary") or {}).get("symbol_code") or "").lower()
            p1 = float((n1.get("details") or {}).get("precipitation_amount") or 0.0)
            if p1 == 0.0 and (n6.get("details") or {}).get("precipitation_amount"):
                p1 = round(float(n6["details"]["precipitation_amount"]) / 6.0, 2)
            t_c = float(det.get("air_temperature") or 27.0)
            rh = float(det.get("relative_humidity") or 75.0)
            ws_kmh = float(det.get("wind_speed") or 3.0) * 3.6
            cld = float(det.get("cloud_area_fraction") or 40.0)
            is_ts = "thunder" in sym
            wcode = 95 if is_ts else (82 if p1 >= 8.0 else (80 if p1 >= 2.0 else (61 if p1 >= 0.4 else 2)))
            dew_c = round(t_c - (100.0 - rh) / 5.0, 1)
            cape_est = 1500.0 if is_ts else (900.0 if p1 >= 5.0 else (500.0 if (p1 >= 1.5 and dew_c >= 23.0) else 250.0))
            li_est = -4.0 if is_ts else (-2.5 if p1 >= 5.0 else -1.0)
            pop_est = 85.0 if (is_ts or p1 >= 3.0) else (55.0 if p1 >= 0.5 else 20.0)
            times.append(dt_sl.strftime("%Y-%m-%dT%H:00"))
            wcodes.append(wcode)
            pops.append(pop_est)
            capes.append(cape_est)
            cins.append(15.0 if (is_ts or p1 >= 1.5) else 45.0)
            lis.append(li_est)
            precs.append(round(p1, 2))
            showers.append(round(p1 * (0.85 if is_ts or p1 >= 2.0 else 0.4), 2))
            mid_c.append(round(cld * 0.85, 1))
            high_c.append(round(cld * 0.75, 1))
            gusts.append(round(ws_kmh * (1.75 if is_ts else 1.45), 1))
            dews.append(dew_c)
            fzls.append(4850.0)
        cur = {
            "time": times[0] if times else datetime.now(slst_tz).strftime("%Y-%m-%dT%H:00"),
            "weather_code": wcodes[0] if wcodes else 0,
            "precipitation": precs[0] if precs else 0.0,
            "showers": showers[0] if showers else 0.0,
            "cape": capes[0] if capes else 250.0,
            "wind_gusts_10m": gusts[0] if gusts else 15.0,
            "dew_point_2m": dews[0] if dews else 22.0,
        }
        return {
            "current": cur,
            "hourly": {
                "time": times,
                "weather_code": wcodes,
                "precipitation_probability": pops,
                "cape": capes,
                "convective_inhibition": cins,
                "lifted_index": lis,
                "precipitation": precs,
                "showers": showers,
                "cloud_cover_mid": mid_c,
                "cloud_cover_high": high_c,
                "wind_gusts_10m": gusts,
                "dew_point_2m": dews,
                "freezing_level_height": fzls,
            },
        }

    with ThreadPoolExecutor(max_workers=5) as ex:
        return list(ex.map(_one, SRI_LANKA_DISTRICTS))


def ingest_lightning_and_flash_flood() -> dict[str, Any]:
    """Physics-gated Lightning/Thunderstorm (CAPE + CIN + LI + convective showers + WMO 95/96/99)
    and Urban Flash Flood (Urban SCS-CN antecedent soil-moisture runoff + 1h/3h peak intensity + urban density)."""
    now = datetime.now(timezone.utc)
    db = SessionLocal()
    job = ProcessingJob(
        job_name="ingest_lightning_and_flash_flood",
        dataset_slug="lightning_urban_flash_flood",
        status="running",
        started_at=now,
    )
    db.add(job)
    db.commit()

    try:
        lats = ",".join(str(d["lat"]) for d in SRI_LANKA_DISTRICTS)
        lons = ",".join(str(d["lon"]) for d in SRI_LANKA_DISTRICTS)
        try:
            payload = _open_meteo_get_with_retry(
                OPEN_METEO_FORECAST_URL,
                params={
                    "latitude": lats,
                    "longitude": lons,
                    "current": "weather_code,precipitation,showers,cape,wind_gusts_10m,dew_point_2m",
                    "hourly": (
                        "weather_code,precipitation_probability,cape,convective_inhibition,lifted_index,"
                        "precipitation,showers,cloud_cover_mid,cloud_cover_high,wind_gusts_10m,dew_point_2m,freezing_level_height"
                    ),
                    "forecast_days": 2,
                    "timezone": "Asia/Colombo",
                },
                timeout=25.0,
                retries=3,
            )
            items_raw = payload if isinstance(payload, list) else [payload]
        except Exception as om_exc:
            logger.warning("Open-Meteo convective feed unavailable (%s); using MET Norway failover + live ground/SIGMET truth", om_exc)
            items_raw = _fetch_metno_convective_fallback()

        # Pull antecedent soil moisture, trailing 24h/72h/7d rain (multi-day saturation) & live river gauges (canal backwater lock)
        soil_map: dict[str, float] = {}
        rain24_obs_map: dict[str, float] = {}
        rain72_obs_map: dict[str, float] = {}
        rain7d_obs_map: dict[str, float] = {}
        live_gauges: list[dict[str, Any]] = []
        navy_rain_by_dist: dict[str, float] = {}
        navy_rising_by_dist: dict[str, float] = {}
        navy_gates_by_dist: dict[str, int] = {}
        navy_incidents_by_dist: dict[str, int] = {}
        navy_incident_pts: list[tuple[float, float]] = []
        active_ground_gauges: list[dict[str, Any]] = []
        ground_rain_by_dist: dict[str, dict[str, float]] = {}
        coastal_tide_sectors: list[dict[str, Any]] = []
        try:
            for sr in query_dicts("SELECT district, sm_rootzone_m3m3 FROM soil_moisture"):
                if sr.get("sm_rootzone_m3m3") is not None:
                    soil_map[str(sr["district"])] = float(sr["sm_rootzone_m3m3"])
            for rr in query_dicts("SELECT district, rain_24h_mm, rain_72h_mm, rain_7d_mm FROM rainfall_accumulations"):
                dn_r = str(rr["district"])
                if rr.get("rain_24h_mm") is not None:
                    rain24_obs_map[dn_r] = float(rr["rain_24h_mm"])
                if rr.get("rain_72h_mm") is not None:
                    rain72_obs_map[dn_r] = float(rr["rain_72h_mm"])
                if rr.get("rain_7d_mm") is not None:
                    rain7d_obs_map[dn_r] = float(rr["rain_7d_mm"])
            live_gauges = [
                g for g in query_dicts("SELECT gauge, basin, district, lat, lon, pct_of_minor_flood, current_stage FROM river_gauges_live")
                if g.get("lat") is not None and g.get("lon") is not None
            ]
        except Exception:
            pass
        # Load unified ~380-400 active Sri Lanka ground rain gauges (NBRO 251 + Met Dept 114 ARG + 24 Synoptic + Navy/Irrig)
        try:
            active_ground_gauges = query_dicts(
                """
                SELECT station_name, source, district, lat, lon,
                       rain_15m_mm, rain_1h_mm, rain_3h_mm, rain_24h_mm, rain_72h_mm
                FROM ground_rain_gauges_live
                WHERE is_active = TRUE AND lat IS NOT NULL AND lon IS NOT NULL
                """
            )
            by_d_tmp: dict[str, dict[str, list[float]]] = {}
            for gg in active_ground_gauges:
                dk = str(gg.get("district") or "")
                if not dk:
                    continue
                b = by_d_tmp.setdefault(dk, {"r24": [], "r1": [], "r3": []})
                if gg.get("rain_24h_mm") is not None:
                    b["r24"].append(float(gg["rain_24h_mm"]))
                if gg.get("rain_1h_mm") is not None:
                    b["r1"].append(float(gg["rain_1h_mm"]))
                if gg.get("rain_3h_mm") is not None:
                    b["r3"].append(float(gg["rain_3h_mm"]))
            for dk, b in by_d_tmp.items():
                r1_vals = sorted(b["r1"])
                r3_vals = sorted(b["r3"])
                # Use p90 / 2nd-highest for district-wide 1h/3h intensity so one isolated foothill shower
                # doesn't escalate an entire dry district (localized GNs near that gauge still get point IDW!).
                r1_p90 = float(np.percentile(r1_vals, 90)) if len(r1_vals) >= 3 else (float(r1_vals[-1]) if r1_vals else 0.0)
                r3_p90 = float(np.percentile(r3_vals, 90)) if len(r3_vals) >= 3 else (float(r3_vals[-1]) if r3_vals else 0.0)
                ground_rain_by_dist[dk] = {
                    "count": float(max(len(b["r24"]), len(b["r1"]), 1)),
                    "r24_p90": float(np.percentile(b["r24"], 90)) if b["r24"] else 0.0,
                    "r24_max": float(max(b["r24"])) if b["r24"] else 0.0,
                    "r1_p90": r1_p90,
                    "r1_max": float(max(b["r1"])) if b["r1"] else 0.0,
                    "r3_p90": r3_p90,
                    "r3_max": float(max(b["r3"])) if b["r3"] else 0.0,
                }
        except Exception:
            pass
        # Load live coastal sea-level / high-tide / storm-surge sectors for coastal gravity-drain outfall locking
        try:
            coastal_tide_sectors = [
                cw for cw in query_dicts("SELECT sector, district, lat, lon, sea_level_now_m, sea_level_24h_peak_m, storm_surge_est_cm FROM coastal_waves_live")
                if cw.get("lat") is not None and cw.get("lon") is not None
            ]
        except Exception:
            pass
        # Optional live Sri Lanka Navy FloodMS coupling (rain gauges, rising rivers, fresh open spill gates & incidents)
        try:
            for nr in query_dicts("SELECT district, station_rain_mm, delta_24h_m, hydrograph_trend FROM navy_river_trends_live"):
                d_k = str(nr.get("district") or "")
                if not d_k:
                    continue
                if nr.get("station_rain_mm") is not None:
                    navy_rain_by_dist[d_k] = max(navy_rain_by_dist.get(d_k, 0.0), float(nr["station_rain_mm"]))
                if nr.get("delta_24h_m") is not None and float(nr["delta_24h_m"]) > 0:
                    navy_rising_by_dist[d_k] = max(navy_rising_by_dist.get(d_k, 0.0), float(nr["delta_24h_m"]))
        except Exception:
            pass
        try:
            for ng in query_dicts("SELECT district, open_gates, observed_at FROM navy_reservoirs_live WHERE open_gates > 0"):
                d_k = str(ng.get("district") or "")
                obs_s = str(ng.get("observed_at") or "")
                if not d_k or not obs_s:
                    continue
                try:
                    obs_dt = datetime.fromisoformat(obs_s.replace("Z", "+00:00"))
                    if obs_dt.tzinfo is None:
                        obs_dt = obs_dt.replace(tzinfo=timezone.utc)
                    if (now - obs_dt).total_seconds() > 36 * 3600:
                        continue
                except Exception:
                    continue
                navy_gates_by_dist[d_k] = navy_gates_by_dist.get(d_k, 0) + int(ng.get("open_gates") or 0)
        except Exception:
            pass
        try:
            for ni in query_dicts("SELECT district, lat, lon FROM navy_flood_incidents_live"):
                d_k = str(ni.get("district") or "")
                if d_k:
                    navy_incidents_by_dist[d_k] = navy_incidents_by_dist.get(d_k, 0) + 1
                if ni.get("lat") is not None and ni.get("lon") is not None:
                    navy_incident_pts.append((float(ni["lat"]), float(ni["lon"])))
        except Exception:
            pass

        # Compute flat urban lowland GN count & district urban population density from 14,043 GN master
        urban_flat_gns: dict[str, int] = {}
        pop_density: dict[str, float] = {}
        gn_parquet = settings.analytics_dir / "sri_lanka_gn_master.parquet"
        if gn_parquet.exists():
            df_gn = pd.read_parquet(gn_parquet, columns=["district", "slope_deg", "elev_m", "population", "area_km2"])
            flat = df_gn[(df_gn["slope_deg"] <= 3.0) & (df_gn["elev_m"] <= 50.0)]
            urban_flat_gns = flat.groupby("district").size().to_dict()
            grp = df_gn.groupby("district").agg(pop=("population", "sum"), area=("area_km2", "sum"))
            for dist_name, row in grp.iterrows():
                pop_density[str(dist_name)] = round(float(row["pop"] or 0.0) / max(1.0, float(row["area"] or 1.0)), 1)

        lightning_rows: list[dict[str, Any]] = []
        flash_rows: list[dict[str, Any]] = []

        # Live Official Colombo FIR (VCCF) SIGMETs + Katunayake/Ratmalana/Mattala METAR & TAF ground truth
        av_wx = _fetch_sri_lanka_sigmets_and_metars(now)
        ts_sigmets = [s for s in av_wx.get("active_sigmets", []) if s.get("is_thunderstorm")]
        metar_ts_by_dist: dict[str, str] = {}
        metar_cb_by_dist: dict[str, str] = {}
        metar_heavy_rain_pts: list[tuple[float, float]] = []
        for m_rec in av_wx.get("metars", []):
            if m_rec.get("heavy_rain_observed") and m_rec.get("lat") is not None and m_rec.get("lon") is not None:
                metar_heavy_rain_pts.append((float(m_rec["lat"]), float(m_rec["lon"])))
            for md in m_rec.get("districts", []):
                if m_rec.get("ts_observed"):
                    metar_ts_by_dist[md] = f"{m_rec['icao']} ({m_rec['station_name']})"
                elif m_rec.get("cb_or_vcts_observed"):
                    metar_cb_by_dist[md] = f"{m_rec['icao']} ({m_rec['station_name']})"

        # Live Real-Time Sri Lanka Dept. of Meteorology Lightning Strike Detector (last 60 min)
        live_lt_data = _load_meteo_live_lightning_strikes()
        live_strikes_60m = [
            s for s in (live_lt_data.get("strikes") or [])
            if s.get("lat") is not None and s.get("lon") is not None
        ]

        def _count_nearby_strikes(lat_v: float, lon_v: float) -> tuple[int, int]:
            """Return (cg_count_within_20km, ic_count_within_15km) from live Met Dept lightning detector."""
            cg_n = 0
            ic_n = 0
            for st_s in live_strikes_60m:
                d_deg = math.hypot(float(st_s["lat"]) - lat_v, float(st_s["lon"]) - lon_v)
                if st_s.get("strike_type") == "CG" and d_deg <= 0.18:
                    cg_n += 1
                elif d_deg <= 0.135:
                    ic_n += 1
            return cg_n, ic_n

        def _find_covering_sigmet(lon_v: float, lat_v: float) -> dict[str, Any] | None:
            for sig in ts_sigmets:
                rings = sig.get("rings") or []
                if not rings and "VCCF" in str(sig.get("fir_id", "")):
                    return sig
                for ring in rings:
                    if _point_in_polygon(lon_v, lat_v, ring):
                        return sig
            return None

        slst_tz = timezone(timedelta(hours=5, minutes=30))
        now_slst = now.astimezone(slst_tz)
        now_hr_prefix = now_slst.strftime("%Y-%m-%dT%H:")
        today_date_str = now_slst.strftime("%Y-%m-%d")

        # Supplemental 50-point urban/foothill hourly rain forecast grid (merged with 25 districts = 75-pt grid)
        urban_extra_pts = _fetch_urban_rain_grid_extra(now_hr_prefix)

        for d, rec in zip(SRI_LANKA_DISTRICTS, items_raw):
            dn = d["name"]
            cur = rec.get("current", {})
            hr = rec.get("hourly", {})
            obs_time = str(cur.get("time") or now.isoformat())
            wcode_now = int(cur.get("weather_code") or 0)
            cape_now = float(cur.get("cape") or 0.0)
            cur_showers = float(cur.get("showers") or 0.0)
            cur_precip = float(cur.get("precipitation") or 0.0)
            cur_gust = float(cur.get("wind_gusts_10m") or 0.0)
            cur_dew = float(cur.get("dew_point_2m") or 22.0)

            hr_times = list(hr.get("time") or [])
            start_idx = 0
            for idx_t, t_str in enumerate(hr_times):
                if str(t_str).startswith(now_hr_prefix):
                    start_idx = idx_t
                    break
            end_idx = min(len(hr_times), start_idx + 24) if hr_times else 24

            def _slice_f(arr: list[Any] | None, default: float = 0.0) -> list[float]:
                raw_a = list(arr or [])[start_idx:end_idx]
                return [float(v) if v is not None else default for v in raw_a]

            times_24 = [str(t) for t in hr_times[start_idx:end_idx]]
            wcodes_24 = [int(v) if v is not None else 0 for v in list(hr.get("weather_code") or [])[start_idx:end_idx]]
            pops_24 = _slice_f(hr.get("precipitation_probability"), 30.0)
            capes_24 = _slice_f(hr.get("cape"), cape_now)
            cins_24 = _slice_f(hr.get("convective_inhibition"), 0.0)
            lis_24 = _slice_f(hr.get("lifted_index"), 0.0)
            precs = _slice_f(hr.get("precipitation"), 0.0)
            showers_24 = _slice_f(hr.get("showers"), 0.0)
            mid_24 = _slice_f(hr.get("cloud_cover_mid"), 0.0)
            high_24 = _slice_f(hr.get("cloud_cover_high"), 0.0)
            gusts_24 = _slice_f(hr.get("wind_gusts_10m"), cur_gust)
            dewpts_24 = _slice_f(hr.get("dew_point_2m"), cur_dew)
            fzl_24 = _slice_f(hr.get("freezing_level_height"), 4900.0)

            n_hrs = len(times_24)
            hourly_evals: list[dict[str, Any]] = []
            for h_i in range(n_hrs):
                wc_h = wcode_now if (h_i == 0 and wcode_now in (95, 96, 99)) else (wcodes_24[h_i] if h_i < len(wcodes_24) else 0)
                sh_h = max(cur_showers, showers_24[h_i]) if h_i == 0 else showers_24[h_i]
                pr_h = max(cur_precip, precs[h_i]) if h_i == 0 else precs[h_i]
                gu_h = max(cur_gust, gusts_24[h_i]) if h_i == 0 else gusts_24[h_i]
                ca_h = max(cape_now, capes_24[h_i]) if h_i == 0 else capes_24[h_i]
                ci_h = abs(cins_24[h_i])
                li_h = lis_24[h_i]
                dc_h = 0.5 * (mid_24[h_i] + high_24[h_i])
                dw_h = dewpts_24[h_i]
                pp_h = 95.0 if wc_h in (95, 96, 99) else pops_24[h_i]
                sc_h, lv_h, cg_h, h_mod, h_str = _score_hourly_cg_lightning(
                    ca_h, ci_h, li_h, sh_h, pr_h, dc_h, gu_h, dw_h, wc_h, pp_h
                )
                hourly_evals.append(
                    {
                        "idx": h_i,
                        "time": times_24[h_i],
                        "score": sc_h,
                        "level": lv_h,
                        "cg_flashes": cg_h,
                        "has_mod": h_mod,
                        "has_strong": h_str,
                        "cape": round(ca_h, 0),
                        "cin": round(ci_h, 1),
                        "li": round(li_h, 1),
                        "showers": round(max(sh_h, pr_h * 0.7), 1),
                        "gust": round(gu_h, 1),
                        "dew": round(dw_h, 1),
                        "deep_cld": round(dc_h, 0),
                        "pop": round(pp_h, 0),
                        "wcode": wc_h,
                    }
                )

            if not hourly_evals:
                sc0, lv0, cg0, hm0, hs0 = _score_hourly_cg_lightning(cape_now, 0.0, 0.0, cur_showers, cur_precip, 50.0, cur_gust, cur_dew, wcode_now, 50.0)
                hourly_evals.append(
                    {
                        "idx": 0, "time": now_slst.strftime("%Y-%m-%dT%H:00"), "score": sc0, "level": lv0,
                        "cg_flashes": cg0, "has_mod": hm0, "has_strong": hs0, "cape": round(cape_now, 0),
                        "cin": 0.0, "li": 0.0, "showers": round(cur_showers, 1), "gust": round(cur_gust, 1),
                        "dew": round(cur_dew, 1), "deep_cld": 50.0, "pop": 50.0, "wcode": wcode_now,
                    }
                )

            # Pick the TRUE COINCIDENT peak storm hour (next 24h) + immediate Next-3-Hour status
            peak_ev = max(hourly_evals, key=lambda x: (x["score"], x["showers"], x["cape"]))
            next3_ev = max(hourly_evals[:3], key=lambda x: (x["score"], x["showers"]))
            now_3h_score = int(next3_ev["score"])
            now_3h_level = str(next3_ev["level"])
            l_score = int(peak_ev["score"])
            l_level = str(peak_ev["level"])
            storm_now = (wcode_now in (95, 96, 99)) or (hourly_evals[0]["wcode"] in (95, 96, 99))
            storm_hours = [ev for ev in hourly_evals if ev["score"] >= 40]
            storm_hours_count = len(storm_hours)

            # Compute contiguous SLST peak timing window containing peak_ev
            if l_score >= 40:
                p_i = int(peak_ev["idx"])
                w_start = p_i
                while w_start > 0 and hourly_evals[w_start - 1]["score"] >= 38:
                    w_start -= 1
                w_end = p_i
                while w_end + 1 < len(hourly_evals) and hourly_evals[w_end + 1]["score"] >= 38:
                    w_end += 1
                end_dt_str = hourly_evals[min(w_end + 1, len(hourly_evals) - 1)]["time"]
                if w_start <= 1:
                    peak_window_slst = f"Active Now – {_fmt_hour_12h(end_dt_str, today_date_str)}"
                else:
                    peak_window_slst = f"{_fmt_hour_12h(hourly_evals[w_start]['time'], today_date_str)} – {_fmt_hour_12h(end_dt_str, today_date_str)}"
            else:
                peak_window_slst = "Clear (Next 24h)"

            imminent = now_3h_level in ("Extreme", "High") or storm_now
            if storm_now or now_3h_level in ("Extreme", "High"):
                timing_status = "Active / Imminent (<3h)"
            elif now_3h_level == "Moderate":
                timing_status = "Building (<3h)"
            elif l_level in ("Extreme", "High"):
                timing_status = "Peak Later Today"
            elif l_level == "Moderate":
                timing_status = "Isolated Watch"
            else:
                timing_status = "Safe / Clear"

            cape_peak_24h = peak_ev["cape"]
            cin_at_peak = peak_ev["cin"]
            min_li = peak_ev["li"]
            conv_peak = peak_ev["showers"]
            gust_peak = peak_ev["gust"]
            dew_pt = peak_ev["dew"]
            deep_cloud_pct = peak_ev["deep_cld"]
            pop_at_peak = peak_ev["pop"]
            est_cg_flashes = peak_ev["cg_flashes"]
            fzl_m = round(float(np.median(fzl_24)), 0) if fzl_24 else 4900.0
            rain_1h_peak = round(max([cur_precip] + precs), 1) if precs else round(cur_precip, 1)

            practical_advice = _practical_lightning_advice(l_level, peak_window_slst, gust_peak, conv_peak, imminent)
            sigmet_active = False
            sigmet_summary = ""
            metar_override = ""

            # Ground-Truth Override #1: Official Colombo FIR (VCCF) Thunderstorm SIGMET covering this district
            cg_near, ic_near = _count_nearby_strikes(float(d["lat"]), float(d["lon"]))
            live_strikes_near = cg_near + ic_near
            cov_sig = _find_covering_sigmet(float(d["lon"]), float(d["lat"]))
            if cov_sig is not None:
                sigmet_active = True
                sigmet_summary = str(cov_sig.get("summary") or "VCCF TS SIGMET")
                storm_now = True
                now_3h_score = max(now_3h_score, 92)
                now_3h_level = "Extreme"
                l_score = max(l_score, 92)
                l_level = "Extreme"
                until_s = cov_sig.get("valid_to_slst") or "expiry"
                peak_window_slst = f"SIGMET Active (until {until_s})"
                timing_status = "Official VCCF SIGMET Active"
                practical_advice = (
                    f"OFFICIAL COLOMBO FIR SIGMET ({sigmet_summary}) — active severe thunderstorm cell; "
                    f"move inside a solid building NOW, unplug electronics, avoid trees & open water."
                )
            # Ground-Truth Override #2: Real-Time Met Dept Ground Lightning Strike Detector (<60m within 20km)
            elif cg_near > 0 or ic_near >= 2:
                storm_now = True
                base_sc = 88 if cg_near > 0 else 74
                now_3h_score = max(now_3h_score, base_sc)
                now_3h_level = "Extreme" if now_3h_score >= 85 else "High"
                l_score = max(l_score, base_sc)
                l_level = "Extreme" if l_score >= 85 else "High"
                peak_window_slst = f"LIVE STRIKES ({live_strikes_near} in 60m)"
                timing_status = "LIVE STRIKES DETECTED (<60m)"
                practical_advice = (
                    f"LIVE LIGHTNING DETECTED ({cg_near} CG / {ic_near} IC strikes within 20 km in past 60 min) — "
                    f"move inside a solid building NOW and unplug electronics."
                )
            # Ground-Truth Override #3: Live Sri Lanka Airport METAR observing active TS/TSRA/SQ or CB/VCTS
            elif dn in metar_ts_by_dist:
                metar_override = f"Observed TS at {metar_ts_by_dist[dn]}"
                storm_now = True
                now_3h_score = max(now_3h_score, 84)
                now_3h_level = "Extreme" if now_3h_score >= 85 else "High"
                l_score = max(l_score, 84)
                l_level = "Extreme" if l_score >= 85 else "High"
                peak_window_slst = f"Active Now ({metar_ts_by_dist[dn]} METAR)"
                timing_status = "Observed Now (Airport METAR)"
                practical_advice = (
                    f"Live thunderstorm observed at {metar_ts_by_dist[dn]} — seek solid indoor shelter NOW "
                    f"and avoid open areas until storm passes."
                )
            elif dn in metar_cb_by_dist:
                metar_override = f"Storm clouds (CB/VCTS) at {metar_cb_by_dist[dn]}"
                if now_3h_score < 45:
                    now_3h_score = 45
                    now_3h_level = "Moderate"
                if l_score < 45:
                    l_score = 45
                    l_level = "Moderate"
                    peak_window_slst = f"Nearby Storm Clouds ({metar_cb_by_dist[dn]})"
                    timing_status = "Building (<3h)"

            if sigmet_active:
                storm_type = f"Official VCCF SIGMET ({sigmet_summary})"
                trigger_txt = f"OFFICIAL SIGMET: {sigmet_summary} • {peak_window_slst}"
            elif metar_override and storm_now:
                storm_type = f"Observed Airport Thunderstorm ({metar_ts_by_dist[dn]})"
                trigger_txt = f"{metar_override} • Gusts {gust_peak:.0f} km/h"
            elif l_level == "Extreme":
                storm_type = "Severe Thunderstorm & Active Lightning"
                trigger_txt = f"{peak_window_slst} • Rain {conv_peak:.0f}mm/h • Gusts {gust_peak:.0f} km/h"
            elif l_level == "High":
                storm_type = "High Lightning & Squall Risk" if gust_peak >= 40.0 else "High Afternoon Lightning Risk"
                trigger_txt = f"{peak_window_slst} • Rain {conv_peak:.0f}mm/h • Gusts {gust_peak:.0f} km/h"
            elif l_level == "Moderate":
                storm_type = "Isolated Thundershowers"
                trigger_txt = f"{peak_window_slst} • {int(pop_at_peak)}% rain chance • {conv_peak:.1f}mm/h"
            else:
                storm_type = "Safe / No Storm Core"
                trigger_txt = "Clear / no deep thunderstorm core expected in next 24h"

            lightning_rows.append(
                {
                    "district_code": d["code"],
                    "district": dn,
                    "province": d["province"],
                    "lat": float(d["lat"]),
                    "lon": float(d["lon"]),
                    "cape_now_jkg": round(cape_now, 0),
                    "cape_24h_peak_jkg": cape_peak_24h,
                    "cin_jkg": cin_at_peak,
                    "min_lifted_index": min_li,
                    "convective_rain_peak_mm": conv_peak,
                    "dew_point_c": dew_pt,
                    "wind_gusts_kmh": gust_peak,
                    "deep_cloud_pct": deep_cloud_pct,
                    "precip_prob_pct": pop_at_peak,
                    "freezing_level_m": fzl_m,
                    "est_cg_flashes_km2_hr": est_cg_flashes,
                    "cg_strike_probability_pct": l_score,
                    "now_3h_score": now_3h_score,
                    "now_3h_risk_level": now_3h_level,
                    "peak_window_slst": peak_window_slst,
                    "storm_timing_status": timing_status,
                    "storm_hours_count": storm_hours_count,
                    "practical_advice": practical_advice,
                    "sigmet_active": sigmet_active,
                    "sigmet_summary": sigmet_summary,
                    "metar_ground_truth": metar_override,
                    "live_strikes_60m_nearby": live_strikes_near,
                    "storm_hazard_type": storm_type,
                    "weather_code": peak_ev["wcode"],
                    "thunderstorm_active_now": storm_now,
                    "trigger_summary": trigger_txt,
                    "lightning_risk_score": l_score,
                    "risk_level": l_level,
                    "last_detected_at": obs_time,
                    "updated_at": now.isoformat(),
                }
            )

            # Accurate Urban Flash Flood / Drainage Overflow Detection:
            # Urban SCS-CN Runoff modulated by live ground rain gauges (NBRO + Met Dept + Navy) + soil moisture + 1h/3h peak intensity
            best_3h_i = 0
            rain_3h_peak = rain_1h_peak
            if precs:
                rain_3h_peak = 0.0
                for idx3 in range(max(1, len(precs) - 2)):
                    s3 = sum(precs[idx3 : idx3 + 3])
                    if s3 > rain_3h_peak:
                        rain_3h_peak = s3
                        best_3h_i = idx3
                rain_3h_peak = round(rain_3h_peak, 1)
            flash_peak_window = _format_3h_window_slst(times_24, best_3h_i) if rain_3h_peak >= 4.0 else "Dry / Light"
            rain_now_3h = round(sum(precs[:3]), 1) if precs else rain_1h_peak
            rain_24h_sum = round(sum(precs), 1)
            navy_rain_mm = round(navy_rain_by_dist.get(dn, 0.0), 1)
            navy_rise_m = round(navy_rising_by_dist.get(dn, 0.0), 2)
            navy_gates = int(navy_gates_by_dist.get(dn, 0))
            navy_incidents = int(navy_incidents_by_dist.get(dn, 0))

            # Calibrate district summary with spatially representative p90 ground rainfall (not a single isolated foothill outlier!)
            # Individual GNs near a localized cloudburst gauge still receive exact point-level IDW below.
            gr_d = ground_rain_by_dist.get(dn, {})
            ground_r24_p90 = round(float(gr_d.get("r24_p90") or 0.0), 1)
            ground_r24_max = round(float(gr_d.get("r24_max") or 0.0), 1)
            ground_r1_p90 = round(float(gr_d.get("r1_p90") or 0.0), 1)
            ground_r1_max = round(float(gr_d.get("r1_max") or 0.0), 1)
            ground_r3_p90 = round(float(gr_d.get("r3_p90") or 0.0), 1)
            ground_cnt_d = int(gr_d.get("count") or 0)

            nwp_rain_1h_peak = round(rain_1h_peak, 1)
            nwp_rain_3h_peak = round(rain_3h_peak, 1)
            eff_rain_1h_peak = round(max(nwp_rain_1h_peak, ground_r1_p90), 1)
            eff_rain_3h_peak = round(max(nwp_rain_3h_peak, ground_r3_p90), 1)
            obs_r24 = max(rain24_obs_map.get(dn, 0.0), navy_rain_mm, ground_r24_p90)
            sm = soil_map.get(dn, 0.30)
            dens = pop_density.get(dn, 350.0)
            flat_gns = int(urban_flat_gns.get(dn, 20))

            # Urban Curve Number (80 rural/dry -> 95 dense impervious saturated city)
            imperv_boost = min(8.0, math.log1p(dens) * 0.9)
            sat_boost = max(0.0, (sm - 0.25) * 28.0) + min(4.0, obs_r24 * 0.06)
            cn_urban = max(78.0, min(95.0, 78.0 + imperv_boost + sat_boost))
            s_ret = (25400.0 / cn_urban) - 254.0
            ia = 0.15 * s_ret
            runoff_3h_mm = round(((eff_rain_3h_peak - ia) ** 2 / (eff_rain_3h_peak - ia + s_ret)), 1) if eff_rain_3h_peak > ia else 0.0

            # Canal backwater / rising river / fresh open spill gate coupling (bounded +0..14 pts)
            backwater_boost = 0.0
            if eff_rain_3h_peak >= 8.0 or obs_r24 >= 25.0:
                if navy_rise_m >= 0.15:
                    backwater_boost += min(8.0, navy_rise_m * 10.0)
                if navy_gates > 0:
                    backwater_boost += min(6.0, navy_gates * 1.5)

            # Drainage bottleneck score (0-100) calibrated to physical Sri Lanka urban drainage thresholds
            f_score = int(
                min(
                    100,
                    round(
                        eff_rain_1h_peak * 1.35
                        + runoff_3h_mm * 1.15
                        + (min(12.0, obs_r24 * 0.12) if eff_rain_3h_peak >= 10.0 or ground_r24_p90 >= 40.0 else 0.0)
                        + backwater_boost
                    ),
                )
            )
            # Verified active Navy crowdsourced flood incidents elevate risk floor to at least High
            if navy_incidents > 0:
                f_score = max(f_score, 70)

            if (
                eff_rain_1h_peak >= 45.0
                or eff_rain_3h_peak >= 75.0
                or runoff_3h_mm >= 50.0
                or (f_score >= 85 and (eff_rain_1h_peak >= 30.0 or eff_rain_3h_peak >= 50.0))
            ):
                f_level = "Extreme"
            elif (
                eff_rain_1h_peak >= 25.0
                or eff_rain_3h_peak >= 45.0
                or runoff_3h_mm >= 30.0
                or (f_score >= 65 and (eff_rain_1h_peak >= 18.0 or eff_rain_3h_peak >= 30.0))
            ):
                f_level = "High"
            elif eff_rain_1h_peak >= 12.0 or eff_rain_3h_peak >= 22.0 or runoff_3h_mm >= 12.0 or f_score >= 35:
                f_level = "Moderate"
            else:
                f_level = "Low"

            flash_rows.append(
                {
                    "district_code": d["code"],
                    "district": dn,
                    "province": d["province"],
                    "lat": float(d["lat"]),
                    "lon": float(d["lon"]),
                    "rain_1h_peak_mm": eff_rain_1h_peak,
                    "rain_3h_peak_mm": eff_rain_3h_peak,
                    "nwp_rain_1h_peak_mm": nwp_rain_1h_peak,
                    "nwp_rain_3h_peak_mm": nwp_rain_3h_peak,
                    "rain_now_3h_mm": rain_now_3h,
                    "peak_window_slst": flash_peak_window,
                    "urban_runoff_3h_mm": runoff_3h_mm,
                    "antecedent_rain_24h_mm": round(obs_r24, 1),
                    "ground_rain_24h_p90_mm": ground_r24_p90,
                    "ground_rain_24h_max_mm": ground_r24_max,
                    "ground_rain_1h_max_mm": ground_r1_max,
                    "active_ground_gauges": ground_cnt_d,
                    "navy_gauge_rain_mm": navy_rain_mm,
                    "navy_river_rise_24h_m": navy_rise_m,
                    "navy_open_gates": navy_gates,
                    "navy_active_incidents": navy_incidents,
                    "soil_moisture_m3m3": round(sm, 3),
                    "rain_24h_mm": rain_24h_sum,
                    "lowland_drainage_gns": flat_gns,
                    "urban_pop_density_km2": dens,
                    "drainage_risk_score": f_score,
                    "risk_level": f_level,
                    "last_detected_at": obs_time,
                    "updated_at": now.isoformat(),
                }
            )

        lightning_rows.sort(key=lambda x: x["lightning_risk_score"], reverse=True)
        flash_rows.sort(key=lambda x: x["drainage_risk_score"], reverse=True)

        _save_duckdb_table("lightning_risk_live", "lightning_risk_live.parquet", lightning_rows, list(lightning_rows[0].keys()))
        _save_duckdb_table("urban_flash_flood_live", "urban_flash_flood_live.parquet", flash_rows, list(flash_rows[0].keys()))

        # Extend Lightning & Severe Thunderstorms to all ~339 official Sri Lanka DS Divisions
        # (4-nearest IDW of 9-13 km ECMWF/GFS CAPE, CIN, LI & convective showers + orographic uplift)
        ds_lightning_count = 0
        ds_lightning_high = 0
        if gn_parquet.exists() and lightning_rows:
            df_gn_lt = pd.read_parquet(
                gn_parquet,
                columns=["ds_division", "district", "province", "lat", "lon", "elev_m", "slope_deg"],
            )
            ds_grp = (
                df_gn_lt.groupby(["district", "ds_division", "province"], as_index=False)
                .agg(
                    lat=("lat", "mean"),
                    lon=("lon", "mean"),
                    mean_elev_m=("elev_m", "mean"),
                    max_slope_deg=("slope_deg", "max"),
                    gn_count=("lat", "count"),
                )
            )
            l_pts = np.asarray([[r["lat"], r["lon"]] for r in lightning_rows], dtype=float)
            l_cape = np.asarray([r["cape_24h_peak_jkg"] for r in lightning_rows], dtype=float)
            l_cin = np.asarray([r["cin_jkg"] for r in lightning_rows], dtype=float)
            l_li = np.asarray([r["min_lifted_index"] for r in lightning_rows], dtype=float)
            l_shw = np.asarray([r["convective_rain_peak_mm"] for r in lightning_rows], dtype=float)
            l_dew = np.asarray([r["dew_point_c"] for r in lightning_rows], dtype=float)
            l_gust = np.asarray([r["wind_gusts_kmh"] for r in lightning_rows], dtype=float)
            l_cld = np.asarray([r["deep_cloud_pct"] for r in lightning_rows], dtype=float)
            l_pop = np.asarray([r["precip_prob_pct"] for r in lightning_rows], dtype=float)
            l_now3 = np.asarray([r["now_3h_score"] for r in lightning_rows], dtype=float)
            l_by_dist = {r["district"]: r for r in lightning_rows}
            l_obs = lightning_rows[0]["last_detected_at"]

            ltree = cKDTree(l_pts)
            ds_xy = ds_grp[["lat", "lon"]].to_numpy(dtype=float)
            ldists, lidxs = ltree.query(ds_xy, k=4)
            lw = 1.0 / (ldists + 0.02) ** 1.5
            lw = lw / lw.sum(axis=1, keepdims=True)

            cape_ds = (l_cape[lidxs] * lw).sum(axis=1)
            cin_ds = (l_cin[lidxs] * lw).sum(axis=1)
            li_ds = (l_li[lidxs] * lw).sum(axis=1)
            shw_ds = (l_shw[lidxs] * lw).sum(axis=1)
            dew_ds = (l_dew[lidxs] * lw).sum(axis=1)
            gust_ds = (l_gust[lidxs] * lw).sum(axis=1)
            cld_ds = (l_cld[lidxs] * lw).sum(axis=1)
            pop_ds = (l_pop[lidxs] * lw).sum(axis=1)
            now3_ds = (l_now3[lidxs] * lw).sum(axis=1)

            ds_lt_rows: list[dict[str, Any]] = []
            for i, row in enumerate(ds_grp.itertuples(index=False)):
                dn = str(row.district)
                d_ref = l_by_dist.get(dn) or lightning_rows[int(lidxs[i][0])]
                elev = float(row.mean_elev_m) if pd.notna(row.mean_elev_m) else 50.0
                mslp_deg = float(row.max_slope_deg) if pd.notna(row.max_slope_deg) else 3.0
                c_val = round(float(cape_ds[i]), 0)
                cin_val = round(float(cin_ds[i]), 1)
                li_val = round(float(li_ds[i]), 1)
                shw_val = round(float(shw_ds[i]), 1)
                dew_val = round(float(dew_ds[i]) - max(0.0, (elev - 100.0) / 100.0) * 0.25, 1)
                gust_val = round(float(gust_ds[i]), 1)
                cld_val = round(float(cld_ds[i]), 0)
                pop_val = round(float(pop_ds[i]), 0)
                storm_flag = bool(d_ref.get("thunderstorm_active_now", False))
                wc_val = int(d_ref.get("weather_code", 0)) if storm_flag else 0

                oro_boost = 1.0 + 0.14 * max(0.0, min(1.0, (elev - 150.0) / 1000.0)) * max(0.35, min(1.0, mslp_deg / 18.0))
                sc, lvl, cg_flashes, has_mod, _ = _score_hourly_cg_lightning(
                    c_val, cin_val, li_val, shw_val, shw_val, cld_val, gust_val, dew_val, wc_val, pop_val, oro_boost=oro_boost
                )
                n3_sc = int(max(0, min(100, round(float(now3_ds[i]) * (oro_boost if now3_ds[i] >= 40 else 1.0)))))
                if storm_flag:
                    n3_sc = max(n3_sc, 80)
                n3_lvl = "Extreme" if n3_sc >= 85 else "High" if n3_sc >= 68 else "Moderate" if n3_sc >= 40 else "Low"

                peak_win = str(d_ref.get("peak_window_slst") or "Clear (Next 24h)") if sc >= 40 else "Clear (Next 24h)"
                imminent_ds = n3_lvl in ("Extreme", "High") or storm_flag
                if imminent_ds:
                    t_stat = "Active / Imminent (<3h)"
                elif n3_lvl == "Moderate":
                    t_stat = "Building (<3h)"
                elif lvl in ("Extreme", "High"):
                    t_stat = "Peak Later Today"
                elif lvl == "Moderate":
                    t_stat = "Isolated Watch"
                else:
                    t_stat = "Safe / Clear"

                advice_ds = _practical_lightning_advice(lvl, peak_win, gust_val, shw_val, imminent_ds)
                sig_ds = _find_covering_sigmet(float(row.lon), float(row.lat))
                cg_ds, ic_ds = _count_nearby_strikes(float(row.lat), float(row.lon))
                strikes_ds_near = cg_ds + ic_ds
                sig_ds_active = False
                sig_ds_sum = ""
                if sig_ds is not None:
                    sig_ds_active = True
                    sig_ds_sum = str(sig_ds.get("summary") or "VCCF TS SIGMET")
                    storm_flag = True
                    sc = max(sc, 92)
                    lvl = "Extreme"
                    n3_sc = max(n3_sc, 92)
                    n3_lvl = "Extreme"
                    peak_win = f"SIGMET Active (until {sig_ds.get('valid_to_slst') or 'expiry'})"
                    t_stat = "Official VCCF SIGMET Active"
                    advice_ds = f"OFFICIAL COLOMBO FIR SIGMET ({sig_ds_sum}) — move indoors NOW, unplug electronics & avoid open areas."
                elif cg_ds > 0 or ic_ds >= 2:
                    storm_flag = True
                    b_sc = 88 if cg_ds > 0 else 74
                    sc = max(sc, b_sc)
                    lvl = "Extreme" if sc >= 85 else "High"
                    n3_sc = max(n3_sc, b_sc)
                    n3_lvl = "Extreme" if n3_sc >= 85 else "High"
                    peak_win = f"LIVE STRIKES ({strikes_ds_near} in 60m)"
                    t_stat = "LIVE STRIKES DETECTED (<60m)"
                    advice_ds = f"LIVE LIGHTNING ({cg_ds} CG / {ic_ds} IC within 20 km in past 60m) — move indoors NOW & unplug electronics."
                elif dn in metar_ts_by_dist:
                    storm_flag = True
                    sc = max(sc, 84)
                    lvl = "Extreme" if sc >= 85 else "High"
                    n3_sc = max(n3_sc, 84)
                    n3_lvl = "Extreme" if n3_sc >= 85 else "High"
                    peak_win = f"Active Now ({metar_ts_by_dist[dn]} METAR)"
                    t_stat = "Observed Now (Airport METAR)"
                    advice_ds = f"Live thunderstorm observed at {metar_ts_by_dist[dn]} — shelter indoors NOW."

                if sig_ds_active:
                    trig = f"OFFICIAL SIGMET: {sig_ds_sum} • {peak_win}"
                elif lvl in ("Extreme", "High"):
                    trig = f"{peak_win} • Rain {shw_val:.0f}mm/h • Gusts {gust_val:.0f} km/h"
                elif lvl == "Moderate":
                    trig = f"{peak_win} • {int(pop_val)}% chance • {shw_val:.1f}mm/h"
                else:
                    trig = "Clear / no storm core expected"

                ds_lt_rows.append(
                    {
                        "ds_division": str(row.ds_division),
                        "district": dn,
                        "province": str(row.province),
                        "lat": round(float(row.lat), 4),
                        "lon": round(float(row.lon), 4),
                        "mean_elev_m": round(elev, 0),
                        "cape_24h_peak_jkg": c_val,
                        "cin_jkg": cin_val,
                        "min_lifted_index": li_val,
                        "convective_rain_peak_mm": shw_val,
                        "dew_point_c": dew_val,
                        "wind_gusts_kmh": gust_val,
                        "deep_cloud_pct": cld_val,
                        "precip_prob_pct": pop_val,
                        "est_cg_flashes_km2_hr": cg_flashes,
                        "cg_strike_probability_pct": sc,
                        "now_3h_score": n3_sc,
                        "now_3h_risk_level": n3_lvl,
                        "peak_window_slst": peak_win,
                        "storm_timing_status": t_stat,
                        "practical_advice": advice_ds,
                        "sigmet_active": sig_ds_active,
                        "sigmet_summary": sig_ds_sum,
                        "live_strikes_60m_nearby": strikes_ds_near,
                        "thunderstorm_active_now": storm_flag,
                        "trigger_summary": trig,
                        "lightning_risk_score": sc,
                        "risk_level": lvl,
                        "source_resolution_m": 9000,
                        "coarse_source_downscaled": True,
                        "last_detected_at": l_obs,
                        "updated_at": now.isoformat(),
                    }
                )

            ds_lt_rows.sort(key=lambda x: (x["lightning_risk_score"], x["cape_24h_peak_jkg"]), reverse=True)
            _save_duckdb_table("lightning_risk_ds_live", "lightning_risk_ds_live.parquet", ds_lt_rows, list(ds_lt_rows[0].keys()))
            ds_lightning_count = len(ds_lt_rows)
            ds_lightning_high = sum(1 for r in ds_lt_rows if r["risk_level"] in ("High", "Extreme"))

        # Vectorized 14,043-GN Urban Flash Flood / Drainage Overflow scoring incorporating:
        # 1) 1h/3h intense rainfall + Urban SCS-CN runoff (NDVI imperviousness + pop density + soil moisture)
        # 2) Canal / River Backwater Locking (live nearby Irrigation Dept river gauge % of minor flood)
        # 3) Foothill / Urban Valley Funneling (local relief + steep surrounding slopes funneling into low-HAND valleys like Kandy/Akurana)
        # 4) Multi-day compound saturation (72h + 7d trailing rainfall)
        # 5) Documented Sri Lanka municipal drainage-bottleneck hotspot sensitivity (only active during rain/runoff)
        RECURRING_DRAINAGE_KEYWORDS = (
            "mattakkuliya", "grandpass", "dematagoda", "maradana", "borella", "narahenpita",
            "wellawatta", "mahawatta", "wanathamulla", "attidiya", "kolonnawa", "wellampitiya",
            "kaduwela", "kelaniya", "biyagama", "wattala", "ja-ela", "gampaha", "kalutara",
            "akurana", "gangawata", "kandy", "peradeniya", "ratnapura", "kegalle", "peliyagoda",
        )
        gn_flash_count = 0
        gn_high_count = 0
        if gn_parquet.exists() and flash_rows:
            import pyarrow.parquet as pq

            avail_gn_cols = set(pq.read_schema(gn_parquet).names)
            req_cols = ["gn_code", "name", "ds_division", "district", "province", "lat", "lon", "elev_m", "slope_deg", "ndvi", "population", "area_km2"]
            opt_cols = [c for c in ("hand_30m_m", "sink_depth_30m_m", "esa_builtup_pct") if c in avail_gn_cols]
            df_all_gn = pd.read_parquet(gn_parquet, columns=req_cols + opt_cols)
            d_pts = np.asarray([[r["lat"], r["lon"]] for r in flash_rows], dtype=float)
            d_r1 = np.asarray([r["rain_1h_peak_mm"] for r in flash_rows], dtype=float)
            d_r3 = np.asarray([r["rain_3h_peak_mm"] for r in flash_rows], dtype=float)
            d_obs24 = np.asarray([r["antecedent_rain_24h_mm"] for r in flash_rows], dtype=float)
            d_obs72 = np.asarray([rain72_obs_map.get(r["district"], r["antecedent_rain_24h_mm"] * 1.4) for r in flash_rows], dtype=float)
            d_obs7d = np.asarray([rain7d_obs_map.get(r["district"], r["antecedent_rain_24h_mm"] * 2.0) for r in flash_rows], dtype=float)
            d_sm = np.asarray([r["soil_moisture_m3m3"] for r in flash_rows], dtype=float)
            obs_time_gn = flash_rows[0]["last_detected_at"]

            dtree = cKDTree(d_pts)
            gn_xy = df_all_gn[["lat", "lon"]].to_numpy(dtype=float)
            ddists, didxs = dtree.query(gn_xy, k=4)
            dw = 1.0 / (ddists + 0.02) ** 1.5
            dw = dw / dw.sum(axis=1, keepdims=True)

            obs24_gn = (d_obs24[didxs] * dw).sum(axis=1)
            obs72_gn = (d_obs72[didxs] * dw).sum(axis=1)
            obs7d_gn = (d_obs7d[didxs] * dw).sum(axis=1)
            sm_gn = (d_sm[didxs] * dw).sum(axis=1)

            # High-Resolution 75-Point Hourly Urban/Foothill Rain Forecast Grid (25 Districts + 50 Urban/Watershed points)
            # IMPORTANT: Use pure NWP forecast values here (nwp_rain_1h_peak_mm / nwp_rain_3h_peak_mm) so a single
            # foothill rain gauge 35 km away NEVER teleports onto the district capital's coordinate!
            fc_pts_list = [[r["lat"], r["lon"]] for r in flash_rows] + [[p["lat"], p["lon"]] for p in urban_extra_pts]
            fc_r1_list = [r.get("nwp_rain_1h_peak_mm", r["rain_1h_peak_mm"]) for r in flash_rows] + [p["r1"] for p in urban_extra_pts]
            fc_r3_list = [r.get("nwp_rain_3h_peak_mm", r["rain_3h_peak_mm"]) for r in flash_rows] + [p["r3"] for p in urban_extra_pts]
            fc_win_list = [str(r.get("peak_window_slst") or "Dry / Light") for r in flash_rows] + [p["peak_window"] for p in urban_extra_pts]
            fc_tree = cKDTree(np.asarray(fc_pts_list, dtype=float))
            fc_dists, fc_idxs = fc_tree.query(gn_xy, k=4)
            fc_w = 1.0 / (fc_dists + 0.015) ** 1.6
            fc_w = fc_w / fc_w.sum(axis=1, keepdims=True)
            r1_gn = (np.asarray(fc_r1_list, dtype=float)[fc_idxs] * fc_w).sum(axis=1)
            r3_gn = (np.asarray(fc_r3_list, dtype=float)[fc_idxs] * fc_w).sum(axis=1)
            peak_win_gn = [fc_win_list[int(fc_idxs[i, 0])] for i in range(len(df_all_gn))]

            # Point-Level Assimilation of ~387 Active Sri Lanka Ground Rain Gauges (NBRO 251 + Met Dept 114 ARG + 24 Synoptic + Navy/Irrig)
            ground_r24_gn = np.zeros(len(df_all_gn), dtype=float)
            ground_r1_gn = np.zeros(len(df_all_gn), dtype=float)
            if active_ground_gauges:
                gg_pts = np.asarray([[float(g["lat"]), float(g["lon"])] for g in active_ground_gauges], dtype=float)
                gg_r24 = np.asarray([float(g["rain_24h_mm"]) if g.get("rain_24h_mm") is not None else np.nan for g in active_ground_gauges], dtype=float)
                # Treat active gauges with <= 0.5mm 24h rain as confirmed 0.0mm for 1h/3h so dry stations properly damp nearby convective outliers
                gg_r1 = np.asarray(
                    [
                        min(float(g["rain_1h_mm"]), float(g["rain_24h_mm"]))
                        if (g.get("rain_1h_mm") is not None and g.get("rain_24h_mm") is not None)
                        else (float(g["rain_1h_mm"]) if g.get("rain_1h_mm") is not None else (0.0 if (g.get("rain_24h_mm") is not None and float(g["rain_24h_mm"]) <= 0.5) else np.nan))
                        for g in active_ground_gauges
                    ],
                    dtype=float,
                )
                gg_r3 = np.asarray(
                    [
                        min(float(g["rain_3h_mm"]), float(g["rain_24h_mm"]))
                        if (g.get("rain_3h_mm") is not None and g.get("rain_24h_mm") is not None)
                        else (float(g["rain_3h_mm"]) if g.get("rain_3h_mm") is not None else (0.0 if (g.get("rain_24h_mm") is not None and float(g["rain_24h_mm"]) <= 0.5) else np.nan))
                        for g in active_ground_gauges
                    ],
                    dtype=float,
                )
                gg_r72 = np.asarray([float(g["rain_72h_mm"]) if g.get("rain_72h_mm") is not None else np.nan for g in active_ground_gauges], dtype=float)

                v24 = np.isfinite(gg_r24)
                if v24.sum() >= 4:
                    t24 = cKDTree(gg_pts[v24])
                    gd24, gi24 = t24.query(gn_xy, k=4)
                    gw24 = 1.0 / (gd24 + 0.012) ** 1.6
                    gw24 = gw24 / gw24.sum(axis=1, keepdims=True)
                    g24_idw = (gg_r24[v24][gi24] * gw24).sum(axis=1)
                    near24 = gd24[:, 0]
                    w_blend = np.clip(1.0 - (near24 / 0.14), 0.0, 0.85)
                    ground_r24_gn = np.where(near24 <= 0.14, g24_idw, 0.0)
                    blended_24 = np.where(near24 <= 0.14, (1.0 - w_blend) * obs24_gn + w_blend * g24_idw, obs24_gn)
                    obs24_gn = np.where(near24 <= 0.09, np.maximum(blended_24, g24_idw), blended_24)
                    v72_vals = np.where(np.isfinite(gg_r72[v24]), gg_r72[v24], gg_r24[v24])
                    g72_idw = (v72_vals[gi24] * gw24).sum(axis=1)
                    obs72_gn = np.where(near24 <= 0.12, np.maximum(obs72_gn, g72_idw), obs72_gn)

                # Local convective burst assimilation (~8.5 km radius = 0.078 deg) with inverse-square decay
                v1 = np.isfinite(gg_r1)
                if v1.sum() >= 2:
                    k1 = min(4, int(v1.sum()))
                    t1 = cKDTree(gg_pts[v1])
                    gd1, gi1 = t1.query(gn_xy, k=k1)
                    if k1 == 1:
                        gd1, gi1 = gd1[:, None], gi1[:, None]
                    gw1 = 1.0 / (gd1 + 0.008) ** 2.0
                    gw1 = gw1 / gw1.sum(axis=1, keepdims=True)
                    g1_idw = (gg_r1[v1][gi1] * gw1).sum(axis=1)
                    near1 = gd1[:, 0]
                    prox1 = np.clip(1.0 - (near1 / 0.078), 0.0, 1.0)
                    ground_r1_gn = np.where(near1 <= 0.078, g1_idw * prox1, 0.0)
                    r1_gn = np.maximum(r1_gn, ground_r1_gn)

                v3 = np.isfinite(gg_r3)
                if v3.sum() >= 2:
                    k3 = min(4, int(v3.sum()))
                    t3 = cKDTree(gg_pts[v3])
                    gd3, gi3 = t3.query(gn_xy, k=k3)
                    if k3 == 1:
                        gd3, gi3 = gd3[:, None], gi3[:, None]
                    gw3 = 1.0 / (gd3 + 0.008) ** 2.0
                    gw3 = gw3 / gw3.sum(axis=1, keepdims=True)
                    g3_idw = (gg_r3[v3][gi3] * gw3).sum(axis=1)
                    near3 = gd3[:, 0]
                    prox3 = np.clip(1.0 - (near3 / 0.078), 0.0, 1.0)
                    r3_gn = np.maximum(r3_gn, np.where(near3 <= 0.078, g3_idw * prox3, 0.0))

            # Live Airport METAR heavy rain (+RA / +TSRA) ground floor within ~12 km
            if metar_heavy_rain_pts:
                mtree = cKDTree(np.asarray(metar_heavy_rain_pts, dtype=float))
                mdists, _ = mtree.query(gn_xy, k=1)
                r1_gn = np.where(mdists <= 0.11, np.maximum(r1_gn, 18.0), r1_gn)
                r3_gn = np.where(mdists <= 0.11, np.maximum(r3_gn, 26.0), r3_gn)

            # Local HAND + Foothill Valley-Confinement metrics via 15-nearest GN neighborhood
            gn_tree = cKDTree(gn_xy)
            _, nb_idxs = gn_tree.query(gn_xy, k=min(15, len(df_all_gn)))
            elev_arr = pd.to_numeric(df_all_gn["elev_m"], errors="coerce").fillna(40.0).to_numpy(dtype=float)
            slope_arr = pd.to_numeric(df_all_gn["slope_deg"], errors="coerce").fillna(3.0).to_numpy(dtype=float)
            valley_elev = np.percentile(elev_arr[nb_idxs], 12, axis=1)
            hand_centroid = np.clip(elev_arr - valley_elev, 0.0, 500.0)
            # Prefer true 30m FABDEM bare-earth local HAND when present in sri_lanka_gn_master.parquet
            if "hand_30m_m" in df_all_gn.columns:
                h30 = pd.to_numeric(df_all_gn["hand_30m_m"], errors="coerce").to_numpy(dtype=float)
                hand_arr = np.where(np.isfinite(h30), np.clip(h30, 0.0, 500.0), hand_centroid)
            else:
                hand_arr = hand_centroid
            sink_arr = (
                np.clip(pd.to_numeric(df_all_gn["sink_depth_30m_m"], errors="coerce").fillna(0.0).to_numpy(dtype=float), 0.0, 20.0)
                if "sink_depth_30m_m" in df_all_gn.columns
                else np.zeros(len(df_all_gn), dtype=float)
            )
            local_relief_arr = np.clip(np.max(elev_arr[nb_idxs], axis=1) - elev_arr, 0.0, 1500.0)
            surr_slope_arr = np.percentile(slope_arr[nb_idxs], 90, axis=1)

            ndvi_arr = np.clip(pd.to_numeric(df_all_gn["ndvi"], errors="coerce").fillna(0.5).to_numpy(dtype=float), -0.2, 1.0)
            pop_arr = pd.to_numeric(df_all_gn["population"], errors="coerce").fillna(0.0).to_numpy(dtype=float)
            area_arr = np.clip(pd.to_numeric(df_all_gn["area_km2"], errors="coerce").fillna(1.0).to_numpy(dtype=float), 0.05, 500.0)
            dens_arr = pop_arr / area_arr

            # 1) River / Canal Backwater Locking from live Irrigation Dept gauges within ~12 km (0.11 deg)
            backwater_mult = np.ones(len(df_all_gn), dtype=float)
            if live_gauges:
                g_pts = np.asarray([[float(g["lat"]), float(g["lon"])] for g in live_gauges], dtype=float)
                g_pct = np.asarray([float(g.get("pct_of_minor_flood") or 0.0) for g in live_gauges], dtype=float)
                gtree = cKDTree(g_pts)
                gdists, gidxs = gtree.query(gn_xy, k=1)
                near_pct = g_pct[gidxs]
                # Elevated river (>=50% of minor flood) within 12 km impedes urban canal outflow (up to 1.45x)
                prox_w = np.clip(1.0 - (gdists / 0.11), 0.0, 1.0)
                backwater_mult = 1.0 + prox_w * np.clip((near_pct - 45.0) / 110.0, 0.0, 0.45)

            # 2) Foothill / Urban Valley Funneling (e.g., Kandy, Akurana: valley floor surrounded by steep hills >=10 deg)
            valley_funnel_mult = np.where(
                (hand_arr <= 10.0) & (local_relief_arr >= 55.0) & (surr_slope_arr >= 10.0),
                1.0 + np.clip(local_relief_arr / 300.0, 0.08, 0.35),
                1.0,
            )

            # 3) Multi-day saturation (72h + 7d trailing rain) boosts Urban SCS-CN
            # Prefer true 10m ESA WorldCover built-up fraction when available in sri_lanka_gn_master.parquet
            imperv_proxy = (1.0 - ndvi_arr) * 0.50 + np.clip(np.log1p(dens_arr) / 10.0, 0.0, 1.0) * 0.50
            if "esa_builtup_pct" in df_all_gn.columns:
                wc_bu = pd.to_numeric(df_all_gn["esa_builtup_pct"], errors="coerce").to_numpy(dtype=float)
                imperv_wc = wc_bu * 0.55 + (1.0 - ndvi_arr) * 0.25 + np.clip(np.log1p(dens_arr) / 10.0, 0.0, 1.0) * 0.20
                imperv_arr = np.clip(np.where(np.isfinite(wc_bu), imperv_wc, imperv_proxy), 0.05, 0.95)
            else:
                imperv_arr = np.clip(imperv_proxy, 0.05, 0.95)
            multiday_cn_boost = np.clip((obs72_gn / 80.0) * 4.0 + (obs7d_gn / 180.0) * 3.0, 0.0, 7.0)
            cn_gn = np.clip(68.0 + imperv_arr * 22.0 + np.maximum(0.0, (sm_gn - 0.25) * 18.0) + multiday_cn_boost, 68.0, 96.5)
            s_gn = (25400.0 / cn_gn) - 254.0
            ia_gn = 0.14 * s_gn
            runoff_3h_gn = np.where(r3_gn > ia_gn, ((r3_gn - ia_gn) ** 2) / (r3_gn - ia_gn + s_gn), 0.0)

            # 4) Coastal High-Tide / Storm-Surge Outfall Locking (Colombo, Negombo, Kalutara, Galle, Matara, Jaffna)
            # Low-lying coastal GNs (elev <= 4.5m within ~8.5 km of a marine sector) face gravity-drain lock during high tide + rain
            coastal_tide_mult = np.ones(len(df_all_gn), dtype=float)
            if coastal_tide_sectors:
                c_pts = np.asarray([[float(c["lat"]), float(c["lon"])] for c in coastal_tide_sectors], dtype=float)
                c_msl = np.asarray([float(c.get("sea_level_24h_peak_m") or c.get("sea_level_now_m") or 0.35) for c in coastal_tide_sectors], dtype=float)
                c_srg = np.asarray([float(c.get("storm_surge_est_cm") or 0.0) for c in coastal_tide_sectors], dtype=float)
                ctree = cKDTree(c_pts)
                cdists, cidxs = ctree.query(gn_xy, k=1)
                near_msl = c_msl[cidxs]
                near_srg = c_srg[cidxs]
                tide_excess = np.clip((near_msl - 0.45) / 0.35, 0.0, 0.18) + np.clip((near_srg - 15.0) / 40.0, 0.0, 0.10)
                coastal_lowland = (elev_arr <= 4.5) & (cdists <= 0.085) & ((r3_gn >= 6.0) | (obs24_gn >= 25.0))
                coastal_tide_mult = np.where(coastal_lowland, 1.0 + np.clip(tide_excess, 0.0, 0.25), 1.0)

            # 5) Recurring municipal drainage bottleneck prior (active ONLY when rain/runoff is occurring — never fabricates dry floods)
            names_lower = (df_all_gn["name"].astype(str) + " " + df_all_gn["ds_division"].astype(str)).str.lower()
            is_hotspot = names_lower.apply(lambda s: any(k in s for k in RECURRING_DRAINAGE_KEYWORDS)).to_numpy(dtype=bool)
            has_rain_event = (r3_gn >= 6.0) | (obs24_gn >= 25.0) | (obs72_gn >= 60.0)
            hotspot_mult = np.where(is_hotspot & has_rain_event, 1.22, 1.0)

            # 6) GN-level verified on-ground flood incident pinning (Navy FloodMS coordinates within ~2 km)
            confirmed_on_ground = np.zeros(len(df_all_gn), dtype=bool)
            if navy_incident_pts:
                itree = cKDTree(np.asarray(navy_incident_pts, dtype=float))
                idists, _ = itree.query(gn_xy, k=1)
                confirmed_on_ground = idists <= 0.018

            # Ponding bottleneck: flat lowland GNs (low slope, low 30m HAND, or 30m closed-depression sink) pool water
            slope_pond = 1.0 / (1.0 + np.exp((slope_arr - 4.8) / 1.6))
            hand_pond = 1.0 / (1.0 + np.exp((hand_arr - 7.0) / 2.8))
            sink_bonus = np.clip((sink_arr - 0.25) * 0.12, 0.0, 0.18)
            pond_factor = np.clip(0.38 + 0.62 * slope_pond * hand_pond + sink_bonus, 0.38, 1.0)

            sat_term = np.where(
                (r3_gn >= 8.0) | (obs24_gn >= 35.0),
                np.minimum(15.0, obs24_gn * 0.12 + obs72_gn * 0.04),
                0.0,
            )
            raw_score = (
                (r1_gn * 1.35 + runoff_3h_gn * 1.25 + sat_term)
                * pond_factor
                * (0.85 + 0.30 * imperv_arr)
                * backwater_mult
                * valley_funnel_mult
                * coastal_tide_mult
                * hotspot_mult
            )
            # Strictly include ONLY Urban & Town GN divisions in the Urban Flash Flood monitor
            # (ESA WorldCover built-up >= 15% OR population density >= 1,500/km2 OR recurring urban drainage hotspot).
            # All rural village / paddy / forest GNs (~10,300 GNs) are EXCLUDED from Urban Flash Flood (monitored by River & Landslide models).
            if "esa_builtup_pct" in df_all_gn.columns:
                bu_raw = np.nan_to_num(pd.to_numeric(df_all_gn["esa_builtup_pct"], errors="coerce").to_numpy(dtype=float), nan=0.0)
                bu_pct_arr = np.where(bu_raw <= 1.0, bu_raw * 100.0, bu_raw)
            else:
                bu_pct_arr = np.zeros(len(df_all_gn), dtype=float)
            is_urban_gn = (bu_pct_arr >= 15.0) | (dens_arr >= 1500.0) | is_hotspot

            raw_score = np.where(confirmed_on_ground, np.maximum(raw_score, 75.0), raw_score)
            score_gn = np.clip(np.round(raw_score), 0, 100).astype(int)
            lvl_gn = np.where(
                is_urban_gn
                & (
                    (r1_gn >= 45.0)
                    | (r3_gn >= 75.0)
                    | (runoff_3h_gn >= 50.0)
                    | ((score_gn >= 85) & ((r1_gn >= 30.0) | (r3_gn >= 50.0)))
                ),
                "Extreme",
                np.where(
                    is_urban_gn
                    & (
                        confirmed_on_ground
                        | (r1_gn >= 25.0)
                        | (r3_gn >= 45.0)
                        | (runoff_3h_gn >= 30.0)
                        | ((score_gn >= 65) & ((r1_gn >= 18.0) | (r3_gn >= 30.0)))
                    ),
                    "High",
                    np.where(
                        is_urban_gn & ((r1_gn >= 12.0) | (r3_gn >= 22.0) | (runoff_3h_gn >= 12.0) | (score_gn >= 35)),
                        "Moderate",
                        "Low",
                    ),
                ),
            )

            # Filter strictly to Urban & Town GNs only (exclude all rural village areas)
            urban_idxs = np.where(is_urban_gn)[0]
            mech_list: list[str] = []
            for i in urban_idxs:
                if confirmed_on_ground[i]:
                    mech_list.append("Confirmed On-Ground Flood Report (Navy FloodMS)")
                elif score_gn[i] < 20:
                    mech_list.append("Normal Urban Drainage Capacity")
                elif coastal_tide_mult[i] >= 1.08:
                    mech_list.append("Coastal High-Tide Outfall Lock + Urban Runoff")
                elif backwater_mult[i] >= 1.12 and is_hotspot[i]:
                    mech_list.append("Canal Backwater + Urban Drainage Bottleneck")
                elif valley_funnel_mult[i] >= 1.12:
                    mech_list.append("Foothill Valley Funneling + Compound Runoff")
                elif backwater_mult[i] >= 1.10:
                    mech_list.append("Riverine Backwater Locking")
                elif is_hotspot[i]:
                    mech_list.append("Recurring Urban Drainage Bottleneck")
                elif obs72_gn[i] >= 60.0:
                    mech_list.append("Multi-Day Saturated Urban Runoff")
                else:
                    mech_list.append("Short-Duration Impervious Runoff")

            df_urb_gn = df_all_gn.iloc[urban_idxs]
            df_gn_out = pd.DataFrame(
                {
                    "gn_code": df_urb_gn["gn_code"].astype(str).to_numpy(),
                    "gn_division": df_urb_gn["name"].astype(str).to_numpy(),
                    "ds_division": df_urb_gn["ds_division"].astype(str).to_numpy(),
                    "district": df_urb_gn["district"].astype(str).to_numpy(),
                    "province": df_urb_gn["province"].astype(str).to_numpy(),
                    "lat": np.round(df_urb_gn["lat"].to_numpy(dtype=float), 5),
                    "lon": np.round(df_urb_gn["lon"].to_numpy(dtype=float), 5),
                    "elev_m": np.round(elev_arr[urban_idxs], 1),
                    "slope_deg": np.round(slope_arr[urban_idxs], 1),
                    "hand_m": np.round(hand_arr[urban_idxs], 1),
                    "local_relief_m": np.round(local_relief_arr[urban_idxs], 1),
                    "esa_builtup_pct": np.round(bu_pct_arr[urban_idxs], 1),
                    "backwater_factor": np.round(backwater_mult[urban_idxs], 2),
                    "coastal_tide_factor": np.round(coastal_tide_mult[urban_idxs], 2),
                    "valley_funnel_factor": np.round(valley_funnel_mult[urban_idxs], 2),
                    "recurring_hotspot": is_hotspot[urban_idxs],
                    "confirmed_on_ground": confirmed_on_ground[urban_idxs],
                    "impervious_index": np.round(imperv_arr[urban_idxs], 2),
                    "pop_density_km2": np.round(dens_arr[urban_idxs], 1),
                    "rain_1h_peak_mm": np.round(r1_gn[urban_idxs], 1),
                    "rain_3h_peak_mm": np.round(r3_gn[urban_idxs], 1),
                    "rain_72h_mm": np.round(obs72_gn[urban_idxs], 1),
                    "ground_rain_24h_mm": np.round(ground_r24_gn[urban_idxs], 1),
                    "ground_rain_1h_mm": np.round(ground_r1_gn[urban_idxs], 1),
                    "peak_window_slst": [peak_win_gn[int(i)] for i in urban_idxs],
                    "urban_runoff_3h_mm": np.round(runoff_3h_gn[urban_idxs], 1),
                    "flash_flood_mechanism": mech_list,
                    "drainage_risk_score": score_gn[urban_idxs],
                    "risk_level": lvl_gn[urban_idxs],
                    "last_detected_at": obs_time_gn,
                    "updated_at": now.isoformat(),
                }
            ).sort_values(by=["drainage_risk_score", "urban_runoff_3h_mm", "pop_density_km2"], ascending=[False, False, False])

            p_gn = settings.analytics_dir / "urban_flash_flood_gn_live.parquet"
            df_gn_out.to_parquet(p_gn, index=False)
            with get_duckdb(read_only=False) as conn:
                conn.execute(f"CREATE OR REPLACE TABLE urban_flash_flood_gn_live AS SELECT * FROM read_parquet('{p_gn.as_posix()}')")
            gn_flash_count = len(df_gn_out)
            gn_high_count = int((df_gn_out["risk_level"].isin(["High", "Extreme"])).sum())

            # Align district-level urban_flash_flood_live risk strictly with each district's Urban GNs (no rural village inflation)
            lvl_rank = {"Low": 0, "Moderate": 1, "High": 2, "Extreme": 3}
            dist_urb_stats = df_gn_out.groupby("district").agg(
                urban_gn_count=("gn_code", "count"),
                urban_max_score=("drainage_risk_score", "max"),
                urban_elevated=("risk_level", lambda s: int(s.isin(["Moderate", "High", "Extreme"]).sum())),
            )
            dist_worst_lvl = (
                df_gn_out.assign(_rk=df_gn_out["risk_level"].map(lvl_rank).fillna(0))
                .groupby("district")["_rk"]
                .max()
                .to_dict()
            )
            rk_to_lvl = {0: "Low", 1: "Moderate", 2: "High", 3: "Extreme"}
            for fr in flash_rows:
                dn = fr["district"]
                if dn in dist_urb_stats.index:
                    fr["urban_gn_count"] = int(dist_urb_stats.loc[dn, "urban_gn_count"])
                    fr["urban_gn_elevated_count"] = int(dist_urb_stats.loc[dn, "urban_elevated"])
                    fr["drainage_risk_score"] = int(dist_urb_stats.loc[dn, "urban_max_score"])
                    fr["risk_level"] = rk_to_lvl.get(int(dist_worst_lvl.get(dn, 0)), "Low")
                else:
                    fr["urban_gn_count"] = 0
                    fr["urban_gn_elevated_count"] = 0
            flash_rows.sort(key=lambda x: x["drainage_risk_score"], reverse=True)
            _save_duckdb_table("urban_flash_flood_live", "urban_flash_flood_live.parquet", flash_rows, list(flash_rows[0].keys()))

        meta = {
            "districts": len(lightning_rows),
            "gn_flash_flood_divisions": gn_flash_count,
            "high_lightning_districts": sum(1 for r in lightning_rows if r["risk_level"] in ("High", "Extreme")),
            "high_flash_flood_districts": sum(1 for r in flash_rows if r["risk_level"] in ("High", "Extreme")),
            "high_flash_flood_gns": gn_high_count,
            "updated_at": now.isoformat(),
        }
        _upsert_dataset(
            db,
            "lightning_urban_flash_flood",
            "Lightning / Severe Thunderstorms (CIN-Gated) & Urban SCS-CN Flash Flood Monitor",
            "hazard",
            "Open-Meteo GFS/ECMWF Convective & Hourly Precipitation + SMAP Soil Moisture",
            11000,
            "hourly",
            "fresh",
            now,
            meta,
        )
        job.status = "success"
        job.finished_at = now
        job.records_processed = len(lightning_rows)
        job.details_json = json.dumps(meta)
        db.commit()
        return meta
    except Exception as exc:
        job.status = "failed"
        job.finished_at = datetime.now(timezone.utc)
        job.error_message = str(exc)
        db.commit()
        raise
    finally:
        db.close()


def parse_reservoir_report_date(raw_val: Any, today_slst=None) -> tuple[str | None, int | None, bool]:
    """Parse Mahaweli/Irrigation date strings ('2026/12/30', '31-Dec', ISO) -> (YYYY-MM-DD, age_days, is_recent<=1d).

    Strictly rejects outdated reports (>= 2 calendar days old in SLST, e.g. 29-Dec on 31-Dec)
    so stale dam readings never trigger active spill or downstream-rise alerts.
    """
    slst_tz = timezone(timedelta(hours=5, minutes=30))
    if today_slst is None:
        today_slst = datetime.now(slst_tz).date()
    s = str(raw_val or "").strip()
    if not s or s.lower() in ("none", "null", "nan", "-"):
        return None, None, False
    parsed_d = None
    for fmt in ("%Y/%m/%d", "%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d-%b-%Y", "%d %b %Y"):
        try:
            parsed_d = datetime.strptime(s[:11].strip(), fmt).date()
            break
        except Exception:
            continue
    if parsed_d is None and "T" in s:
        try:
            parsed_d = datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(slst_tz).date()
        except Exception:
            parsed_d = None
    if parsed_d is None:
        # Day-Month without year (e.g. '31-Dec', '29-Dec') — infer closest non-future year
        for fmt in ("%d-%b", "%d %b"):
            try:
                md = datetime.strptime(s, fmt)
                cand = md.replace(year=today_slst.year).date()
                if cand > today_slst + timedelta(days=2):
                    cand = md.replace(year=today_slst.year - 1).date()
                parsed_d = cand
                break
            except Exception:
                continue
    if parsed_d is None:
        return None, None, False
    age_days = (today_slst - parsed_d).days
    is_recent = 0 <= age_days <= 1
    return parsed_d.isoformat(), age_days, is_recent


def ingest_reservoir_spillway_risk() -> dict[str, Any]:
    """Combine live Mahaweli WMS (48) + Irrigation Dept reservoirs with verified districts, exact coordinates,
    realistic weather-coupled spill risk, and downstream river gauge flood-impact assessment."""
    now = datetime.now(timezone.utc)
    db = SessionLocal()
    job = ProcessingJob(
        job_name="ingest_reservoir_spillway_risk",
        dataset_slug="reservoir_spillway_risk",
        status="running",
        started_at=now,
    )
    db.add(job)
    db.commit()

    try:
        # Build lookup of live downstream river gauges by receiving river basin
        gauges_by_basin: dict[str, list[dict[str, Any]]] = {}
        try:
            for g in query_dicts("SELECT * FROM river_gauges_live"):
                b = str(g.get("basin") or "").strip().lower()
                if b:
                    gauges_by_basin.setdefault(b, []).append(g)
        except Exception:
            pass

        def _assess_downstream(basin: str, spill_m3s: float, pct: float, fc72_mm: float) -> tuple[str, str, float, str]:
            """Assess downstream river water-level rise & flood contribution when spillway releases water."""
            b_gauges = gauges_by_basin.get(basin.lower(), [])
            # Pick the most stressed (highest % of minor flood) downstream gauge in this basin
            primary_g = (
                max(b_gauges, key=lambda x: float(x.get("pct_of_minor_flood") or 0.0))
                if b_gauges
                else None
            )
            g_name = str(primary_g["gauge"]) if primary_g else f"{basin} Downstream"
            g_stage = str(primary_g.get("current_stage") or "Normal") if primary_g else "Unmonitored"
            wl = float(primary_g["water_level_m"]) if (primary_g and primary_g.get("water_level_m") is not None) else None
            minor_m = float(primary_g["minor_flood_m"]) if (primary_g and primary_g.get("minor_flood_m") is not None) else None
            alert_m = float(primary_g["alert_level_m"]) if (primary_g and primary_g.get("alert_level_m") is not None) else None

            # Estimate stage rise (+m) from active spillway discharge Q_spill or imminent FSL overflow
            est_rise = 0.0
            if spill_m3s > 0.0:
                est_rise = round(min(2.5, 0.085 * (spill_m3s ** 0.45)), 2)
            elif pct >= 100.0:
                est_rise = round(min(1.6, 0.35 + fc72_mm * 0.008), 2)
            elif pct >= 96.0 and fc72_mm >= 30.0:
                est_rise = round(min(1.2, (fc72_mm - 20.0) * 0.007), 2)

            if est_rise <= 0.0:
                return g_name, g_stage, 0.0, "None (No Spill Release)"

            if wl is not None and minor_m is not None and (wl + est_rise) >= minor_m:
                contrib = f"High — Could Push {g_name} to Minor Flood (+{est_rise}m)"
            elif wl is not None and alert_m is not None and (wl + est_rise) >= alert_m:
                contrib = f"Moderate — Pushing {g_name} Toward Alert (+{est_rise}m)"
            elif est_rise >= 0.45:
                contrib = f"Moderate — Noticeable Downstream Rise (+{est_rise}m)"
            else:
                contrib = f"Low — Absorbed Within Channel (+{est_rise}m)"
            return g_name, g_stage, est_rise, contrib

        def _score_real_spill_risk(pct: float, proj72: float, spill_m3s: float, fc72_mm: float, downstream_rise: float) -> tuple[int, str]:
            """Realistic weather-coupled spillway risk (prevents dry-weather 90% tanks from triggering false alarms)."""
            if spill_m3s > 0.0 or pct >= 100.0:
                return (96 if downstream_rise >= 0.4 else 90), "Spilling Now"
            if pct >= 98.0 or (pct >= 93.0 and fc72_mm >= 35.0 and proj72 >= 98.0):
                return 84, "Critical Spill Risk"
            if (pct >= 95.0 and fc72_mm >= 15.0) or (pct >= 90.0 and proj72 >= 96.0 and fc72_mm >= 25.0):
                return 68, "High Watch"
            if pct >= 90.0:
                return 48, "High Storage (Dry — Low Immediate Spill)"
            if pct >= 80.0:
                return 34, "Moderate Storage"
            return int(min(30, pct * 0.32)), "Normal"

        slst_tz = timezone(timedelta(hours=5, minutes=30))
        today_slst = now.astimezone(slst_tz).date()

        def _parse_reservoir_report_date(raw_val: Any) -> tuple[str | None, int | None, bool]:
            return parse_reservoir_report_date(raw_val, today_slst)

        rows: list[dict[str, Any]] = []
        stale_excluded = 0

        # 1. Mahaweli WMS PDF reservoirs (strictly filtered to recent reports <= 1 day old in SLST)
        try:
            mah = query_dicts("SELECT * FROM mahaweli_reservoirs_live")
        except Exception:
            mah = []
        for m in mah:
            # Prefer individual dam observation date (obs_day e.g. '31-Dec' vs stale '28-Dec') over PDF header date
            raw_dt = m.get("obs_day") or m.get("report_date")
            iso_d, age_d, is_rec = _parse_reservoir_report_date(raw_dt)
            if not is_rec:
                stale_excluded += 1
                continue
            rname = str(m.get("reservoir") or "Unknown").strip()
            reg = RESERVOIR_EXACT_REGISTRY.get(rname.lower())
            dist = reg[0] if reg else _normalize_district(m.get("catchment_district"))
            basin = reg[1] if reg else DISTRICT_PRIMARY_BASIN.get(dist, "Mahaweli Ganga")
            lat, lon = (reg[2], reg[3]) if reg else DISTRICT_COORD_MAP.get(dist.lower(), (7.29, 80.63))
            pct = float(m["storage_pct"]) if m.get("storage_pct") is not None else 0.0
            proj72 = float(m["projected_storage_72h_pct"]) if m.get("projected_storage_72h_pct") is not None else pct
            fc72 = float(m["forecast_rain_72h_mm"]) if m.get("forecast_rain_72h_mm") is not None else 0.0
            spill_m3s = float(m["spilling_m3s"]) if m.get("spilling_m3s") is not None else 0.0

            dg, dstage, drise, dcontrib = _assess_downstream(basin, spill_m3s, pct, fc72)
            score, status = _score_real_spill_risk(pct, proj72, spill_m3s, fc72, drise)

            rows.append(
                {
                    "reservoir": rname,
                    "authority": "Mahaweli Authority (WMS)",
                    "district": dist,
                    "receiving_river_basin": basin,
                    "lat": lat,
                    "lon": lon,
                    "storage_pct": round(pct, 1),
                    "projected_72h_pct": round(proj72, 1),
                    "forecast_rain_72h_mm": round(fc72, 1),
                    "spill_m3s": round(spill_m3s, 2),
                    "downstream_gauge": dg,
                    "downstream_gauge_stage": dstage,
                    "est_downstream_rise_m": drise,
                    "downstream_flood_contribution": dcontrib,
                    "spill_risk_score": score,
                    "spill_status": status,
                    "is_recent": True,
                    "report_age_days": age_d,
                    "last_detected_at": iso_d or today_slst.isoformat(),
                    "updated_at": now.isoformat(),
                }
            )

        # 2. Irrigation Dept Major/Medium reservoirs (strictly filtered to recent reports <= 1 day old in SLST)
        try:
            irr = query_dicts("SELECT * FROM irrigation_reservoirs_live")
        except Exception:
            irr = []
        seen = {r["reservoir"].lower() for r in rows}
        for ir in irr:
            rname = str(ir.get("reservoir") or "Unknown").strip()
            raw_d = str(ir.get("district") or "").strip()
            if not raw_d or raw_d.isdigit() or ir.get("storage_pct") is None:
                continue
            iso_d, age_d, is_rec = _parse_reservoir_report_date(ir.get("report_date"))
            if not is_rec:
                stale_excluded += 1
                continue
            if rname.lower() in seen:
                continue
            reg = RESERVOIR_EXACT_REGISTRY.get(rname.lower())
            dist = reg[0] if reg else _normalize_district(raw_d)
            basin = reg[1] if reg else DISTRICT_PRIMARY_BASIN.get(dist, "Malwathu Oya")
            lat, lon = (reg[2], reg[3]) if reg else DISTRICT_COORD_MAP.get(dist.lower(), (8.31, 80.40))
            pct = float(ir["storage_pct"])
            proj72 = float(ir["projected_storage_72h_pct"]) if ir.get("projected_storage_72h_pct") is not None else pct
            fc72 = float(ir["forecast_rain_72h_mm"]) if ir.get("forecast_rain_72h_mm") is not None else 0.0

            dg, dstage, drise, dcontrib = _assess_downstream(basin, 0.0, pct, fc72)
            score, status = _score_real_spill_risk(pct, proj72, 0.0, fc72, drise)

            rows.append(
                {
                    "reservoir": rname,
                    "authority": "Irrigation Dept",
                    "district": dist,
                    "receiving_river_basin": basin,
                    "lat": lat,
                    "lon": lon,
                    "storage_pct": round(pct, 1),
                    "projected_72h_pct": round(proj72, 1),
                    "forecast_rain_72h_mm": round(fc72, 1),
                    "spill_m3s": 0.0,
                    "downstream_gauge": dg,
                    "downstream_gauge_stage": dstage,
                    "est_downstream_rise_m": drise,
                    "downstream_flood_contribution": dcontrib,
                    "spill_risk_score": score,
                    "spill_status": status,
                    "is_recent": True,
                    "report_age_days": age_d,
                    "last_detected_at": iso_d or today_slst.isoformat(),
                    "updated_at": now.isoformat(),
                }
            )

        rows.sort(key=lambda x: (x["spill_risk_score"], x["est_downstream_rise_m"], x["storage_pct"]), reverse=True)
        schema_cols = [
            "reservoir", "authority", "district", "receiving_river_basin", "lat", "lon",
            "storage_pct", "projected_72h_pct", "forecast_rain_72h_mm", "spill_m3s",
            "downstream_gauge", "downstream_gauge_stage", "est_downstream_rise_m",
            "downstream_flood_contribution", "spill_risk_score", "spill_status",
            "is_recent", "report_age_days", "last_detected_at", "updated_at",
        ]
        _save_duckdb_table("reservoir_spillway_live", "reservoir_spillway_live.parquet", rows, schema_cols)

        meta = {
            "total_reservoirs": len(rows),
            "stale_excluded_count": stale_excluded,
            "freshness_window": f"SLST <= 1 day (since {(today_slst - timedelta(days=1)).isoformat()})",
            "spilling_or_critical": sum(1 for r in rows if r["spill_risk_score"] >= 80),
            "downstream_flood_impact_count": sum(1 for r in rows if r["est_downstream_rise_m"] > 0.0),
            "updated_at": now.isoformat(),
        }
        _upsert_dataset(
            db,
            "reservoir_spillway_risk",
            "Reservoir Spillway, Dam Release & Downstream Flood Impact (Mahaweli + Irrigation)",
            "hazard",
            "Mahaweli Authority WMS + Sri Lanka Irrigation Dept",
            1000,
            "daily / 30m sync",
            "fresh" if rows else "unavailable",
            now,
            meta,
        )
        job.status = "success"
        job.finished_at = now
        job.records_processed = len(rows)
        job.details_json = json.dumps(meta)
        db.commit()
        return meta
    finally:
        db.close()


def ingest_marine_and_coastal_hazards() -> dict[str, Any]:
    """Ingest live Open-Meteo Marine wave height, swell, currents & SST across 12 Sri Lanka coastal sectors."""
    now = datetime.now(timezone.utc)
    db = SessionLocal()
    job = ProcessingJob(
        job_name="ingest_marine_and_coastal_hazards",
        dataset_slug="marine_coastal_hazards",
        status="running",
        started_at=now,
    )
    db.add(job)
    db.commit()

    try:
        lats = ",".join(str(s["lat"]) for s in SL_COASTAL_SECTORS)
        lons = ",".join(str(s["lon"]) for s in SL_COASTAL_SECTORS)
        r = httpx.get(
            OPEN_METEO_MARINE_URL,
            params={
                "latitude": lats,
                "longitude": lons,
                "current": "wave_height,wave_period,swell_wave_height,ocean_current_velocity,sea_surface_temperature,sea_level_height_msl",
                "hourly": "wave_height,swell_wave_height,sea_level_height_msl",
                "forecast_days": 2,
                "timezone": "Asia/Colombo",
            },
            timeout=20.0,
        )
        r.raise_for_status()
        payload = r.json()
        items_raw = payload if isinstance(payload, list) else [payload]

        pressure_map: dict[str, float] = {}
        wind_map: dict[str, float] = {}
        rain7_map: dict[str, float] = {}
        try:
            for wr in query_dicts("SELECT district, pressure_hpa, wind_speed_kmh FROM weather_current"):
                if wr.get("pressure_hpa") is not None:
                    pressure_map[str(wr["district"])] = float(wr["pressure_hpa"])
                if wr.get("wind_speed_kmh") is not None:
                    wind_map[str(wr["district"])] = float(wr["wind_speed_kmh"])
            for rr in query_dicts("SELECT district, rain_7d_mm FROM rainfall_accumulations"):
                if rr.get("rain_7d_mm") is not None:
                    rain7_map[str(rr["district"])] = float(rr["rain_7d_mm"])
        except Exception:
            pass

        wave_rows: list[dict[str, Any]] = []
        erosion_rows: list[dict[str, Any]] = []

        for s, rec in zip(SL_COASTAL_SECTORS, items_raw):
            cur = rec.get("current", {})
            hr = rec.get("hourly", {})
            obs_time = str(cur.get("time") or now.isoformat())
            hs = float(cur.get("wave_height") or 0.0)
            tp = max(2.0, float(cur.get("wave_period") or 6.0))
            swell = float(cur.get("swell_wave_height") or 0.0)
            curr_v = float(cur.get("ocean_current_velocity") or 0.0)
            sst = float(cur["sea_surface_temperature"]) if cur.get("sea_surface_temperature") is not None else 28.5
            sea_lvl_now = round(float(cur["sea_level_height_msl"]), 2) if cur.get("sea_level_height_msl") is not None else 0.35
            h_waves = [float(v) for v in (hr.get("wave_height") or [])[:24] if v is not None]
            hs_24h_peak = round(max([hs] + h_waves), 2) if h_waves else round(hs, 2)
            h_msl = [float(v) for v in (hr.get("sea_level_height_msl") or [])[:24] if v is not None]
            sea_lvl_24h_peak = round(max([sea_lvl_now] + h_msl), 2) if h_msl else sea_lvl_now

            # Deep-water wavelength L0 = 1.56 * Tp^2 (m), wave steepness Hs/L0, and Komar-Gaughan breaker height Hb
            l0_m = 1.56 * (tp ** 2)
            steepness = round(hs_24h_peak / max(1.0, l0_m), 4)
            breaker_h_m = round(0.56 * hs_24h_peak * ((max(0.001, hs_24h_peak / l0_m)) ** -0.2), 2) if hs_24h_peak > 0.05 else 0.0

            # Inverse barometer + onshore wind-setup (W^2) + wave-setup storm surge (cm)
            mslp = pressure_map.get(s["district"], 1011.0)
            wind_ms = wind_map.get(s["district"], 12.0) / 3.6
            wind_setup_cm = min(40.0, 0.08 * (wind_ms ** 2))
            surge_cm = round(max(0.0, (1011.0 - mslp) * 1.05 + wind_setup_cm + max(0.0, hs - 1.2) * 12.0), 1)

            rip_idx = swell * tp + curr_v * 6.0
            rip_risk = "High" if (rip_idx >= 18.0 or hs_24h_peak >= 2.5) else ("Moderate" if (rip_idx >= 10.0 or hs_24h_peak >= 1.6) else "Low")
            w_level = "High" if (hs_24h_peak >= 2.8 or breaker_h_m >= 3.2 or surge_cm >= 35.0) else ("Moderate" if (hs_24h_peak >= 1.8 or surge_cm >= 18.0 or rip_risk == "High") else "Low")

            wave_rows.append(
                {
                    "sector": s["sector"],
                    "district": s["district"],
                    "coast": s["coast"],
                    "lat": s["lat"],
                    "lon": s["lon"],
                    "wave_height_m": round(hs, 2),
                    "wave_24h_peak_m": hs_24h_peak,
                    "breaker_height_m": breaker_h_m,
                    "swell_height_m": round(swell, 2),
                    "wave_period_s": round(tp, 1),
                    "current_speed_ms": round(curr_v, 2),
                    "sea_level_now_m": sea_lvl_now,
                    "sea_level_24h_peak_m": sea_lvl_24h_peak,
                    "storm_surge_est_cm": surge_cm,
                    "rip_current_risk": rip_risk,
                    "risk_level": w_level,
                    "last_detected_at": obs_time,
                    "updated_at": now.isoformat(),
                }
            )

            # Bruun-style Coastal Erosion: wave energy flux P = 0.49 * Hs^2 * Tp (kW/m) + steepness erosion boost (>0.025)
            wave_power_kw_m = round(0.49 * (hs_24h_peak ** 2) * tp, 1)
            erosion_eff = wave_power_kw_m * (1.35 if steepness >= 0.025 else 1.0)
            erosion_lvl = "High" if erosion_eff >= 35.0 else ("Moderate" if erosion_eff >= 15.0 else "Low")
            # NOAA GNOME oil-slick drift rate (km/24h): 3% wind speed + 100% surface current
            oil_drift_km_24h = round((0.03 * wind_ms + curr_v) * 86.4, 1)
            r7 = rain7_map.get(s["district"], 0.0)
            algal_risk = "Elevated" if (sst >= 29.5 and r7 >= 50.0) else ("Moderate" if (sst >= 28.8 and r7 >= 20.0) else "Low")

            erosion_rows.append(
                {
                    "sector": s["sector"],
                    "district": s["district"],
                    "coast": s["coast"],
                    "lat": s["lat"],
                    "lon": s["lon"],
                    "wave_energy_kw_m": wave_power_kw_m,
                    "wave_steepness": steepness,
                    "erosion_risk_level": erosion_lvl,
                    "sea_surface_temp_c": round(sst, 1),
                    "algal_bloom_risk": algal_risk,
                    "oil_drift_km_24h": oil_drift_km_24h,
                    "shipping_lane_exposure": s["shipping_lane"],
                    "oil_spill_watch_status": f"No Confirmed Slick (Drift ~{oil_drift_km_24h} km/24h)",
                    "last_detected_at": obs_time,
                    "updated_at": now.isoformat(),
                }
            )

        wave_rows.sort(key=lambda x: x["wave_24h_peak_m"], reverse=True)
        erosion_rows.sort(key=lambda x: x["wave_energy_kw_m"], reverse=True)

        _save_duckdb_table("coastal_waves_live", "coastal_waves_live.parquet", wave_rows, list(wave_rows[0].keys()))
        _save_duckdb_table("coastal_erosion_marine_live", "coastal_erosion_marine_live.parquet", erosion_rows, list(erosion_rows[0].keys()))

        meta = {
            "sectors": len(wave_rows),
            "max_wave_24h_m": max(r["wave_24h_peak_m"] for r in wave_rows),
            "high_erosion_sectors": sum(1 for r in erosion_rows if r["erosion_risk_level"] == "High"),
            "updated_at": now.isoformat(),
        }
        _upsert_dataset(
            db,
            "marine_coastal_hazards",
            "Coastal High Waves, Rip Currents, Storm Surge & Marine Erosion/Algal Watch",
            "hazard",
            "Open-Meteo Marine (ECMWF WAM / Copernicus CMEMS)",
            8000,
            "hourly",
            "fresh",
            now,
            meta,
        )
        job.status = "success"
        job.finished_at = now
        job.records_processed = len(wave_rows)
        job.details_json = json.dumps(meta)
        db.commit()
        return meta
    except Exception as exc:
        job.status = "failed"
        job.finished_at = datetime.now(timezone.utc)
        job.error_message = str(exc)
        db.commit()
        raise
    finally:
        db.close()


def ingest_dengue_climate_risk() -> dict[str, Any]:
    """Compute Climatic Vector Suitability Index for Dengue (Aedes aegypti) at DS-DIVISION level (~331 DS divisions)
    using 4-nearest IDW climate interpolation + elevation lapse rate (-0.65C/100m) + exact DS population density."""
    now = datetime.now(timezone.utc)
    db = SessionLocal()
    job = ProcessingJob(
        job_name="ingest_dengue_climate_risk",
        dataset_slug="dengue_climate_suitability",
        status="running",
        started_at=now,
    )
    db.add(job)
    db.commit()

    try:
        weather = {r["district"]: r for r in query_dicts("SELECT * FROM weather_current")}
        accums = {r["district"]: r for r in query_dicts("SELECT * FROM rainfall_accumulations")}

        # Build IDW arrays across all 25 Sri Lanka districts
        dist_pts, dist_temp, dist_rh, dist_r14 = [], [], [], []
        obs_fallback = now.isoformat()
        for d in SRI_LANKA_DISTRICTS:
            dn = d["name"]
            w = weather.get(dn, {})
            ac = accums.get(dn, {})
            if w.get("observed_at"):
                obs_fallback = str(w["observed_at"])
            dist_pts.append([float(d["lat"]), float(d["lon"])])
            dist_temp.append(float(w.get("temperature_c") or 27.5))
            dist_rh.append(float(w.get("humidity_pct") or 75.0))
            r7 = float(ac.get("rain_7d_mm") or 0.0)
            dist_r14.append(float(ac.get("rain_14d_mm") or r7 * 1.6))

        tree = cKDTree(np.asarray(dist_pts, dtype=float))

        # Aggregate all 14,043 GN divisions into ~331 official Sri Lanka DS Divisions
        ds_rows: list[dict[str, Any]] = []
        gn_parquet = settings.analytics_dir / "sri_lanka_gn_master.parquet"
        if gn_parquet.exists():
            df_gn = pd.read_parquet(
                gn_parquet,
                columns=["ds_division", "district", "province", "lat", "lon", "elev_m", "population", "area_km2"],
            )
            grp = (
                df_gn.groupby(["district", "ds_division", "province"], as_index=False)
                .agg(
                    lat=("lat", "mean"),
                    lon=("lon", "mean"),
                    mean_elev_m=("elev_m", "mean"),
                    population=("population", "sum"),
                    area_km2=("area_km2", "sum"),
                    gn_count=("lat", "count"),
                )
            )
            # District mean elevation for lapse-rate adjustment
            dist_mean_elev = df_gn.groupby("district")["elev_m"].mean().to_dict()

            ds_xy = grp[["lat", "lon"]].to_numpy(dtype=float)
            dists, idxs = tree.query(ds_xy, k=4)
            wts = 1.0 / (dists + 0.02) ** 1.5
            wts = wts / wts.sum(axis=1, keepdims=True)

            t_idw = (np.asarray(dist_temp)[idxs] * wts).sum(axis=1)
            rh_idw = (np.asarray(dist_rh)[idxs] * wts).sum(axis=1)
            r14_idw = (np.asarray(dist_r14)[idxs] * wts).sum(axis=1)

            for i, row in enumerate(grp.itertuples(index=False)):
                dn = str(row.district)
                elev = float(row.mean_elev_m) if pd.notna(row.mean_elev_m) else 50.0
                d_elev = float(dist_mean_elev.get(dn, 80.0))
                # Environmental lapse rate (-0.65 C per 100 m) + Urban Heat Island (+0.8 C for dense urban DS > 3,000/km2)
                area = max(0.5, float(row.area_km2 or 1.0))
                pop = int(row.population or 0)
                dens = round(pop / area, 1)
                uhi_c = 0.8 if dens >= 3000.0 else (0.4 if dens >= 1200.0 else 0.0)
                temp_c = round(float(t_idw[i]) - ((elev - d_elev) / 100.0) * 0.65 + uhi_c, 1)
                rh = round(float(rh_idw[i]), 0)
                r14 = round(float(r14_idw[i]), 1)

                # Aedes aegypti thermal suitability peaks at 26-31C, drops sharply in cool hill-country (<20C)
                temp_factor = math.exp(-((temp_c - 28.5) ** 2) / (2.0 * (4.2 ** 2)))
                if r14 < 10.0:
                    rain_factor = r14 / 20.0
                elif r14 <= 180.0:
                    rain_factor = 0.5 + 0.5 * min(1.0, (r14 - 10.0) / 80.0)
                else:
                    rain_factor = max(0.55, 1.0 - (r14 - 180.0) / 500.0)
                rh_factor = min(1.0, max(0.2, (rh - 45.0) / 40.0))
                pop_factor = min(1.0, 0.25 + math.log1p(dens) / 10.5)

                score = int(round(100.0 * (0.34 * temp_factor + 0.30 * rain_factor + 0.14 * rh_factor + 0.22 * pop_factor)))
                lvl = "High" if score >= 75 else ("Moderate" if score >= 55 else "Low")

                ds_rows.append(
                    {
                        "ds_division": str(row.ds_division),
                        "district": dn,
                        "province": str(row.province),
                        "lat": round(float(row.lat), 4),
                        "lon": round(float(row.lon), 4),
                        "mean_elev_m": round(elev, 0),
                        "gn_count": int(row.gn_count),
                        "population": pop,
                        "pop_density_km2": dens,
                        "temperature_c": temp_c,
                        "humidity_pct": rh,
                        "breeding_rain_14d_mm": r14,
                        "dengue_suitability_score": score,
                        "risk_level": lvl,
                        "last_detected_at": str(weather.get(dn, {}).get("observed_at") or obs_fallback),
                        "updated_at": now.isoformat(),
                    }
                )

        ds_rows.sort(key=lambda x: (x["dengue_suitability_score"], x["pop_density_km2"]), reverse=True)
        _save_duckdb_table("dengue_climate_live", "dengue_climate_live.parquet", ds_rows, list(ds_rows[0].keys()))

        meta = {
            "ds_divisions": len(ds_rows),
            "high_suitability_ds": sum(1 for r in ds_rows if r["risk_level"] == "High"),
            "updated_at": now.isoformat(),
        }
        _upsert_dataset(
            db,
            "dengue_climate_suitability",
            "Dengue / Vector-Borne Climate Suitability Index (331 DS Divisions)",
            "hazard",
            "LankaWeather Bio-Climate Model (IDW + Elevation Lapse Rate + National GN Population)",
            2000,
            "hourly",
            "fresh",
            now,
            meta,
        )
        job.status = "success"
        job.finished_at = now
        job.records_processed = len(ds_rows)
        job.details_json = json.dumps(meta)
        db.commit()
        return meta
    finally:
        db.close()


def ingest_space_weather_geomagnetic() -> dict[str, Any]:
    """Ingest live NOAA SWPC Planetary K-index, IMF Bz, and GOES X-ray flux -> official NOAA G & R scales."""
    now = datetime.now(timezone.utc)
    db = SessionLocal()
    job = ProcessingJob(
        job_name="ingest_space_weather_geomagnetic",
        dataset_slug="noaa_swpc_space_weather",
        status="running",
        started_at=now,
    )
    db.add(job)
    db.commit()

    kp_val: float | None = None
    kp_time: str = now.isoformat()
    bz_nt: float | None = None
    xray_flux: float | None = None
    xray_class: str = "A/B (Quiet)"
    errors: list[str] = []

    try:
        with httpx.Client(timeout=15.0) as client:
            try:
                rk = client.get(NOAA_SWPC_KP_URL)
                rk.raise_for_status()
                data = rk.json()
                if isinstance(data, list) and len(data) > 0:
                    last = data[-1]
                    if isinstance(last, dict):
                        raw_kt = str(last.get("time_tag") or now.isoformat()).strip()
                        kp_time = raw_kt if ("Z" in raw_kt or "+" in raw_kt) else f"{raw_kt.replace(' ', 'T')}Z"
                        kp_val = float(last.get("Kp") if last.get("Kp") is not None else last.get("kp_index", 0.0))
                    elif isinstance(last, list) and len(last) >= 2:
                        raw_kt = str(last[0]).strip()
                        kp_time = raw_kt if ("Z" in raw_kt or "+" in raw_kt) else f"{raw_kt.replace(' ', 'T')}Z"
                        kp_val = float(last[1])
            except Exception as exc:
                errors.append(f"Kp: {exc}")

            try:
                rm = client.get(NOAA_SWPC_MAG_URL)
                rm.raise_for_status()
                mdata = rm.json()
                if isinstance(mdata, list) and len(mdata) > 0:
                    for row in reversed(mdata):
                        if isinstance(row, dict) and row.get("bz_gsm") not in (None, ""):
                            bz_nt = round(float(row["bz_gsm"]), 1)
                            break
                        if isinstance(row, list) and len(row) > 3 and row[3] not in (None, ""):
                            bz_nt = round(float(row[3]), 1)
                            break
            except Exception as exc:
                errors.append(f"Mag: {exc}")

            try:
                rx = client.get(NOAA_SWPC_XRAY_URL)
                rx.raise_for_status()
                xdata = rx.json()
                long_ch = [x for x in xdata if x.get("energy") == "0.1-0.8nm" and x.get("flux") is not None]
                if long_ch:
                    xray_flux = float(long_ch[-1]["flux"])
                    if xray_flux >= 1e-4:
                        xray_class = f"X{xray_flux / 1e-4:.1f}"
                    elif xray_flux >= 1e-5:
                        xray_class = f"M{xray_flux / 1e-5:.1f}"
                    elif xray_flux >= 1e-6:
                        xray_class = f"C{xray_flux / 1e-6:.1f}"
                    else:
                        xray_class = "A/B (Quiet)"
            except Exception as exc:
                errors.append(f"Xray: {exc}")

        kp_num = kp_val if kp_val is not None else 0.0
        if kp_num >= 9.0:
            g_scale, risk_lvl = "G5 (Extreme)", "Extreme"
        elif kp_num >= 8.0:
            g_scale, risk_lvl = "G4 (Severe)", "High"
        elif kp_num >= 7.0:
            g_scale, risk_lvl = "G3 (Strong)", "High"
        elif kp_num >= 6.0:
            g_scale, risk_lvl = "G2 (Moderate)", "Moderate"
        elif kp_num >= 5.0:
            g_scale, risk_lvl = "G1 (Minor)", "Moderate"
        else:
            g_scale, risk_lvl = "G0 (Quiet)", "Low"

        if xray_flux is not None and xray_flux >= 1e-3:
            r_scale = "R4–R5 (Severe/Extreme Radio Blackout)"
        elif xray_flux is not None and xray_flux >= 1e-4:
            r_scale = "R3 (Strong Radio Blackout)"
        elif xray_flux is not None and xray_flux >= 5e-5:
            r_scale = "R2 (Moderate Radio Blackout)"
        elif xray_flux is not None and xray_flux >= 1e-5:
            r_scale = "R1 (Minor Radio Blackout)"
        else:
            r_scale = "R0 (Normal HF Radio)"

        if kp_num >= 6.0 or (xray_flux is not None and xray_flux >= 5e-5):
            sl_impact = "Elevated Equatorial Ionospheric Scintillation — GNSS/Aviation & HF Radio Degradation Possible"
        elif kp_num >= 5.0 or (xray_flux is not None and xray_flux >= 1e-5):
            sl_impact = "Minor GNSS Timing Drift & Weak HF Radio Fade on Sunlit Side"
        else:
            sl_impact = "Nominal GNSS, Maritime Comms & Power Grid Conditions"

        row = {
            "kp_index": round(kp_num, 2),
            "g_scale": g_scale,
            "r_scale": r_scale,
            "imf_bz_nt": bz_nt,
            "xray_class": xray_class,
            "risk_level": risk_lvl,
            "sri_lanka_impact": sl_impact,
            "last_detected_at": kp_time,
            "updated_at": now.isoformat(),
        }
        _save_duckdb_table("space_weather_live", "space_weather_live.parquet", [row], list(row.keys()))

        freshness = "fresh" if kp_val is not None else "degraded"
        meta = {**row, "errors": errors}
        _upsert_dataset(
            db,
            "noaa_swpc_space_weather",
            "Geomagnetic & Space Weather Storms (NOAA SWPC)",
            "hazard",
            "NOAA Space Weather Prediction Center (SWPC)",
            100000,
            "3-hourly / 1-min real-time",
            freshness,
            now,
            meta,
        )
        job.status = "success" if kp_val is not None else "partial"
        job.finished_at = now
        job.records_processed = 1
        job.error_message = "; ".join(errors) if errors else None
        job.details_json = json.dumps(meta)
        db.commit()
        return meta
    finally:
        db.close()


def run_all_extended_hazards() -> dict[str, Any]:
    """Run all extended live hazard ingestion pipelines (ground rainfall + marine tide BEFORE flash flood & lightning)."""
    from pipeline.ground_rainfall_ingest import ingest_unified_ground_rainfall

    def _ground_rain_if_stale() -> dict[str, Any]:
        sp = settings.analytics_dir / "ground_rain_summary_live.json"
        if sp.exists() and (time.time() - sp.stat().st_mtime) < 120.0:
            return {"status": "skipped_fresh_within_120s"}
        return ingest_unified_ground_rainfall()

    out: dict[str, Any] = {}
    for name, fn in [
        ("ground_rainfall", _ground_rain_if_stale),
        ("marine_coastal", ingest_marine_and_coastal_hazards),
        ("lightning_flash_flood", ingest_lightning_and_flash_flood),
        ("reservoir_spillway", ingest_reservoir_spillway_risk),
        ("dengue_climate", ingest_dengue_climate_risk),
        ("space_weather", ingest_space_weather_geomagnetic),
    ]:
        try:
            out[name] = fn()
        except Exception as exc:
            logger.exception("Extended hazard job %s failed", name)
            out[name] = {"status": "failed", "error": str(exc)}
    return out


if __name__ == "__main__":
    print(json.dumps(run_all_extended_hazards(), indent=2))
