"""End-to-end CLI runner for the Sri Lanka Compound Pluvial + Fluvial Flood Risk Pipeline."""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path

# Ensure flood_pipeline root is importable regardless of working directory
PIPELINE_ROOT = Path(__file__).resolve().parent
if str(PIPELINE_ROOT) not in sys.path:
    sys.path.insert(0, str(PIPELINE_ROOT))

from config_loader import load_config
from data_fetch.synthetic_sample import generate_synthetic_basin
from modeling.fluvial_hand_model import run_fluvial_hand_model
from modeling.pluvial_ml_model import run_pluvial_and_compound_model
from outputs.visualize import generate_interactive_dashboard, generate_static_maps
from preprocessing.scs_cn_grid import generate_scs_cn_grid
from preprocessing.terrain_hydro import run_terrain_hydrology
from risk_quantification.exposure_damage import run_exposure_and_damage

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("flood_pipeline.runner")


def run_pipeline(mode: str = "synthetic", study_area: str | None = None, ee_project: str | None = None) -> dict:
    cfg = load_config()
    if study_area:
        if study_area not in cfg["study_areas"]:
            raise ValueError(f"Unknown study area '{study_area}'. Options: {list(cfg['study_areas'].keys())}")
        cfg["active_study_area"] = study_area
        cfg["area"] = cfg["study_areas"][study_area]
        cfg["raw_dir"] = cfg["pipeline_root"] / cfg["paths"]["raw_dir"] / study_area
        cfg["processed_dir"] = cfg["pipeline_root"] / cfg["paths"]["processed_dir"] / study_area
        cfg["outputs_dir"] = cfg["pipeline_root"] / cfg["paths"]["outputs_dir"] / study_area
        for d in (cfg["raw_dir"], cfg["processed_dir"], cfg["outputs_dir"]):
            d.mkdir(parents=True, exist_ok=True)

    logger.info("=== Sri Lanka Compound Flood Risk Pipeline ===")
    logger.info("Study Area: %s | Mode: %s", cfg["area"]["name"], mode)

    if mode == "synthetic":
        generate_synthetic_basin(cfg)
    elif mode == "live":
        from data_fetch.gee_fetch import fetch_gee_rasters
        from data_fetch.osm_buildings_fetch import fetch_osm_vectors

        project_id = ee_project or os.environ.get("EE_PROJECT")
        fetch_gee_rasters(cfg, project_id=project_id)
        fetch_osm_vectors(cfg)
    elif mode == "existing":
        logger.info("Using pre-downloaded rasters/vectors in %s", cfg["raw_dir"])
    else:
        raise ValueError(f"Unsupported mode: {mode}")

    terrain_out = run_terrain_hydrology(cfg)
    cn_out = generate_scs_cn_grid(cfg)
    fluvial_out = run_fluvial_hand_model(cfg)
    pluvial_out = run_pluvial_and_compound_model(cfg)
    exposure_out = run_exposure_and_damage(cfg)
    static_png = generate_static_maps(cfg)
    folium_html = generate_interactive_dashboard(cfg)

    report = {
        "study_area": cfg["area"]["name"],
        "mode": mode,
        "terrain_rasters": len(terrain_out),
        "scs_cn_raster": str(cn_out["scs_cn"]),
        "fluvial_scenarios": fluvial_out,
        "ml_metrics": pluvial_out["metrics"],
        "exposure_summary_json": exposure_out["summary_json"],
        "exposure_summary_csv": exposure_out["summary_csv"],
        "static_map_png": str(static_png),
        "interactive_dashboard_html": str(folium_html),
    }
    logger.info("Pipeline completed successfully. Dashboard: %s", folium_html)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Sri Lanka Compound Pluvial + Fluvial Flood Risk Pipeline")
    parser.add_argument(
        "--mode",
        choices=["synthetic", "live", "existing"],
        default="synthetic",
        help="synthetic: run offline 30m Horana benchmark; live: fetch GEE + OSM; existing: use local data/raw/",
    )
    parser.add_argument(
        "--study-area",
        default=None,
        help="Study area key from config.yaml (e.g. horana_kaluganga, colombo_kelani, ratnapura_kaluganga)",
    )
    parser.add_argument(
        "--basins",
        default=None,
        help="Comma-separated list of basin keys to run in one batch (used by parallel GitHub Actions matrix)",
    )
    parser.add_argument(
        "--all-basins",
        action="store_true",
        help="Run the pipeline sequentially across every basin configured in config.yaml",
    )
    parser.add_argument(
        "--ee-project",
        default=None,
        help="Google Cloud Earth Engine project ID (or set EE_PROJECT environment variable)",
    )
    args = parser.parse_args()

    if args.all_basins or args.basins:
        cfg = load_config()
        target_keys = (
            [k.strip() for k in args.basins.split(",") if k.strip()]
            if args.basins
            else list(cfg["study_areas"].keys())
        )
        all_results = {}
        for area_key in target_keys:
            logger.info(">>> Running basin: %s", area_key)
            try:
                res = run_pipeline(mode=args.mode, study_area=area_key, ee_project=args.ee_project)
                all_results[area_key] = res["ml_metrics"]
            except Exception as exc:
                logger.exception("Basin %s failed (continuing to next basin): %s", area_key, exc)
                all_results[area_key] = {"error": str(exc)}
        print(json.dumps(all_results, indent=2))
    else:
        result = run_pipeline(mode=args.mode, study_area=args.study_area, ee_project=args.ee_project)
        print(json.dumps(result["ml_metrics"], indent=2))


if __name__ == "__main__":
    main()
