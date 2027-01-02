"""Geospatial Map Layers, Metadata, Location Search, and District/DS/GN Analytics endpoints."""
from __future__ import annotations

import json
import time
from typing import Any
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.config import settings
from app.db_duckdb import query_dicts
from app.db_sqlite import get_db
from app.geodata import (
    SAMPLE_DS_DIVISIONS,
    SAMPLE_GN_DIVISIONS,
    SRI_LANKA_DISTRICTS,
    build_districts_geojson,
    build_rivers_geojson,
    build_watersheds_geojson,
)
from app.models import Dataset, RasterAsset
from app.services.intelligence import (
    get_district_flood_susceptibility,
    get_district_landslide_monitoring,
    get_gn_division_ml_risks,
)

router = APIRouter(tags=["Geospatial & Analytics"])
_GN_DEFAULT_TTL_CACHE: dict[int, tuple[float, dict[str, Any]]] = {}


@router.get("/map/layers")
def map_layers() -> dict[str, Any]:
    return {
        "crs_display": "EPSG:3857",
        "crs_interchange": "EPSG:4326",
        "sri_lanka_bounds": [79.50, 5.85, 81.95, 9.90],
        "layers": [
            {
                "id": "districts",
                "name": "Sri Lanka Districts (Live Weather & Risk)",
                "type": "geojson",
                "endpoint": "/api/v1/map/geojson/districts",
                "default_visible": True,
                "default_opacity": 0.72,
                "metrics": ["rain_24h_mm", "temperature_c", "sm_rootzone_m3m3", "static_susceptibility_score", "dynamic_risk_score", "terrain_flood_susceptibility"],
            },
            {
                "id": "ditwah_landslides",
                "name": "Cyclone Ditwah Landslide Inventory (QC)",
                "type": "geojson",
                "endpoint": "/api/v1/landslide/inventory?only_landslides=true&limit=1500",
                "default_visible": True,
                "default_opacity": 0.85,
            },
            {
                "id": "rivers",
                "name": "Major Sri Lanka River Networks",
                "type": "geojson",
                "endpoint": "/api/v1/map/geojson/rivers",
                "default_visible": True,
                "default_opacity": 0.80,
            },
            {
                "id": "watersheds",
                "name": "Major River Basins / Watersheds",
                "type": "geojson",
                "endpoint": "/api/v1/map/geojson/watersheds",
                "default_visible": False,
                "default_opacity": 0.35,
            },
        ],
    }


@router.get("/map/metadata")
def map_metadata(db: Session = Depends(get_db)) -> dict[str, Any]:
    datasets = db.query(Dataset).order_by(Dataset.category, Dataset.slug).all()
    rasters = db.query(RasterAsset).order_by(RasterAsset.processed_at.desc()).limit(20).all()
    return {
        "datasets": [
            {
                "slug": d.slug,
                "name": d.name,
                "category": d.category,
                "provider": d.provider,
                "license": d.license,
                "native_resolution_m": d.native_resolution_m,
                "temporal_resolution": d.temporal_resolution,
                "crs": d.crs,
                "last_observed_at": d.last_observed_at.isoformat() if d.last_observed_at else None,
                "last_updated_at": d.last_updated_at.isoformat(),
                "freshness_status": d.freshness_status,
            }
            for d in datasets
        ],
        "raster_assets": [
            {
                "id": r.id,
                "storage_uri": r.storage_uri,
                "asset_type": r.asset_type,
                "crs": r.crs,
                "bbox": json.loads(r.bbox_json),
                "resolution_m": r.resolution_m,
                "observed_at": r.observed_at.isoformat(),
                "processed_at": r.processed_at.isoformat(),
                "version": r.version,
                "qc_status": r.qc_status,
            }
            for r in rasters
        ],
    }


@router.get("/map/geojson/{layer_id}")
def map_geojson(layer_id: str) -> dict[str, Any]:
    if layer_id == "districts":
        weather = {r["district"]: r for r in query_dicts("SELECT * FROM weather_current")}
        accum = {r["district"]: r for r in query_dicts("SELECT * FROM rainfall_accumulations")}
        soil = {r["district"]: r for r in query_dicts("SELECT * FROM soil_moisture")}
        ls = {r["district"]: r for r in get_district_landslide_monitoring()}
        fl = {r["district"]: r for r in get_district_flood_susceptibility()}

        merged: dict[str, dict[str, Any]] = {}
        for d in SRI_LANKA_DISTRICTS:
            n = d["name"]
            w = weather.get(n, {})
            a = accum.get(n, {})
            s = soil.get(n, {})
            l = ls.get(n, {})
            f = fl.get(n, {})
            merged[n] = {
                "temperature_c": w.get("temperature_c"),
                "relative_humidity_pct": w.get("relative_humidity_pct"),
                "wind_speed_kmh": w.get("wind_speed_kmh"),
                "pressure_hpa": w.get("pressure_hpa"),
                "cloud_cover_pct": w.get("cloud_cover_pct"),
                "rain_24h_mm": a.get("rain_24h_mm"),
                "rain_48h_mm": a.get("rain_48h_mm"),
                "rain_7d_mm": a.get("rain_7d_mm"),
                "sm_surface_m3m3": s.get("sm_surface_m3m3"),
                "sm_rootzone_m3m3": s.get("sm_rootzone_m3m3"),
                "static_susceptibility_score": l.get("static_susceptibility_score"),
                "static_susceptibility_level": l.get("static_susceptibility_level"),
                "dynamic_risk_score": l.get("dynamic_risk_score"),
                "dynamic_risk_level": l.get("dynamic_risk_level"),
                "historical_ditwah_landslides": l.get("historical_ditwah_landslides", 0),
                "terrain_flood_susceptibility": f.get("terrain_flood_susceptibility"),
                "terrain_susceptibility_level": f.get("terrain_susceptibility_level"),
                "observed_at": w.get("observed_at"),
            }
        return build_districts_geojson(merged)
    if layer_id == "rivers":
        if settings.gpkg_path.exists():
            import geopandas as gpd
            try:
                gdf_r = gpd.read_file(settings.gpkg_path, layer="rivers")
                if not gdf_r.empty:
                    return json.loads(gdf_r.to_json())
            except Exception:
                pass
        return build_rivers_geojson()
    if layer_id == "watersheds":
        return build_watersheds_geojson()
    if layer_id == "gn_divisions":
        items, total = get_gn_division_ml_risks(limit=600)
        return {
            "type": "FeatureCollection",
            "total_gn_national": total,
            "count": len(items),
            "features": [
                {
                    "type": "Feature",
                    "id": g["gn_code"],
                    "properties": g,
                    "geometry": {"type": "Point", "coordinates": [float(g["lon"]), float(g["lat"])]},
                }
                for g in items
            ],
        }
    raise HTTPException(status_code=404, detail=f"Unknown map layer '{layer_id}'")


@router.get("/location/search")
def location_search(q: str = Query(min_length=1, max_length=80)) -> dict[str, Any]:
    term = q.strip().lower()
    results: list[dict[str, Any]] = []
    for d in SRI_LANKA_DISTRICTS:
        if term in d["name"].lower() or term in d["province"].lower() or term in d["code"].lower():
            results.append({"type": "district", "name": d["name"], "province": d["province"], "code": d["code"], "lat": d["lat"], "lon": d["lon"]})
    for ds in SAMPLE_DS_DIVISIONS:
        if term in ds["name"].lower() or term in ds["district"].lower():
            results.append({"type": "ds_division", "name": ds["name"], "district": ds["district"], "code": ds["ds_code"], "lat": ds["lat"], "lon": ds["lon"]})
    gn_hits = query_dicts(
        """
        SELECT gn_code, name, ds_division, district, lat, lon
        FROM sri_lanka_gn_master
        WHERE LOWER(name) LIKE LOWER(?) OR LOWER(ds_division) LIKE LOWER(?) OR LOWER(gn_code) LIKE LOWER(?)
        LIMIT 20
        """,
        [f"%{term}%", f"%{term}%", f"%{term}%"],
    )
    if gn_hits:
        for gn in gn_hits:
            results.append({"type": "gn_division", "name": gn["name"], "ds_division": gn["ds_division"], "district": gn["district"], "code": gn["gn_code"], "lat": gn["lat"], "lon": gn["lon"]})
    else:
        for gn in SAMPLE_GN_DIVISIONS:
            if term in gn["name"].lower() or term in gn["ds_division"].lower():
                results.append({"type": "gn_division", "name": gn["name"], "ds_division": gn["ds_division"], "district": gn["district"], "code": gn["gn_code"], "lat": gn["lat"], "lon": gn["lon"]})
    return {"query": q, "count": len(results), "items": results[:25]}


@router.get("/analytics/district")
def analytics_district(district: str | None = Query(default=None)) -> dict[str, Any]:
    weather = {r["district"]: r for r in query_dicts("SELECT * FROM weather_current")}
    accum = {r["district"]: r for r in query_dicts("SELECT * FROM rainfall_accumulations")}
    soil = {r["district"]: r for r in query_dicts("SELECT * FROM soil_moisture")}
    ls = {r["district"]: r for r in get_district_landslide_monitoring()}
    fl = {r["district"]: r for r in get_district_flood_susceptibility()}

    items = []
    for d in SRI_LANKA_DISTRICTS:
        if district and d["name"].lower() != district.strip().lower():
            continue
        n = d["name"]
        items.append(
            {
                **d,
                "weather": weather.get(n),
                "rainfall": accum.get(n),
                "soil_moisture": soil.get(n),
                "landslide": ls.get(n),
                "flood": fl.get(n),
            }
        )
    return {"level": "district", "count": len(items), "items": items}


@router.get("/analytics/divisional-secretariat")
def analytics_ds(district: str | None = Query(default=None)) -> dict[str, Any]:
    accum = {r["district"]: r for r in query_dicts("SELECT * FROM rainfall_accumulations")}
    soil = {r["district"]: r for r in query_dicts("SELECT * FROM soil_moisture")}
    items = []
    for ds in SAMPLE_DS_DIVISIONS:
        if district and ds["district"].lower() != district.strip().lower():
            continue
        a = accum.get(ds["district"], {})
        s = soil.get(ds["district"], {})
        items.append(
            {
                **ds,
                "rain_24h_mm": a.get("rain_24h_mm"),
                "rain_48h_mm": a.get("rain_48h_mm"),
                "rain_7d_mm": a.get("rain_7d_mm"),
                "sm_rootzone_m3m3": s.get("sm_rootzone_m3m3"),
                "source_resolution_m": 11000,
                "resolution_note": "Parent ~9-11 km satellite/NWP grid cells; valid for regional context.",
            }
        )
    return {"level": "divisional_secretariat", "count": len(items), "items": items}


@router.get("/analytics/gn-division")
def analytics_gn(
    district: str | None = Query(default=None),
    ds_division: str | None = Query(default=None),
    q: str | None = Query(default=None),
    limit: int = Query(default=150, ge=1, le=15000),
) -> dict[str, Any]:
    is_default = district is None and ds_division is None and not (q and q.strip())
    if is_default:
        hit = _GN_DEFAULT_TTL_CACHE.get(limit)
        if hit is not None and (time.monotonic() - hit[0]) < 45.0:
            return hit[1]
    items, total = get_gn_division_ml_risks(district=district, ds_division=ds_division, query=q, limit=limit)
    payload = {
        "level": "gn_division",
        "model_engine": "RandomForest + XGBoost Ensemble (Cyclone Ditwah Spatial-CV)",
        "coarse_source_downscaled": True,
        "is_official_warning": False,
        "resolution_policy": (
            "Grama Niladhari ML risk scores combine local GN terrain features with ~9-11 km satellite/NWP "
            "rainfall & soil moisture grids. Modelled risk estimates only; NOT official NBRO warnings."
        ),
        "total_gn_national": total,
        "count": len(items),
        "items": items,
    }
    if is_default:
        _GN_DEFAULT_TTL_CACHE[limit] = (time.monotonic(), payload)
    return payload
