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


def _simplify_and_copy_geojson(src_geojson: Path, dst_geojson: Path, tolerance_deg: float = 0.00025) -> bool:
    """Simplify 30m HAND polygons (~25m tolerance) so GeoJSON stays compact (<150 KB) for Render/CDN."""
    if not src_geojson.exists():
        return False
    import geopandas as gpd

    gdf = gpd.read_file(src_geojson)
    if gdf.empty:
        return False
    gdf = gdf.to_crs("EPSG:4326")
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


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--rebuild-index-only", action="store_true")
    args = parser.parse_args()
    if args.rebuild_index_only:
        rebuild_index_from_exported_dir()
    else:
        export_all_completed_basins()
