"""SCS Curve Number (CN) & USDA Hydrologic Soil Group (HSG) Runoff Grid Generator.

Combines ISRIC SoilGrids (clay/sand/silt %) with ESA WorldCover (10m) land cover
using standard NRCS TR-55 lookup tables and Antecedent Moisture Condition (AMC) scaling.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import numpy as np
import rasterio

from preprocessing.terrain_hydro import write_geotiff

logger = logging.getLogger("flood_pipeline.preprocessing.scs_cn")

# NRCS TR-55 Curve Number lookup (AMC-II): ESA WorldCover code -> (HSG A, B, C, D)
# Codes: 10=Tree, 20=Shrub, 30=Grass, 40=Cropland/Paddy, 50=Built-up, 60=Bare, 80=Water, 90=Wetland
_WORLDCOVER_CN_II: dict[int, tuple[float, float, float, float]] = {
    10: (30.0, 55.0, 70.0, 77.0),   # Tree cover / forest
    20: (35.0, 56.0, 70.0, 77.0),   # Shrubland
    30: (39.0, 61.0, 74.0, 80.0),   # Grassland
    40: (67.0, 78.0, 85.0, 89.0),   # Cropland / paddy fields
    50: (89.0, 92.0, 94.0, 95.0),   # Built-up / impervious urban
    60: (77.0, 86.0, 91.0, 94.0),   # Bare / sparse vegetation
    80: (100.0, 100.0, 100.0, 100.0),  # Permanent water bodies
    90: (85.0, 88.0, 91.0, 93.0),   # Herbaceous wetland
    95: (85.0, 88.0, 91.0, 93.0),   # Mangroves
}


def classify_hsg(clay_pct: np.ndarray, sand_pct: np.ndarray) -> np.ndarray:
    """Classify USDA Hydrologic Soil Groups (1=A, 2=B, 3=C, 4=D) from texture fractions.

    - Group A (high infiltration): sand >= 70% and clay < 10%
    - Group B (moderate infiltration): sand >= 45% and clay < 25%
    - Group C (slow infiltration): clay < 40%
    - Group D (very slow infiltration / alluvial clays): clay >= 40%
    """
    hsg = np.full(clay_pct.shape, 3, dtype=np.uint8)  # Default C
    hsg[clay_pct >= 40.0] = 4  # D
    hsg[(sand_pct >= 45.0) & (clay_pct < 25.0)] = 2  # B
    hsg[(sand_pct >= 70.0) & (clay_pct < 10.0)] = 1  # A
    return hsg


def adjust_cn_amc(cn_ii: np.ndarray, amc: str) -> np.ndarray:
    """Apply standard NRCS Antecedent Moisture Condition adjustment (AMC_I, AMC_II, AMC_III)."""
    amc_u = amc.upper()
    if amc_u == "AMC_I":
        cn = (4.2 * cn_ii) / np.maximum(10.0 - 0.058 * cn_ii, 0.1)
    elif amc_u == "AMC_III":
        cn = (23.0 * cn_ii) / np.maximum(10.0 + 0.13 * cn_ii, 0.1)
    else:
        cn = cn_ii
    return np.clip(cn, 30.0, 100.0).astype(np.float32)


def generate_scs_cn_grid(cfg: dict[str, Any]) -> dict[str, Path]:
    """Generate aligned HSG and SCS Curve Number GeoTIFF rasters in processed_dir."""
    proc_dir: Path = cfg["processed_dir"]
    lulc_path = proc_dir / "worldcover_lulc.tif"
    clay_path = proc_dir / "soil_clay_pct.tif"
    sand_path = proc_dir / "soil_sand_pct.tif"

    with rasterio.open(lulc_path) as src:
        lulc = src.read(1)
        profile = src.profile.copy()
    with rasterio.open(clay_path) as src:
        clay = src.read(1).astype(np.float32)
    with rasterio.open(sand_path) as src:
        sand = src.read(1).astype(np.float32)

    hsg = classify_hsg(clay, sand)
    cn_ii = np.full(lulc.shape, 75.0, dtype=np.float32)

    for code, cn_tuple in _WORLDCOVER_CN_II.items():
        class_mask = lulc == code
        if not np.any(class_mask):
            continue
        for hsg_val in (1, 2, 3, 4):
            cn_ii[class_mask & (hsg == hsg_val)] = cn_tuple[hsg_val - 1]

    amc = str(cfg["hydrology"].get("ant_moisture_condition", "AMC_II"))
    cn = adjust_cn_amc(cn_ii, amc)

    hsg_path = write_geotiff(proc_dir / "hsg.tif", hsg, profile, nodata=0, dtype="uint8")
    cn_path = write_geotiff(proc_dir / "scs_cn.tif", cn, profile, nodata=-9999.0, dtype="float32")
    logger.info(
        "SCS Curve Number grid generated (%s): mean CN=%.1f, range=%.1f-%.1f",
        amc,
        float(np.mean(cn)),
        float(np.min(cn)),
        float(np.max(cn)),
    )
    return {"hsg": hsg_path, "scs_cn": cn_path}
