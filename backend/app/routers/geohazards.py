"""Earthquakes (Sri Lanka & Indian Ocean), Tsunami Threat Monitor, and Air Quality (CEA aq.cea.lk + CAMS) API endpoints."""
from __future__ import annotations

import json
from typing import Any
from fastapi import APIRouter, Query

from app.db_duckdb import query_dicts
from app.db_sqlite import SessionLocal
from app.models import Dataset
from pipeline.geohazards_aq_ingest import ingest_air_quality, ingest_cyclone_risk, ingest_earthquakes_and_tsunami

router = APIRouter(tags=["Earthquakes, Tsunami & Air Quality"])


def _get_dataset_meta(slug: str) -> dict[str, Any]:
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


@router.get("/earthquakes")
def list_earthquakes(sri_lanka_only: bool = Query(default=False)) -> dict[str, Any]:
    """Live earthquakes in Sri Lanka (30d, M>=2.0) and full Indian Ocean basin incl. Java–Sunda Trench & Makran (52E-130E)."""
    try:
        if sri_lanka_only:
            rows = query_dicts("SELECT * FROM earthquakes_live WHERE in_sri_lanka = TRUE ORDER BY event_time_utc DESC")
        else:
            rows = query_dicts("SELECT * FROM earthquakes_live ORDER BY event_time_utc DESC")
    except Exception:
        rows = []

    st = _get_dataset_meta("emsc_usgs_earthquakes_tsunami")
    sl_rows = [r for r in rows if r.get("in_sri_lanka")]
    return {
        "product_type": "live_seismic_monitoring",
        "sources": st["metadata"].get("sources", ["EMSC", "USGS"]),
        "auto_refresh_minutes": 5,
        "last_updated_at": st["last_updated_at"],
        "freshness_status": st["freshness_status"],
        "sri_lanka_count_30d": len(sl_rows),
        "indian_ocean_count": len(rows),
        "count": len(rows),
        "items": rows,
        "disclaimer": "Real-time seismic feed from EMSC/USGS. Follow GSMB Sri Lanka for official local seismic bulletins.",
    }


@router.get("/tsunami")
def tsunami_threat_status() -> dict[str, Any]:
    """Indian Ocean tsunami threat screening for Sri Lanka (Sumatra-Andaman & Makran subduction zones)."""
    try:
        rows = query_dicts(
            "SELECT * FROM earthquakes_live ORDER BY magnitude DESC, event_time_utc DESC LIMIT 15"
        )
    except Exception:
        rows = []

    st = _get_dataset_meta("emsc_usgs_earthquakes_tsunami")
    overall = st["metadata"].get("tsunami_overall_status", "No Threat")
    significant = [r for r in rows if float(r.get("magnitude") or 0.0) >= 5.5]
    return {
        "product_type": "tsunami_threat_indicator",
        "overall_threat_level": overall,
        "is_official_warning": False,
        "monitored_subduction_zones": ["Sumatra-Andaman Trench", "Java Trench", "Makran Subduction Zone", "Carlsberg Ridge"],
        "screening_criteria": "Flags M>=6.2 shallow (<60-70 km) Indian Ocean quakes with estimated wave travel time at ~750 km/h.",
        "last_updated_at": st["last_updated_at"],
        "significant_events_count": len(significant),
        "recent_ocean_events": rows[:10],
        "disclaimer": (
            "Automated seismic-tsunami screening indicator only. NOT an official tsunami warning. "
            "Always follow official Department of Meteorology Sri Lanka, DMC, and IOTWMS/PTWC warnings."
        ),
    }


@router.get("/air-quality")
def air_quality_sri_lanka(district: str | None = Query(default=None)) -> dict[str, Any]:
    """Live Air Quality across all 25 Sri Lanka districts (CEA aq.cea.lk station registry + Copernicus CAMS AQI/PM2.5/PM10)."""
    try:
        if district:
            rows = query_dicts(
                "SELECT * FROM air_quality_live WHERE LOWER(district) = LOWER(?) ORDER BY us_aqi DESC NULLS LAST",
                [district.strip()],
            )
        else:
            rows = query_dicts("SELECT * FROM air_quality_live ORDER BY us_aqi DESC NULLS LAST")
    except Exception:
        rows = []

    st = _get_dataset_meta("sri_lanka_air_quality")
    meta = st["metadata"]
    return {
        "product_type": "sri_lanka_air_quality",
        "cea_portal_url": meta.get("cea_portal_url", "https://aq.cea.lk/"),
        "cea_portal_status": meta.get("cea_portal_status", "unknown"),
        "cea_official_stations_count": meta.get("cea_official_stations_count", 0),
        "cea_stations": meta.get("cea_stations", []),
        "model_source": meta.get("model_source", "Copernicus CAMS Global Air Quality via Open-Meteo"),
        "auto_refresh_minutes": 30,
        "last_updated_at": st["last_updated_at"],
        "freshness_status": st["freshness_status"],
        "count": len(rows),
        "items": rows,
        "disclaimer": (
            "Official CEA Sri Lanka station registry sourced from https://aq.cea.lk/ (whose internal sensor API requires browser session auth / returns HTTP 401 to external servers). "
            "Live hourly 25-district AQI, PM2.5, PM10, NO2, O3, SO2, and CO readings are provided by Copernicus CAMS via Open-Meteo."
        ),
    }


@router.get("/cyclone")
def cyclone_risk_sri_lanka() -> dict[str, Any]:
    """Live Bay of Bengal / Arabian Sea Tropical Cyclone & Sri Lanka low-pressure/gale wind risk monitor."""
    try:
        cyclones = query_dicts("SELECT * FROM cyclones_live ORDER BY distance_to_sl_km ASC")
    except Exception:
        cyclones = []
    try:
        wrows = query_dicts(
            "SELECT district, pressure_hpa, wind_speed_kmh, observed_at FROM weather_current"
        )
    except Exception:
        wrows = []
    try:
        frows = query_dicts(
            "SELECT district, MAX(wind_speed_max_kmh) AS peak_wind_7d_kmh, SUM(rainfall_mm) AS total_rain_7d_mm FROM weather_forecasts GROUP BY district"
        )
    except Exception:
        frows = []

    pressures = [float(r["pressure_hpa"]) for r in wrows if r.get("pressure_hpa") is not None]
    winds = [float(r["wind_speed_kmh"]) for r in wrows if r.get("wind_speed_kmh") is not None]
    fc_winds = [float(r["peak_wind_7d_kmh"]) for r in frows if r.get("peak_wind_7d_kmh") is not None]
    fc_rains = [float(r["total_rain_7d_mm"]) for r in frows if r.get("total_rain_7d_mm") is not None]

    min_pressure = round(min(pressures), 1) if pressures else None
    pressure_anomaly_hpa = round(min_pressure - 1011.0, 1) if min_pressure is not None else None
    max_wind = round(max(winds), 1) if winds else None
    peak_fc_wind = round(max(fc_winds), 1) if fc_winds else None
    max_7d_rain = round(max(fc_rains), 1) if fc_rains else None
    min_pressure_dist = min(wrows, key=lambda r: float(r["pressure_hpa"]) if r.get("pressure_hpa") is not None else 9999.0)["district"] if pressures else None
    max_wind_dist = max(wrows, key=lambda r: float(r["wind_speed_kmh"]) if r.get("wind_speed_kmh") is not None else -1.0)["district"] if winds else None
    max_rain_dist = max(frows, key=lambda r: float(r["total_rain_7d_mm"]) if r.get("total_rain_7d_mm") is not None else -1.0)["district"] if fc_rains else None

    # Cyclogenesis & Gale Watch Score (0-100): combines MSLP deficit, peak wind, 7d rainfall & active GDACS proximity
    p_def = max(0.0, 1011.0 - (min_pressure or 1011.0))
    gale_score = min(
        100,
        int(
            p_def * 4.5
            + max(0.0, (max(max_wind or 0.0, peak_fc_wind or 0.0) - 25.0) * 1.1)
            + max(0.0, ((max_7d_rain or 0.0) - 80.0) * 0.15)
            + (40.0 if cyclones and float(cyclones[0]["distance_to_sl_km"]) <= 1200.0 else 0.0)
        ),
    )

    # Official IMD North Indian Ocean Cyclone Intensity Scale based on peak wind (km/h)
    ref_wind = max(max_wind or 0.0, peak_fc_wind or 0.0)
    if ref_wind >= 222:
        imd_class = "Super Cyclonic Storm"
    elif ref_wind >= 118:
        imd_class = "Very Severe Cyclonic Storm"
    elif ref_wind >= 89:
        imd_class = "Severe Cyclonic Storm"
    elif ref_wind >= 62:
        imd_class = "Cyclonic Storm"
    elif ref_wind >= 50:
        imd_class = "Deep Depression"
    elif ref_wind >= 31:
        imd_class = "Depression / Squally"
    else:
        imd_class = "Normal / Low Pressure Area"

    nearest_dist = float(cyclones[0]["distance_to_sl_km"]) if cyclones else None
    if cyclones and nearest_dist is not None and nearest_dist <= 800.0:
        risk_level = f"High (Active Cyclone Nearby • {imd_class})"
    elif cyclones and nearest_dist is not None and nearest_dist <= 1600.0:
        risk_level = f"Elevated (Bay of Bengal System • {imd_class})"
    elif (min_pressure is not None and min_pressure <= 1002.0) or ref_wind >= 62.0:
        risk_level = f"Watch ({imd_class})"
    elif (min_pressure is not None and min_pressure <= 1006.0) or ref_wind >= 45.0:
        risk_level = f"Moderate ({imd_class})"
    else:
        risk_level = "Low (No Active Cyclone)"

    st = _get_dataset_meta("gdacs_cyclone_risk")
    return {
        "product_type": "cyclone_and_severe_wind_risk",
        "risk_level": risk_level,
        "imd_classification": imd_class,
        "is_official_warning": False,
        "active_cyclones_count": len(cyclones),
        "active_cyclones": cyclones,
        "sri_lanka_atmosphere": {
            "min_pressure_hpa": min_pressure,
            "pressure_anomaly_hpa": pressure_anomaly_hpa,
            "min_pressure_district": min_pressure_dist,
            "max_current_wind_kmh": max_wind,
            "max_wind_district": max_wind_dist,
            "forecast_7d_peak_wind_kmh": peak_fc_wind,
            "forecast_7d_max_rain_mm": max_7d_rain,
            "max_rain_district": max_rain_dist,
            "cyclogenesis_gale_score": gale_score,
        },
        "last_updated_at": st["last_updated_at"],
        "freshness_status": st["freshness_status"],
        "disclaimer": (
            "Automated cyclone risk indicator from GDACS (UN/EC) and live MSLP/wind observations. "
            "NOT an official Department of Meteorology Sri Lanka / RSMC New Delhi cyclone warning."
        ),
    }


@router.post("/geohazards/refresh")
def refresh_geohazards_and_aq() -> dict[str, Any]:
    """Manually refresh live Earthquakes, Tsunami status, Cyclone risk, and Air Quality."""
    return {
        "earthquakes_tsunami": ingest_earthquakes_and_tsunami(),
        "air_quality": ingest_air_quality(),
        "cyclone": ingest_cyclone_risk(),
    }
