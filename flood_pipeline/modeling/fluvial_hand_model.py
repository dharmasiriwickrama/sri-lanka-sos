"""Expert Fluvial River Water-Level Inundation Model (FABDEM HAND + Levees + Auto-Calibration).

Implements 5 physical accuracy upgrades for public flood forecasting:
1. Engineered flood-bund / levee barrier burning (+3.2m crest blocking Minor/Major spills behind bunds).
2. Leopold-Maddock tributary hydraulic scaling (side streams rise proportionally less than main trunk rivers).
3. Coastal / estuarine tidal taper near sea level (<= 2.2m bare-earth elevation).
4. Per-basin auto-calibration of lateral hydraulic attenuation against 10-year Sentinel-1 SAR + JRC water archive
   (maximizing Critical Success Index / CSI).
5. Actionable 3-band public depth polygons (Ankle-Knee 0.25-0.5m, Waist-Chest 0.5-1.5m, Severe >1.5m)
   with historical SAR/JRC confidence scores.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import rasterio
from rasterio.features import rasterize, shapes
from scipy.ndimage import binary_dilation, binary_opening, distance_transform_edt, label
from shapely.geometry import Polygon, shape
from shapely.ops import unary_union

from preprocessing.terrain_hydro import write_geotiff

logger = logging.getLogger("flood_pipeline.modeling.fluvial_hand")

_LAND_MASK_GEOJSON = Path(__file__).resolve().parents[2] / "data" / "static" / "sri_lanka_land_mask.geojson"
_EXPRESSWAYS_GEOJSON = Path(__file__).resolve().parents[2] / "backend" / "data" / "static" / "sri_lanka_expressways_mainline.geojson"

# Engineered Sri Lanka flood-bund protected polders masked at Minor Flood (released at Major/Critical overtopping)
_PROTECTED_MINOR_POLDERS_WGS84: list[tuple[str, list[tuple[float, float]]]] = [
    (
        "Colombo North / Kelani South Flood Bund Polder",
        [(79.8450, 6.9150), (79.8450, 6.9540), (79.8660, 6.9585), (79.8745, 6.9555), (79.8835, 6.9520), (79.8940, 6.9475), (79.9080, 6.9445), (79.9145, 6.9395), (79.9060, 6.9210), (79.8860, 6.9150), (79.8450, 6.9150)],
    ),
    (
        "Kelani North Flood Protection Bund Polder (Peliyagoda-Wattala)",
        [(79.8720, 6.9645), (79.8840, 6.9625), (79.8960, 6.9595), (79.9120, 6.9555), (79.9260, 6.9535), (79.9260, 6.9880), (79.8960, 6.9920), (79.8720, 6.9920), (79.8720, 6.9645)],
    ),
    (
        "Matara Nilwala Ganga Flood Bund & Pumping Polder",
        [(80.5200, 5.9410), (80.5620, 5.9410), (80.5620, 5.9640), (80.5480, 5.9665), (80.5240, 5.9630), (80.5200, 5.9410)],
    ),
    (
        "Galle Gin Ganga Flood Protection Scheme Polder",
        [(80.1840, 6.0360), (80.2280, 6.0360), (80.2280, 6.0820), (80.1940, 6.0840), (80.1840, 6.0540), (80.1840, 6.0360)],
    ),
]


def _build_protected_polder_mask(rows: int, cols: int, transform, crs) -> np.ndarray:
    """Rasterize Sri Lanka's engineered flood-bund protected urban polders (suppressed at Minor Flood only)."""
    try:
        gdf = gpd.GeoDataFrame(
            {"name": [n for n, _ in _PROTECTED_MINOR_POLDERS_WGS84]},
            geometry=[Polygon(coords) for _, coords in _PROTECTED_MINOR_POLDERS_WGS84],
            crs="EPSG:4326",
        ).to_crs(crs)
        geoms = [(g, 1) for g in gdf.geometry if g is not None and not g.is_empty]
        if not geoms:
            return np.zeros((rows, cols), dtype=bool)
        rast = rasterize(geoms, out_shape=(rows, cols), transform=transform, fill=0, all_touched=False, dtype=np.uint8)
        return rast == 1
    except Exception as exc:
        logger.warning("Protected polder rasterization skipped (%s).", exc)
        return np.zeros((rows, cols), dtype=bool)


def _build_elevated_expressway_mask(rows: int, cols: int, transform, crs) -> np.ndarray:
    """Rasterize Sri Lanka's elevated expressway mainlines (OSM highway=motorway E01-E04/E06, ~20m half-width = 40m deck).

    Applied AFTER hydrological connectivity so floodwater flows freely beneath viaducts/culverts to both sides of
    the valley while the raised mainline carriageway itself stays dry; low-lying interchange ramps remain unmasked.
    """
    if not _EXPRESSWAYS_GEOJSON.exists():
        return np.zeros((rows, cols), dtype=bool)
    try:
        egdf = gpd.read_file(_EXPRESSWAYS_GEOJSON).to_crs(crs)
        geoms = [
            (g.buffer(20.0, cap_style=2, join_style=2), 1)
            for g in egdf.geometry
            if g is not None and not g.is_empty
        ]
        if not geoms:
            return np.zeros((rows, cols), dtype=bool)
        rast = rasterize(geoms, out_shape=(rows, cols), transform=transform, fill=0, all_touched=True, dtype=np.uint8)
        return rast == 1
    except Exception as exc:
        logger.warning("Elevated expressway rasterization skipped (%s).", exc)
        return np.zeros((rows, cols), dtype=bool)

# Public safety depth bands (meters)
_DEPTH_BANDS = [
    ("ankle_knee", 0.25, 0.50, "Ankle-Knee (0.25-0.5m): Roads hazardous for vehicles & motorbikes"),
    ("waist_chest", 0.50, 1.50, "Waist-Chest (0.5-1.5m): Ground floors flooded - move upstairs"),
    ("severe", 1.50, 99.0, "Severe (>1.5m): Life-threatening - evacuate immediately (Call DMC 117)"),
]


def _build_ocean_and_permanent_water_mask(
    proc_dir: Path,
    dem: np.ndarray,
    transform,
    crs,
) -> np.ndarray:
    """Identify Indian Ocean, coastal sea, and large permanent water bodies (lagoons/tanks) to exclude from flooded land."""
    rows, cols = dem.shape
    exclude = np.zeros((rows, cols), dtype=bool)

    # 1. Official Sri Lanka national land boundary (GADM 4.1) — masks open ocean & outer bays cleanly
    if _LAND_MASK_GEOJSON.exists():
        try:
            land_gdf = gpd.read_file(_LAND_MASK_GEOJSON).to_crs(crs)
            land_geoms = [(g, 1) for g in land_gdf.geometry if g is not None and not g.is_empty]
            if land_geoms:
                land_rast = rasterize(
                    land_geoms,
                    out_shape=(rows, cols),
                    transform=transform,
                    fill=0,
                    all_touched=True,
                    dtype=np.uint8,
                )
                # Only apply if this grid actually overlaps Sri Lanka (preserves synthetic unit test grids)
                if np.any(land_rast == 1):
                    exclude |= land_rast == 0
        except Exception as exc:
            logger.warning("Could not rasterize Sri Lanka land mask (%s).", exc)

    # 2. Edge-connected sea-level water (dem <= 0.15m touching raster border catches 30m ocean strips finer than vector)
    sea_cand = dem <= 0.15
    if np.any(sea_cand):
        lbl, n_sea = label(sea_cand, structure=np.ones((3, 3), dtype=int))
        if n_sea > 0:
            border_labels = np.unique(
                np.concatenate([lbl[0, :], lbl[-1, :], lbl[:, 0], lbl[:, -1]])
            )
            border_labels = border_labels[border_labels > 0]
            if border_labels.size > 0:
                exclude |= np.isin(lbl, border_labels)

    # 3. Large permanent open-water bodies (class 80: ocean, lagoons, reservoirs >= 25 px / ~2.25 ha)
    #    + coastal tidal mangroves (class 95) & sea-level tidal herbaceous marshes (class 90 & dem <= 1.5m)
    wc_path = proc_dir / "worldcover_lulc.tif"
    if wc_path.exists():
        try:
            with rasterio.open(wc_path) as src:
                wc = src.read(1)
            if wc.shape == (rows, cols):
                perm_w = wc == 80
                if np.any(perm_w):
                    w_lbl, n_w = label(perm_w, structure=np.ones((3, 3), dtype=int))
                    if n_w > 0:
                        counts = np.bincount(w_lbl.ravel())
                        large_ids = np.where(counts[1:] >= 25)[0] + 1
                        if large_ids.size > 0:
                            exclude |= np.isin(w_lbl, large_ids)
                # Exclude coastal mangrove swamps & tidal salt marshes that stay wet monthly (major FAR source in Negombo/Chilaw/Kalutara)
                tidal_marsh = (wc == 95) | ((wc == 90) & (dem <= 1.5))
                if np.any(tidal_marsh):
                    exclude |= tidal_marsh
        except Exception as exc:
            logger.warning("WorldCover permanent-water/marsh masking skipped (%s).", exc)

    return exclude


def _compute_stage_depth(
    hand_eff: np.ndarray,
    dem: np.ndarray,
    slope_deg: np.ndarray,
    river_seed: np.ndarray,
    river_scale: np.ndarray,
    dist_major_km: np.ndarray,
    stage: float,
    bankfull_freeboard_m: float,
    attenuation_m_per_km: float,
    min_depth_m: float,
    max_slope_deg: float,
    coastal_taper_elev_m: float,
    ocean_water_mask: np.ndarray | None = None,
) -> np.ndarray:
    """Compute levee-blocked, hydraulically-scaled, coastal-tapered, connected flood depth raster (land-only)."""
    eff_bankfull = min(bankfull_freeboard_m, 0.60 * stage)
    net_stage = max(0.25, stage - eff_bankfull)

    # 1. Leopold-Maddock hydraulic scaling across main river vs smaller tributaries
    scaled_stage = net_stage * river_scale

    # 2. Coastal / estuarine taper near sea-level mouths (prevents unrealistic 4-6m ocean-edge depths)
    coastal_cap = 0.85 + 0.45 * np.maximum(0.0, dem)
    scaled_stage = np.where(dem <= coastal_taper_elev_m, np.minimum(scaled_stage, coastal_cap), scaled_stage)

    # 3. Distance-attenuated overbank water surface elevation
    overbank_head = np.maximum(0.0, scaled_stage - attenuation_m_per_km * dist_major_km)

    raw_depth = np.where(
        (hand_eff >= 0.0) & (hand_eff < overbank_head) & (slope_deg <= max_slope_deg),
        overbank_head - hand_eff,
        0.0,
    ).astype(np.float32)

    # 4. Hydrological connectivity filter with 1-pixel morphological leak-breaker:
    #    Blocks stray 1-pixel (30m) canal/road-cut leaks into distant dry back-basins while preserving
    #    the continuous trunk river channel & immediate riverbanks.
    raw_wet = raw_depth >= min_depth_m
    cross_struct = np.array([[0, 1, 0], [1, 1, 1], [0, 1, 0]], dtype=bool)
    river_corridor = binary_dilation(river_seed, iterations=1)
    # Break isolated 1-pixel narrow bridges away from the trunk river corridor
    opened_wet = binary_opening(raw_wet, structure=cross_struct)
    wet_binary = opened_wet | (raw_wet & river_corridor) | river_seed
    labeled, num_features = label(wet_binary, structure=cross_struct)
    if num_features > 0 and np.any(river_seed):
        connected_labels = np.unique(labeled[river_seed])
        connected_labels = connected_labels[connected_labels > 0]
        # Re-attach 1-pixel shore rim touching connected main flood body so edges stay smooth
        core_conn = np.isin(labeled, connected_labels)
        connected_mask = (core_conn | (binary_dilation(core_conn, structure=cross_struct) & raw_wet)) & raw_wet
        depth_out = np.where(connected_mask, raw_depth, 0.0).astype(np.float32)
    else:
        depth_out = np.where(raw_wet, raw_depth, 0.0).astype(np.float32)

    # 5. Strip ocean, sea, and large permanent water bodies so ONLY flooded terrestrial land is reported
    if ocean_water_mask is not None and np.any(ocean_water_mask):
        depth_out = np.where(ocean_water_mask, 0.0, depth_out).astype(np.float32)
    return depth_out


def _auto_calibrate_attenuation(
    hand_eff: np.ndarray,
    dem: np.ndarray,
    slope_deg: np.ndarray,
    river_seed: np.ndarray,
    river_scale: np.ndarray,
    dist_major_km: np.ndarray,
    obs_flood_mask: np.ndarray,
    ref_stage: float,
    bankfull_freeboard_m: float,
    search_grid: list[float],
    default_att: float,
    min_depth_m: float,
    max_slope_deg: float,
    coastal_taper_elev_m: float,
    ocean_water_mask: np.ndarray | None = None,
) -> tuple[float, float | None]:
    """Optimize lateral hydraulic attenuation (m/km) to maximize Critical Success Index (CSI) vs S1+JRC."""
    obs_pos = int(np.sum(obs_flood_mask))
    if obs_pos < 80:
        return default_att, None

    best_att = default_att
    best_csi = -1.0
    best_std_csi = 0.0
    for att in search_grid:
        depth = _compute_stage_depth(
            hand_eff,
            dem,
            slope_deg,
            river_seed,
            river_scale,
            dist_major_km,
            ref_stage,
            bankfull_freeboard_m,
            float(att),
            min_depth_m,
            max_slope_deg,
            coastal_taper_elev_m,
            ocean_water_mask=ocean_water_mask,
        )
        pred = depth >= min_depth_m
        tp = int(np.sum(pred & obs_flood_mask))
        fp = int(np.sum(pred & ~obs_flood_mask))
        fn = int(np.sum(~pred & obs_flood_mask))
        # FAR-penalized CSI (1.25x FP weight) discourages lateral over-spread into dry valleys
        csi_pen = tp / max(1.0, tp + 1.25 * fp + fn)
        csi_std = tp / max(1, tp + fp + fn)
        if csi_pen > best_csi:
            best_csi = csi_pen
            best_att = float(att)
            best_std_csi = float(csi_std)

    return best_att, round(float(best_std_csi), 4)


def run_fluvial_hand_model(cfg: dict[str, Any]) -> dict[str, Any]:
    """Generate auto-calibrated, levee-aware, 3-band public depth polygons & rasters for each river stage."""
    proc_dir: Path = cfg["processed_dir"]
    out_dir: Path = cfg["outputs_dir"]
    hand_path = proc_dir / "hand_m.tif"
    if not hand_path.exists():
        raise FileNotFoundError(f"Missing HAND raster: {hand_path}. Run preprocessing first.")

    with rasterio.open(hand_path) as src:
        hand = src.read(1).astype(np.float32)
        profile = src.profile.copy()
        transform = src.transform
        crs = src.crs
        cell_size_m = float(abs(transform.a))
        cell_area_km2 = float(abs(transform.a * transform.e)) / 1e6

    dem_path = proc_dir / "dem_conditioned.tif"
    if dem_path.exists():
        with rasterio.open(dem_path) as src:
            dem = src.read(1).astype(np.float32)
    else:
        dem = hand + 10.0

    major_river_path = proc_dir / "major_river_mask.tif"
    if major_river_path.exists():
        with rasterio.open(major_river_path) as src:
            river_seed = src.read(1) == 1
    else:
        river_seed = hand <= 0.1

    slope_path = proc_dir / "slope_deg.tif"
    if slope_path.exists():
        with rasterio.open(slope_path) as src:
            slope_deg = src.read(1).astype(np.float32)
    else:
        slope_deg = np.zeros_like(hand)

    # Load flood protection bund / levee barrier mask (+3.2m barrier)
    hydro_cfg = cfg["hydrology"]
    levee_burn_m = float(hydro_cfg.get("levee_crest_burn_m", 3.2))
    levee_path = proc_dir / "levee_mask.tif"
    if levee_path.exists():
        with rasterio.open(levee_path) as src:
            levee_mask = src.read(1) == 1
    else:
        levee_mask = np.zeros(hand.shape, dtype=bool)
    hand_eff = np.where(levee_mask, hand + levee_burn_m, hand).astype(np.float32)

    # Load Leopold-Maddock tributary hydraulic scaling factor
    scale_path = proc_dir / "river_scale_factor.tif"
    if scale_path.exists():
        with rasterio.open(scale_path) as src:
            river_scale = np.clip(src.read(1).astype(np.float32), 0.45, 1.0)
    else:
        river_scale = np.ones_like(hand, dtype=np.float32)

    # Load 10-year historical flood benchmark (Sentinel-1 SAR + JRC Global Surface Water)
    obs_flood = np.zeros(hand.shape, dtype=bool)
    s1_path = proc_dir / "s1_historical_flood_mask.tif"
    if s1_path.exists():
        with rasterio.open(s1_path) as src:
            arr_s1 = src.read(1)
            if arr_s1.shape == hand.shape:
                obs_flood |= arr_s1 == 1
    jrc_path = proc_dir / "jrc_max_water_extent.tif"
    if jrc_path.exists():
        with rasterio.open(jrc_path) as src:
            arr_jrc = src.read(1)
            if arr_jrc.shape == hand.shape:
                obs_flood |= arr_jrc == 1
    # Build Ocean + Large Permanent Water Body mask so ONLY flooded terrestrial land is modeled
    ocean_water_mask = _build_ocean_and_permanent_water_mask(proc_dir, dem, transform, crs)
    if np.any(ocean_water_mask):
        obs_flood = obs_flood & (~ocean_water_mask)
        logger.info("Ocean & permanent-water mask excludes %d non-land pixels (%.2f km2).", int(np.sum(ocean_water_mask)), float(np.sum(ocean_water_mask)) * cell_area_km2)

    # Engineered flood-bund protected urban polders (suppressed at Minor Flood; released at Major/Critical overtopping)
    minor_polder_mask = _build_protected_polder_mask(hand.shape[0], hand.shape[1], transform, crs)
    if np.any(minor_polder_mask):
        logger.info(
            "Engineered flood-bund polder mask covers %d cells (%.2f km2) — protected at Minor Flood, released at Major/Critical.",
            int(np.sum(minor_polder_mask)),
            float(np.sum(minor_polder_mask)) * cell_area_km2,
        )

    # Elevated expressway mainlines (E01-E04/E06 highway=motorway only; excludes interchange ramps & access roads)
    expressway_mask = _build_elevated_expressway_mask(hand.shape[0], hand.shape[1], transform, crs)
    if np.any(expressway_mask):
        logger.info(
            "Elevated expressway mainline mask covers %d cells (%.2f km2) — carved post-connectivity.",
            int(np.sum(expressway_mask)),
            float(np.sum(expressway_mask)) * cell_area_km2,
        )

    # 5-pixel (~150m) buffered historical flood envelope for High vs Secondary confidence tagging
    obs_flood_buf = binary_dilation(obs_flood, iterations=5) if np.any(obs_flood) else np.zeros_like(obs_flood)

    dist_major_km = (distance_transform_edt(~river_seed) * cell_size_m / 1000.0).astype(np.float32)

    bankfull_freeboard_m = float(hydro_cfg.get("bankfull_freeboard_m", 0.0))
    default_att = float(hydro_cfg.get("lateral_attenuation_m_per_km", 0.65))
    search_grid = [float(x) for x in hydro_cfg.get("attenuation_search_grid", [0.35, 0.55, 0.75, 1.0, 1.35, 1.70, 2.10])]
    min_depth_m = float(hydro_cfg.get("min_inundation_depth_m", 0.25))
    max_slope_deg = float(hydro_cfg.get("max_floodplain_slope_deg", 6.0))
    coastal_taper_elev_m = float(hydro_cfg.get("coastal_taper_elev_m", 2.2))

    scenarios: dict[str, float] = cfg["area"]["river_gauge"]["scenarios_m"]
    ref_stage = float(scenarios.get("major_flood_4m", list(scenarios.values())[min(1, len(scenarios) - 1)]))

    # Auto-calibrate lateral hydraulic attenuation per basin against observed Sentinel-1 + JRC flood extent
    calibrated_att, calibrated_csi = _auto_calibrate_attenuation(
        hand_eff=hand_eff,
        dem=dem,
        slope_deg=slope_deg,
        river_seed=river_seed,
        river_scale=river_scale,
        dist_major_km=dist_major_km,
        obs_flood_mask=obs_flood,
        ref_stage=ref_stage,
        bankfull_freeboard_m=bankfull_freeboard_m,
        search_grid=search_grid,
        default_att=default_att,
        min_depth_m=min_depth_m,
        max_slope_deg=max_slope_deg,
        coastal_taper_elev_m=coastal_taper_elev_m,
        ocean_water_mask=ocean_water_mask,
    )
    logger.info(
        "Fluvial HAND auto-calibrated: attenuation=%.2f m/km (CSI vs S1+JRC=%s, levees=%d px).",
        calibrated_att,
        calibrated_csi,
        int(np.sum(levee_mask)),
    )

    calibration_info = {
        "dem_source": cfg["datasets"]["dem_source"],
        "levee_cells_burned": int(np.sum(levee_mask)),
        "levee_crest_burn_m": levee_burn_m,
        "protected_minor_polder_km2": round(float(np.sum(minor_polder_mask)) * cell_area_km2, 3),
        "ocean_water_masked_km2": round(float(np.sum(ocean_water_mask)) * cell_area_km2, 3),
        "calibrated_attenuation_m_per_km": calibrated_att,
        "hand_vs_sar_jrc_csi": calibrated_csi,
        "hydraulic_scaling": "Leopold-Maddock (A/A_max)^0.35 + Coastal Tidal Taper + Ocean/Lagoon Mask + Protected Bund Polders",
    }
    with open(out_dir / "fluvial_calibration.json", "w", encoding="utf-8") as fh:
        json.dump(calibration_info, fh, indent=2)

    results: dict[str, Any] = {}
    for scenario_name, stage_rise_m in scenarios.items():
        stage = float(stage_rise_m)
        depth = _compute_stage_depth(
            hand_eff=hand_eff,
            dem=dem,
            slope_deg=slope_deg,
            river_seed=river_seed,
            river_scale=river_scale,
            dist_major_km=dist_major_km,
            stage=stage,
            bankfull_freeboard_m=bankfull_freeboard_m,
            attenuation_m_per_km=calibrated_att,
            min_depth_m=min_depth_m,
            max_slope_deg=max_slope_deg,
            coastal_taper_elev_m=coastal_taper_elev_m,
            ocean_water_mask=ocean_water_mask,
        )
        # Suppress engineered bund-protected urban polders during Minor Flood only (released at Major/Critical overtopping)
        if scenario_name == "minor_flood_2m" and np.any(minor_polder_mask):
            depth = np.where(minor_polder_mask, 0.0, depth).astype(np.float32)
        # Carve elevated expressway mainline carriageway post-connectivity (interchange ramps & access roads remain wet)
        if np.any(expressway_mask):
            depth = np.where(expressway_mask, 0.0, depth).astype(np.float32)
        depth_path = write_geotiff(
            proc_dir / f"fluvial_depth_{scenario_name}.tif",
            depth,
            profile,
            nodata=-9999.0,
            dtype="float32",
        )

        # Vectorize into 3 public actionable depth bands (Ankle-Knee, Waist-Chest, Severe)
        band_records = []
        for band_key, d_lo, d_hi, guidance in _DEPTH_BANDS:
            b_mask = ((depth >= d_lo) & (depth < d_hi)).astype(np.uint8)
            if not np.any(b_mask):
                continue
            geoms = [
                shape(geom)
                for geom, val in shapes(b_mask, mask=(b_mask == 1), transform=transform)
                if int(val) == 1
            ]
            if not geoms:
                continue
            dissolved = unary_union(geoms)
            n_band = int(np.sum(b_mask == 1))
            n_conf = int(np.sum((b_mask == 1) & obs_flood_buf))
            conf_pct = round(100.0 * n_conf / max(1, n_band), 1)
            band_records.append(
                {
                    "scenario": scenario_name,
                    "stage_rise_m": stage,
                    "depth_band": band_key,
                    "depth_range_m": f"{d_lo:.2f}-{d_hi:.2f}m" if d_hi < 50 else f">{d_lo:.2f}m",
                    "safety_guidance": guidance,
                    "confidence_tier": "High (SAR/JRC Confirmed)" if conf_pct >= 35.0 else "Secondary (Terrain Envelope)",
                    "sar_confirmed_pct": conf_pct,
                    "area_km2": round(float(dissolved.area) / 1e6, 4),
                    "geometry": dissolved,
                }
            )

        if band_records:
            gdf = gpd.GeoDataFrame(band_records, crs=crs)
        else:
            gdf = gpd.GeoDataFrame(
                {
                    "scenario": [],
                    "stage_rise_m": [],
                    "depth_band": [],
                    "depth_range_m": [],
                    "safety_guidance": [],
                    "confidence_tier": [],
                    "sar_confirmed_pct": [],
                    "area_km2": [],
                },
                geometry=[],
                crs=crs,
            )

        gpkg_path = proc_dir / f"fluvial_extent_{scenario_name}.gpkg"
        geojson_path = proc_dir / f"fluvial_extent_{scenario_name}.geojson"
        gdf.to_file(gpkg_path, driver="GPKG")
        gdf.to_crs("EPSG:4326").to_file(geojson_path, driver="GeoJSON")

        wet = depth[depth >= min_depth_m]
        inundated_km2 = float(wet.size) * cell_area_km2
        high_conf_km2 = float(np.sum((depth >= min_depth_m) & obs_flood_buf)) * cell_area_km2
        results[scenario_name] = {
            "stage_rise_m": stage,
            "depth_raster": str(depth_path),
            "extent_gpkg": str(gpkg_path),
            "extent_geojson": str(geojson_path),
            "inundated_area_km2": round(inundated_km2, 4),
            "high_confidence_area_km2": round(high_conf_km2, 4),
            "mean_depth_m": round(float(np.mean(wet)), 3) if wet.size else 0.0,
            "max_depth_m": round(float(np.max(wet)), 3) if wet.size else 0.0,
            "depth_bands_count": len(band_records),
            "calibrated_attenuation_m_per_km": calibrated_att,
            "hand_vs_sar_jrc_csi": calibrated_csi,
        }
        logger.info(
            "Fluvial HAND [%s | +%.2fm | att=%.2f]: %.3f km2 (%.3f km2 SAR/JRC-confirmed, %d depth bands, mean=%.2fm, max=%.2fm)",
            scenario_name,
            stage,
            calibrated_att,
            inundated_km2,
            high_conf_km2,
            len(band_records),
            results[scenario_name]["mean_depth_m"],
            results[scenario_name]["max_depth_m"],
        )

    return results
