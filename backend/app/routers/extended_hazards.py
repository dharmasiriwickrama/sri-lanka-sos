"""API Router for Extended Sri Lanka Hazards (7 Live Hazards):
- Lightning & Severe Thunderstorms
- Reservoir Spillway & Dam Release Risk
- Urban Flash Flood / Drainage Overflow
- Coastal High Waves, Rip Currents & Storm Surge
- Coastal Erosion & Marine Oil-Spill / Algal Bloom Watch
- Dengue / Vector-Borne Climate Outbreak Risk
- Geomagnetic / Space Weather Storms
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import threading
import time
from typing import Any
from fastapi import APIRouter, Query
import httpx

from app.config import settings
from app.db_duckdb import query_dicts
from app.db_sqlite import SessionLocal
from app.models import Dataset
from app.services.intelligence import get_gn_division_ml_risks
from pipeline.extended_hazards_ingest import parse_reservoir_report_date, run_all_extended_hazards

SLST = timezone(timedelta(hours=5, minutes=30))

router = APIRouter(prefix="/hazards/extended", tags=["Extended Multi-Hazard Intelligence"])

COLOMBO_FIR_AIRSPACE_URL = "https://radar.cricoracle.site/api/sri-lanka/airspace-summary"
_AVIATION_CACHE: dict[str, Any] = {"fetched_at": None, "data": None}
_AVIATION_BG_LOCK = threading.Lock()
_AVIATION_BG_RUNNING = False
_EXTENDED_ALL_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}
_URBAN_GN_HAS_BUILTUP_COL: dict[str, Any] = {"checked_at": 0.0, "has_col": False}


def _urban_gn_where_sql() -> str:
    """Defensive runtime filter ensuring ONLY Urban / Town GNs (never rural villages) appear in Urban Flash Flood."""
    now_m = time.monotonic()
    if (now_m - float(_URBAN_GN_HAS_BUILTUP_COL["checked_at"])) > 120.0:
        try:
            cols = query_dicts("DESCRIBE urban_flash_flood_gn_live")
            col_names = {str(c.get("column_name") or "").lower() for c in cols}
            _URBAN_GN_HAS_BUILTUP_COL["has_col"] = "esa_builtup_pct" in col_names
        except Exception:
            _URBAN_GN_HAS_BUILTUP_COL["has_col"] = False
        _URBAN_GN_HAS_BUILTUP_COL["checked_at"] = now_m
    if _URBAN_GN_HAS_BUILTUP_COL["has_col"]:
        return "(COALESCE(esa_builtup_pct, 0) >= 15.0 OR COALESCE(pop_density_km2, 0) >= 1500.0 OR recurring_hotspot = TRUE)"
    return "(COALESCE(pop_density_km2, 0) >= 1500.0 OR recurring_hotspot = TRUE)"


def _ds_meta(slug: str) -> dict[str, Any]:
    db = SessionLocal()
    try:
        ds = db.query(Dataset).filter_by(slug=slug).first()
        if not ds:
            return {"last_updated_at": None, "freshness_status": "unknown", "metadata": {}}
        return {
            "last_updated_at": ds.last_updated_at.isoformat() if ds.last_updated_at else None,
            "freshness_status": ds.freshness_status,
            "metadata": json.loads(ds.metadata_json) if ds.metadata_json else {},
        }
    finally:
        db.close()


def _safe_query(sql: str) -> list[dict[str, Any]]:
    try:
        return query_dicts(sql)
    except Exception:
        return []


def _read_analytics_json(filename: str, default: dict[str, Any]) -> dict[str, Any]:
    p = settings.analytics_dir / filename
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            pass
    return default


@router.get("/lightning")
def lightning_risk() -> dict[str, Any]:
    rows = _safe_query("SELECT * FROM lightning_risk_live ORDER BY lightning_risk_score DESC")
    ds_rows = _safe_query("SELECT * FROM lightning_risk_ds_live ORDER BY lightning_risk_score DESC, cape_24h_peak_jkg DESC")
    st = _ds_meta("lightning_urban_flash_flood")
    av_wx = _read_analytics_json(
        "sri_lanka_sigmet_metar_live.json",
        {"sigmet_count": 0, "ts_sigmet_count": 0, "active_sigmets": [], "metars": [], "tafs": []},
    )
    live_strikes = _read_analytics_json(
        "meteo_lightning_strikes_live.json",
        {"count_60m": 0, "land_strikes_60m": 0, "cg_strikes_60m": 0, "land_cg_strikes_60m": 0, "count_6h": 0, "strikes": []},
    )
    meteo_warnings = _read_analytics_json("meteo_public_warnings_live.json", {"count": 0, "warnings": []})
    return {
        "product_type": "lightning_severe_thunderstorm_risk_ds_level",
        "is_official_warning": False,
        "source_resolution_m": 9000,
        "coarse_source_downscaled": True,
        "last_detected_at": rows[0]["last_detected_at"] if rows else st["last_updated_at"],
        "last_updated_at": st["last_updated_at"],
        "elevated_count": sum(1 for r in rows if r.get("risk_level") in ("Moderate", "High", "Extreme")),
        "high_district_count": sum(1 for r in rows if r.get("risk_level") in ("High", "Extreme")),
        "active_now_3h_districts": sum(1 for r in rows if r.get("now_3h_risk_level") in ("High", "Extreme")),
        "count": len(rows),
        "items": rows,
        "ds_count": len(ds_rows),
        "ds_elevated_count": sum(1 for r in ds_rows if r.get("risk_level") in ("Moderate", "High", "Extreme")),
        "ds_high_count": sum(1 for r in ds_rows if r.get("risk_level") in ("High", "Extreme")),
        "ds_active_now_3h_count": sum(1 for r in ds_rows if r.get("now_3h_risk_level") in ("High", "Extreme")),
        "ds_items": ds_rows,
        "aviation_weather": av_wx,
        "live_strikes": live_strikes,
        "meteo_warnings": meteo_warnings,
        "disclaimer": (
            "Coincident hour-by-hour Cloud-to-Ground lightning & squall screening (~9 km ECMWF/GFS downscaled to 339 DS divisions) "
            "fused with live Sri Lanka Met Dept lightning strike detections, official Colombo FIR (VCCF) SIGMETs & airport METAR/TAF ground truth."
        ),
    }


def _filter_recent_spillway_rows(rows: list[dict[str, Any]], max_age_days: int = 1) -> list[dict[str, Any]]:
    """Dynamically verify every reservoir row's report date is <= max_age_days old in SLST."""
    today_slst = datetime.now(SLST).date()
    out: list[dict[str, Any]] = []
    for r in rows:
        if r.get("is_recent") is False:
            continue
        dt_val = r.get("last_detected_at") or r.get("report_date")
        _, age_days, _ = parse_reservoir_report_date(dt_val, today_slst)
        if age_days is not None and 0 <= age_days <= max_age_days:
            out.append(r)
    return out


@router.get("/reservoir-spillway")
def reservoir_spillway_risk() -> dict[str, Any]:
    rows = _safe_query("SELECT * FROM reservoir_spillway_live ORDER BY spill_risk_score DESC, est_downstream_rise_m DESC, storage_pct DESC")
    recent_rows = _filter_recent_spillway_rows(rows, max_age_days=1)
    st = _ds_meta("reservoir_spillway_risk")
    latest_dt = max((str(r.get("last_detected_at") or "") for r in recent_rows), default=None) or st["last_updated_at"]
    runtime_excluded = max(0, len(rows) - len(recent_rows))
    return {
        "product_type": "reservoir_spillway_dam_release_risk",
        "is_official_warning": False,
        "last_detected_at": latest_dt,
        "last_updated_at": st["last_updated_at"],
        "stale_excluded_count": max(int(st["metadata"].get("stale_excluded_count") or 0), runtime_excluded),
        "spilling_or_high_count": sum(1 for r in recent_rows if int(r.get("spill_risk_score") or 0) >= 80),
        "downstream_impact_count": sum(1 for r in recent_rows if float(r.get("est_downstream_rise_m") or 0.0) > 0.0),
        "count": len(recent_rows),
        "items": recent_rows,
        "disclaimer": (
            "Recent (<=24-36h SLST) Mahaweli WMS & Irrigation Dept reservoir storage levels coupled with downstream river gauges; "
            "outdated dam reports (>=2 days old) are excluded. Official spill releases are issued by Irrigation Dept & MASL."
        ),
    }


@router.get("/urban-flash-flood")
def urban_flash_flood_risk(limit: int = Query(default=100, ge=1, le=500)) -> dict[str, Any]:
    urban_cond = _urban_gn_where_sql()
    rows = _safe_query("SELECT * FROM urban_flash_flood_live ORDER BY drainage_risk_score DESC")
    gn_rows = _safe_query(
        f"SELECT * FROM urban_flash_flood_gn_live WHERE {urban_cond} "
        f"ORDER BY drainage_risk_score DESC, urban_runoff_3h_mm DESC, pop_density_km2 DESC LIMIT {int(limit)}"
    )
    gn_stats = _safe_query(
        "SELECT COUNT(*) AS total, "
        "SUM(CASE WHEN risk_level IN ('Moderate','High','Extreme') THEN 1 ELSE 0 END) AS elevated, "
        "SUM(CASE WHEN risk_level IN ('High','Extreme') THEN 1 ELSE 0 END) AS high_extreme, "
        "SUM(CASE WHEN risk_level = 'Extreme' THEN 1 ELSE 0 END) AS extreme_only "
        f"FROM urban_flash_flood_gn_live WHERE {urban_cond}"
    )
    gn_total = int(gn_stats[0]["total"]) if gn_stats else 0
    gn_elev = int(gn_stats[0]["elevated"] or 0) if gn_stats else 0
    gn_high_ext = int(gn_stats[0]["high_extreme"] or 0) if gn_stats else 0
    gn_ext = int(gn_stats[0]["extreme_only"] or 0) if gn_stats else 0
    st = _ds_meta("lightning_urban_flash_flood")
    gr_summary = _read_analytics_json(
        "ground_rain_summary_live.json",
        {"total_gauges": 0, "active_gauges": 0, "districts_covered": 0, "sources": []},
    )
    return {
        "product_type": "urban_flash_flood_drainage_overflow_urban_gn_only",
        "is_official_warning": False,
        "urban_only_filter": "ESA WorldCover Built-Up >= 15% OR Pop. Density >= 1,500/km2 OR Municipal Drainage Hotspot (Villages Excluded)",
        "last_detected_at": rows[0]["last_detected_at"] if rows else st["last_updated_at"],
        "last_updated_at": st["last_updated_at"],
        "elevated_count": sum(1 for r in rows if r.get("risk_level") in ("Moderate", "High", "Extreme")),
        "count": len(rows),
        "items": rows,
        "gn_total": gn_total,
        "gn_elevated_count": gn_elev,
        "gn_high_extreme_count": gn_high_ext,
        "gn_extreme_count": gn_ext,
        "gn_items": gn_rows,
        "ground_rain_summary": gr_summary,
        "disclaimer": (
            "Urban/Town GNs only (rural villages excluded; ESA built-up >= 15% or >= 1,500/km2) — Urban SCS-CN runoff fused with "
            "live ground rain gauges (NBRO + Met Dept ARG/3h + Navy/Irrig), 75-pt hourly rain grid, coastal tide lock, river backwater & 30m HAND."
        ),
    }


@router.get("/urban-flash-flood/gn")
def urban_flash_flood_gn(
    q: str | None = Query(default=None),
    district: str | None = Query(default=None),
    limit: int = Query(default=120, ge=1, le=500),
) -> dict[str, Any]:
    """Search Urban Flash Flood / Drainage Overflow risk across Urban & Town GN divisions only (villages excluded)."""
    where_clauses: list[str] = [_urban_gn_where_sql()]
    params: list[Any] = []
    if district:
        where_clauses.append("LOWER(district) = LOWER(?)")
        params.append(district.strip())
    if q:
        pat = f"%{q.strip().lower()}%"
        where_clauses.append("(LOWER(gn_division) LIKE ? OR LOWER(ds_division) LIKE ? OR LOWER(district) LIKE ?)")
        params.extend([pat, pat, pat])
    where_sql = f"WHERE {' AND '.join(where_clauses)}"
    try:
        items = query_dicts(
            f"SELECT * FROM urban_flash_flood_gn_live {where_sql} ORDER BY drainage_risk_score DESC, urban_runoff_3h_mm DESC, pop_density_km2 DESC LIMIT ?",
            params + [limit],
        )
    except Exception:
        items = []
    return {
        "product_type": "urban_flash_flood_gn_search_urban_only",
        "is_official_warning": False,
        "count": len(items),
        "items": items,
    }


@router.get("/coastal-waves")
def coastal_waves_risk() -> dict[str, Any]:
    rows = _safe_query("SELECT * FROM coastal_waves_live ORDER BY wave_24h_peak_m DESC")
    st = _ds_meta("marine_coastal_hazards")
    return {
        "product_type": "coastal_high_waves_rip_currents_storm_surge",
        "is_official_warning": False,
        "last_detected_at": rows[0]["last_detected_at"] if rows else st["last_updated_at"],
        "last_updated_at": st["last_updated_at"],
        "elevated_count": sum(1 for r in rows if r.get("risk_level") in ("Moderate", "High")),
        "count": len(rows),
        "items": rows,
        "disclaimer": "Open-Meteo Marine (ECMWF WAM/CMEMS) wave & surge screening. Follow Dept. of Meteorology naval & fishing advisories.",
    }


@router.get("/coastal-erosion")
def coastal_erosion_marine_watch() -> dict[str, Any]:
    rows = _safe_query("SELECT * FROM coastal_erosion_marine_live ORDER BY wave_energy_kw_m DESC")
    st = _ds_meta("marine_coastal_hazards")
    return {
        "product_type": "coastal_erosion_oil_spill_algal_bloom_watch",
        "is_official_warning": False,
        "last_detected_at": rows[0]["last_detected_at"] if rows else st["last_updated_at"],
        "last_updated_at": st["last_updated_at"],
        "elevated_count": sum(1 for r in rows if r.get("erosion_risk_level") in ("Moderate", "High") or r.get("algal_bloom_risk") == "Elevated"),
        "count": len(rows),
        "items": rows,
        "disclaimer": "Wave-energy erosion index, SST/runoff algal suitability, and shipping-corridor watch. Follow MEPA Sri Lanka for official marine pollution alerts.",
    }


@router.get("/dengue")
def dengue_climate_risk(
    q: str | None = Query(default=None),
    district: str | None = Query(default=None),
    limit: int = Query(default=350, ge=1, le=500),
) -> dict[str, Any]:
    rows = _safe_query("SELECT * FROM dengue_climate_live ORDER BY dengue_suitability_score DESC, pop_density_km2 DESC")
    if district:
        t = district.strip().lower()
        rows = [r for r in rows if str(r.get("district", "")).lower() == t]
    if q:
        t = q.strip().lower()
        rows = [
            r for r in rows
            if t in str(r.get("ds_division", "")).lower() or t in str(r.get("district", "")).lower()
        ]
    st = _ds_meta("dengue_climate_suitability")
    return {
        "product_type": "dengue_vector_climate_suitability_ds_level",
        "is_official_warning": False,
        "last_detected_at": rows[0]["last_detected_at"] if rows else st["last_updated_at"],
        "last_updated_at": st["last_updated_at"],
        "high_suitability_count": sum(1 for r in rows if r.get("risk_level") == "High"),
        "count": len(rows),
        "items": rows[:limit],
        "disclaimer": "DS-division climatic Aedes aegypti vector suitability index (IDW rain, lapse-adjusted temp, humidity, pop density) — NOT an official Epidemiology Unit Sri Lanka dengue case count.",
    }


@router.get("/space-weather")
def space_weather_storms() -> dict[str, Any]:
    rows = _safe_query("SELECT * FROM space_weather_live LIMIT 1")
    st = _ds_meta("noaa_swpc_space_weather")
    item = rows[0] if rows else None
    return {
        "product_type": "geomagnetic_space_weather_storms",
        "is_official_warning": False,
        "last_detected_at": item["last_detected_at"] if item else st["last_updated_at"],
        "last_updated_at": st["last_updated_at"],
        "current": item,
        "disclaimer": "Live NOAA SWPC Kp-index, solar wind IMF Bz, and GOES X-ray flux monitoring for Sri Lanka GNSS, aviation, and HF radio resilience.",
    }


def _empty_aviation_payload(now: datetime, err_msg: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "product_type": "colombo_fir_airspace_emergencies",
        "is_official_warning": False,
        "region": "Colombo FIR (VCCF) - Sri Lanka Air Traffic Control Region",
        "fir_code": "VCCF",
        "last_detected_at": None,
        "last_updated_at": now.isoformat(),
        "summary": {
            "total_aircraft": 0,
            "on_ground": 0,
            "airborne": 0,
            "missed_signals": 0,
            "severe_weather_warning": 0,
            "radio_disturbances": 0,
            "emergencies_and_alerts": 0,
        },
        "on_ground": {"count": 0, "flight_numbers": [], "aircraft": []},
        "airborne": {"count": 0, "flight_numbers": [], "aircraft": []},
        "missed_signals": {"count": 0, "flight_numbers": [], "aircraft": []},
        "severe_weather_warning": {"count": 0, "flight_numbers": [], "aircraft": []},
        "radio_disturbances": {"count": 0, "flight_numbers": [], "aircraft": []},
        "emergencies_and_alerts": {"count": 0, "flight_numbers": [], "aircraft": []},
    }
    if err_msg:
        out["error"] = err_msg
    return out


def _refresh_aviation_sync(timeout_s: float = 6.0) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    try:
        r = httpx.get(COLOMBO_FIR_AIRSPACE_URL, timeout=timeout_s, follow_redirects=True)
        r.raise_for_status()
        raw = r.json()
        ts_utc = raw.get("timestamp_utc") or now.isoformat()
        payload = {
            "product_type": "colombo_fir_airspace_emergencies",
            "is_official_warning": False,
            "region": raw.get("region") or "Colombo FIR (VCCF) - Sri Lanka Air Traffic Control Region",
            "fir_code": raw.get("fir_code") or "VCCF",
            "last_detected_at": ts_utc,
            "last_updated_at": now.isoformat(),
            "summary": raw.get("summary") or {},
            "on_ground": raw.get("on_ground") or {"count": 0, "flight_numbers": [], "aircraft": []},
            "airborne": raw.get("airborne") or {"count": 0, "flight_numbers": [], "aircraft": []},
            "missed_signals": raw.get("missed_signals") or {"count": 0, "flight_numbers": [], "aircraft": []},
            "severe_weather_warning": raw.get("severe_weather_warning") or {"count": 0, "flight_numbers": [], "aircraft": []},
            "radio_disturbances": raw.get("radio_disturbances") or {"count": 0, "flight_numbers": [], "aircraft": []},
            "emergencies_and_alerts": raw.get("emergencies_and_alerts") or {"count": 0, "flight_numbers": [], "aircraft": []},
            "disclaimer": "Live ADS-B airspace & aviation hazard screening for Colombo FIR (VCCF) via radar.cricoracle.site. Not an official AASL / CAASL ATC bulletin.",
        }
        _AVIATION_CACHE["fetched_at"] = now
        _AVIATION_CACHE["data"] = payload
        return payload
    except Exception as exc:
        if _AVIATION_CACHE["data"] is not None:
            return _AVIATION_CACHE["data"]
        return _empty_aviation_payload(now, str(exc))


def _trigger_aviation_bg_refresh() -> None:
    """Single-flight non-blocking refresh of external aviation feed so /extended/all never blocks initial page load."""
    global _AVIATION_BG_RUNNING
    with _AVIATION_BG_LOCK:
        if _AVIATION_BG_RUNNING:
            return
        _AVIATION_BG_RUNNING = True

    def _worker() -> None:
        global _AVIATION_BG_RUNNING
        try:
            _refresh_aviation_sync(timeout_s=6.0)
        finally:
            with _AVIATION_BG_LOCK:
                _AVIATION_BG_RUNNING = False

    threading.Thread(target=_worker, name="vccf-aviation-bg", daemon=True).start()


def _get_aviation_nonblocking() -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    fetched = _AVIATION_CACHE["fetched_at"]
    if fetched is None or (now - fetched).total_seconds() >= 30:
        _trigger_aviation_bg_refresh()
    if _AVIATION_CACHE["data"] is not None:
        return _AVIATION_CACHE["data"]
    return _empty_aviation_payload(now)


@router.get("/aviation")
def colombo_fir_airspace_emergencies() -> dict[str, Any]:
    """Live Colombo FIR (VCCF) Sri Lanka Air Traffic Control Region aircraft emergencies & airspace alerts."""
    now = datetime.now(timezone.utc)
    if (
        _AVIATION_CACHE["fetched_at"] is not None
        and (now - _AVIATION_CACHE["fetched_at"]).total_seconds() < 30
        and _AVIATION_CACHE["data"] is not None
    ):
        return _AVIATION_CACHE["data"]
    return _refresh_aviation_sync(timeout_s=6.0)


@router.get("/ground-rainfall")
def unified_ground_rainfall(
    district: str | None = Query(default=None),
    basin: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=500),
) -> dict[str, Any]:
    """Unified Sri Lanka ground rain gauge mesh (NBRO 251 + Met Dept 114 ARG + 24 Synoptic + Irrigation/Navy) + Met Dept public warnings."""
    summary = _read_analytics_json(
        "ground_rain_summary_live.json",
        {"total_gauges": 0, "active_gauges": 0, "districts_covered": 0, "sources": []},
    )
    meteo_warnings = _read_analytics_json("meteo_public_warnings_live.json", {"count": 0, "warnings": []})
    basins = _safe_query("SELECT * FROM basin_ground_rainfall_live ORDER BY p90_rain_24h_mm DESC, max_rain_24h_mm DESC")

    clauses = ["is_active = TRUE"]
    params: list[Any] = []
    if district:
        clauses.append("LOWER(district) = LOWER(?)")
        params.append(district.strip())
    if basin:
        clauses.append("LOWER(basin) LIKE LOWER(?)")
        params.append(f"%{basin.strip()}%")
    where_sql = f"WHERE {' AND '.join(clauses)}"
    try:
        gauges = query_dicts(
            f"SELECT * FROM ground_rain_gauges_live {where_sql} ORDER BY rain_24h_mm DESC NULLS LAST, rain_1h_mm DESC NULLS LAST LIMIT ?",
            params + [limit],
        )
    except Exception:
        gauges = []

    return {
        "product_type": "unified_sri_lanka_ground_rainfall_mesh",
        "is_official_warning": False,
        "summary": summary,
        "meteo_warnings": meteo_warnings,
        "basin_summary": basins,
        "count": len(gauges),
        "gauges": gauges,
    }


@router.get("/all")
def all_extended_hazards() -> dict[str, Any]:
    """Single-call bundle returning all extended live hazards for the dashboard (45s TTL cache, non-blocking aviation)."""
    now_m = time.monotonic()
    cached = _EXTENDED_ALL_CACHE["data"]
    if cached is not None and (now_m - float(_EXTENDED_ALL_CACHE["ts"])) < 45.0:
        # Refresh aviation pointer if background thread has populated newer ADS-B data
        av_now = _get_aviation_nonblocking()
        if av_now is not cached.get("aviation"):
            cached = {**cached, "aviation": av_now}
            _EXTENDED_ALL_CACHE["data"] = cached
        return cached

    bundle = {
        "lightning": lightning_risk(),
        "reservoir_spillway": reservoir_spillway_risk(),
        "urban_flash_flood": urban_flash_flood_risk(limit=100),
        "coastal_waves": coastal_waves_risk(),
        "coastal_erosion": coastal_erosion_marine_watch(),
        "dengue": dengue_climate_risk(q=None, district=None, limit=350),
        "space_weather": space_weather_storms(),
        "aviation": _get_aviation_nonblocking(),
        "ground_rainfall": unified_ground_rainfall(district=None, basin=None, limit=40),
    }
    _EXTENDED_ALL_CACHE["ts"] = now_m
    _EXTENDED_ALL_CACHE["data"] = bundle
    return bundle


@router.post("/refresh")
def refresh_extended_hazards() -> dict[str, Any]:
    """Manually refresh all 7 extended live hazard feeds."""
    _EXTENDED_ALL_CACHE["ts"] = 0.0
    _EXTENDED_ALL_CACHE["data"] = None
    _URBAN_GN_HAS_BUILTUP_COL["checked_at"] = 0.0
    return run_all_extended_hazards()


@router.get("/affected-gns")
def affected_gn_divisions(
    hazard: str = Query(default="reservoir_spillway"),
    limit: int = Query(default=1000, ge=1, le=5000),
) -> dict[str, Any]:
    """Return all affected GN divisions for Spillway, River Floods, Landslides, or Urban Flash Floods."""
    import numpy as np
    import pandas as pd
    from scipy.spatial import cKDTree

    h = hazard.strip().lower()
    items: list[dict[str, Any]] = []

    if h == "landslides":
        gns, _ = get_gn_division_ml_risks(limit=5000)
        for g in gns:
            if g.get("dynamic_risk_level") in ("Very High", "High"):
                items.append(
                    {
                        "code": g.get("gn_code", ""),
                        "name": g.get("name", ""),
                        "ds_division": g.get("ds_division", ""),
                        "district": g.get("district", ""),
                        "level": g.get("dynamic_risk_level", "High"),
                        "metric": f"{(float(g.get('dynamic_risk_score') or 0) * 100):.1f}% Risk • Slope {g.get('slope_deg')}° • 48h {g.get('rain_48h_mm') or 0}mm",
                    }
                )
    elif h == "urban_flash_flood":
        urban_cond = _urban_gn_where_sql()
        rows = _safe_query(
            f"SELECT * FROM urban_flash_flood_gn_live WHERE {urban_cond} AND risk_level IN ('Extreme','High','Moderate') "
            f"ORDER BY drainage_risk_score DESC, urban_runoff_3h_mm DESC LIMIT {int(limit)}"
        )
        for r in rows:
            items.append(
                {
                    "code": r.get("gn_code", ""),
                    "name": r.get("gn_division", ""),
                    "ds_division": r.get("ds_division", ""),
                    "district": r.get("district", ""),
                    "level": r.get("risk_level", "Moderate"),
                    "metric": f"Score {r.get('drainage_risk_score')}/100 • 1h {r.get('rain_1h_peak_mm')}mm • Runoff {r.get('urban_runoff_3h_mm')}mm • HAND {r.get('hand_m')}m",
                }
            )
    elif h in ("reservoir_spillway", "rivers"):
        gn_parquet = settings.analytics_dir / "sri_lanka_gn_master.parquet"
        if gn_parquet.exists():
            df_gn = pd.read_parquet(
                gn_parquet,
                columns=["gn_code", "name", "ds_division", "district", "lat", "lon", "elev_m", "slope_deg"],
            )
            if h == "reservoir_spillway":
                sp_rows = _filter_recent_spillway_rows(
                    _safe_query("SELECT * FROM reservoir_spillway_live WHERE spill_risk_score >= 80"),
                    max_age_days=1,
                )
                dist_res: dict[str, list[str]] = {}
                for sr in sp_rows:
                    d = str(sr.get("district") or "")
                    if d:
                        lbl = f"{sr.get('reservoir')} ({sr.get('receiving_river_basin') or ''})"
                        dist_res.setdefault(d, []).append(lbl)
                if dist_res:
                    sub = df_gn[df_gn["district"].isin(dist_res.keys()) & (df_gn["slope_deg"] <= 5.0)].copy()
                    # Prioritize lowest elevation / valley floor GNs per district
                    sub["dist_p35_elev"] = sub.groupby("district")["elev_m"].transform(lambda s: np.percentile(s.dropna(), 35) if len(s.dropna()) else 50.0)
                    lowland = sub[sub["elev_m"] <= sub["dist_p35_elev"]].sort_values(by=["elev_m", "slope_deg"])
                    for row in lowland.head(limit).itertuples(index=False):
                        res_list = ", ".join(dist_res.get(str(row.district), [])[:2])
                        items.append(
                            {
                                "code": str(row.gn_code),
                                "name": str(row.name),
                                "ds_division": str(row.ds_division),
                                "district": str(row.district),
                                "level": "Downstream Flood Watch",
                                "metric": f"Downstream of {res_list} • Elev {round(float(row.elev_m), 1)}m • Slope {round(float(row.slope_deg), 1)}°",
                            }
                        )
            else:
                g_rows = _safe_query(
                    "SELECT gauge, basin, district, lat, lon, current_stage, water_level_m FROM river_gauges_live WHERE current_stage != 'Normal'"
                )
                valid_g = [g for g in g_rows if g.get("lat") is not None and g.get("lon") is not None]
                if valid_g:
                    tree = cKDTree(df_gn[["lat", "lon"]].to_numpy(dtype=float))
                    seen_codes: set[str] = set()
                    for g in valid_g:
                        idxs = tree.query_ball_point([float(g["lat"]), float(g["lon"])], r=0.10)
                        local = df_gn.iloc[idxs]
                        lowland = local[local["slope_deg"] <= 5.5].sort_values(by=["elev_m", "slope_deg"]).head(80)
                        for row in lowland.itertuples(index=False):
                            code = str(row.gn_code)
                            if code in seen_codes:
                                continue
                            seen_codes.add(code)
                            items.append(
                                {
                                    "code": code,
                                    "name": str(row.name),
                                    "ds_division": str(row.ds_division),
                                    "district": str(row.district),
                                    "level": str(g.get("current_stage") or "Alert"),
                                    "metric": f"{g.get('gauge')} ({g.get('basin')}: {g.get('water_level_m')}m) • Elev {round(float(row.elev_m), 1)}m",
                                }
                            )

    return {
        "hazard": h,
        "count": len(items),
        "items": items[:limit],
    }
