"""Landslide Intelligence (Static vs. Dynamic) & Flood Susceptibility endpoints."""
from __future__ import annotations

from typing import Any
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app.db_duckdb import query_dicts
from app.services.intelligence import (
    get_district_flood_susceptibility,
    get_district_landslide_monitoring,
    get_gn_division_ml_risks,
    load_ml_metrics,
    predict_landslide_point,
)

router = APIRouter(tags=["Landslide & Flood Intelligence"])


class LandslidePredictRequest(BaseModel):
    Raw_Slope_Value: float = Field(ge=0, le=90, default=24.0)
    Raw_SRTM_Elevation: float = Field(ge=-10, le=2600, default=450.0)
    Raw_Aspect: float = Field(ge=0, le=360, default=180.0)
    Raw_Plan_Curvature: float = Field(default=0.0)
    Raw_Profile_Curvature: float = Field(default=0.0)
    Raw_NDVI: float = Field(ge=-1.0, le=1.0, default=0.75)
    Raw_Sand: float = Field(ge=0, le=100, default=42.0)
    Raw_Clay: float = Field(ge=0, le=100, default=30.0)
    Raw_Silt: float = Field(ge=0, le=100, default=25.0)
    Raw_BD: float = Field(ge=0.5, le=2.5, default=1.18)
    Raw_Soil_Depth: float = Field(ge=0, le=500, default=150.0)
    Raw_Road_Distance: float = Field(ge=0, le=1, default=0.42)
    Raw_IMERG_48hr: float = Field(ge=0, le=1500, default=180.0)
    Raw_IMERG_7day: float = Field(ge=0, le=3000, default=350.0)
    Raw_SMAP_Moisture: float = Field(ge=0.0, le=0.7, default=0.42)
    Calculated_E_Wind_Factor: float = Field(ge=-1.0, le=1.0, default=0.2)
    nbro_zonation_score: float = Field(ge=0.05, le=1.0, default=0.40)
    nbro_zonation_max_300m: float = Field(ge=0.05, le=1.0, default=0.40)


@router.get("/landslide/susceptibility")
def landslide_susceptibility(district: str | None = Query(default=None)) -> dict[str, Any]:
    rows = get_district_landslide_monitoring()
    if district:
        rows = [r for r in rows if r["district"].lower() == district.strip().lower()]
    static_items = [
        {
            "district_code": r["district_code"],
            "district": r["district"],
            "province": r["province"],
            "lat": r["lat"],
            "lon": r["lon"],
            "static_susceptibility_score": r["static_susceptibility_score"],
            "static_susceptibility_level": r["static_susceptibility_level"],
            "mean_slope_deg": r["mean_slope_deg"],
            "historical_ditwah_landslides": r["historical_ditwah_landslides"],
        }
        for r in rows
    ]
    static_items.sort(key=lambda x: x["static_susceptibility_score"], reverse=True)
    return {
        "product_type": "static_landslide_susceptibility",
        "is_official_warning": False,
        "disclaimer": (
            "Static terrain & environmental susceptibility index only. "
            "Distinct from dynamic rainfall-triggered risk indicators and official NBRO warnings."
        ),
        "model_validation": load_ml_metrics(),
        "count": len(static_items),
        "items": static_items,
    }


@router.get("/landslide/monitoring")
def landslide_monitoring(district: str | None = Query(default=None)) -> dict[str, Any]:
    import json
    from app.config import settings

    rows = get_district_landslide_monitoring()
    if district:
        rows = [r for r in rows if r["district"].lower() == district.strip().lower()]
    rows.sort(key=lambda x: (x["dynamic_risk_score"] is not None, x["dynamic_risk_score"] or 0.0), reverse=True)
    gr_summary: dict[str, Any] = {"active_gauges": 0, "total_gauges": 0, "districts_covered": 0}
    gr_p = settings.analytics_dir / "ground_rain_summary_live.json"
    if gr_p.exists():
        try:
            gr_summary = json.loads(gr_p.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {
        "product_type": "dynamic_landslide_risk_indicator",
        "model_engine": "RF + Monotonic XGBoost (30m FABDEM v1.2 + NBRO LRIP 1:10k/50k + Multi-Storm Monsoon Calibrated)",
        "is_official_warning": False,
        "official_authority": "National Building Research Organisation (NBRO) — Sri Lanka",
        "ground_rain_summary": gr_summary,
        "disclaimer": (
            "Dynamic ML risk indicator (Random Forest + Monotonic XGBoost) trained on 30m FABDEM terrain, NBRO LRIP 1:10k/1:50k "
            "geological hazard zonation, 7,645 SPI investigations, 2021-2025 monsoon incidents & Cyclone Ditwah, fused with live rain gauges. "
            "Live alerts are produced strictly by our ML model; NOT an official NBRO warning."
        ),
        "count": len(rows),
        "items": rows,
    }


@router.get("/landslide/monitoring/gn")
def landslide_monitoring_gn(
    district: str | None = Query(default=None),
    ds_division: str | None = Query(default=None),
    q: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=15000),
) -> dict[str, Any]:
    """Grama Niladhari (GN) division-level current ML landslide risks across all 14,043 official GN divisions."""
    items, total = get_gn_division_ml_risks(district=district, ds_division=ds_division, query=q, limit=limit)
    return {
        "product_type": "gn_division_ml_landslide_monitoring",
        "model_engine": "RandomForest + XGBoost Ensemble (Cyclone Ditwah Spatial-CV)",
        "is_official_warning": False,
        "coarse_source_downscaled": True,
        "disclaimer": (
            "GN-division ML risk estimates combine local terrain attributes with ~9-11 km rainfall & soil moisture grids. "
            "NOT an official NBRO landslide warning."
        ),
        "total_gn_matching": total,
        "count": len(items),
        "items": items,
    }


@router.post("/landslide/predict")
def landslide_predict(req: LandslidePredictRequest) -> dict[str, Any]:
    try:
        return predict_landslide_point(req.model_dump())
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/landslide/inventory")
def landslide_inventory(
    only_landslides: bool = Query(default=True),
    limit: int = Query(default=600, ge=1, le=3000),
) -> dict[str, Any]:
    where = "WHERE y = 1" if only_landslides else ""
    rows = query_dicts(
        f"""
        SELECT Location, Lat, Lon, district, province,
               Raw_Slope_Value, Raw_IMERG_48hr, Raw_IMERG_7day,
               Raw_SMAP_Moisture, Raw_NDVI, Raw_SRTM_Elevation, LRI_Score, y
        FROM ditwah_landslides_clean
        {where}
        LIMIT ?
        """,
        [limit],
    )
    features = [
        {
            "type": "Feature",
            "properties": {
                "location": r["Location"],
                "district": r["district"],
                "province": r["province"],
                "slope_deg": round(float(r["Raw_Slope_Value"]), 2),
                "imerg_48h_mm": round(float(r["Raw_IMERG_48hr"]), 1),
                "imerg_7d_mm": round(float(r["Raw_IMERG_7day"]), 1),
                "smap_moisture": round(float(r["Raw_SMAP_Moisture"]), 3),
                "ndvi": round(float(r["Raw_NDVI"]), 3),
                "elevation_m": round(float(r["Raw_SRTM_Elevation"]), 1),
                "lri_score": round(float(r["LRI_Score"]), 3),
                "is_landslide": int(r["y"]),
            },
            "geometry": {"type": "Point", "coordinates": [float(r["Lon"]), float(r["Lat"])]},
        }
        for r in rows
    ]
    return {"type": "FeatureCollection", "count": len(features), "features": features}


@router.get("/flood/susceptibility")
def flood_susceptibility(district: str | None = Query(default=None)) -> dict[str, Any]:
    rows = get_district_flood_susceptibility()
    if district:
        rows = [r for r in rows if r["district"].lower() == district.strip().lower()]
    rows.sort(key=lambda x: x["terrain_flood_susceptibility"], reverse=True)
    return {
        "product_type": "terrain_flood_susceptibility",
        "is_flood_forecast": False,
        "official_authority": "Department of Irrigation & Disaster Management Centre (DMC) — Sri Lanka",
        "disclaimer": (
            "Terrain-based flood susceptibility and rainfall accumulation context only. "
            "This is NOT a hydrodynamic or hydrological flood forecast."
        ),
        "count": len(rows),
        "items": rows,
    }
