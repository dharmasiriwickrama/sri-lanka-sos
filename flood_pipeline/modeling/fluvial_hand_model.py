"""Fluvial River Water-Level Inundation Model (HAND + Gauge Thresholds).

Computes inundation depth rasters (Depth = max(0, River_Stage_Rise - HAND))
for configurable river flood stages (+2m, +4m, +6m above baseflow) and exports
dissolved flood extent polygons as GeoPackage (projected) and GeoJSON (WGS84).
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import rasterio
from rasterio.features import shapes
from shapely.geometry import shape
from shapely.ops import unary_union

from preprocessing.terrain_hydro import write_geotiff

logger = logging.getLogger("flood_pipeline.modeling.fluvial_hand")


def run_fluvial_hand_model(cfg: dict[str, Any]) -> dict[str, Any]:
    """Generate depth rasters and flood extent polygons for each configured river stage."""
    proc_dir: Path = cfg["processed_dir"]
    hand_path = proc_dir / "hand_m.tif"
    if not hand_path.exists():
        raise FileNotFoundError(f"Missing HAND raster: {hand_path}. Run preprocessing first.")

    with rasterio.open(hand_path) as src:
        hand = src.read(1).astype(np.float32)
        profile = src.profile.copy()
        transform = src.transform
        crs = src.crs
        cell_area_km2 = float(abs(transform.a * transform.e)) / 1e6

    scenarios: dict[str, float] = cfg["area"]["river_gauge"]["scenarios_m"]
    results: dict[str, Any] = {}

    for scenario_name, stage_rise_m in scenarios.items():
        stage = float(stage_rise_m)
        depth = np.where((hand >= 0.0) & (hand < stage), stage - hand, 0.0).astype(np.float32)
        depth_path = write_geotiff(
            proc_dir / f"fluvial_depth_{scenario_name}.tif",
            depth,
            profile,
            nodata=-9999.0,
            dtype="float32",
        )

        # Vectorize inundated footprint (depth >= 0.05 m)
        flood_mask = (depth >= 0.05).astype(np.uint8)
        geoms = [
            shape(geom)
            for geom, val in shapes(flood_mask, mask=(flood_mask == 1), transform=transform)
            if int(val) == 1
        ]
        if geoms:
            dissolved = unary_union(geoms)
            gdf = gpd.GeoDataFrame(
                {
                    "scenario": [scenario_name],
                    "stage_rise_m": [stage],
                    "area_km2": [round(float(dissolved.area) / 1e6, 4)],
                },
                geometry=[dissolved],
                crs=crs,
            )
        else:
            gdf = gpd.GeoDataFrame(
                {"scenario": [], "stage_rise_m": [], "area_km2": []},
                geometry=[],
                crs=crs,
            )

        gpkg_path = proc_dir / f"fluvial_extent_{scenario_name}.gpkg"
        geojson_path = proc_dir / f"fluvial_extent_{scenario_name}.geojson"
        gdf.to_file(gpkg_path, driver="GPKG")
        gdf.to_crs("EPSG:4326").to_file(geojson_path, driver="GeoJSON")

        wet = depth[depth >= 0.05]
        inundated_km2 = float(wet.size) * cell_area_km2
        results[scenario_name] = {
            "stage_rise_m": stage,
            "depth_raster": str(depth_path),
            "extent_gpkg": str(gpkg_path),
            "extent_geojson": str(geojson_path),
            "inundated_area_km2": round(inundated_km2, 4),
            "mean_depth_m": round(float(np.mean(wet)), 3) if wet.size else 0.0,
            "max_depth_m": round(float(np.max(wet)), 3) if wet.size else 0.0,
        }
        logger.info(
            "Fluvial HAND [%s | +%.1fm]: %.3f km2 inundated (mean=%.2fm, max=%.2fm)",
            scenario_name,
            stage,
            inundated_km2,
            results[scenario_name]["mean_depth_m"],
            results[scenario_name]["max_depth_m"],
        )

    return results
