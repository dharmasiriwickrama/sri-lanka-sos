"""Stage 1-4 Pipeline: Ingest & QC Cyclone Ditwah landslide inventory into Parquet + DuckDB + SQLite."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from app.config import settings
from app.db_duckdb import get_duckdb
from app.db_sqlite import SessionLocal
from app.geodata import nearest_district
from app.models import Dataset, ProcessingJob

SRI_LANKA_LAT_MIN, SRI_LANKA_LAT_MAX = 5.85, 9.90
SRI_LANKA_LON_MIN, SRI_LANKA_LON_MAX = 79.50, 81.95

REQUIRED_FEATURE_COLS = [
    "Raw_Slope_Value",
    "Raw_IMERG_48hr",
    "Raw_IMERG_7day",
    "Raw_SMAP_Moisture",
    "Raw_Aspect",
    "Raw_NDVI",
    "Raw_Plan_Curvature",
    "Raw_Profile_Curvature",
    "Raw_Sand",
    "Raw_Clay",
    "Raw_Silt",
    "Raw_BD",
    "Raw_Soil_Depth",
    "Raw_Road_Distance",
    "Raw_SRTM_Elevation",
    "Raw_SRTM_Slope",
]


def ingest_ditwah_inventory(csv_path: Path | None = None) -> dict[str, Any]:
    """Read raw CSV, run coordinate & null QC, write clean/quarantine Parquet, and register in DuckDB & SQLite."""
    source_path = csv_path or (settings.raw_dir / "landslide_results_final.csv")
    if not source_path.exists():
        raise FileNotFoundError(f"Landslide inventory CSV not found at {source_path}")

    started_at = datetime.now(timezone.utc)
    db = SessionLocal()
    job = ProcessingJob(
        job_name="ingest_ditwah_inventory",
        dataset_slug="ditwah_landslide_inventory",
        status="running",
        started_at=started_at,
    )
    db.add(job)
    db.commit()

    try:
        df = pd.read_csv(source_path)
        total_rows = len(df)

        # Quality control checks (no silent zero-filling or fabrication)
        qc_reasons: list[str] = []
        for idx, row in df.iterrows():
            reasons = []
            lat = row.get("Lat")
            lon = row.get("Lon")
            if pd.isna(lat) or pd.isna(lon):
                reasons.append("missing_coordinates")
            elif not (SRI_LANKA_LAT_MIN <= float(lat) <= SRI_LANKA_LAT_MAX and SRI_LANKA_LON_MIN <= float(lon) <= SRI_LANKA_LON_MAX):
                reasons.append("out_of_sri_lanka_bounds")

            missing_feats = [c for c in REQUIRED_FEATURE_COLS if c in df.columns and pd.isna(row[c])]
            if missing_feats:
                reasons.append(f"missing_features:{len(missing_feats)}")
            qc_reasons.append(";".join(reasons))

        df["qc_reason"] = qc_reasons
        clean_df = df[df["qc_reason"] == ""].drop(columns=["qc_reason"]).copy()
        quarantine_df = df[df["qc_reason"] != ""].copy()

        # Assign nearest Sri Lankan district & province to clean rows
        districts = []
        provinces = []
        for lat, lon in zip(clean_df["Lat"].astype(float), clean_df["Lon"].astype(float)):
            d = nearest_district(lat, lon)
            districts.append(d["name"])
            provinces.append(d["province"])
        clean_df["district"] = districts
        clean_df["province"] = provinces

        # Spatial block ID (~0.15 deg grid ~ 16 km) for spatial cross-validation
        clean_df["spatial_block"] = (
            (clean_df["Lat"] // 0.15).astype(int).astype(str)
            + "_"
            + (clean_df["Lon"] // 0.15).astype(int).astype(str)
        )

        settings.analytics_dir.mkdir(parents=True, exist_ok=True)
        clean_parquet = settings.analytics_dir / "ditwah_landslides_clean.parquet"
        quarantine_parquet = settings.analytics_dir / "ditwah_landslides_quarantine.parquet"
        clean_df.to_parquet(clean_parquet, index=False)
        quarantine_df.to_parquet(quarantine_parquet, index=False)

        with get_duckdb(read_only=False) as conn:
            conn.execute(
                f"CREATE OR REPLACE TABLE ditwah_landslides_clean AS SELECT * FROM read_parquet('{clean_parquet.as_posix()}')"
            )
            conn.execute(
                f"CREATE OR REPLACE TABLE ditwah_landslides_quarantine AS SELECT * FROM read_parquet('{quarantine_parquet.as_posix()}')"
            )

        checksum = hashlib.sha256(source_path.read_bytes()).hexdigest()
        now = datetime.now(timezone.utc)

        ds = db.query(Dataset).filter_by(slug="ditwah_landslide_inventory").first()
        meta = {
            "total_rows": total_rows,
            "clean_rows": len(clean_df),
            "quarantined_rows": len(quarantine_df),
            "positive_landslides": int((clean_df["y"] == 1).sum()),
            "negative_samples": int((clean_df["y"] == 0).sum()),
            "checksum_sha256": checksum,
            "parquet_uri": settings.to_storage_uri(clean_parquet),
        }
        if ds is None:
            ds = Dataset(
                slug="ditwah_landslide_inventory",
                name="Cyclone Ditwah Landslide Inventory (QC-Cleaned)",
                category="hazard",
                provider="Local Research Inventory (landslide_results_final.csv)",
                license="Project Internal / Research",
                native_resolution_m=30,
                temporal_resolution="event",
                crs="EPSG:4326",
                last_observed_at=now,
                last_updated_at=now,
                freshness_status="fresh",
                metadata_json=json.dumps(meta),
            )
            db.add(ds)
        else:
            ds.last_updated_at = now
            ds.freshness_status = "fresh"
            ds.metadata_json = json.dumps(meta)

        job.status = "success"
        job.finished_at = now
        job.records_processed = len(clean_df)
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
    print(json.dumps(ingest_ditwah_inventory(), indent=2))
