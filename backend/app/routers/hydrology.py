"""Live Sri Lanka River Water Levels, Flood Stage Outlook, Major/Medium Reservoirs, and Mahaweli WMS Predictions."""
from __future__ import annotations

from pathlib import Path
import json
from typing import Any
from fastapi import APIRouter, HTTPException, Query

from app.db_duckdb import query_dicts
from app.services.flood_footprints import compute_realistic_flood_footprints
from pipeline.hydrology_ingest import run_all_hydrology_ingestion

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
                "source": "Google Flood Hub / GloFAS (ECMWF Copernicus Emergency Management Service)",
                "resolution": "~5 km river reach",
                "latency": "Daily 7-day ensemble",
                "status": "Recommended Next Integration",
            },
        ]
    }


@router.get("/flood-footprints")
def live_flood_footprints() -> dict[str, Any]:
    """Terrain-derived (HAND + 14,043 GN DEM/slope + 40 live river gauges) organic floodplain inundation footprints
    with observation timestamp, hydrograph trend (Rising/Peaking/Receding), depth & severity, flood source,
    and full administrative & river-basin context.
    """
    return compute_realistic_flood_footprints()


@router.post("/refresh")
def refresh_hydrology() -> dict[str, Any]:
    """Manually refresh Irrigation Dept river gauges, Major/Medium reservoirs, and Mahaweli WMS PDF."""
    return run_all_hydrology_ingestion()


_BASINS_DATA_DIR = Path(__file__).resolve().parents[2] / "data" / "basins"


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
    index_path = _BASINS_DATA_DIR / "index.json"
    if not index_path.exists():
        return {"count": 0, "updated_at_utc": None, "basins": []}

    with open(index_path, "r", encoding="utf-8") as fh:
        index_data = json.load(fh)

    try:
        live_gauges = query_dicts("SELECT * FROM river_gauges_live")
    except Exception:
        live_gauges = []
    try:
        navy_incidents = query_dicts("SELECT * FROM navy_flood_incidents_live")
    except Exception:
        navy_incidents = []

    basins_out: list[dict[str, Any]] = []
    for item in index_data.get("basins", []):
        bkey = item["basin_key"]
        summary_path = _BASINS_DATA_DIR / bkey / "basin_summary.json"
        if not summary_path.exists():
            continue
        with open(summary_path, "r", encoding="utf-8") as fh:
            bundle = json.load(fh)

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
                "hydrograph_trend": matched.get("hydrograph_trend", "Steady") if matched else "Steady",
                "delta_24h_m": matched.get("delta_24h_m", 0.0) if matched else 0.0,
                "rate_of_rise_m_per_hr": matched.get("rate_of_rise_m_per_hr", 0.0) if matched else 0.0,
                "live_station_rain_mm": matched.get("station_rain_mm") if matched else None,
                "navy_open_gates_in_district": matched.get("navy_open_gates_in_district", 0) if matched else 0,
                "active_navy_incidents_in_basin": len(basin_incidents),
                "upstream_routed_rise_m": matched.get("upstream_routed_rise_m", 0.0) if matched else 0.0,
                "routing_eta_summary": matched.get("routing_eta_summary", "") if matched else "",
                "live_status": live_stage_str,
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

    return {
        "count": len(basins_out),
        "updated_at_utc": index_data.get("updated_at_utc"),
        "methodology": "30m Copernicus GLO-30 HAND + ISRIC SoilGrids/ESA WorldCover SCS-CN + Sentinel-1 SAR Spatial-CV ML",
        "basins": basins_out,
    }


@router.get("/basin-models/{basin_key}/geojson")
def basin_model_stage_geojson(
    basin_key: str,
    stage: str = Query(default="major_flood_4m", pattern="^(minor_flood_2m|major_flood_4m|critical_flood_6m)$"),
) -> dict[str, Any]:
    """Return simplified WGS84 30m HAND flood inundation polygon for a basin and river stage."""
    safe_key = "".join(c for c in basin_key if c.isalnum() or c in ("_", "-"))
    gj_path = _BASINS_DATA_DIR / safe_key / f"fluvial_extent_{stage}.geojson"
    if not gj_path.exists():
        raise HTTPException(status_code=404, detail=f"GeoJSON not found for basin '{safe_key}' stage '{stage}'")
    with open(gj_path, "r", encoding="utf-8") as fh:
        return json.load(fh)


@router.get("/navy-floodms")
def live_navy_floodms() -> dict[str, Any]:
    """Live Sri Lanka Navy FloodMS (floodms.navy.lk) 18-basin 7-day river hydrograph trends,
    reservoirs with open spill gates, and active crowdsourced flood incidents.
    """
    try:
        trends = query_dicts("SELECT * FROM navy_river_trends_live ORDER BY delta_24h_m DESC NULLS LAST")
    except Exception:
        trends = []
    try:
        reservoirs = query_dicts(
            "SELECT * FROM navy_reservoirs_live WHERE open_gates > 0 OR LOWER(risk_level) = 'overflow' "
            "ORDER BY is_fresh_48h DESC, open_gates DESC, water_level_pct DESC NULLS LAST LIMIT 60"
        )
    except Exception:
        reservoirs = []
    try:
        incidents = query_dicts("SELECT * FROM navy_flood_incidents_live ORDER BY observed_at DESC")
    except Exception:
        incidents = []

    fresh_open_gates = [r for r in reservoirs if r.get("is_fresh_48h") and int(r.get("open_gates") or 0) > 0]
    rising_stations = [t for t in trends if t.get("hydrograph_trend") in ("Rising", "Peaking")]

    return {
        "source": "Sri Lanka Navy Flood Management System (https://floodms.navy.lk/)",
        "river_stations_count": len(trends),
        "rising_or_peaking_count": len(rising_stations),
        "fresh_open_gate_reservoirs_count": len(fresh_open_gates),
        "active_incidents_count": len(incidents),
        "river_trends": trends,
        "spillway_reservoirs": reservoirs,
        "active_incidents": incidents,
    }
