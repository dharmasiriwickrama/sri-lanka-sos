"""Satellite Power Outage ('Power Breakups') & Sudden Fire Detection API endpoints."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import threading
import time
from typing import Any
from fastapi import APIRouter, Query

from app.db_duckdb import query_dicts
from app.db_sqlite import SessionLocal
from app.geodata import SRI_LANKA_DISTRICTS
from app.models import Dataset
from pipeline.hazards_satellite import (
    ingest_active_fires_firms,
    ingest_power_outage_proxy,
    load_power_outage_areas_geojson,
)

router = APIRouter(prefix="/hazards", tags=["Satellite Power Outages & Sudden Fires"])


def _dataset_status(slug: str) -> dict[str, Any]:
    db = SessionLocal()
    try:
        ds = db.query(Dataset).filter_by(slug=slug).first()
        if not ds:
            return {"last_updated_at": None, "freshness_status": "unknown", "metadata": {}}
        meta = json.loads(ds.metadata_json) if ds.metadata_json else {}
        return {
            "last_updated_at": ds.last_updated_at.isoformat() if ds.last_updated_at else None,
            "freshness_status": ds.freshness_status,
            "metadata": meta,
        }
    finally:
        db.close()


@router.get("/fires")
def active_fires(
    district: str | None = Query(default=None),
    geojson: bool = Query(default=False),
) -> dict[str, Any]:
    """Live/cached NASA FIRMS (VIIRS 375m & MODIS 1km) active thermal anomalies over Sri Lanka."""
    if district:
        rows = query_dicts(
            "SELECT * FROM active_fires WHERE LOWER(district) = LOWER(?) ORDER BY frp_mw DESC NULLS LAST",
            [district.strip()],
        )
    else:
        rows = query_dicts("SELECT * FROM active_fires ORDER BY frp_mw DESC NULLS LAST")

    # Enforce strict rolling 24h freshness filter at read time so expired detections never appear
    cutoff_24h = datetime.now(timezone.utc) - timedelta(hours=24)
    fresh_rows: list[dict[str, Any]] = []
    for r in rows:
        acq_d = str(r.get("acq_date") or "").strip()
        acq_t = str(r.get("acq_time_utc") or "0000").strip().zfill(4)
        if acq_d:
            try:
                acq_dt = datetime.strptime(f"{acq_d} {acq_t}", "%Y-%m-%d %H%M").replace(tzinfo=timezone.utc)
                if acq_dt < cutoff_24h:
                    continue
            except ValueError:
                pass
        fresh_rows.append(r)
    rows = fresh_rows

    if geojson:
        return {
            "type": "FeatureCollection",
            "count": len(rows),
            "features": [
                {
                    "type": "Feature",
                    "properties": r,
                    "geometry": {"type": "Point", "coordinates": [float(r["lon"]), float(r["lat"])]},
                }
                for r in rows
            ],
        }

    fire_status = _dataset_status("nasa_firms_active_fires")
    return {
        "product_type": "satellite_active_fire_thermal_anomalies",
        "sources": [
            "NASA FIRMS VIIRS S-NPP (375m)",
            "NASA FIRMS VIIRS NOAA-20 (375m)",
            "NASA FIRMS VIIRS NOAA-21 (375m)",
            "NASA FIRMS MODIS C6.1 (1km)",
        ],
        "auto_refresh_minutes": 30,
        "last_updated_at": fire_status["last_updated_at"],
        "freshness_status": fire_status["freshness_status"],
        "burn_scar_verification": {
            "sensor": "Sentinel-2 L2A (10m/20m)",
            "NBR_formula": "(B08 - B12) / (B08 + B12)",
            "dNBR_formula": "NBR_pre - NBR_post (>0.27 moderate-low burn, >0.44 moderate-high burn)",
        },
        "scientific_caveat": (
            "Thermal anomalies may include agricultural burning (chena), industrial heat sources, or waste fires. "
            "Cloud cover blocks infrared detection. Not an official Fire Service dispatch feed."
        ),
        "count": len(rows),
        "items": rows,
    }


@router.post("/fires/refresh")
def refresh_fires() -> dict[str, Any]:
    """Manually refresh NASA FIRMS 24h active thermal anomalies for Sri Lanka."""
    return ingest_active_fires_firms()


@router.post("/power-outages/refresh")
def refresh_power_outages() -> dict[str, Any]:
    """Manually refresh NASA CMR VIIRS Black Marble granule index & district visibility QC."""
    return ingest_power_outage_proxy()


@router.post("/refresh")
def refresh_all_satellite_hazards() -> dict[str, Any]:
    """Manually refresh both NASA FIRMS fires and NASA VIIRS Black Marble power-outage proxy."""
    return {
        "fires": ingest_active_fires_firms(),
        "power_outages": ingest_power_outage_proxy(),
    }


@router.get("/power-outages")
def power_outages_proxy(district: str | None = Query(default=None)) -> dict[str, Any]:
    """Satellite nighttime-light power-breakup proxy monitoring (Live NASA GIBS NOAA-20 VIIRS DNB + CMR NRT)."""
    po_status = _dataset_status("viirs_black_marble_ntl")
    meta = po_status["metadata"]
    latest_granules = meta.get("latest_cmr_granules", [])

    items: list[dict[str, Any]] = []
    try:
        if district:
            items = query_dicts(
                "SELECT * FROM power_outage_proxy_live WHERE LOWER(district) = LOWER(?) ORDER BY radiance_drop_pct DESC NULLS LAST",
                [district.strip()],
            )
        else:
            items = query_dicts("SELECT * FROM power_outage_proxy_live ORDER BY radiance_drop_pct DESC NULLS LAST")
        items.sort(
            key=lambda r: (
                float(r.get("blackout_area_km2") or 0.0),
                float(r.get("dimmed_area_km2") or 0.0),
                float(r.get("radiance_drop_pct") or -999.0),
            ),
            reverse=True,
        )
    except Exception:
        items = []

    if not items:
        weather = {r["district"]: r for r in query_dicts("SELECT * FROM weather_current")}
        for d in SRI_LANKA_DISTRICTS:
            if district and d["name"].lower() != district.strip().lower():
                continue
            w = weather.get(d["name"], {})
            cloud_pct = w.get("cloud_cover_pct")
            if cloud_pct is not None and float(cloud_pct) >= 65.0:
                visibility_qc = "cloud_obscured"
            elif cloud_pct is not None:
                visibility_qc = "clear_for_viirs_overpass"
            else:
                visibility_qc = "unknown"
            items.append(
                {
                    "district_code": d["code"],
                    "district": d["name"],
                    "province": d["province"],
                    "lat": d["lat"],
                    "lon": d["lon"],
                    "current_cloud_cover_pct": cloud_pct,
                    "viirs_visibility_qc": visibility_qc,
                    "viirs_image_date": None,
                    "latest_ntl_dn": None,
                    "baseline_ntl_dn": None,
                    "radiance_drop_pct": None,
                    "outage_proxy_status": "awaiting_viirs_granule",
                    "observed_at": w.get("observed_at"),
                }
            )

    areas_fc = load_power_outage_areas_geojson()
    area_sum = areas_fc.get("summary") or {}

    return {
        "product_type": "satellite_nighttime_light_power_outage_proxy",
        "sensor": area_sum.get("sensor") or "NASA NOAA-20 + NOAA-21 VIIRS BRDF Black Marble (610m Dual-Sat) + 01:30 AM Clear-Sky Mask",
        "native_resolution_m": 500,
        "overpass_local_time": "~01:00–01:50 Asia/Colombo (NOAA-20 + NOAA-21 nighttime passes)",
        "auto_refresh_minutes": 60,
        "viirs_image_date": meta.get("viirs_image_date") or area_sum.get("viirs_image_date"),
        "detected_at_utc": meta.get("detected_at_utc") or area_sum.get("detected_at_utc"),
        "detected_at_slst": meta.get("detected_at_slst") or area_sum.get("detected_at_slst"),
        "baseline_dates_used": meta.get("baseline_dates_used") or area_sum.get("baseline_dates_used", []),
        "gibs_tile_url_template": meta.get("gibs_tile_url_template"),
        "last_updated_at": po_status["last_updated_at"],
        "freshness_status": po_status["freshness_status"],
        "latest_cmr_granules": latest_granules[:3],
        "areas_geojson_endpoint": "/api/v1/hazards/power-outages/areas",
        "total_blackout_area_km2": float(meta.get("total_blackout_area_km2") or area_sum.get("total_blackout_area_km2") or 0.0),
        "total_dimmed_area_km2": float(meta.get("total_dimmed_area_km2") or area_sum.get("total_dimmed_area_km2") or 0.0),
        "outage_zones_count": int(meta.get("outage_zones_count") or area_sum.get("outage_zones_count") or 0),
        "dimmed_zones_count": int(meta.get("dimmed_zones_count") or area_sum.get("dimmed_zones_count") or 0),
        "dual_satellite_confirmed_zones": int(meta.get("dual_satellite_confirmed_zones") or area_sum.get("dual_satellite_confirmed_zones") or 0),
        "rejected_single_sat_artifacts": int(meta.get("rejected_single_sat_artifacts") or area_sum.get("rejected_single_sat_artifacts") or 0),
        "cloud_obscured_elec_area_km2": float(
            meta.get("cloud_obscured_elec_area_km2") or area_sum.get("cloud_obscured_elec_area_km2") or 0.0
        ),
        "detection_methodology": {
            "baseline": "4-week same-weekday moon-free BRDF NOAA-20 VIIRS median (-7, -14, -21, -28 days) + temporal stability CV <= 0.45",
            "dual_satellite_cross_check": "Independent NOAA-21 VIIRS BRDF pass (~50 min apart) confirms sustained blackouts & rejects single-pass artifacts",
            "electrified_settlement_gate": "Sri Lanka coastline clipped + baseline >= 32 DN + inhabited/built-up GN division overlap (>= 2% built-up or >= 300 pop)",
            "cloud_mask": "Simultaneous ~01:30 AM NASA VIIRS Clear-Sky Confidence Night >= 78% with 1.2 km cloud-edge erosion buffer",
            "anomaly_threshold": "Blackout area: drop >= 45%, >= 24 DN & Z >= 2.2 (>= 2.2 km2); Dimmed area: 30-45% drop & Z >= 1.6 (>= 2.9 km2)",
            "gee_extractor": "backend/pipeline/satellite_power_fire_gee.py",
        },
        "scientific_caveat": (
            "Dual-satellite VIIRS Day/Night Band detects sustained nighttime (~01:00–01:50 SLST) large-area illumination drops under clear skies only. "
            "Cloud-obscured electrified regions are explicitly separated as gray polygons. Cannot detect short daytime cuts; "
            "NOT an official CEB/LECO outage feed."
        ),
        "count": len(items),
        "items": items,
    }


_POWER_AREAS_BG_LOCK = threading.Lock()
_POWER_AREAS_BG_LAST_START = 0.0


def _trigger_power_areas_bg_refresh() -> None:
    """Kick off a non-blocking single-flight background VIIRS extraction so GET /power-outages/areas never blocks."""
    global _POWER_AREAS_BG_LAST_START
    now_mono = time.monotonic()
    with _POWER_AREAS_BG_LOCK:
        if now_mono - _POWER_AREAS_BG_LAST_START < 120.0:
            return
        _POWER_AREAS_BG_LAST_START = now_mono

    def _worker() -> None:
        try:
            ingest_power_outage_proxy()
        except Exception:
            pass

    threading.Thread(target=_worker, name="viirs-blackout-areas-bg", daemon=True).start()


@router.get("/power-outages/areas")
def power_outage_satellite_areas(
    include_cloud_mask: bool = Query(default=True, description="Include 01:30 AM cloud-obscured electrified areas"),
    district: str | None = Query(default=None, description="Optional district filter"),
) -> dict[str, Any]:
    """Return real pixel-vectorized 610m NASA NOAA-20 VIIRS blackout, dimmed, and cloud-obscured polygons."""
    fc = load_power_outage_areas_geojson()
    fc_sum = fc.get("summary") or {}
    if (not fc.get("features") and not fc_sum.get("viirs_image_date")) or not fc_sum.get("detected_at_slst"):
        _trigger_power_areas_bg_refresh()

    feats = list(fc.get("features") or [])
    if not include_cloud_mask:
        feats = [f for f in feats if (f.get("properties") or {}).get("status") != "cloud_obscured"]
    if district:
        d_low = district.strip().lower()
        feats = [f for f in feats if str((f.get("properties") or {}).get("district") or "").strip().lower() == d_low]

    return {
        "type": "FeatureCollection",
        "summary": fc.get("summary") or {},
        "count": len(feats),
        "features": feats,
    }
