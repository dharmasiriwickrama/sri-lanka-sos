"""Upgrade Sri Lanka Landslide Training Inventory (2,914 samples) & All 14,043 GN Divisions
to 30m FABDEM v1.2 Bare-Earth DTM (forest canopy & buildings removed) via Google Earth Engine,
then rebuild the spatiotemporal training table and retrain the RF + XGBoost Landslide Ensemble.

What this script upgrades:
  1. `data/analytics/ditwah_landslides_clean.parquet`:
     - Replaces SRTM/ALOS DSM elevation, slope, aspect, plan & profile curvature with true
       30m bare-earth FABDEM v1.2 DTM (gap-filled on coasts with Copernicus GLO-30).
     - Preserves original DSM columns as `Orig_SRTM_Elevation` / `Orig_Slope_Value` for auditing.
  2. `data/analytics/sri_lanka_gn_master.parquet` (all 14,043 official Sri Lanka GN divisions):
     - Samples true 30m FABDEM v1.2 bare-earth `elev_m`, `slope_deg`, `aspect_deg`,
       `plan_curvature`, `profile_curvature`, `hand_30m_m`, `sink_depth_30m_m`, `slope_max_210m_deg`,
       plus 10m ESA WorldCover `esa_builtup_pct`, Sentinel-2 `ndvi`, and 250m SoilGrids
       (`sand_pct`, `clay_pct`, `silt_pct`, `bulk_density`) directly at every GN — eliminating
       the old 18 km IDW / district-mean terrain fallback!
  3. Rebuilds `data/analytics/landslide_spatiotemporal_training.parquet` using cached ERA5-Land controls
     and retrains `data/processed/models/landslide_models.joblib` + `model_metrics.json` + COG.

Usage (GitHub Actions or local with GEE auth):
  python -m pipeline.upgrade_landslide_fabdem --ee-project quantum-potion-479907-v9
  python -m pipeline.upgrade_landslide_fabdem --ee-project quantum-potion-479907-v9 --dry-run 10
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from app.config import settings
from app.db_duckdb import get_duckdb

logger = logging.getLogger("lankaweather.pipeline.upgrade_fabdem")

FABDEM_COLLECTION = "projects/sat-io/open-datasets/FABDEM"
GLO30_FALLBACK = "COPERNICUS/DEM/GLO30_2024_1"
WORLDCOVER_COLLECTION = "ESA/WorldCover/v200"
SENTINEL2_COLLECTION = "COPERNICUS/S2_SR_HARMONIZED"


def init_gee(project_id: str | None = None):
    """Initialize Google Earth Engine via Service Account JSON env var (GitHub Actions) or local OAuth."""
    import ee

    sa_json = os.environ.get("GEE_SERVICE_ACCOUNT_JSON")
    proj = project_id or os.environ.get("GEE_PROJECT_ID") or None
    if sa_json:
        sa_info = json.loads(sa_json)
        client_email = sa_info["client_email"]
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False, encoding="utf-8") as tf:
            tf.write(sa_json)
            key_path = tf.name
        creds = ee.ServiceAccountCredentials(client_email, key_path)
        ee.Initialize(credentials=creds, project=proj) if proj else ee.Initialize(credentials=creds)
        logger.info("Initialized GEE via Service Account (%s, project=%s).", client_email, proj)
        return ee

    ee.Initialize(project=proj) if proj else ee.Initialize()
    logger.info("Initialized GEE via local credentials (project=%s).", proj)
    return ee


def build_fabdem_terrain_image(ee, include_gn_extras: bool = False):
    """Build multi-band 30m FABDEM v1.2 bare-earth DTM + Zevenbergen-Thorne curvature & optional GN layers."""
    fabdem_col = ee.ImageCollection(FABDEM_COLLECTION)
    # Preserve native 1-arcsecond (~30.8m) projection before computing derivatives!
    fabdem_proj = fabdem_col.first().projection()
    dem_glo30 = ee.ImageCollection(GLO30_FALLBACK).select("DEM").mosaic()
    dem = fabdem_col.mosaic().unmask(dem_glo30).rename("fabdem_elev").toFloat().setDefaultProjection(fabdem_proj)

    slope = ee.Terrain.slope(dem).rename("fabdem_slope").toFloat()
    aspect = ee.Terrain.aspect(dem).rename("fabdem_aspect").toFloat()

    # Exact Zevenbergen & Thorne (1987) 3x3 finite-difference Plan & Profile Curvature on 30m grid (units: 1/m)
    L = 30.0
    kx = ee.Kernel.fixed(3, 3, [[0, 0, 0], [-1 / (2 * L), 0, 1 / (2 * L)], [0, 0, 0]], normalize=False)
    ky = ee.Kernel.fixed(3, 3, [[0, 1 / (2 * L), 0], [0, 0, 0], [0, -1 / (2 * L), 0]], normalize=False)
    kxx = ee.Kernel.fixed(3, 3, [[0, 0, 0], [1 / (L * L), -2 / (L * L), 1 / (L * L)], [0, 0, 0]], normalize=False)
    kyy = ee.Kernel.fixed(3, 3, [[0, 1 / (L * L), 0], [0, -2 / (L * L), 0], [0, 1 / (L * L), 0]], normalize=False)
    kxy = ee.Kernel.fixed(
        3,
        3,
        [[-1 / (4 * L * L), 0, 1 / (4 * L * L)], [0, 0, 0], [1 / (4 * L * L), 0, -1 / (4 * L * L)]],
        normalize=False,
    )

    zx = dem.convolve(kx)
    zy = dem.convolve(ky)
    zxx = dem.convolve(kxx)
    zyy = dem.convolve(kyy)
    zxy = dem.convolve(kxy)

    p = zx.multiply(zx).add(zy.multiply(zy))
    q = p.add(1.0)
    p_safe = p.max(1e-8)

    # Profile curvature (downslope acceleration) & Plan curvature (flow convergence/divergence)
    prof_num = zxx.multiply(zx).multiply(zx).add(zxy.multiply(zx).multiply(zy).multiply(2.0)).add(zyy.multiply(zy).multiply(zy))
    prof_curv = (
        prof_num.multiply(-1.0)
        .divide(p_safe.multiply(q.pow(1.5)))
        .where(p.lt(1e-6), 0.0)
        .clamp(-0.15, 0.15)
        .rename("fabdem_prof_curv")
        .toFloat()
    )

    plan_num = zxx.multiply(zy).multiply(zy).subtract(zxy.multiply(zx).multiply(zy).multiply(2.0)).add(zyy.multiply(zx).multiply(zx))
    plan_curv = (
        plan_num.multiply(-1.0)
        .divide(p_safe.pow(1.5))
        .where(p.lt(1e-6), 0.0)
        .clamp(-0.35, 0.35)
        .rename("fabdem_plan_curv")
        .toFloat()
    )

    bands = [dem, slope, aspect, plan_curv, prof_curv]

    if include_gn_extras:
        # 30m Bare-Earth local HAND (height above 450m local valley floor), closed-sink depth & nearby steep slope
        valley_floor = dem.focal_min(radius=450, kernelType="circle", units="meters")
        hand_30m = dem.subtract(valley_floor).max(0.0).rename("hand_30m_m").toFloat()
        local_mean_120 = dem.focal_mean(radius=120, kernelType="circle", units="meters")
        sink_depth = local_mean_120.subtract(dem).max(0.0).rename("sink_depth_30m_m").toFloat()
        slope_max_210 = slope.focal_max(radius=210, kernelType="circle", units="meters").rename("slope_max_210m_deg").toFloat()

        # 10m ESA WorldCover Built-up (class 50) imperviousness fraction averaged over 250m GN neighborhood
        wc = ee.ImageCollection(WORLDCOVER_COLLECTION).first().select("Map")
        builtup_frac = wc.eq(50).toFloat().focal_mean(radius=250, kernelType="circle", units="meters").rename("esa_builtup_pct")

        # 250m ISRIC SoilGrids (g/kg -> %; cg/cm3 -> g/cm3), unmasking dense urban masked pixels via 1.5km focal mean
        def _sg(asset: str, band: str, scale_div: float, out_name: str):
            raw = ee.Image(asset).select(band).divide(scale_div).toFloat()
            return raw.unmask(raw.focal_mean(radius=1500, kernelType="circle", units="meters")).rename(out_name)

        sand = _sg("projects/soilgrids-isric/sand_mean", "sand_0-5cm_mean", 10.0, "sg_sand")
        clay = _sg("projects/soilgrids-isric/clay_mean", "clay_0-5cm_mean", 10.0, "sg_clay")
        silt = _sg("projects/soilgrids-isric/silt_mean", "silt_0-5cm_mean", 10.0, "sg_silt")
        bdod = _sg("projects/soilgrids-isric/bdod_mean", "bdod_0-5cm_mean", 100.0, "sg_bd")

        bands.extend([hand_30m, sink_depth, slope_max_210, builtup_frac, sand, clay, silt, bdod])

    return ee.Image.cat(bands)


def _sample_points_chunked(
    ee,
    base_image,
    df_pts: pd.DataFrame,
    lat_col: str,
    lon_col: str,
    id_col: str,
    chunk_size: int = 400,
    include_s2_ndvi: bool = False,
) -> pd.DataFrame:
    """Spatially tile & batch-sample GEE raster bands at point coordinates with automatic retries."""
    work = df_pts[[id_col, lat_col, lon_col]].copy().reset_index(drop=True)
    # Sort spatially into ~33 km grid blocks so each chunk touches only 1-2 GEE tiles!
    work["_tile_y"] = (work[lat_col].astype(float) // 0.30).astype(int)
    work["_tile_x"] = (work[lon_col].astype(float) // 0.30).astype(int)
    work = work.sort_values(["_tile_y", "_tile_x"]).reset_index(drop=True)

    total = len(work)
    n_chunks = (total + chunk_size - 1) // chunk_size
    sampled_rows: list[dict[str, Any]] = []

    def _mask_s2(img):
        scl = img.select("SCL")
        mask = scl.neq(3).And(scl.neq(8)).And(scl.neq(9)).And(scl.neq(10))
        return img.updateMask(mask).divide(10000.0)

    for ci in range(n_chunks):
        sub = work.iloc[ci * chunk_size : (ci + 1) * chunk_size]
        feats = [
            ee.Feature(
                ee.Geometry.Point([float(r[lon_col]), float(r[lat_col])]),
                {"_rid": str(r[id_col])},
            )
            for _, r in sub.iterrows()
        ]
        fc = ee.FeatureCollection(feats)
        img = base_image

        if include_s2_ndvi:
            roi = fc.geometry().bounds().buffer(500)
            s2_ndvi = (
                ee.ImageCollection(SENTINEL2_COLLECTION)
                .filterBounds(roi)
                .filterDate("2025-01-01", "2026-06-01")
                .filter(ee.Filter.lt("CLOUDY_PIXEL_PERCENTAGE", 25))
                .map(_mask_s2)
                .median()
                .normalizedDifference(["B8", "B4"])
                .rename("s2_ndvi")
                .toFloat()
            )
            img = img.addBands(s2_ndvi)

        last_err: Exception | None = None
        for attempt in range(3):
            try:
                tile_scale = 2 if attempt == 0 else 4
                fc_res = img.reduceRegions(
                    collection=fc,
                    reducer=ee.Reducer.first(),
                    scale=30,
                    tileScale=tile_scale,
                )
                info = fc_res.getInfo()
                for f in info.get("features") or []:
                    props = f.get("properties") or {}
                    sampled_rows.append(props)
                break
            except Exception as exc:
                last_err = exc
                logger.warning("GEE chunk %d/%d failed (attempt %d/3): %s", ci + 1, n_chunks, attempt + 1, exc)
                time.sleep(4 * (attempt + 1))
        else:
            raise RuntimeError(f"GEE chunk {ci + 1}/{n_chunks} failed after 3 retries: {last_err}")

        if (ci + 1) % 5 == 0 or (ci + 1) == n_chunks:
            logger.info("Sampled %d / %d points (%d/%d chunks)...", len(sampled_rows), total, ci + 1, n_chunks)

    res_df = pd.DataFrame(sampled_rows)
    if "_rid" in res_df.columns:
        res_df = res_df.rename(columns={"_rid": id_col})
    return res_df


def upgrade_ditwah_and_gn_with_fabdem(
    project_id: str | None = None,
    dry_run: int = 0,
    skip_retrain: bool = False,
    chunk_size: int = 400,
) -> dict[str, Any]:
    """Run full 30m FABDEM v1.2 bare-earth terrain upgrade for training points + 14,043 GNs + model retrain."""
    ee = init_gee(project_id)

    clean_parquet = settings.analytics_dir / "ditwah_landslides_clean.parquet"
    gn_parquet = settings.analytics_dir / "sri_lanka_gn_master.parquet"
    if not clean_parquet.exists():
        raise FileNotFoundError(f"Missing {clean_parquet}")
    if not gn_parquet.exists():
        raise FileNotFoundError(f"Missing {gn_parquet}")

    dw = pd.read_parquet(clean_parquet)
    gn = pd.read_parquet(gn_parquet)

    if dry_run > 0:
        logger.info("=== DRY RUN MODE (%d points from Ditwah + %d from GN master) ===", dry_run, dry_run)
        dw_sub = dw.head(dry_run).copy()
        dw_sub["_row_id"] = dw_sub.index.astype(str)
        img_train = build_fabdem_terrain_image(ee, include_gn_extras=False)
        res_dw = _sample_points_chunked(ee, img_train, dw_sub, "Lat", "Lon", "_row_id", chunk_size=dry_run, include_s2_ndvi=False)

        gn_sub = gn.head(dry_run).copy()
        img_gn = build_fabdem_terrain_image(ee, include_gn_extras=True)
        res_gn = _sample_points_chunked(ee, img_gn, gn_sub, "lat", "lon", "gn_code", chunk_size=dry_run, include_s2_ndvi=True)
        return {
            "mode": "dry_run",
            "ditwah_sample": res_dw.head(5).to_dict(orient="records"),
            "gn_sample": res_gn.head(5).to_dict(orient="records"),
        }

    # --- STEP 1: Upgrade all 2,914 Cyclone Ditwah Landslide Training Points to 30m FABDEM v1.2 ---
    logger.info("Step 1/3: Sampling 30m FABDEM v1.2 bare-earth DTM for %d Cyclone Ditwah training points...", len(dw))
    dw["_row_id"] = dw.index.astype(str)
    img_train = build_fabdem_terrain_image(ee, include_gn_extras=False)
    res_dw = _sample_points_chunked(ee, img_train, dw, "Lat", "Lon", "_row_id", chunk_size=chunk_size, include_s2_ndvi=False)
    res_dw = res_dw.drop_duplicates(subset=["_row_id"]).set_index("_row_id")

    # Preserve original DSM values for audit comparison (only once)
    if "Orig_SRTM_Elevation" not in dw.columns:
        dw["Orig_SRTM_Elevation"] = dw["Raw_SRTM_Elevation"]
    if "Orig_Slope_Value" not in dw.columns:
        dw["Orig_Slope_Value"] = dw["Raw_Slope_Value"]

    dw_idx = dw["_row_id"]
    elev_new = pd.to_numeric(dw_idx.map(res_dw["fabdem_elev"]), errors="coerce")
    slope_new = pd.to_numeric(dw_idx.map(res_dw["fabdem_slope"]), errors="coerce")
    aspect_new = pd.to_numeric(dw_idx.map(res_dw["fabdem_aspect"]), errors="coerce")
    plan_new = pd.to_numeric(dw_idx.map(res_dw["fabdem_plan_curv"]), errors="coerce")
    prof_new = pd.to_numeric(dw_idx.map(res_dw["fabdem_prof_curv"]), errors="coerce")

    valid_dw = int(elev_new.notna().sum())
    dw["Raw_SRTM_Elevation"] = elev_new.fillna(dw["Raw_SRTM_Elevation"]).round(3)
    dw["Raw_Slope_Value"] = slope_new.fillna(dw["Raw_Slope_Value"]).round(4)
    dw["Raw_Aspect"] = aspect_new.fillna(dw["Raw_Aspect"]).round(3)
    dw["Raw_Plan_Curvature"] = plan_new.fillna(dw["Raw_Plan_Curvature"]).round(6)
    dw["Raw_Profile_Curvature"] = prof_new.fillna(dw["Raw_Profile_Curvature"]).round(6)
    dw["dem_source"] = "FABDEM_v1_2_30m_bare_earth"
    dw = dw.drop(columns=["_row_id"])
    dw.to_parquet(clean_parquet, index=False)

    with get_duckdb(read_only=False) as conn:
        conn.execute(
            f"CREATE OR REPLACE TABLE ditwah_landslides_clean AS SELECT * FROM read_parquet('{clean_parquet.as_posix()}')"
        )
    logger.info("Upgraded %d/%d Ditwah training points with 30m FABDEM v1.2.", valid_dw, len(dw))

    # --- STEP 2: Upgrade all 14,043 Sri Lanka GN Divisions to Direct 30m FABDEM + 10m WorldCover + S2 + SoilGrids ---
    logger.info("Step 2/3: Sampling 30m FABDEM v1.2 + 10m WorldCover + S2 NDVI + SoilGrids for %d GN divisions...", len(gn))
    img_gn = build_fabdem_terrain_image(ee, include_gn_extras=True)
    res_gn = _sample_points_chunked(ee, img_gn, gn, "lat", "lon", "gn_code", chunk_size=chunk_size, include_s2_ndvi=True)
    res_gn = res_gn.drop_duplicates(subset=["gn_code"]).set_index("gn_code")

    def _map_num(col: str, fallback: pd.Series, decimals: int = 3, clip_lo: float | None = None, clip_hi: float | None = None) -> pd.Series:
        if col not in res_gn.columns:
            return fallback
        s = pd.to_numeric(gn["gn_code"].astype(str).map(res_gn[col]), errors="coerce")
        if clip_lo is not None or clip_hi is not None:
            s = s.clip(lower=clip_lo, upper=clip_hi)
        return s.fillna(fallback).round(decimals)

    valid_gn = int(pd.to_numeric(gn["gn_code"].astype(str).map(res_gn["fabdem_elev"]), errors="coerce").notna().sum())

    gn["elev_m"] = _map_num("fabdem_elev", gn["elev_m"], decimals=1, clip_lo=-2.0, clip_hi=2600.0)
    gn["slope_deg"] = _map_num("fabdem_slope", gn["slope_deg"], decimals=2, clip_lo=0.0, clip_hi=80.0)
    gn["aspect_deg"] = _map_num("fabdem_aspect", gn["aspect_deg"], decimals=1, clip_lo=0.0, clip_hi=360.0)
    gn["plan_curvature"] = _map_num("fabdem_plan_curv", gn["plan_curvature"], decimals=5, clip_lo=-0.35, clip_hi=0.35)
    gn["profile_curvature"] = _map_num("fabdem_prof_curv", gn["profile_curvature"], decimals=5, clip_lo=-0.15, clip_hi=0.15)
    gn["hand_30m_m"] = _map_num("hand_30m_m", pd.Series(np.full(len(gn), np.nan)), decimals=1, clip_lo=0.0, clip_hi=500.0)
    gn["sink_depth_30m_m"] = _map_num("sink_depth_30m_m", pd.Series(np.zeros(len(gn))), decimals=2, clip_lo=0.0, clip_hi=30.0)
    gn["slope_max_210m_deg"] = _map_num("slope_max_210m_deg", gn["slope_deg"], decimals=2, clip_lo=0.0, clip_hi=85.0)
    gn["esa_builtup_pct"] = _map_num("esa_builtup_pct", pd.Series(np.full(len(gn), np.nan)), decimals=3, clip_lo=0.0, clip_hi=1.0)
    gn["ndvi"] = _map_num("s2_ndvi", gn["ndvi"], decimals=3, clip_lo=-0.2, clip_hi=1.0)
    gn["sand_pct"] = _map_num("sg_sand", gn["sand_pct"], decimals=2, clip_lo=5.0, clip_hi=95.0)
    gn["clay_pct"] = _map_num("sg_clay", gn["clay_pct"], decimals=2, clip_lo=2.0, clip_hi=85.0)
    gn["silt_pct"] = _map_num("sg_silt", gn["silt_pct"], decimals=2, clip_lo=2.0, clip_hi=85.0)
    gn["bulk_density"] = _map_num("sg_bd", gn["bulk_density"], decimals=3, clip_lo=0.6, clip_hi=2.1)
    gn["terrain_source"] = "FABDEM_v1_2_30m_WorldCover10m_S2_SoilGrids250m"

    gn.to_parquet(gn_parquet, index=False)
    with get_duckdb(read_only=False) as conn:
        conn.execute(
            f"CREATE OR REPLACE TABLE sri_lanka_gn_master AS SELECT * FROM read_parquet('{gn_parquet.as_posix()}')"
        )
    logger.info("Upgraded %d/%d Sri Lanka GN divisions with 30m FABDEM v1.2 + WorldCover 10m + S2 + SoilGrids.", valid_gn, len(gn))

    # --- STEP 3: Rebuild Spatiotemporal Dataset & Retrain RF + XGBoost Landslide Ensemble ---
    retrain_summary: dict[str, Any] = {"skipped": True}
    if not skip_retrain:
        logger.info("Step 3/3: Rebuilding spatiotemporal training set (using cached ERA5-Land controls) & retraining RF + XGBoost...")
        from app.db_sqlite import init_sqlite_db
        from pipeline.enrich_highres_training import build_spatiotemporal_training_dataset
        from pipeline.train_landslide_models import train_and_register_models

        init_sqlite_db()
        st_meta = build_spatiotemporal_training_dataset(force_refresh_era5=False)
        ml_metrics = train_and_register_models()
        retrain_summary = {
            "skipped": False,
            "spatiotemporal_rows": st_meta["total_rows"],
            "static_rf_spatial_auc": ml_metrics["static_susceptibility"]["random_forest"]["spatial_block_cv"]["roc_auc"],
            "static_xgb_spatial_auc": ml_metrics["static_susceptibility"]["xgboost"]["spatial_block_cv"]["roc_auc"],
            "dynamic_rf_spatial_auc": ml_metrics["dynamic_risk"]["random_forest"]["spatial_block_cv"]["roc_auc"],
            "dynamic_xgb_spatial_auc": ml_metrics["dynamic_risk"]["xgboost"]["spatial_block_cv"]["roc_auc"],
            "physical_sanity_checks": ml_metrics["physical_scenario_sanity_checks"],
        }

    return {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "dem_model": "FABDEM v1.2 (30m Bare-Earth DTM, GLO-30 coastal gap-fill)",
        "ditwah_points_upgraded": valid_dw,
        "ditwah_points_total": len(dw),
        "gn_divisions_upgraded": valid_gn,
        "gn_divisions_total": len(gn),
        "retrain": retrain_summary,
    }


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [%(name)s] %(message)s")
    parser = argparse.ArgumentParser(description="Upgrade landslide training & 14,043 GNs to 30m FABDEM v1.2 DTM")
    parser.add_argument("--ee-project", default=None, help="Google Earth Engine project ID (e.g. quantum-potion-479907-v9)")
    parser.add_argument("--dry-run", type=int, default=0, help="Sample only N points without writing files or retraining")
    parser.add_argument("--skip-retrain", action="store_true", help="Only update Parquets, skip RF/XGBoost retrain")
    parser.add_argument("--chunk-size", type=int, default=400, help="Points per GEE reduceRegions batch")
    args = parser.parse_args()

    out = upgrade_ditwah_and_gn_with_fabdem(
        project_id=args.ee_project,
        dry_run=args.dry_run,
        skip_retrain=args.skip_retrain,
        chunk_size=args.chunk_size,
    )
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
