"""Quantitative Exposure & Structural Damage Assessment.

Intersects modeled fluvial depth rasters (+2m/+4m/+6m) and the Compound Flood Hazard Map
with WorldPop population, Google Open Buildings footprints (using Asian depth-damage curves),
OSM road networks, and OSM critical facilities.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import pandas as pd
import rasterio

logger = logging.getLogger("flood_pipeline.risk_quantification")

HAZARD_LABELS = {
    1: "Low",
    2: "Moderate",
    3: "High",
    4: "Very High",
}


def _sample_raster_at_points(raster_path: Path, points_gdf: gpd.GeoDataFrame) -> np.ndarray:
    """Sample single-band raster values at point/centroid coordinates."""
    if points_gdf.empty or not raster_path.exists():
        return np.zeros(len(points_gdf), dtype=np.float32)
    with rasterio.open(raster_path) as src:
        pts_proj = points_gdf.to_crs(src.crs)
        coords = [(geom.x, geom.y) for geom in pts_proj.geometry]
        vals = np.array([v[0] for v in src.sample(coords)], dtype=np.float32)
        if src.nodata is not None:
            vals = np.where(vals == src.nodata, 0.0, vals)
    return np.nan_to_num(vals, nan=0.0)


def _compute_damage_ratio(depths_m: np.ndarray, curve: list[list[float]]) -> np.ndarray:
    """Interpolate fractional structural damage (0.0-1.0) from Asian depth-damage curve."""
    xp = np.array([pt[0] for pt in curve], dtype=np.float32)
    fp = np.array([pt[1] for pt in curve], dtype=np.float32)
    return np.interp(np.maximum(depths_m, 0.0), xp, fp).astype(np.float32)


def run_exposure_and_damage(cfg: dict[str, Any]) -> dict[str, Any]:
    """Compute exposed population, flooded buildings & damage, inundated road km, and critical facilities."""
    raw_dir: Path = cfg["raw_dir"]
    proc_dir: Path = cfg["processed_dir"]
    out_dir: Path = cfg["outputs_dir"]

    compound_class_path = proc_dir / "compound_flood_hazard_class.tif"
    worldpop_path = proc_dir / "worldpop_100m.tif"

    with rasterio.open(compound_class_path) as src:
        hazard_class = src.read(1)
        crs = src.crs
        cell_area_km2 = float(abs(src.transform.a * src.transform.e)) / 1e6

    if worldpop_path.exists():
        with rasterio.open(worldpop_path) as src:
            pop = np.maximum(0.0, np.nan_to_num(src.read(1).astype(np.float32), nan=0.0))
            if src.nodata is not None:
                pop = np.where(pop == src.nodata, 0.0, pop)
    else:
        pop = np.zeros_like(hazard_class, dtype=np.float32)

    # 1. Exposure by Compound Hazard Class
    compound_summary: list[dict[str, Any]] = []
    for cls_id, label in HAZARD_LABELS.items():
        mask = hazard_class == cls_id
        compound_summary.append(
            {
                "hazard_class_id": cls_id,
                "hazard_class": label,
                "area_km2": round(float(np.sum(mask)) * cell_area_km2, 4),
                "population_exposed": int(round(float(np.sum(pop[mask])))),
            }
        )

    # Load vector exposure layers
    bldg_path = raw_dir / "buildings.gpkg"
    roads_path = raw_dir / "osm_roads.gpkg"
    crit_path = raw_dir / "osm_critical_facilities.gpkg"

    bldg_gdf = gpd.read_file(bldg_path).to_crs(crs) if bldg_path.exists() else gpd.GeoDataFrame(geometry=[], crs=crs)
    roads_gdf = gpd.read_file(roads_path).to_crs(crs) if roads_path.exists() else gpd.GeoDataFrame(geometry=[], crs=crs)
    crit_gdf = gpd.read_file(crit_path).to_crs(crs) if crit_path.exists() else gpd.GeoDataFrame(geometry=[], crs=crs)

    bldg_centroids = gpd.GeoDataFrame(geometry=bldg_gdf.geometry.centroid, crs=crs) if not bldg_gdf.empty else bldg_gdf
    if not bldg_gdf.empty:
        bldg_gdf["compound_class"] = _sample_raster_at_points(compound_class_path, bldg_centroids).astype(int)
        bldg_gdf["hazard_label"] = bldg_gdf["compound_class"].map(HAZARD_LABELS).fillna("Low")
        if "building_class" not in bldg_gdf.columns:
            bldg_gdf["building_class"] = "residential"

    curve = cfg["exposure_and_damage"]["depth_damage_curve_residential"]
    rep_values = cfg["exposure_and_damage"]["avg_building_replacement_usd"]
    usd_to_lkr = float(cfg["exposure_and_damage"]["usd_to_lkr"])

    # 2. Per-river-stage scenario exposure & structural damage
    scenarios: dict[str, float] = cfg["area"]["river_gauge"]["scenarios_m"]
    scenario_rows: list[dict[str, Any]] = []
    critical_facilities_exposed: dict[str, list[dict[str, Any]]] = {}

    for scenario_name, stage_rise_m in scenarios.items():
        depth_path = proc_dir / f"fluvial_depth_{scenario_name}.tif"
        extent_path = proc_dir / f"fluvial_extent_{scenario_name}.gpkg"

        with rasterio.open(depth_path) as src:
            depth = np.maximum(0.0, np.nan_to_num(src.read(1).astype(np.float32), nan=0.0))

        wet_mask = depth >= 0.15
        pop_exposed = int(round(float(np.sum(pop[wet_mask]))))
        inundated_km2 = round(float(np.sum(wet_mask)) * cell_area_km2, 4)

        # Buildings & depth-damage estimation
        bldg_flooded_count = 0
        total_damage_usd = 0.0
        if not bldg_gdf.empty:
            b_depths = _sample_raster_at_points(depth_path, bldg_centroids)
            b_ratios = _compute_damage_ratio(b_depths, curve)
            b_unit_usd = np.array(
                [float(rep_values.get(str(bc), rep_values["residential"])) for bc in bldg_gdf["building_class"]],
                dtype=np.float32,
            )
            b_dmg_usd = np.where(b_depths >= 0.15, b_ratios * b_unit_usd, 0.0)
            bldg_flooded_count = int(np.sum(b_depths >= 0.15))
            total_damage_usd = float(np.sum(b_dmg_usd))

            if scenario_name == "major_flood_4m":
                bldg_gdf["depth_major_4m_m"] = np.round(b_depths, 2)
                bldg_gdf["damage_ratio_4m"] = np.round(b_ratios, 3)
                bldg_gdf["damage_usd_4m"] = np.round(b_dmg_usd, 0)
                bldg_gdf["damage_lkr_4m"] = np.round(b_dmg_usd * usd_to_lkr, 0)

        # Inundated road length (km) — exclude elevated expressway mainlines (highway=motorway) & bridge/viaduct decks
        # while strictly keeping low-lying interchange ramps (highway=motorway_link) & town access roads!
        flooded_road_km = 0.0
        if not roads_gdf.empty and extent_path.exists():
            def _is_elevated_road(row) -> bool:
                hw = str(row.get("highway") or "").lower()
                # Match exact 'motorway' (or list containing 'motorway') but NEVER 'motorway_link' interchange ramps
                hw_tokens = [t.strip(" []'\"") for t in hw.split(",")]
                if "motorway" in hw_tokens:
                    return True
                br = str(row.get("bridge") or "").strip().lower()
                if br and br not in ("no", "none", "nan", "false", "0"):
                    return True
                try:
                    lyr = float(row.get("layer"))
                    if lyr >= 1.0:
                        return True
                except Exception:
                    pass
                return False

            ground_roads_gdf = roads_gdf[~roads_gdf.apply(_is_elevated_road, axis=1)]
            ext_gdf = gpd.read_file(extent_path).to_crs(crs)
            if not ext_gdf.empty and not ground_roads_gdf.empty:
                clipped_roads = gpd.clip(ground_roads_gdf, ext_gdf)
                if not clipped_roads.empty:
                    flooded_road_km = float(clipped_roads.geometry.length.sum()) / 1000.0
                    if scenario_name == "major_flood_4m":
                        clipped_roads.to_file(out_dir / "flooded_roads_major_4m.gpkg", driver="GPKG")
                        clipped_roads.to_crs("EPSG:4326").to_file(
                            out_dir / "flooded_roads_major_4m.geojson", driver="GeoJSON"
                        )

        # Critical facilities exposed
        exposed_facs: list[dict[str, Any]] = []
        if not crit_gdf.empty:
            c_depths = _sample_raster_at_points(depth_path, crit_gdf)
            for idx, d_val in enumerate(c_depths):
                if d_val >= 0.15:
                    row = crit_gdf.iloc[idx]
                    exposed_facs.append(
                        {
                            "name": str(row.get("name", "Critical Facility")),
                            "amenity": str(row.get("amenity", "critical")),
                            "depth_m": round(float(d_val), 2),
                        }
                    )
        critical_facilities_exposed[scenario_name] = exposed_facs

        scenario_rows.append(
            {
                "scenario": scenario_name,
                "stage_rise_m": float(stage_rise_m),
                "inundated_area_km2": inundated_km2,
                "population_exposed": pop_exposed,
                "buildings_flooded": bldg_flooded_count,
                "estimated_damage_usd": round(total_damage_usd, 2),
                "estimated_damage_lkr": round(total_damage_usd * usd_to_lkr, 0),
                "roads_inundated_km": round(flooded_road_km, 3),
                "critical_facilities_exposed": len(exposed_facs),
            }
        )

    # Export flooded buildings (Major +4m or High/Very High compound hazard)
    if not bldg_gdf.empty:
        if "depth_major_4m_m" not in bldg_gdf.columns:
            bldg_gdf["depth_major_4m_m"] = 0.0
            bldg_gdf["damage_usd_4m"] = 0.0
            bldg_gdf["damage_lkr_4m"] = 0.0
        flooded_bldgs = bldg_gdf[(bldg_gdf["depth_major_4m_m"] >= 0.15) | (bldg_gdf["compound_class"] >= 3)].copy()
        flooded_bldgs.to_file(out_dir / "flooded_buildings.gpkg", driver="GPKG")
        flooded_bldgs.to_crs("EPSG:4326").to_file(out_dir / "flooded_buildings.geojson", driver="GeoJSON")

    summary = {
        "study_area": cfg["area"]["name"],
        "river_gauge": cfg["area"]["river_gauge"]["name"],
        "compound_hazard_exposure": compound_summary,
        "river_stage_scenarios": scenario_rows,
        "critical_facilities_by_scenario": critical_facilities_exposed,
    }

    json_path = out_dir / "exposure_risk_summary.json"
    with open(json_path, "w", encoding="utf-8") as fh:
        json.dump(summary, fh, indent=2)

    csv_path = out_dir / "exposure_risk_summary.csv"
    pd.DataFrame(scenario_rows).to_csv(csv_path, index=False)

    logger.info("Exposure & damage summary written to %s and %s", json_path, csv_path)
    return {
        "summary": summary,
        "summary_json": str(json_path),
        "summary_csv": str(csv_path),
    }
