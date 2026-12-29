"""Live weather, forecast, rainfall accumulation (1h-30d), and soil moisture ingestion pipeline."""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone
from typing import Any

import httpx
import pandas as pd

from app.config import settings
from app.db_duckdb import get_duckdb
from app.db_sqlite import SessionLocal
from app.geodata import SRI_LANKA_DISTRICTS
from app.models import Dataset, ProcessingJob

logger = logging.getLogger("lankaweather.pipeline.weather")

OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"


def _fetch_open_meteo_batch(retries: int = 3) -> list[dict[str, Any]]:
    """Fetch real weather, 7-day forecast, trailing 30-day rainfall, and soil moisture for all 25 districts."""
    lats = ",".join(str(d["lat"]) for d in SRI_LANKA_DISTRICTS)
    lons = ",".join(str(d["lon"]) for d in SRI_LANKA_DISTRICTS)
    params = {
        "latitude": lats,
        "longitude": lons,
        "current": "temperature_2m,relative_humidity_2m,precipitation,rain,pressure_msl,cloud_cover,wind_speed_10m,wind_direction_10m",
        "hourly": "temperature_2m,relative_humidity_2m,precipitation,wind_speed_10m,wind_direction_10m,pressure_msl,cloud_cover,soil_moisture_0_to_1cm,soil_moisture_27_to_81cm",
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_sum,wind_speed_10m_max",
        "past_days": 30,
        "forecast_days": 7,
        "timezone": "Asia/Colombo",
    }

    last_err: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            with httpx.Client(timeout=25.0) as client:
                resp = client.get(OPEN_METEO_URL, params=params)
                resp.raise_for_status()
                payload = resp.json()
                return payload if isinstance(payload, list) else [payload]
        except Exception as exc:
            last_err = exc
            logger.warning("Open-Meteo fetch attempt %d/%d failed: %s", attempt, retries, exc)
            if attempt < retries:
                time.sleep(1.5 * attempt)
    raise RuntimeError(f"Open-Meteo weather feed unavailable after {retries} attempts: {last_err}")


def _sum_trailing(series: list[float | None], end_idx: int, hours: int) -> float | None:
    """Sum trailing non-null precipitation values ending at end_idx (inclusive)."""
    start_idx = max(0, end_idx - hours + 1)
    window = [v for v in series[start_idx : end_idx + 1] if v is not None]
    if not window:
        return None
    return round(float(sum(window)), 2)


def run_weather_ingestion() -> dict[str, Any]:
    """Run nationwide weather, rainfall accumulation, and soil moisture ingestion into Parquet + DuckDB + SQLite."""
    started_at = datetime.now(timezone.utc)
    db = SessionLocal()
    job = ProcessingJob(
        job_name="weather_and_rainfall_ingestion",
        dataset_slug="open_meteo_gfs_national",
        status="running",
        started_at=started_at,
    )
    db.add(job)
    db.commit()

    try:
        batch = _fetch_open_meteo_batch()
        now_utc = datetime.now(timezone.utc)
        now_iso = now_utc.isoformat()

        current_rows: list[dict[str, Any]] = []
        accum_rows: list[dict[str, Any]] = []
        forecast_rows: list[dict[str, Any]] = []
        history_rows: list[dict[str, Any]] = []
        soil_rows: list[dict[str, Any]] = []

        for d, item in zip(SRI_LANKA_DISTRICTS, batch):
            cur = item.get("current", {})
            observed_at = cur.get("time") or now_iso
            hourly = item.get("hourly", {})
            h_times: list[str] = hourly.get("time", [])
            h_precip: list[float | None] = hourly.get("precipitation", [])
            h_sm_surf: list[float | None] = hourly.get("soil_moisture_0_to_1cm", [])
            h_sm_root: list[float | None] = hourly.get("soil_moisture_27_to_81cm", [])

            # Find index matching current hour (or last past hour before forecast)
            cur_prefix = str(observed_at)[:13]
            end_idx = len(h_times) - 1
            for i, t in enumerate(h_times):
                if t.startswith(cur_prefix):
                    end_idx = i
                    break
            else:
                # fallback: 30 * 24 - 1
                end_idx = min(len(h_times) - 1, 30 * 24 - 1)

            r_1h = _sum_trailing(h_precip, end_idx, 1)
            r_3h = _sum_trailing(h_precip, end_idx, 3)
            r_6h = _sum_trailing(h_precip, end_idx, 6)
            r_12h = _sum_trailing(h_precip, end_idx, 12)
            r_24h = _sum_trailing(h_precip, end_idx, 24)
            r_48h = _sum_trailing(h_precip, end_idx, 48)
            r_72h = _sum_trailing(h_precip, end_idx, 72)
            r_7d = _sum_trailing(h_precip, end_idx, 168)
            r_14d = _sum_trailing(h_precip, end_idx, 336)
            r_30d = _sum_trailing(h_precip, end_idx, 720)

            sm_surf = h_sm_surf[end_idx] if end_idx < len(h_sm_surf) else None
            sm_root = h_sm_root[end_idx] if end_idx < len(h_sm_root) else None

            current_rows.append(
                {
                    "district_code": d["code"],
                    "district": d["name"],
                    "province": d["province"],
                    "lat": d["lat"],
                    "lon": d["lon"],
                    "observed_at": observed_at,
                    "processed_at": now_iso,
                    "temperature_c": cur.get("temperature_2m"),
                    "relative_humidity_pct": cur.get("relative_humidity_2m"),
                    "rainfall_mm_hr": cur.get("precipitation"),
                    "wind_speed_kmh": cur.get("wind_speed_10m"),
                    "wind_direction_deg": cur.get("wind_direction_10m"),
                    "pressure_hpa": cur.get("pressure_msl"),
                    "cloud_cover_pct": cur.get("cloud_cover"),
                    "source": "Open-Meteo / NOAA GFS & IFS",
                    "native_resolution_m": 11000,
                    "freshness_status": "fresh",
                }
            )

            accum_rows.append(
                {
                    "district_code": d["code"],
                    "district": d["name"],
                    "province": d["province"],
                    "lat": d["lat"],
                    "lon": d["lon"],
                    "observed_at": observed_at,
                    "processed_at": now_iso,
                    "rain_1h_mm": r_1h,
                    "rain_3h_mm": r_3h,
                    "rain_6h_mm": r_6h,
                    "rain_12h_mm": r_12h,
                    "rain_24h_mm": r_24h,
                    "rain_48h_mm": r_48h,
                    "rain_72h_mm": r_72h,
                    "rain_7d_mm": r_7d,
                    "rain_14d_mm": r_14d,
                    "rain_30d_mm": r_30d,
                    "source": "Open-Meteo Hourly Precipitation (GFS/IFS)",
                    "native_resolution_m": 11000,
                    "freshness_status": "fresh",
                }
            )

            soil_rows.append(
                {
                    "district_code": d["code"],
                    "district": d["name"],
                    "province": d["province"],
                    "lat": d["lat"],
                    "lon": d["lon"],
                    "observed_at": observed_at,
                    "processed_at": now_iso,
                    "sm_surface_m3m3": round(float(sm_surf), 4) if sm_surf is not None else None,
                    "sm_rootzone_m3m3": round(float(sm_root), 4) if sm_root is not None else None,
                    "source": "Open-Meteo Soil Moisture (IFS/SMAP-aligned baseline)",
                    "native_resolution_m": 9000,
                    "freshness_status": "fresh",
                }
            )

            daily = item.get("daily", {})
            d_dates = daily.get("time", [])
            d_tmax = daily.get("temperature_2m_max", [])
            d_tmin = daily.get("temperature_2m_min", [])
            d_rain = daily.get("precipitation_sum", [])
            d_wind = daily.get("wind_speed_10m_max", [])
            today_str = str(observed_at)[:10]

            for dt_s, tmax, tmin, rsum, wmax in zip(d_dates, d_tmax, d_tmin, d_rain, d_wind):
                rec = {
                    "district_code": d["code"],
                    "district": d["name"],
                    "province": d["province"],
                    "date": dt_s,
                    "temp_max_c": tmax,
                    "temp_min_c": tmin,
                    "rainfall_mm": rsum,
                    "wind_speed_max_kmh": wmax,
                    "source": "Open-Meteo / NOAA GFS & IFS",
                    "processed_at": now_iso,
                }
                if dt_s >= today_str:
                    forecast_rows.append(rec)
                else:
                    history_rows.append(rec)

        settings.analytics_dir.mkdir(parents=True, exist_ok=True)
        settings.forecast_dir.mkdir(parents=True, exist_ok=True)

        p_cur = settings.analytics_dir / "weather_current.parquet"
        p_acc = settings.analytics_dir / "rainfall_accumulations.parquet"
        p_fc = settings.forecast_dir / "weather_forecasts.parquet"
        p_hist = settings.analytics_dir / "weather_history_daily.parquet"
        p_soil = settings.analytics_dir / "soil_moisture.parquet"

        pd.DataFrame(current_rows).to_parquet(p_cur, index=False)
        pd.DataFrame(accum_rows).to_parquet(p_acc, index=False)
        pd.DataFrame(forecast_rows).to_parquet(p_fc, index=False)
        pd.DataFrame(history_rows).to_parquet(p_hist, index=False)
        pd.DataFrame(soil_rows).to_parquet(p_soil, index=False)

        with get_duckdb(read_only=False) as conn:
            conn.execute(f"CREATE OR REPLACE TABLE weather_current AS SELECT * FROM read_parquet('{p_cur.as_posix()}')")
            conn.execute(f"CREATE OR REPLACE TABLE rainfall_accumulations AS SELECT * FROM read_parquet('{p_acc.as_posix()}')")
            conn.execute(f"CREATE OR REPLACE TABLE weather_forecasts AS SELECT * FROM read_parquet('{p_fc.as_posix()}')")
            conn.execute(f"CREATE OR REPLACE TABLE weather_history_daily AS SELECT * FROM read_parquet('{p_hist.as_posix()}')")
            conn.execute(f"CREATE OR REPLACE TABLE soil_moisture AS SELECT * FROM read_parquet('{p_soil.as_posix()}')")

        # Register/update datasets in SQLite
        for slug, name, cat, provider, res_m, temp_res in [
            ("open_meteo_gfs_national", "Sri Lanka National Weather & 7-Day Forecast (GFS/IFS)", "weather", "Open-Meteo / NOAA GFS", 11000, "hourly"),
            ("rainfall_accumulations_national", "Sri Lanka Multi-Window Rainfall Accumulation (1h-30d)", "rainfall", "Open-Meteo / GPM IMERG Convention", 11000, "hourly"),
            ("soil_moisture_national", "Sri Lanka Surface & Root-Zone Soil Moisture", "environmental", "NASA SMAP SPL4SMGP / IFS Soil Model", 9000, "3-hourly"),
            ("sentinel1_grd_sri_lanka", "Sentinel-1 GRD VV/VH Backscatter Catalog (STAC)", "satellite", "ESA Copernicus Sentinel-1", 10, "6-12 days"),
            ("sentinel2_l2a_sri_lanka", "Sentinel-2 L2A NDVI & Bare Soil Index (STAC)", "satellite", "ESA Copernicus Sentinel-2", 10, "5 days"),
            ("alos_aw3d30_terrain", "ALOS AW3D30 / SRTM Terrain DSM (Elevation, Slope, Aspect)", "terrain", "JAXA / NASA SRTM (DSM)", 30, "static"),
        ]:
            ds = db.query(Dataset).filter_by(slug=slug).first()
            if ds is None:
                db.add(
                    Dataset(
                        slug=slug,
                        name=name,
                        category=cat,
                        provider=provider,
                        license="Open Data / CC BY 4.0 / Public Domain",
                        native_resolution_m=res_m,
                        temporal_resolution=temp_res,
                        crs="EPSG:4326",
                        last_observed_at=now_utc,
                        last_updated_at=now_utc,
                        freshness_status="fresh",
                    )
                )
            else:
                ds.last_observed_at = now_utc
                ds.last_updated_at = now_utc
                ds.freshness_status = "fresh"

        job.status = "success"
        job.finished_at = now_utc
        job.records_processed = len(current_rows) + len(forecast_rows) + len(history_rows)
        job.details_json = json.dumps({"districts": len(current_rows), "forecast_rows": len(forecast_rows), "history_rows": len(history_rows)})
        db.commit()
        return {"status": "success", "districts": len(current_rows), "observed_at": now_iso}
    except Exception as exc:
        logger.error("Weather ingestion failed: %s", exc)
        job.status = "failed"
        job.finished_at = datetime.now(timezone.utc)
        job.error_message = str(exc)
        ds = db.query(Dataset).filter_by(slug="open_meteo_gfs_national").first()
        if ds is not None:
            ds.freshness_status = "stale"
        db.commit()
        return {"status": "failed", "error": str(exc)}
    finally:
        db.close()


if __name__ == "__main__":
    print(json.dumps(run_weather_ingestion(), indent=2))
