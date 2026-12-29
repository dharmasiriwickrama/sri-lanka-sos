"""Live Sri Lanka River Water Levels, Flood Stage Outlook, Major/Medium Reservoirs, and Mahaweli WMS Predictions."""
from __future__ import annotations

from typing import Any
from fastapi import APIRouter, Query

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
