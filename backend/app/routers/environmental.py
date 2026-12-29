"""Environmental & Satellite Intelligence endpoints (Soil Moisture, Sentinel-1, Sentinel-2, Terrain)."""
from __future__ import annotations

from typing import Any
from fastapi import APIRouter, Query

from app.db_duckdb import query_dicts
from app.geodata import SRI_LANKA_DISTRICTS, get_district_by_name

router = APIRouter(tags=["Environmental & Satellite"])


@router.get("/soil-moisture/latest")
def soil_moisture_latest(district: str | None = Query(default=None)) -> dict[str, Any]:
    if district:
        d = get_district_by_name(district)
        rows = query_dicts("SELECT * FROM soil_moisture WHERE district = ?", [d["name"]]) if d else []
    else:
        rows = query_dicts("SELECT * FROM soil_moisture ORDER BY sm_rootzone_m3m3 DESC NULLS LAST")

    ditwah_smap = query_dicts(
        """
        SELECT district,
               ROUND(AVG(Raw_SMAP_Moisture), 4) AS ditwah_event_smap_mean,
               ROUND(MAX(Raw_SMAP_Moisture), 4) AS ditwah_event_smap_max,
               COUNT(*) AS sample_count
        FROM ditwah_landslides_clean
        GROUP BY district
        """
    )
    smap_map = {r["district"]: r for r in ditwah_smap}
    for r in rows:
        extra = smap_map.get(r["district"], {})
        r["ditwah_event_smap_mean_m3m3"] = extra.get("ditwah_event_smap_mean")
        r["ditwah_event_smap_max_m3m3"] = extra.get("ditwah_event_smap_max")

    return {
        "source": "NASA SMAP SPL4SMGP (9 km) / Open-Meteo Soil Moisture Model",
        "native_resolution_m": 9000,
        "units": "m3/m3 (volumetric water content)",
        "resolution_note": "Native 9 km EASE-Grid 2.0 scale preserved; do not interpret as field-level soil probe measurements.",
        "count": len(rows),
        "items": rows,
    }


@router.get("/satellite/sentinel1")
def satellite_sentinel1() -> dict[str, Any]:
    """Sentinel-1 GRD VV/VH monitoring metadata and surface-change disclaimer."""
    return {
        "sensor": "Copernicus Sentinel-1A/1C C-band SAR (IW GRD)",
        "polarizations": ["VV", "VH"],
        "native_resolution_m": 10,
        "revisit_days": "6-12 days",
        "stac_endpoint": "https://planetarycomputer.microsoft.com/api/stac/v1/collections/sentinel-1-grd",
        "processing_status": "catalog_configured",
        "important_scientific_note": (
            "SAR VV/VH backscatter changes indicate potential surface roughness, moisture, or vegetation disturbances. "
            "Radar backscatter change alone MUST NOT be treated as a confirmed landslide event without optical or field verification."
        ),
        "monitored_corridors": [
            {"corridor": "Central Highlands (Kandy / Nuwara Eliya / Matale)", "priority": "High", "polarizations": ["VV", "VH"]},
            {"corridor": "Sabaragamuwa Escarpment (Ratnapura / Kegalle)", "priority": "High", "polarizations": ["VV", "VH"]},
            {"corridor": "Uva Slopes (Badulla / Haldummulla)", "priority": "High", "polarizations": ["VV", "VH"]},
            {"corridor": "Kelani & Kalu River Floodplains", "priority": "High", "polarizations": ["VV", "VH"]},
        ],
    }


@router.get("/satellite/sentinel2")
def satellite_sentinel2() -> dict[str, Any]:
    """Sentinel-2 L2A NDVI & Bare Soil Index (BSI) environmental indicators."""
    stats = query_dicts(
        """
        SELECT district,
               province,
               COUNT(*) AS sample_count,
               ROUND(AVG(Raw_NDVI), 4) AS mean_ndvi,
               ROUND(MIN(Raw_NDVI), 4) AS min_ndvi,
               ROUND(MAX(Raw_NDVI), 4) AS max_ndvi,
               ROUND(AVG(1.0 - Raw_NDVI), 4) AS mean_bare_exposure_proxy
        FROM ditwah_landslides_clean
        GROUP BY district, province
        ORDER BY mean_ndvi ASC
        """
    )
    return {
        "sensor": "Copernicus Sentinel-2 L2A Surface Reflectance",
        "native_resolution_m": 10,
        "cloud_masking": "Scene Classification Layer (SCL) cloud & shadow masking",
        "formulas": {
            "NDVI": "(B08 - B04) / (B08 + B04)",
            "BSI": "((B11 + B04) - (B08 + B02)) / ((B11 + B04) + (B08 + B02)) [B11 resampled 20m -> 10m bilinear]",
        },
        "data_note": (
            "District NDVI statistics below are aggregated from QC-cleaned Cyclone Ditwah sample extractions "
            "(note: source research NDVI values were clamped to [0, 1]; production Sentinel-2 L2A retains [-1, +1])."
        ),
        "count": len(stats),
        "items": stats,
    }


@router.get("/terrain")
def terrain_overview(district: str | None = Query(default=None)) -> dict[str, Any]:
    """Terrain elevation, slope, and aspect from ALOS AW3D30 / SRTM DSM."""
    ditwah_terrain = {
        r["district"]: r
        for r in query_dicts(
            """
            SELECT district,
                   ROUND(AVG(Raw_SRTM_Elevation), 1) AS sample_elev_mean_m,
                   ROUND(MAX(Raw_SRTM_Elevation), 1) AS sample_elev_max_m,
                   ROUND(AVG(Raw_Slope_Value), 2) AS sample_slope_mean_deg,
                   ROUND(MAX(Raw_Slope_Value), 2) AS sample_slope_max_deg,
                   ROUND(AVG(Raw_Aspect), 1) AS sample_aspect_mean_deg
            FROM ditwah_landslides_clean
            GROUP BY district
            """
        )
    }

    items = []
    for d in SRI_LANKA_DISTRICTS:
        if district and d["name"].lower() != district.strip().lower():
            continue
        t = ditwah_terrain.get(d["name"], {})
        items.append(
            {
                "district_code": d["code"],
                "district": d["name"],
                "province": d["province"],
                "mean_elevation_m": t.get("sample_elev_mean_m") or d["mean_elev_m"],
                "max_sampled_elevation_m": t.get("sample_elev_max_m"),
                "mean_slope_deg": t.get("sample_slope_mean_deg") or d["mean_slope_deg"],
                "max_sampled_slope_deg": t.get("sample_slope_max_deg"),
                "mean_aspect_deg": t.get("sample_aspect_mean_deg"),
            }
        )

    return {
        "source": "JAXA ALOS AW3D30 / NASA SRTM GL1",
        "elevation_model_type": "DSM (Digital Surface Model — includes forest canopy and structures, not bare-earth DTM)",
        "native_resolution_m": 30,
        "analytical_crs": "EPSG:5234 (Kandawala / Sri Lanka Grid)",
        "count": len(items),
        "items": items,
    }
