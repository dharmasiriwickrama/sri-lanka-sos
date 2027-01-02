"""Build a multi-storm, matched-highland Sri Lanka landslide training dataset fusing:
1. Official NBRO LRIP (lrip.nbro.gov.lk) Multi-Year Dated Monsoon Landslide Incidents (2021-2025)
   paired with real ECMWF ERA5-Land (~9 km) 48h/7d rainfall & root-zone soil moisture on each incident date.
2. Official NBRO LRIP Site-Specific Geotechnical Investigations (7,645 SPI sites across 10 hill districts)
   and Official NBRO 1:10,000 / 1:50,000 Landslide Hazard Zonation tiles (z=11, ~76 m/px).
3. 30m Bare-Earth FABDEM v1.2 Cyclone Ditwah Landslide Inventory (1,452 extreme-storm landslides).
4. Matched Highland Non-Landslide Controls (elev >= 100m or slope >= 7 deg, > 1.0 km from all mapped
   NBRO/Ditwah landslides, low/modest NBRO zonation) evaluated under real dry, heavy-monsoon (100-250 mm/48h),
   and extreme-rain regimes — eliminating highland static saturation & single-storm overfitting.
"""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone
from typing import Any

import httpx
import numpy as np
import pandas as pd
from scipy.spatial import cKDTree

from app.config import settings
from app.db_duckdb import get_duckdb
from app.db_sqlite import SessionLocal
from app.models import Dataset, ProcessingJob
from pipeline.ingest_nbro_lrip import (
    enrich_gn_master_with_nbro_lrip,
    fetch_nbro_lrip_inventories,
    sample_nbro_hazard_zonation_tiles,
)

logger = logging.getLogger("lankaweather.pipeline.enrich_highres_training")

OPEN_METEO_ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"


def _fetch_era5_batch(
    coords: list[tuple[float, float]],
    start_date: str = "2024-01-01",
    end_date: str = "2024-12-31",
) -> pd.DataFrame:
    """Fetch real ERA5-Land (~9 km) daily rainfall & multi-depth root-zone soil moisture."""
    params = {
        "latitude": ",".join(f"{lat:.2f}" for lat, _ in coords),
        "longitude": ",".join(f"{lon:.2f}" for _, lon in coords),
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
                r24 = pd.Series(pd.to_numeric(daily["precipitation_sum"], errors="coerce")).fillna(0.0)
                sm0 = pd.Series(pd.to_numeric(daily["soil_moisture_0_to_7cm_mean"], errors="coerce"))
                sm1 = pd.Series(pd.to_numeric(daily["soil_moisture_7_to_28cm_mean"], errors="coerce"))
                sm2 = pd.Series(pd.to_numeric(daily["soil_moisture_28_to_100cm_mean"], errors="coerce"))
                df = pd.DataFrame(
                    {
                        "date": pd.to_datetime(daily["time"]).strftime("%Y-%m-%d"),
                        "rain_24h": r24,
                        "sm_0_7": sm0,
                        "sm_7_28": sm1,
                        "sm_28_100": sm2,
                    }
                )
                df["rain_48h"] = df["rain_24h"].rolling(2, min_periods=1).sum()
                df["rain_7d"] = df["rain_24h"].rolling(7, min_periods=1).sum()
                df["root_sm"] = (
                    0.15 * df["sm_0_7"].fillna(df["sm_7_28"])
                    + 0.35 * df["sm_7_28"].fillna(df["sm_28_100"])
                    + 0.50 * df["sm_28_100"].fillna(df["sm_7_28"])
                ).fillna(0.32)
                df["era5_lat"] = round(float(req_lat), 2)
                df["era5_lon"] = round(float(req_lon), 2)
                frames.append(df)
            return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
        except Exception:
            if attempt == 3:
                raise
            time.sleep(2.5 * (attempt + 1))
    return pd.DataFrame()


def add_physical_interaction_features(df: pd.DataFrame) -> pd.DataFrame:
    """Compute physically-grounded hydro-geomorphic & geological zonation interaction features."""
    out = df.copy()
    slope = np.clip(pd.to_numeric(out["Raw_Slope_Value"], errors="coerce").fillna(0.0), 0.0, 80.0)
    rain48 = np.clip(pd.to_numeric(out["Raw_IMERG_48hr"], errors="coerce").fillna(0.0), 0.0, 2000.0)
    rain7d = np.clip(pd.to_numeric(out["Raw_IMERG_7day"], errors="coerce").fillna(0.0), 0.0, 4000.0)
    sm = np.clip(pd.to_numeric(out["Raw_SMAP_Moisture"], errors="coerce").fillna(0.25), 0.05, 0.70)
    z_pt = np.clip(pd.to_numeric(out.get("nbro_zonation_score", 0.10), errors="coerce").fillna(0.10), 0.05, 1.0)
    z_max = np.clip(pd.to_numeric(out.get("nbro_zonation_max_300m", z_pt), errors="coerce").fillna(z_pt), 0.05, 1.0)

    out["nbro_zonation_score"] = np.round(z_pt, 3)
    out["nbro_zonation_max_300m"] = np.round(z_max, 3)
    out["rain_intensity_ratio"] = np.round(rain48 / (rain7d + 1.0), 4)
    out["slope_x_rain48"] = np.round(slope * np.log1p(rain48), 4)
    out["slope_x_moisture"] = np.round(slope * sm, 4)
    out["antecedent_saturation_index"] = np.round(np.log1p(rain7d) * sm, 4)
    out["zonation_x_rain48"] = np.round(z_max * np.log1p(rain48), 4)
    return out


def _spatial_block_id(lat: float, lon: float) -> str:
    return f"b_{int(math.floor(lat / 0.15))}_{int(math.floor(lon / 0.15))}"


import math  # noqa: E402


def _gn_rows_to_feature_df(df_sub: pd.DataFrame, medians: dict[str, float]) -> pd.DataFrame:
    """Map GN master columns (30m FABDEM v1.2 + SoilGrids + S2 NDVI + NBRO zonation) to exact ML schema."""
    def _col(name: str, med_k: str) -> np.ndarray:
        if name in df_sub.columns:
            return pd.to_numeric(df_sub[name], errors="coerce").fillna(medians[med_k]).to_numpy(dtype=float)
        return np.full(len(df_sub), medians[med_k], dtype=float)

    lats = df_sub["lat"].to_numpy(dtype=float)
    lons = df_sub["lon"].to_numpy(dtype=float)
    return pd.DataFrame(
        {
            "Lat": lats,
            "Lon": lons,
            "district": df_sub["district"].astype(str).to_numpy(),
            "province": df_sub["province"].astype(str).to_numpy(),
            "spatial_block": [_spatial_block_id(la, lo) for la, lo in zip(lats, lons)],
            "Raw_Slope_Value": _col("slope_deg", "Raw_Slope_Value"),
            "Raw_SRTM_Elevation": _col("elev_m", "Raw_SRTM_Elevation"),
            "Raw_Aspect": _col("aspect_deg", "Raw_Aspect"),
            "Raw_Plan_Curvature": _col("plan_curvature", "Raw_Plan_Curvature"),
            "Raw_Profile_Curvature": _col("profile_curvature", "Raw_Profile_Curvature"),
            "Raw_NDVI": _col("ndvi", "Raw_NDVI"),
            "Raw_Sand": _col("sand_pct", "Raw_Sand"),
            "Raw_Clay": _col("clay_pct", "Raw_Clay"),
            "Raw_Silt": _col("silt_pct", "Raw_Silt"),
            "Raw_BD": _col("bulk_density", "Raw_BD"),
            "Raw_Soil_Depth": _col("soil_depth_cm", "Raw_Soil_Depth"),
            "Raw_Road_Distance": _col("road_distance", "Raw_Road_Distance"),
            "nbro_zonation_score": pd.to_numeric(df_sub.get("nbro_zonation_score", 0.10), errors="coerce").fillna(0.10).to_numpy(dtype=float),
            "nbro_zonation_max_300m": pd.to_numeric(df_sub.get("nbro_zonation_max_300m", 0.10), errors="coerce").fillna(0.10).to_numpy(dtype=float),
        }
    )


def _attach_nearest_gn_terrain(
    pts_df: pd.DataFrame,
    gn_df: pd.DataFrame,
    gn_tree: cKDTree,
    medians: dict[str, float],
) -> pd.DataFrame:
    """Attach 30m FABDEM terrain/SoilGrids/NDVI from nearest GN + exact NBRO 1:10k/1:50k zonation at point (lat, lon)."""
    if pts_df.empty:
        return pd.DataFrame()
    lats = pts_df["lat"].to_numpy(dtype=float)
    lons = pts_df["lon"].to_numpy(dtype=float)
    _, idxs = gn_tree.query(np.column_stack([lats, lons]), k=1)
    matched_gn = gn_df.iloc[idxs].reset_index(drop=True)
    feat = _gn_rows_to_feature_df(matched_gn, medians)
    feat["Lat"] = lats
    feat["Lon"] = lons
    feat["spatial_block"] = [_spatial_block_id(la, lo) for la, lo in zip(lats, lons)]
    # Override zonation with exact point-level 1:10k/1:50k NBRO tile sampling
    z_pt, z_max, _ = sample_nbro_hazard_zonation_tiles(lats, lons, zoom=11)
    feat["nbro_zonation_score"] = np.round(z_pt, 3)
    feat["nbro_zonation_max_300m"] = np.round(z_max, 3)
    return feat


def build_spatiotemporal_training_dataset(force_refresh_era5: bool = False) -> dict[str, Any]:
    """Build BOTH matched-highland static training AND multi-storm monsoon+cyclone dynamic training tables."""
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

        gn_parquet = settings.analytics_dir / "sri_lanka_gn_master.parquet"
        df_gn = pd.read_parquet(gn_parquet)
        if "nbro_zonation_score" not in df_gn.columns or "nbro_zonation_max_300m" not in df_gn.columns:
            enrich_gn_master_with_nbro_lrip(force_refresh=False)
            df_gn = pd.read_parquet(gn_parquet)

        inv = fetch_nbro_lrip_inventories(force_refresh=False)
        df_inc = inv["incidents"].dropna(subset=["lat", "lon", "incident_date"]).copy()
        df_spi = inv["spi"].dropna(subset=["lat", "lon"]).copy()
        df_nbro_dit = inv["ditwah"].dropna(subset=["lat", "lon"]).copy()

        dw = pd.read_parquet(clean_parquet)
        # Ensure Cyclone Ditwah inventory has exact point-level NBRO 1:10k/1:50k zonation
        if "nbro_zonation_score" not in dw.columns or "nbro_zonation_max_300m" not in dw.columns:
            z_dw, z_dw_max, _ = sample_nbro_hazard_zonation_tiles(
                dw["Lat"].to_numpy(dtype=float), dw["Lon"].to_numpy(dtype=float), zoom=11
            )
            dw["nbro_zonation_score"] = np.round(z_dw, 3)
            dw["nbro_zonation_max_300m"] = np.round(z_dw_max, 3)
            dw.to_parquet(clean_parquet, index=False)

        static_cols = [
            "Raw_Slope_Value", "Raw_SRTM_Elevation", "Raw_Aspect", "Raw_Plan_Curvature",
            "Raw_Profile_Curvature", "Raw_NDVI", "Raw_Sand", "Raw_Clay", "Raw_Silt",
            "Raw_BD", "Raw_Soil_Depth", "Raw_Road_Distance",
            "nbro_zonation_score", "nbro_zonation_max_300m",
        ]
        gn_tree = cKDTree(df_gn[["lat", "lon"]].to_numpy(dtype=float))
        rng = np.random.default_rng(42)

        # Harmonize SoilGrids & road-distance domain on Ditwah points to the exact same GN master layer
        # so RF/XGBoost cannot overfit to legacy CSV soil-unit differences (eliminates dataset-source leakage).
        _, dw_gn_idx = gn_tree.query(dw[["Lat", "Lon"]].to_numpy(dtype=float), k=1)
        gn_match_dw = df_gn.iloc[dw_gn_idx].reset_index(drop=True)
        for src_col, dst_col in (
            ("sand_pct", "Raw_Sand"),
            ("clay_pct", "Raw_Clay"),
            ("silt_pct", "Raw_Silt"),
            ("bulk_density", "Raw_BD"),
            ("soil_depth_cm", "Raw_Soil_Depth"),
            ("road_distance", "Raw_Road_Distance"),
        ):
            if src_col in gn_match_dw.columns:
                vals = pd.to_numeric(gn_match_dw[src_col], errors="coerce").to_numpy(dtype=float)
                orig = pd.to_numeric(dw[dst_col], errors="coerce").to_numpy(dtype=float)
                dw[dst_col] = np.where(np.isfinite(vals), vals, orig)

        medians = {c: float(pd.to_numeric(dw[c], errors="coerce").median()) for c in static_cols}

        # ------------------------------------------------------------------
        # 1. BUILD MATCHED HIGHLAND + LOWLAND STATIC SUSCEPTIBILITY DATASET
        # ------------------------------------------------------------------
        pos_dit = dw[dw["y"] == 1].copy()
        pos_dit_static = pos_dit[["Lat", "Lon", "district", "province", "spatial_block"] + static_cols].copy()
        pos_dit_static["y"] = 1
        pos_dit_static["sample_source"] = "ditwah_30m_landslide"
        pos_dit_static["sample_weight"] = 1.0

        # Official NBRO 2021-2025 Incidents (real monsoon & cutting-failure locations across 12 districts)
        inc_feat = _attach_nearest_gn_terrain(df_inc, df_gn, gn_tree, medians)
        inc_feat["y"] = 1
        inc_feat["sample_source"] = "nbro_lrip_incident_2021_2025"
        inc_feat["sample_weight"] = 2.0
        inc_feat["incident_date"] = df_inc["incident_date"].astype(str).to_numpy()

        # Spatially balanced NBRO High-Risk SPI Geotechnical Investigations (10 hill districts, >300m from Ditwah)
        spi_high = df_spi[df_spi["risk_level"].str.lower() == "high"].copy()
        if not spi_high.empty:
            dit_tree = cKDTree(pos_dit[["Lat", "Lon"]].to_numpy(dtype=float))
            sdists, _ = dit_tree.query(spi_high[["lat", "lon"]].to_numpy(dtype=float), k=1)
            spi_high = spi_high[sdists > 0.0028].copy()  # > 300m from Ditwah points
            # Cap per district so Ratnapura/Kandy/Badulla/Kalutara/Matale/Galle/Matara/Kegalle/NE/Hambantota are all represented
            spi_parts = []
            for _dname, grp in spi_high.groupby("district"):
                take = min(140, len(grp))
                spi_parts.append(grp.sample(take, random_state=42))
            spi_sub = pd.concat(spi_parts, ignore_index=True) if spi_parts else pd.DataFrame()
        else:
            spi_sub = pd.DataFrame()

        if not spi_sub.empty:
            spi_feat = _attach_nearest_gn_terrain(spi_sub, df_gn, gn_tree, medians)
            spi_feat["y"] = 1
            spi_feat["sample_source"] = "nbro_lrip_spi_high_risk"
            spi_feat["sample_weight"] = 1.0
        else:
            spi_feat = pd.DataFrame()

        # Build master exclusion tree of ALL known landslide/SPI locations (> 1.0 km buffer for matched highland negatives!)
        excl_coords = [pos_dit[["Lat", "Lon"]].to_numpy(dtype=float)]
        if not df_inc.empty:
            excl_coords.append(df_inc[["lat", "lon"]].to_numpy(dtype=float))
        if not df_spi.empty:
            excl_coords.append(df_spi[["lat", "lon"]].to_numpy(dtype=float))
        if not df_nbro_dit.empty:
            excl_coords.append(df_nbro_dit[["lat", "lon"]].to_numpy(dtype=float))
        all_ls_tree = cKDTree(np.vstack(excl_coords))

        gn_xy = df_gn[["lat", "lon"]].to_numpy(dtype=float)
        gn_dist_to_ls, _ = all_ls_tree.query(gn_xy, k=1)
        gn_elev = pd.to_numeric(df_gn["elev_m"], errors="coerce").fillna(0.0).to_numpy(dtype=float)
        gn_slope = pd.to_numeric(df_gn["slope_deg"], errors="coerce").fillna(0.0).to_numpy(dtype=float)
        gn_zpt = pd.to_numeric(df_gn["nbro_zonation_score"], errors="coerce").fillna(0.05).to_numpy(dtype=float)
        gn_zmax = pd.to_numeric(df_gn["nbro_zonation_max_300m"], errors="coerce").fillna(0.05).to_numpy(dtype=float)

        # Matched STABLE Highland Negatives: ALWAYS retain ALL steep stable GNs (slope >= 8 deg) + fill up to 2,600 with rolling mid-elevation GNs
        steep_stable_mask = (gn_slope >= 8.0) & (gn_dist_to_ls > 0.009) & (gn_zpt <= 0.45) & (gn_zmax <= 0.50)
        mid_stable_mask = (gn_elev >= 100.0) & (~steep_stable_mask) & (gn_dist_to_ls > 0.009) & (gn_zpt <= 0.45) & (gn_zmax <= 0.50)
        df_steep_neg = df_gn[steep_stable_mask].copy()
        df_mid_neg = df_gn[mid_stable_mask].copy()
        rem_n = max(400, 2600 - len(df_steep_neg))
        if len(df_mid_neg) > rem_n:
            df_mid_neg = df_mid_neg.sample(rem_n, random_state=42)
        df_hill_neg_gn = pd.concat([df_steep_neg, df_mid_neg], ignore_index=True)
        hill_neg_feat = _gn_rows_to_feature_df(df_hill_neg_gn, medians)
        hill_neg_feat["y"] = 0
        hill_neg_feat["sample_source"] = "matched_highland_stable_control"
        # Upweight steep stable slopes (slope >= 12 deg) so static susceptibility discriminates geology even on 15-30 deg slopes
        hill_neg_feat["sample_weight"] = np.where(hill_neg_feat["Raw_Slope_Value"] >= 12.0, 2.0, 1.0)

        # Flat lowland negatives from Ditwah clean negatives (keep ~1,000 so flat plains stay near 0%)
        low_neg = dw[(dw["y"] == 0) & (dw["Raw_Slope_Value"] < 8.0)].copy()
        if len(low_neg) > 1000:
            low_neg = low_neg.sample(1000, random_state=42)
        low_neg_static = low_neg[["Lat", "Lon", "district", "province", "spatial_block"] + static_cols].copy()
        low_neg_static["y"] = 0
        low_neg_static["sample_source"] = "lowland_plain_control"
        low_neg_static["sample_weight"] = 1.0

        static_combined = pd.concat(
            [pos_dit_static, inc_feat.drop(columns=["incident_date"], errors="ignore"), spi_feat, hill_neg_feat, low_neg_static],
            ignore_index=True,
        )
        static_out_parquet = settings.analytics_dir / "landslide_static_training.parquet"
        static_combined.to_parquet(static_out_parquet, index=False)

        # ------------------------------------------------------------------
        # 2. FETCH REAL 2021-2025 ERA5-LAND ARCHIVE FOR NBRO MONSOON INCIDENTS + CONTROLS
        # ------------------------------------------------------------------
        # Snap to 0.35 deg (~38 km) hill-country ERA5 cells (~18-22 cells total -> 3-4 API calls, never trips Open-Meteo 429!)
        era5_inc_cache = settings.analytics_dir / "era5_land_nbro_incidents_2021_2025.parquet"
        inc_cells_df = pd.DataFrame(
            {
                "era5_lat": np.round((inc_feat["Lat"].to_numpy() / 0.35).round() * 0.35, 2),
                "era5_lon": np.round((inc_feat["Lon"].to_numpy() / 0.35).round() * 0.35, 2),
            }
        )
        all_cells = inc_cells_df.drop_duplicates().reset_index(drop=True)

        if era5_inc_cache.exists() and not force_refresh_era5:
            era5_multi = pd.read_parquet(era5_inc_cache)
            cached_keys = set(zip(era5_multi["era5_lat"].round(2), era5_multi["era5_lon"].round(2)))
            need_coords = [
                (float(r.era5_lat), float(r.era5_lon))
                for r in all_cells.itertuples(index=False)
                if (round(float(r.era5_lat), 2), round(float(r.era5_lon), 2)) not in cached_keys
            ]
        else:
            era5_multi = pd.DataFrame()
            need_coords = [(float(r.era5_lat), float(r.era5_lon)) for r in all_cells.itertuples(index=False)]

        if need_coords:
            logger.info("Fetching 2021-2025 ERA5-Land daily weather for %d Sri Lanka hill-country grid cells...", len(need_coords))
            for start_i in range(0, len(need_coords), 8):
                batch = need_coords[start_i : start_i + 8]
                try:
                    bdf = _fetch_era5_batch(batch, start_date="2021-05-01", end_date="2025-12-05")
                    if not bdf.empty:
                        era5_multi = pd.concat([era5_multi, bdf], ignore_index=True) if not era5_multi.empty else bdf
                        era5_multi = era5_multi.drop_duplicates(subset=["era5_lat", "era5_lon", "date"]).reset_index(drop=True)
                        era5_multi.to_parquet(era5_inc_cache, index=False)
                except Exception as exc:
                    logger.warning("ERA5 batch %d skipped (%s); continuing with %d cells cached.", start_i, exc, len(era5_multi))
                if start_i + 8 < len(need_coords):
                    time.sleep(2.0)

        # Fallback: also merge existing 2024 highland ERA5 cache if available
        era5_2024_cache = settings.analytics_dir / "era5_land_highland_controls.parquet"
        if era5_multi.empty and era5_2024_cache.exists():
            era5_multi = pd.read_parquet(era5_2024_cache)
            era5_multi["date"] = pd.to_datetime(era5_multi["date"]).dt.strftime("%Y-%m-%d")

        if era5_multi.empty:
            raise RuntimeError("Failed to fetch ERA5-Land 2021-2025 weather history for NBRO incidents.")

        cell_map: dict[tuple[float, float], pd.DataFrame] = {
            (round(float(k[0]), 2), round(float(k[1]), 2)): g.reset_index(drop=True)
            for k, g in era5_multi.groupby(["era5_lat", "era5_lon"])
        }
        cell_keys_arr = np.array(list(cell_map.keys()), dtype=float)
        cell_key_tree = cKDTree(cell_keys_arr)

        def _get_cell_hist(la: float, lo: float) -> pd.DataFrame:
            _, idx_c = cell_key_tree.query([la, lo], k=1)
            ck = (round(float(cell_keys_arr[int(idx_c), 0]), 2), round(float(cell_keys_arr[int(idx_c), 1]), 2))
            return cell_map[ck]

        # ------------------------------------------------------------------
        # 3. BUILD MULTI-STORM DYNAMIC TRAINING DATASET (MONSOON + CYCLONE)
        # ------------------------------------------------------------------
        # 3a. Real NBRO 2021-2025 Dated Monsoon Landslide Positives (exclude Nov 27-30 2025 Ditwah overlap & dry excavation cuts)
        era5_lookup = era5_multi.set_index(["era5_lat", "era5_lon", "date"])
        monsoon_pos_rows: list[dict[str, Any]] = []
        for row in inc_feat.itertuples(index=False):
            inc_dt_str = str(row.incident_date)
            # Exclude Cyclone Ditwah days already represented by 1,452 30m Ditwah points
            if inc_dt_str.startswith("2025-11-2") or inc_dt_str.startswith("2025-11-30"):
                continue
            la, lo = float(row.Lat), float(row.Lon)
            _, idx_c = cell_key_tree.query([la, lo], k=1)
            ck = (round(float(cell_keys_arr[int(idx_c), 0]), 2), round(float(cell_keys_arr[int(idx_c), 1]), 2))
            dt0 = pd.to_datetime(inc_dt_str)
            best_48, best_7d, best_sm = 0.0, 0.0, 0.36
            for off in (-3, -2, -1, 0, 1):
                ds = (dt0 + pd.Timedelta(days=off)).strftime("%Y-%m-%d")
                k3 = (ck[0], ck[1], ds)
                if k3 in era5_lookup.index:
                    v = era5_lookup.loc[k3]
                    if isinstance(v, pd.DataFrame):
                        v = v.iloc[0]
                    r48_v = float(v["rain_48h"])
                    if r48_v >= best_48:
                        best_48 = r48_v
                        best_7d = max(best_7d, float(v["rain_7d"]))
                        best_sm = float(v["root_sm"]) if pd.notna(v["root_sm"]) else best_sm
            # Keep genuine heavy-monsoon rainfall-triggered landslides (exclude light-rain/cut-slope failures <60 mm/48h)
            if not (best_48 >= 60.0 or (best_48 >= 48.0 and best_7d >= 165.0)):
                continue
            rec = row._asdict()
            rec.pop("incident_date", None)
            rec["y"] = 1
            rec["Raw_IMERG_48hr"] = round(best_48, 2)
            rec["Raw_IMERG_7day"] = round(best_7d, 2)
            rec["Raw_SMAP_Moisture"] = round(best_sm, 4)
            rec["Calculated_E_Wind_Factor"] = 0.5
            rec["sample_source"] = "nbro_monsoon_landslide_2021_2025"
            rec["event_date"] = inc_dt_str
            # Balanced weight so real 2021-2025 heavy monsoon storms calibrate 100-250 mm/48h without triggering on 30 mm days
            rec["sample_weight"] = 3.5
            monsoon_pos_rows.append(rec)
        df_monsoon_pos = pd.DataFrame(monsoon_pos_rows)

        # 3b. Cyclone Ditwah 30m Landslide Positives (extreme cyclone regime)
        dit_pos_dyn = pos_dit[
            ["Lat", "Lon", "district", "province", "spatial_block"]
            + static_cols
            + ["Raw_IMERG_48hr", "Raw_IMERG_7day", "Raw_SMAP_Moisture", "Calculated_E_Wind_Factor"]
        ].copy()
        dit_pos_dyn["y"] = 1
        dit_pos_dyn["sample_source"] = "ditwah_30m_landslide"
        dit_pos_dyn["event_date"] = "2025-11-28"
        dit_pos_dyn["sample_weight"] = 1.0

        # 3c. Dry, Light-Rain & Routine Wet-Soil Sub-Threshold Controls at Unstable Landslide Locations
        # CRITICAL: Includes real 2021-2025 ERA5 days with 20-65 mm/48h + wet clay soil (sm 0.43-0.52) so routine monsoon showers never fire High/Very High!
        unstable_dry_rows: list[dict[str, Any]] = []
        for src_df, n_light, n_wet_sub in ((dit_pos_dyn, 2, 2), (df_monsoon_pos, 2, 3)):
            if src_df.empty:
                continue
            for row in src_df.itertuples(index=False):
                hist = _get_cell_hist(float(row.Lat), float(row.Lon))
                dry_sub = hist[hist["rain_48h"] < 5.0]
                light_sub = hist[(hist["rain_48h"] >= 5.0) & (hist["rain_48h"] < 35.0)]
                wet_sub = hist[(hist["rain_48h"] >= 20.0) & (hist["rain_48h"] <= 60.0) & (hist["rain_7d"] <= 155.0) & (hist["root_sm"] >= 0.43)]
                base_d = row._asdict()
                for reg_name, sub_df, k_n, w_val in (
                    ("unstable_dry_control", dry_sub, 1, 1.0),
                    ("unstable_light_rain_control", light_sub, n_light, 1.0),
                    ("unstable_subthreshold_wet_monsoon_control", wet_sub, n_wet_sub, 1.5),
                ):
                    if sub_df.empty:
                        continue
                    picks = rng.integers(0, len(sub_df), size=k_n)
                    for pidx in picks:
                        p = sub_df.iloc[int(pidx)]
                        rec = dict(base_d)
                        rec["y"] = 0
                        rec["Raw_IMERG_48hr"] = round(float(p["rain_48h"]), 2)
                        rec["Raw_IMERG_7day"] = round(float(p["rain_7d"]), 2)
                        rec["Raw_SMAP_Moisture"] = round(float(p["root_sm"]), 4)
                        rec["Calculated_E_Wind_Factor"] = 0.25
                        rec["sample_source"] = reg_name
                        rec["event_date"] = str(p["date"])[:10]
                        rec["sample_weight"] = w_val
                        unstable_dry_rows.append(rec)
        df_unstable_dry = pd.DataFrame(unstable_dry_rows)

        # 3d. CRITICAL PRECISION ENGINE: Matched STABLE Highland Slopes under REAL HEAVY MONSOON (80-260 mm/48h) & EXTREME RAIN!
        # Teaches RF+XGBoost that stable low-zonation highland slopes do NOT fail during 100-250 mm/48h monsoons.
        extreme_rain_pool = pos_dit[["Raw_IMERG_48hr", "Raw_IMERG_7day", "Raw_SMAP_Moisture"]].reset_index(drop=True)
        stable_hill_dyn_rows: list[dict[str, Any]] = []
        for row in hill_neg_feat.itertuples(index=False):
            hist = _get_cell_hist(float(row.Lat), float(row.Lon))
            dry_s = hist[hist["rain_48h"] < 40.0]
            mon_s = hist[(hist["rain_48h"] >= 80.0) & (hist["rain_48h"] <= 280.0)]
            if mon_s.empty:
                mon_s = hist[hist["rain_48h"] >= 50.0]
            base_d = row._asdict()
            # 1 dry/light day + 2 REAL heavy monsoon days (80-280 mm/48h) + 1 extreme storm day
            for reg_name, sub_df, k_n, w_val in (
                ("stable_highland_dry_control", dry_s, 1, 1.0),
                ("stable_highland_monsoon_control", mon_s, 2, 1.5),
            ):
                if sub_df.empty:
                    continue
                for pidx in rng.integers(0, len(sub_df), size=k_n):
                    p = sub_df.iloc[int(pidx)]
                    rec = dict(base_d)
                    rec["y"] = 0
                    rec["Raw_IMERG_48hr"] = round(float(p["rain_48h"]), 2)
                    rec["Raw_IMERG_7day"] = round(float(p["rain_7d"]), 2)
                    rec["Raw_SMAP_Moisture"] = round(float(p["root_sm"]), 4)
                    rec["Calculated_E_Wind_Factor"] = 0.5
                    rec["sample_source"] = reg_name
                    rec["event_date"] = str(p["date"])[:10]
                    rec["sample_weight"] = w_val
                    stable_hill_dyn_rows.append(rec)

            # Pair ~35% of stable highland slopes with extreme cyclone rain (still y=0 because >1km from Ditwah scars & low zonation)
            if rng.random() < 0.35 and not extreme_rain_pool.empty:
                ep = extreme_rain_pool.iloc[int(rng.integers(0, len(extreme_rain_pool)))]
                rec = dict(base_d)
                rec["y"] = 0
                rec["Raw_IMERG_48hr"] = round(float(ep["Raw_IMERG_48hr"]), 2)
                rec["Raw_IMERG_7day"] = round(float(ep["Raw_IMERG_7day"]), 2)
                rec["Raw_SMAP_Moisture"] = round(float(ep["Raw_SMAP_Moisture"]), 4)
                rec["Calculated_E_Wind_Factor"] = 0.5
                rec["sample_source"] = "stable_highland_extreme_rain_control"
                rec["event_date"] = "2025-11-28"
                rec["sample_weight"] = 1.0
                stable_hill_dyn_rows.append(rec)
        df_stable_hill_dyn = pd.DataFrame(stable_hill_dyn_rows)

        # 3e. Flat Lowland Storm & Extreme-Rain Controls (y=0)
        low_storm = dw[(dw["y"] == 0) & (dw["Raw_Slope_Value"] < 8.0)][
            ["Lat", "Lon", "district", "province", "spatial_block"]
            + static_cols
            + ["Raw_IMERG_48hr", "Raw_IMERG_7day", "Raw_SMAP_Moisture", "Calculated_E_Wind_Factor"]
        ].copy()
        if len(low_storm) > 900:
            low_storm = low_storm.sample(900, random_state=42)
        low_storm["y"] = 0
        low_storm["sample_source"] = "lowland_storm_control"
        low_storm["event_date"] = "2025-11-28"
        low_storm["sample_weight"] = 1.0

        flat_ext = low_storm.sample(min(500, len(low_storm)), random_state=42).copy()
        ep_idx = rng.integers(0, len(extreme_rain_pool), size=len(flat_ext))
        flat_ext["Raw_IMERG_48hr"] = extreme_rain_pool["Raw_IMERG_48hr"].to_numpy()[ep_idx]
        flat_ext["Raw_IMERG_7day"] = extreme_rain_pool["Raw_IMERG_7day"].to_numpy()[ep_idx]
        flat_ext["Raw_SMAP_Moisture"] = extreme_rain_pool["Raw_SMAP_Moisture"].to_numpy()[ep_idx]
        flat_ext["sample_source"] = "flat_terrain_extreme_rain_control"

        combined = pd.concat(
            [dit_pos_dyn, df_monsoon_pos, df_unstable_dry, df_stable_hill_dyn, low_storm, flat_ext],
            ignore_index=True,
        )
        combined = add_physical_interaction_features(combined)

        out_parquet = settings.analytics_dir / "landslide_spatiotemporal_training.parquet"
        combined.to_parquet(out_parquet, index=False)

        with get_duckdb(read_only=False) as conn:
            conn.execute(
                f"CREATE OR REPLACE TABLE landslide_static_training AS SELECT * FROM read_parquet('{static_out_parquet.as_posix()}')"
            )
            conn.execute(
                f"CREATE OR REPLACE TABLE landslide_spatiotemporal_training AS SELECT * FROM read_parquet('{out_parquet.as_posix()}')"
            )

        now = datetime.now(timezone.utc)
        meta = {
            "static_rows": int(len(static_combined)),
            "static_positives": int((static_combined["y"] == 1).sum()),
            "static_matched_highland_negatives": int(len(hill_neg_feat)),
            "static_sources": {k: int(v) for k, v in static_combined["sample_source"].value_counts().items()},
            "total_rows": int(len(combined)),
            "positive_landslides": int((combined["y"] == 1).sum()),
            "nbro_monsoon_positives": int(len(df_monsoon_pos)),
            "negative_controls": int((combined["y"] == 0).sum()),
            "era5_grid_cells_fetched": int(len(all_cells)),
            "era5_daily_records": int(len(era5_multi)),
            "source_breakdown": {k: int(v) for k, v in combined["sample_source"].value_counts().items()},
            "parquet_uri": settings.to_storage_uri(out_parquet),
        }

        ds = db.query(Dataset).filter_by(slug="landslide_spatiotemporal_training").first()
        if ds is None:
            db.add(
                Dataset(
                    slug="landslide_spatiotemporal_training",
                    name="Sri Lanka Multi-Storm Spatiotemporal Landslide Training Dataset (30m FABDEM + NBRO LRIP + 9km ERA5-Land)",
                    category="hazard",
                    provider="NBRO LRIP (1:10k/1:50k Zonation, 7,645 SPI, 2021-2025 Incidents) + 30m FABDEM Ditwah + ERA5-Land",
                    license="CC BY 4.0 / Copernicus / NBRO Public Portal",
                    native_resolution_m=30,
                    temporal_resolution="multi-storm (2021-2025)",
                    crs="EPSG:4326",
                    last_observed_at=now,
                    last_updated_at=now,
                    freshness_status="fresh",
                    metadata_json=json.dumps(meta),
                )
            )
        else:
            ds.last_observed_at = now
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
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    print(json.dumps(build_spatiotemporal_training_dataset(), indent=2))
