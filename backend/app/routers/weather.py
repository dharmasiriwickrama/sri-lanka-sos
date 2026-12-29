"""Weather & Rainfall endpoints (/api/v1/weather/* and /api/v1/rainfall/*)."""
from __future__ import annotations

from typing import Any
from fastapi import APIRouter, HTTPException, Query

from app.db_duckdb import query_dicts
from app.geodata import get_district_by_name, nearest_district

router = APIRouter(tags=["Weather & Rainfall"])


def _resolve_district(district: str | None, lat: float | None, lon: float | None) -> str | None:
    if district:
        found = get_district_by_name(district)
        if not found:
            raise HTTPException(status_code=404, detail=f"District '{district}' not found")
        return found["name"]
    if lat is not None and lon is not None:
        return nearest_district(lat, lon)["name"]
    return None


@router.get("/weather/current")
def weather_current(
    district: str | None = Query(default=None, description="Sri Lankan district name or ISO code"),
    lat: float | None = Query(default=None, ge=5.5, le=10.2),
    lon: float | None = Query(default=None, ge=79.0, le=82.5),
) -> dict[str, Any]:
    target = _resolve_district(district, lat, lon)
    if target:
        rows = query_dicts("SELECT * FROM weather_current WHERE district = ?", [target])
    else:
        rows = query_dicts("SELECT * FROM weather_current ORDER BY district")

    if not rows:
        return {
            "status": "unavailable",
            "message": "No cached weather observations available. Upstream feed may be offline.",
            "items": [],
        }

    return {
        "source": rows[0]["source"],
        "native_resolution_m": rows[0]["native_resolution_m"],
        "observed_at": rows[0]["observed_at"],
        "processed_at": rows[0]["processed_at"],
        "freshness_status": rows[0]["freshness_status"],
        "count": len(rows),
        "items": rows,
    }


@router.get("/weather/forecast")
def weather_forecast(
    district: str = Query(default="Colombo"),
    days: int = Query(default=7, ge=1, le=7),
) -> dict[str, Any]:
    target = _resolve_district(district, None, None)
    rows = query_dicts(
        "SELECT * FROM weather_forecasts WHERE district = ? ORDER BY date ASC LIMIT ?",
        [target, days],
    )
    return {
        "district": target,
        "source": "Open-Meteo / NOAA GFS & IFS",
        "native_resolution_m": 11000,
        "days": len(rows),
        "items": rows,
    }


@router.get("/weather/history")
def weather_history(
    district: str = Query(default="Ratnapura"),
    days: int = Query(default=30, ge=1, le=90),
) -> dict[str, Any]:
    target = _resolve_district(district, None, None)
    rows = query_dicts(
        "SELECT * FROM weather_history_daily WHERE district = ? ORDER BY date DESC LIMIT ?",
        [target, days],
    )
    rows.reverse()
    return {
        "district": target,
        "source": "Open-Meteo Historical Reanalysis / GFS",
        "native_resolution_m": 11000,
        "days": len(rows),
        "items": rows,
    }


@router.get("/rainfall/latest")
def rainfall_latest() -> dict[str, Any]:
    rows = query_dicts(
        """
        SELECT c.district_code, c.district, c.province, c.lat, c.lon,
               c.rainfall_mm_hr, a.rain_1h_mm, a.rain_3h_mm, a.rain_24h_mm,
               a.rain_48h_mm, a.rain_7d_mm, a.observed_at, a.processed_at,
               a.source, a.native_resolution_m, a.freshness_status
        FROM weather_current c
        JOIN rainfall_accumulations a ON c.district = a.district
        ORDER BY a.rain_24h_mm DESC NULLS LAST
        """
    )
    return {
        "units": {"rate": "mm/hr", "accumulation": "mm"},
        "temporal_convention": "Trailing sum ending at observed_at (Asia/Colombo)",
        "count": len(rows),
        "items": rows,
    }


@router.get("/rainfall/accumulation")
def rainfall_accumulation(
    district: str | None = Query(default=None),
) -> dict[str, Any]:
    target = _resolve_district(district, None, None)
    if target:
        rows = query_dicts("SELECT * FROM rainfall_accumulations WHERE district = ?", [target])
    else:
        rows = query_dicts("SELECT * FROM rainfall_accumulations ORDER BY rain_24h_mm DESC NULLS LAST")
    return {
        "windows_supported": ["1h", "3h", "6h", "12h", "24h", "48h", "72h", "7d", "14d", "30d"],
        "units": "mm",
        "temporal_convention": "Trailing hourly accumulation ending at observed_at",
        "count": len(rows),
        "items": rows,
    }


@router.get("/rainfall/history")
def rainfall_history(
    district: str = Query(default="Ratnapura"),
    days: int = Query(default=30, ge=1, le=90),
) -> dict[str, Any]:
    target = _resolve_district(district, None, None)
    rows = query_dicts(
        "SELECT district, province, date, rainfall_mm, source FROM weather_history_daily WHERE district = ? ORDER BY date DESC LIMIT ?",
        [target, days],
    )
    rows.reverse()
    total_mm = round(sum(float(r["rainfall_mm"]) for r in rows if r["rainfall_mm"] is not None), 2)
    return {
        "district": target,
        "days": len(rows),
        "total_rainfall_mm": total_mm,
        "units": "mm/day",
        "items": rows,
    }
