"""Ingest all ~14,043 official Sri Lanka Grama Niladhari (GN) divisions from HDX COD-AB (Survey Dept)
into DuckDB/Parquet & GeoPackage, enriched with spatial terrain/soil features for national ML scoring.
"""
from __future__ import annotations

import ast
import json
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import geopandas as gpd
import httpx
import numpy as np
import pandas as pd
from scipy.spatial import cKDTree
from shapely.geometry import Point

from app.config import settings
from app.db_duckdb import get_duckdb
from app.db_sqlite import SessionLocal
from app.geodata import SRI_LANKA_DISTRICTS
from app.models import Dataset, ProcessingJob

HDX_GDB_ZIP_URL = (
    "https://data.humdata.org/dataset/0bedcaf3-88cd-4591-b9d5-5d3220e26abf/"
    "resource/3bc0e89f-92c9-42f7-86f6-062949cbf8f1/download/lka_admin_boundaries.gdb.zip"
)


def _load_gn_base_dataframe() -> tuple[pd.DataFrame, str]:
    """Load all 14,043 official Sri Lanka GN divisions with coordinates.

    Priority:
    1. Local HDX COD-AB GeoDatabase (`lka_admin_boundaries.gdb.zip`) if already downloaded and valid.
    2. Local HDX COD-AB Excel (`lka_admin_boundaries.xlsx`, 14,043 GN rows) joined with
       `gnd_nuuuwan.tsv` (Department of Census & Statistics / Survey Dept GN centroids & population).
    """
    zip_path = settings.raw_dir / "lka_admin_boundaries.gdb.zip"
    gdb_extract_dir = settings.raw_dir / "lka_cod_ab"

    if zip_path.exists() and zipfile.is_zipfile(zip_path):
        gdb_dirs = list(gdb_extract_dir.glob("*.gdb")) if gdb_extract_dir.exists() else []
        if not gdb_dirs:
            gdb_extract_dir.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(zip_path, "r") as zf:
                zf.extractall(gdb_extract_dir)
            gdb_dirs = list(gdb_extract_dir.glob("*.gdb"))
        if gdb_dirs:
            gdf = gpd.read_file(gdb_dirs[0], layer="lka_admin4")
            if gdf.crs is not None and gdf.crs.to_epsg() != 4326:
                gdf = gdf.to_crs(epsg=4326)
            centroids_wgs84 = gdf.to_crs(epsg=32644).geometry.centroid.to_crs(epsg=4326)
            df = pd.DataFrame(
                {
                    "gn_code": gdf["adm4_pcode"].astype(str),
                    "name": gdf["adm4_name"].fillna("").astype(str).str.strip(),
                    "name_si": gdf["adm4_name1"].fillna("").astype(str).str.strip() if "adm4_name1" in gdf.columns else "",
                    "ds_code": gdf["adm3_pcode"].astype(str),
                    "ds_division": gdf["adm3_name"].fillna("").astype(str).str.strip(),
                    "district_code": gdf["adm2_pcode"].astype(str),
                    "district": gdf["adm2_name"].fillna("").astype(str).str.strip(),
                    "province": gdf["adm1_name"].fillna("").astype(str).str.strip(),
                    "area_km2": pd.to_numeric(gdf["area_sqkm"], errors="coerce").round(3),
                    "population": np.nan,
                    "lat": centroids_wgs84.y.round(5),
                    "lon": centroids_wgs84.x.round(5),
                }
            )
            return df, "HDX OCHA COD-AB GeoDatabase (lka_admin4)"

    xlsx_path = settings.raw_dir / "lka_admin_boundaries.xlsx"
    tsv_path = settings.raw_dir / "gnd_nuuuwan.tsv"
    if not xlsx_path.exists() or not tsv_path.exists():
        raise FileNotFoundError(
            f"Expected {xlsx_path} and {tsv_path} (or valid {zip_path}) in {settings.raw_dir}"
        )

    hdx = pd.read_excel(xlsx_path, sheet_name="lka_admin4")
    gig = pd.read_csv(tsv_path, sep="\t")

    def _parse_centroid(val: Any) -> tuple[float, float]:
        if pd.isna(val) or str(val).strip() in ("", "None"):
            return (np.nan, np.nan)
        try:
            coords = ast.literal_eval(str(val))
            if isinstance(coords, (list, tuple)) and len(coords) == 2:
                return (float(coords[0]), float(coords[1]))
        except Exception:
            pass
        return (np.nan, np.nan)

    parsed = gig["centroid"].map(_parse_centroid)
    gig["lat"] = [p[0] for p in parsed]
    gig["lon"] = [p[1] for p in parsed]
    gig["src_key"] = gig["id"].astype(str).str.replace("-", "", regex=False).str.strip()
    gig["population"] = pd.to_numeric(gig["population"], errors="coerce")

    gig_lookup = gig.drop_duplicates(subset=["src_key"])[["src_key", "lat", "lon", "population"]]

    hdx["src_key"] = hdx["adm4_srcid"].fillna("").astype(str).str.replace("-", "", regex=False).str.strip()
    merged = hdx.merge(gig_lookup, on="src_key", how="left")

    # Fill any unmatched GN rows (e.g. newly split GNs) with their DSD mean centroid, then District centroid
    dsd_means = merged.groupby("adm3_pcode")[["lat", "lon"]].transform("mean")
    merged["lat"] = merged["lat"].fillna(dsd_means["lat"])
    merged["lon"] = merged["lon"].fillna(dsd_means["lon"])

    dist_aliases = {"Moneragala": "Monaragala", "Nuwaraeliya": "Nuwara Eliya"}
    merged["adm2_name_norm"] = merged["adm2_name"].fillna("").astype(str).str.strip().replace(dist_aliases)
    dist_lat = {d["name"]: float(d["lat"]) for d in SRI_LANKA_DISTRICTS}
    dist_lon = {d["name"]: float(d["lon"]) for d in SRI_LANKA_DISTRICTS}
    merged["lat"] = merged["lat"].fillna(merged["adm2_name_norm"].map(dist_lat))
    merged["lon"] = merged["lon"].fillna(merged["adm2_name_norm"].map(dist_lon))

    df = pd.DataFrame(
        {
            "gn_code": merged["adm4_pcode"].astype(str),
            "name": merged["adm4_name"].fillna("").astype(str).str.strip(),
            "name_si": merged["adm4_name1"].fillna("").astype(str).str.strip() if "adm4_name1" in merged.columns else "",
            "ds_code": merged["adm3_pcode"].astype(str),
            "ds_division": merged["adm3_name"].fillna("").astype(str).str.strip(),
            "district_code": merged["adm2_pcode"].astype(str),
            "district": merged["adm2_name_norm"],
            "province": merged["adm1_name"].fillna("").astype(str).str.strip(),
            "area_km2": pd.to_numeric(merged["area_sqkm"], errors="coerce").round(3),
            "population": merged["population"].round(0),
            "lat": pd.to_numeric(merged["lat"], errors="coerce").round(5),
            "lon": pd.to_numeric(merged["lon"], errors="coerce").round(5),
        }
    )
    return df, "HDX OCHA COD-AB (2026-12-18) + Survey Dept/DCS GN Centroids (gig-data)"


def ingest_national_gn_divisions() -> dict[str, Any]:
    """Extract all 14,043 official Sri Lanka GN divisions, enrich terrain features, and save to DuckDB & GPKG."""
    started_at = datetime.now(timezone.utc)
    db = SessionLocal()
    job = ProcessingJob(
        job_name="ingest_national_gn_divisions",
        dataset_slug="sri_lanka_gn_14043",
        status="running",
        started_at=started_at,
    )
    db.add(job)
    db.commit()

    try:
        df, source_desc = _load_gn_base_dataframe()

        # Normalize district names (e.g., "Moneragala" -> "Monaragala") to match weather/district registry
        dist_aliases = {"Moneragala": "Monaragala", "Nuwaraeliya": "Nuwara Eliya"}
        df["district"] = df["district"].replace(dist_aliases)

        # District terrain baselines
        dist_elev = {d["name"]: float(d["mean_elev_m"]) for d in SRI_LANKA_DISTRICTS}
        dist_slope = {d["name"]: float(d["mean_slope_deg"]) for d in SRI_LANKA_DISTRICTS}

        # Enrich with spatial nearest-neighbor terrain/soil/NDVI from QC-cleaned Cyclone Ditwah 30m samples via cKDTree
        ditwah_parquet = settings.analytics_dir / "ditwah_landslides_clean.parquet"
        if ditwah_parquet.exists():
            dw = pd.read_parquet(ditwah_parquet)
            tree = cKDTree(dw[["Lat", "Lon"]].to_numpy(dtype=float))
            dists_deg, idxs = tree.query(df[["lat", "lon"]].to_numpy(dtype=float), k=5)

            # Inverse-distance weighted blend when within 0.15 deg (~16 km) of Ditwah samples; else district baseline
            nearest_deg = dists_deg[:, 0]
            w_local = np.clip(1.0 - (nearest_deg / 0.18), 0.0, 1.0)
            inv_w = 1.0 / (dists_deg + 1e-4)
            inv_w = inv_w / inv_w.sum(axis=1, keepdims=True)

            def idw_col(col_name: str, fallback_series: np.ndarray) -> np.ndarray:
                vals = dw[col_name].to_numpy(dtype=float)[idxs]
                local_est = (vals * inv_w).sum(axis=1)
                return np.round(w_local * local_est + (1.0 - w_local) * fallback_series, 3)

            base_elev = df["district"].map(dist_elev).fillna(80.0).to_numpy(dtype=float)
            base_slope = df["district"].map(dist_slope).fillna(4.0).to_numpy(dtype=float)

            df["elev_m"] = idw_col("Raw_SRTM_Elevation", base_elev).round(1)
            df["slope_deg"] = idw_col("Raw_Slope_Value", base_slope).round(2)
            df["aspect_deg"] = idw_col("Raw_Aspect", np.full(len(df), 180.0)).round(1)
            df["ndvi"] = idw_col("Raw_NDVI", np.full(len(df), 0.68)).round(3)
            df["plan_curvature"] = idw_col("Raw_Plan_Curvature", np.zeros(len(df)))
            df["profile_curvature"] = idw_col("Raw_Profile_Curvature", np.zeros(len(df)))
            df["sand_pct"] = idw_col("Raw_Sand", np.full(len(df), float(dw["Raw_Sand"].median()))).round(2)
            df["clay_pct"] = idw_col("Raw_Clay", np.full(len(df), float(dw["Raw_Clay"].median()))).round(2)
            df["silt_pct"] = idw_col("Raw_Silt", np.full(len(df), float(dw["Raw_Silt"].median()))).round(2)
            df["bulk_density"] = idw_col("Raw_BD", np.full(len(df), float(dw["Raw_BD"].median()))).round(3)
            df["soil_depth_cm"] = idw_col("Raw_Soil_Depth", np.full(len(df), float(dw["Raw_Soil_Depth"].median()))).round(1)
            df["road_distance"] = idw_col("Raw_Road_Distance", np.full(len(df), float(dw["Raw_Road_Distance"].median()))).round(3)
            df["terrain_source"] = np.where(w_local > 0.25, "ditwah_30m_idw", "district_dsm_baseline")
        else:
            df["elev_m"] = df["district"].map(dist_elev).fillna(80.0)
            df["slope_deg"] = df["district"].map(dist_slope).fillna(4.0)
            df["aspect_deg"] = 180.0
            df["ndvi"] = 0.68
            df["terrain_source"] = "district_dsm_baseline"

        # Save Parquet + DuckDB table
        settings.analytics_dir.mkdir(parents=True, exist_ok=True)
        gn_parquet = settings.analytics_dir / "sri_lanka_gn_master.parquet"
        df.to_parquet(gn_parquet, index=False)

        with get_duckdb(read_only=False) as conn:
            conn.execute(
                f"CREATE OR REPLACE TABLE sri_lanka_gn_master AS SELECT * FROM read_parquet('{gn_parquet.as_posix()}')"
            )

        # Also save compact OGC GeoPackage of all 14,043 GN centroids
        gn_gpkg = settings.static_dir / "sri_lanka_gn_14043.gpkg"
        gdf_pts = gpd.GeoDataFrame(
            df[["gn_code", "name", "ds_division", "district", "province", "area_km2", "population", "elev_m", "slope_deg"]],
            geometry=gpd.points_from_xy(df["lon"], df["lat"]),
            crs="EPSG:4326",
        )
        gdf_pts.to_file(gn_gpkg, layer="gn_divisions", driver="GPKG")

        now = datetime.now(timezone.utc)
        meta = {
            "total_gn_divisions": len(df),
            "districts_covered": int(df["district"].nunique()),
            "ds_divisions_covered": int(df["ds_division"].nunique()),
            "source": source_desc,
            "parquet_uri": settings.to_storage_uri(gn_parquet),
            "gpkg_uri": settings.to_storage_uri(gn_gpkg),
        }
        ds = db.query(Dataset).filter_by(slug="sri_lanka_gn_14043").first()
        if ds is None:
            db.add(
                Dataset(
                    slug="sri_lanka_gn_14043",
                    name="Sri Lanka Official ADM4 Grama Niladhari Divisions (14,043 GN)",
                    category="geospatial",
                    provider="Survey Department of Sri Lanka via HDX (OCHA COD-AB)",
                    license="CC BY-IGO",
                    native_resolution_m=30,
                    temporal_resolution="static (2026-12-18 release)",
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
        job.records_processed = len(df)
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
    print(json.dumps(ingest_national_gn_divisions(), indent=2))
