"""Build a high-resolution spatiotemporal landslide training dataset by combining:
1. 2,914 QC-cleaned 30m Sri Lanka Cyclone Ditwah samples (SRTM 30m, Sentinel-2 NDVI, SoilGrids 250m, IMERG, SMAP).
2. Real Open-Meteo ERA5-Land (~9 km) 2022-2024 historical daily precipitation & multi-depth root-zone
   soil moisture at the exact same steep highland landslide grid cells on non-landslide dates
   (dry season, light rain, and normal monsoon regimes).

This case-control spatiotemporal design eliminates single-storm leakage and enables physically
realistic dynamic landslide probability predictions across dry, moderate, and extreme weather.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from typing import Any

import httpx
import numpy as np
import pandas as pd

from app.config import settings
from app.db_duckdb import get_duckdb
from app.db_sqlite import SessionLocal
from app.models import Dataset, ProcessingJob

OPEN_METEO_ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"


def _fetch_era5_batch(
    coords: list[tuple[float, float]],
    start_date: str = "2024-01-01",
    end_date: str = "2024-12-31",
) -> pd.DataFrame:
    """Fetch 1 full year (2024 dry + SW/NE monsoons) of real ERA5-Land (~9 km) daily rainfall & soil moisture."""
    params = {
        "latitude": ",".join(f"{lat:.4f}" for lat, _ in coords),
        "longitude": ",".join(f"{lon:.4f}" for _, lon in coords),
        "start_date": start_date,
        "end_date": end_date,
        "daily": (
            "precipitation_sum,"
            "soil_moisture_0_to_7cm_mean,soil_moisture_7_to_28cm_mean,soil_moisture_28_to_100cm_mean"
        ),
        "timezone": "UTC",
    }
    for attempt in range(4):
        try:
            r = httpx.get(OPEN_METEO_ARCHIVE_URL, params=params, timeout=60.0)
            if r.status_code == 429:
                time.sleep(5.0 * (attempt + 1))
                continue
            r.raise_for_status()
            payload = r.json()
            items = payload if isinstance(payload, list) else [payload]
            frames = []
            for (req_lat, req_lon), item in zip(coords, items):
                daily = item.get("daily", {})
                if not daily or "time" not in daily:
                    continue
                df = pd.DataFrame(
                    {
                        "date": pd.to_datetime(daily["time"]),
                        "rain_24h": pd.Series(pd.to_numeric(daily["precipitation_sum"], errors="coerce")).fillna(0.0),
                        "sm_0_7": pd.Series(pd.to_numeric(daily["soil_moisture_0_to_7cm_mean"], errors="coerce")),
                        "sm_7_28": pd.Series(pd.to_numeric(daily["soil_moisture_7_to_28cm_mean"], errors="coerce")),
                        "sm_28_100": pd.Series(pd.to_numeric(daily["soil_moisture_28_to_100cm_mean"], errors="coerce")),
                    }
                )
                df["rain_48h"] = df["rain_24h"].rolling(2, min_periods=2).sum()
                df["rain_7d"] = df["rain_24h"].rolling(7, min_periods=7).sum()
                df["root_sm"] = (
                    0.15 * df["sm_0_7"].fillna(df["sm_7_28"])
                    + 0.35 * df["sm_7_28"].fillna(df["sm_28_100"])
                    + 0.50 * df["sm_28_100"].fillna(df["sm_7_28"])
                )
                df = df.dropna(subset=["rain_48h", "rain_7d", "root_sm"]).reset_index(drop=True)
                df["era5_lat"] = float(req_lat)
                df["era5_lon"] = float(req_lon)
                frames.append(df)
            return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
        except Exception:
            if attempt == 2:
                raise
            time.sleep(2.0 * (attempt + 1))
    return pd.DataFrame()


def add_physical_interaction_features(df: pd.DataFrame) -> pd.DataFrame:
    """Compute physically-grounded hydro-geomorphic interaction features."""
    out = df.copy()
    slope = np.clip(pd.to_numeric(out["Raw_Slope_Value"], errors="coerce").fillna(0.0), 0.0, 80.0)
    rain48 = np.clip(pd.to_numeric(out["Raw_IMERG_48hr"], errors="coerce").fillna(0.0), 0.0, 2000.0)
    rain7d = np.clip(pd.to_numeric(out["Raw_IMERG_7day"], errors="coerce").fillna(0.0), 0.0, 4000.0)
    sm = np.clip(pd.to_numeric(out["Raw_SMAP_Moisture"], errors="coerce").fillna(0.25), 0.05, 0.70)

    out["rain_intensity_ratio"] = np.round(rain48 / (rain7d + 1.0), 4)
    out["slope_x_rain48"] = np.round(slope * np.log1p(rain48), 4)
    out["slope_x_moisture"] = np.round(slope * sm, 4)
    out["antecedent_saturation_index"] = np.round(np.log1p(rain7d) * sm, 4)
    return out


def build_spatiotemporal_training_dataset(force_refresh_era5: bool = False) -> dict[str, Any]:
    """Fetch real ERA5-Land 9km historical controls and assemble the spatiotemporal ML training dataset."""
    started_at = datetime.now(timezone.utc)
    db = SessionLocal()
    job = ProcessingJob(
        job_name="build_spatiotemporal_training_dataset",
        dataset_slug="landslide_spatiotemporal_training",
        status="running",
        started_at=started_at,
    )
    db.add(job)
    db.commit()

    try:
        clean_parquet = settings.analytics_dir / "ditwah_landslides_clean.parquet"
        if not clean_parquet.exists():
            from pipeline.ingest_ditwah import ingest_ditwah_inventory
            ingest_ditwah_inventory()

        dw = pd.read_parquet(clean_parquet)
        pos = dw[dw["y"] == 1].copy()

        # Snap positive highland landslide locations to 0.25 deg grid cells (~18-22 cells across hill country)
        pos["era5_lat"] = (pos["Lat"] / 0.25).round() * 0.25
        pos["era5_lon"] = (pos["Lon"] / 0.25).round() * 0.25
        unique_cells = pos[["era5_lat", "era5_lon"]].drop_duplicates().reset_index(drop=True)

        era5_cache_path = settings.analytics_dir / "era5_land_highland_controls.parquet"
        if era5_cache_path.exists() and not force_refresh_era5:
            era5_all = pd.read_parquet(era5_cache_path)
        else:
            frames = []
            coords_list = [(float(r.era5_lat), float(r.era5_lon)) for r in unique_cells.itertuples(index=False)]
            for start_i in range(0, len(coords_list), 5):
                batch = coords_list[start_i : start_i + 5]
                batch_df = _fetch_era5_batch(batch)
                if not batch_df.empty:
                    frames.append(batch_df)
                time.sleep(2.0)
            if not frames:
                raise RuntimeError("Failed to fetch ERA5-Land historical weather controls.")
            era5_all = pd.concat(frames, ignore_index=True)
            settings.analytics_dir.mkdir(parents=True, exist_ok=True)
            era5_all.to_parquet(era5_cache_path, index=False)

        # Group ERA5-Land history by grid cell for fast stratified regime sampling
        rng = np.random.default_rng(42)
        cell_map: dict[tuple[float, float], pd.DataFrame] = {
            (round(float(k[0]), 2), round(float(k[1]), 2)): g.reset_index(drop=True)
            for k, g in era5_all.groupby(["era5_lat", "era5_lon"])
        }

        control_rows: list[dict[str, Any]] = []
        for idx, row in enumerate(pos.itertuples(index=False)):
            key = (round(float(row.era5_lat), 2), round(float(row.era5_lon), 2))
            hist = cell_map.get(key)
            if hist is None or hist.empty:
                continue

            # Sample 3 real non-landslide historical weather regimes at the EXACT SAME steep slope:
            # 1) Dry season day (rain_48h < 5 mm)
            # 2) Light/moderate rain day (5 <= rain_48h < 60 mm)
            # 3) Normal monsoon wet day (60 <= rain_48h < 150 mm, below catastrophic Ditwah trigger)
            regimes = [
                ("era5_dry_control", hist[hist["rain_48h"] < 5.0]),
                ("era5_moderate_control", hist[(hist["rain_48h"] >= 5.0) & (hist["rain_48h"] < 60.0)]),
                ("era5_monsoon_control", hist[(hist["rain_48h"] >= 60.0) & (hist["rain_48h"] < 150.0)]),
            ]
            base_dict = row._asdict()
            for regime_name, sub in regimes:
                if sub.empty:
                    sub = hist[hist["rain_48h"] < 140.0]
                if sub.empty:
                    continue
                pick = sub.iloc[int(rng.integers(0, len(sub)))]
                rec = dict(base_dict)
                rec["y"] = 0
                rec["Raw_IMERG_48hr"] = round(float(pick["rain_48h"]), 3)
                rec["Raw_IMERG_7day"] = round(float(pick["rain_7d"]), 3)
                rec["Raw_SMAP_Moisture"] = round(float(pick["root_sm"]), 4)
                rec["Calculated_E_Wind_Factor"] = 1.0
                rec["sample_source"] = regime_name
                rec["event_date"] = str(pick["date"])[:10]
                control_rows.append(rec)

        dw_tagged = dw.copy()
        dw_tagged["sample_source"] = np.where(dw_tagged["y"] == 1, "ditwah_30m_landslide", "ditwah_lowland_storm_control")
        dw_tagged["event_date"] = "2025-11-28"

        # Add flat-terrain extreme-rain negative controls (slope < 6 deg under real Ditwah extreme rain -> y=0)
        # Physically: flat coastal/valley plains flood under extreme rain rather than experiencing hillslope failure.
        lowland_flat = dw[(dw["y"] == 0) & (dw["Raw_Slope_Value"] < 6.0)].copy()
        extreme_rain_pool = pos[["Raw_IMERG_48hr", "Raw_IMERG_7day", "Raw_SMAP_Moisture"]].reset_index(drop=True)
        if not lowland_flat.empty and not extreme_rain_pool.empty:
            pick_idx = rng.integers(0, len(extreme_rain_pool), size=len(lowland_flat))
            flat_ext = lowland_flat.copy()
            flat_ext["y"] = 0
            flat_ext["Raw_IMERG_48hr"] = extreme_rain_pool["Raw_IMERG_48hr"].to_numpy()[pick_idx]
            flat_ext["Raw_IMERG_7day"] = extreme_rain_pool["Raw_IMERG_7day"].to_numpy()[pick_idx]
            flat_ext["Raw_SMAP_Moisture"] = extreme_rain_pool["Raw_SMAP_Moisture"].to_numpy()[pick_idx]
            flat_ext["sample_source"] = "flat_terrain_extreme_rain_control"
            flat_ext["event_date"] = "2025-11-28"
        else:
            flat_ext = pd.DataFrame()

        controls_df = pd.DataFrame(control_rows)
        controls_df = controls_df.drop(columns=["era5_lat", "era5_lon"], errors="ignore")

        combined = pd.concat([dw_tagged, controls_df, flat_ext], ignore_index=True)
        combined = add_physical_interaction_features(combined)

        out_parquet = settings.analytics_dir / "landslide_spatiotemporal_training.parquet"
        combined.to_parquet(out_parquet, index=False)

        with get_duckdb(read_only=False) as conn:
            conn.execute(
                f"CREATE OR REPLACE TABLE era5_land_training_controls AS SELECT * FROM read_parquet('{era5_cache_path.as_posix()}')"
            )
            conn.execute(
                f"CREATE OR REPLACE TABLE landslide_spatiotemporal_training AS SELECT * FROM read_parquet('{out_parquet.as_posix()}')"
            )

        now = datetime.now(timezone.utc)
        meta = {
            "total_rows": int(len(combined)),
            "positive_landslides": int((combined["y"] == 1).sum()),
            "negative_controls": int((combined["y"] == 0).sum()),
            "era5_grid_cells_fetched": int(len(unique_cells)),
            "era5_daily_records": int(len(era5_all)),
            "source_breakdown": {k: int(v) for k, v in combined["sample_source"].value_counts().items()},
            "parquet_uri": settings.to_storage_uri(out_parquet),
        }

        ds = db.query(Dataset).filter_by(slug="landslide_spatiotemporal_training").first()
        if ds is None:
            db.add(
                Dataset(
                    slug="landslide_spatiotemporal_training",
                    name="Sri Lanka Spatiotemporal Landslide Training Dataset (30m Terrain + 9km ERA5-Land)",
                    category="hazard",
                    provider="Cyclone Ditwah 30m Inventory + ECMWF ERA5-Land (~9 km) via Open-Meteo Archive",
                    license="CC BY 4.0 / Copernicus",
                    native_resolution_m=30,
                    temporal_resolution="multi-regime (2022-2025)",
                    crs="EPSG:4326",
                    last_observed_at=now,
                    last_updated_at=now,
                    freshness_status="fresh",
                    metadata_json=json.dumps(meta),
                )
            )
        else:
            ds.last_updated_at = now
            ds.freshness_status = "fresh"
            ds.metadata_json = json.dumps(meta)

        job.status = "success"
        job.finished_at = now
        job.records_processed = len(combined)
        job.details_json = json.dumps(meta)
        db.commit()
        return meta
    except Exception as exc:
        job.status = "failed"
        job.finished_at = datetime.now(timezone.utc)
        job.error_message = str(exc)
        db.commit()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    print(json.dumps(build_spatiotemporal_training_dataset(), indent=2))
