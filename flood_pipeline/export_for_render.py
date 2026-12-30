"""Export lightweight, Render Free-Tier-safe JSON & simplified GeoJSON basin models.

Packages completed `flood_pipeline` outputs (30m HAND flood polygons + exposure/damage
reports + Spatial Block CV ML metrics) into `backend/data/basins/<basin_key>/` so
Render serves real 30m flood intelligence with < 15 MB RAM and zero external rate limits.
"""
from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PIPELINE_ROOT = Path(__file__).resolve().parent
REPO_ROOT = PIPELINE_ROOT.parent
if str(PIPELINE_ROOT) not in sys.path:
    sys.path.insert(0, str(PIPELINE_ROOT))

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("flood_pipeline.export_for_render")

RENDER_BASINS_DIR = REPO_ROOT / "backend" / "data" / "basins"
LAND_MASK_GEOJSON = REPO_ROOT / "data" / "static" / "sri_lanka_land_mask.geojson"
_LAND_UNION_CACHE = None


def _get_sri_lanka_land_union():
    """Load & cache the official GADM 4.1 Sri Lanka landmass polygon (excludes Indian Ocean & sea bays)."""
    global _LAND_UNION_CACHE
    if _LAND_UNION_CACHE is None and LAND_MASK_GEOJSON.exists():
        import geopandas as gpd

        _LAND_UNION_CACHE = gpd.read_file(LAND_MASK_GEOJSON).to_crs("EPSG:4326").union_all()
    return _LAND_UNION_CACHE


def _clip_gdf_to_sri_lanka_land(gdf):
    """Clip a WGS84 GeoDataFrame strictly to Sri Lanka land and recompute per-feature area_km2."""
    import geopandas as gpd

    land = _get_sri_lanka_land_union()
    if land is None or gdf.empty:
        return gdf
    clipped = gpd.clip(gdf, land)
    clipped = clipped[~clipped.geometry.is_empty & clipped.geometry.notna()].copy()
    if not clipped.empty and "area_km2" in clipped.columns:
        areas_utm = clipped.to_crs("EPSG:32644").geometry.area / 1e6
        clipped["area_km2"] = areas_utm.round(4).values
    return clipped


def _simplify_and_copy_geojson(src_geojson: Path, dst_geojson: Path, tolerance_deg: float = 0.00025) -> bool:
    """Clip to Sri Lanka land + simplify 30m HAND polygons (~25m tolerance) so GeoJSON stays ocean-free & compact."""
    if not src_geojson.exists():
        return False
    import geopandas as gpd

    gdf = gpd.read_file(src_geojson)
    if gdf.empty:
        return False
    gdf = gdf.to_crs("EPSG:4326")
    gdf = _clip_gdf_to_sri_lanka_land(gdf)
    if gdf.empty:
        return False
    gdf["geometry"] = gdf.geometry.simplify(tolerance_deg, preserve_topology=True)
    dst_geojson.parent.mkdir(parents=True, exist_ok=True)
    gdf.to_file(dst_geojson, driver="GeoJSON")
    return True


def export_all_completed_basins() -> dict[str, Any]:
    from config_loader import load_config

    cfg = load_config()
    RENDER_BASINS_DIR.mkdir(parents=True, exist_ok=True)
    exported: list[dict[str, Any]] = []

    for area_key, area_cfg in cfg["study_areas"].items():
        proc_dir = PIPELINE_ROOT / cfg["paths"]["processed_dir"] / area_key
        out_dir = PIPELINE_ROOT / cfg["paths"]["outputs_dir"] / area_key
        summary_path = out_dir / "exposure_risk_summary.json"
        metrics_path = out_dir / "ml_validation_metrics.json"

        if not summary_path.exists() or not metrics_path.exists():
            continue

        target_dir = RENDER_BASINS_DIR / area_key
        target_dir.mkdir(parents=True, exist_ok=True)

        with open(summary_path, "r", encoding="utf-8") as fh:
            summary = json.load(fh)
        with open(metrics_path, "r", encoding="utf-8") as fh:
            metrics = json.load(fh)
        cal_path = out_dir / "fluvial_calibration.json"
        calibration = json.load(open(cal_path, "r", encoding="utf-8")) if cal_path.exists() else {}

        # Export simplified WGS84 HAND flood polygons for each river stage scenario
        available_stages: dict[str, str] = {}
        for scen_name in area_cfg["river_gauge"]["scenarios_m"].keys():
            src_gj = proc_dir / f"fluvial_extent_{scen_name}.geojson"
            dst_gj = target_dir / f"fluvial_extent_{scen_name}.geojson"
            if _simplify_and_copy_geojson(src_gj, dst_gj):
                available_stages[scen_name] = dst_gj.name

        # Export compact basin bundle JSON
        bundle = {
            "basin_key": area_key,
            "name": area_cfg["name"],
            "bbox_wgs84": area_cfg["bbox_wgs84"],
            "target_crs": area_cfg["target_crs"],
            "grid_resolution_m": area_cfg["grid_resolution_m"],
            "river_gauge": area_cfg["river_gauge"],
            "available_stage_geojsons": available_stages,
            "fluvial_calibration": calibration,
            "exposure_risk_summary": summary,
            "ml_validation_metrics": metrics,
            "exported_at_utc": datetime.now(timezone.utc).isoformat(),
        }
        bundle_path = target_dir / "basin_summary.json"
        with open(bundle_path, "w", encoding="utf-8") as fh:
            json.dump(bundle, fh, indent=2)

        exported.append(
            {
                "basin_key": area_key,
                "name": area_cfg["name"],
                "bbox_wgs84": area_cfg["bbox_wgs84"],
                "river_gauge_name": area_cfg["river_gauge"]["name"],
                "ensemble_roc_auc": metrics.get("ensemble_roc_auc"),
                "stages": list(available_stages.keys()),
                "exported_at_utc": bundle["exported_at_utc"],
            }
        )
        logger.info(
            "Exported %s -> %s (stages=%s, ROC-AUC=%s)",
            area_key,
            target_dir,
            list(available_stages.keys()),
            metrics.get("ensemble_roc_auc"),
        )

    index_payload = {
        "updated_at_utc": datetime.now(timezone.utc).isoformat(),
        "total_basins": len(exported),
        "basins": exported,
    }
    index_path = RENDER_BASINS_DIR / "index.json"
    with open(index_path, "w", encoding="utf-8") as fh:
        json.dump(index_payload, fh, indent=2)

    logger.info("Render basin index written to %s (%d basins).", index_path, len(exported))
    return index_payload


def rebuild_index_from_exported_dir() -> dict[str, Any]:
    """Scan all `backend/data/basins/*/basin_summary.json` files and rebuild master `index.json`."""
    RENDER_BASINS_DIR.mkdir(parents=True, exist_ok=True)
    exported: list[dict[str, Any]] = []
    for summary_file in sorted(RENDER_BASINS_DIR.glob("*/basin_summary.json")):
        with open(summary_file, "r", encoding="utf-8") as fh:
            bundle = json.load(fh)
        exported.append(
            {
                "basin_key": bundle["basin_key"],
                "name": bundle["name"],
                "bbox_wgs84": bundle["bbox_wgs84"],
                "river_gauge_name": bundle.get("river_gauge", {}).get("name"),
                "ensemble_roc_auc": bundle.get("ml_validation_metrics", {}).get("ensemble_roc_auc"),
                "stages": list(bundle.get("available_stage_geojsons", {}).keys()),
                "exported_at_utc": bundle.get("exported_at_utc"),
            }
        )
    index_payload = {
        "updated_at_utc": datetime.now(timezone.utc).isoformat(),
        "total_basins": len(exported),
        "basins": exported,
    }
    index_path = RENDER_BASINS_DIR / "index.json"
    with open(index_path, "w", encoding="utf-8") as fh:
        json.dump(index_payload, fh, indent=2)
    logger.info("Rebuilt Render basin index at %s (%d basins).", index_path, len(exported))
    return index_payload


def clip_all_existing_render_basins() -> dict[str, Any]:
    """Clip every already-exported GeoJSON under backend/data/basins/ to Sri Lanka land & update land-only areas."""
    import geopandas as gpd

    clipped_files = 0
    ocean_removed_total_km2 = 0.0
    for summary_file in sorted(RENDER_BASINS_DIR.glob("*/basin_summary.json")):
        basin_dir = summary_file.parent
        bundle = json.loads(summary_file.read_text(encoding="utf-8"))
        changed_summary = False
        scen_areas: dict[str, float] = {}

        for scen_name, gj_name in list(bundle.get("available_stage_geojsons", {}).items()):
            gj_path = basin_dir / gj_name
            if not gj_path.exists():
                continue
            gdf = gpd.read_file(gj_path).to_crs("EPSG:4326")
            if gdf.empty:
                continue
            before_km2 = float(gdf.to_crs("EPSG:32644").geometry.area.sum()) / 1e6
            clipped = _clip_gdf_to_sri_lanka_land(gdf)
            after_km2 = float(clipped.to_crs("EPSG:32644").geometry.area.sum()) / 1e6 if not clipped.empty else 0.0
            removed = max(0.0, before_km2 - after_km2)
            scen_areas[scen_name] = round(after_km2, 4)
            if removed > 0.01:
                clipped.to_file(gj_path, driver="GeoJSON")
                clipped_files += 1
                ocean_removed_total_km2 += removed
                changed_summary = True
                logger.info(
                    "Clipped ocean from %s/%s: %.2f -> %.2f km2 (removed %.2f km2 sea/bay)",
                    basin_dir.name,
                    gj_name,
                    before_km2,
                    after_km2,
                    removed,
                )

        if changed_summary:
            fluv_list = bundle.get("exposure_risk_summary", {}).get("fluvial_scenarios", [])
            for sc in fluv_list:
                sn = sc.get("scenario")
                if sn in scen_areas:
                    sc["inundated_area_km2"] = scen_areas[sn]
            summary_file.write_text(json.dumps(bundle, indent=2), encoding="utf-8")

    logger.info("Ocean clipping complete: %d GeoJSONs updated, %.2f km2 ocean removed.", clipped_files, ocean_removed_total_km2)
    return {"clipped_files": clipped_files, "ocean_removed_km2": round(ocean_removed_total_km2, 2)}


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--rebuild-index-only", action="store_true")
    parser.add_argument("--clip-existing-basins", action="store_true")
    args = parser.parse_args()
    if args.clip_existing_basins:
        clip_all_existing_render_basins()
        rebuild_index_from_exported_dir()
    elif args.rebuild_index_only:
        rebuild_index_from_exported_dir()
    else:
        export_all_completed_basins()
