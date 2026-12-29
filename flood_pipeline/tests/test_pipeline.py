"""End-to-end pytest verification suite for the Sri Lanka Compound Flood Risk Pipeline."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import rasterio

PIPELINE_ROOT = Path(__file__).resolve().parents[1]
if str(PIPELINE_ROOT) not in sys.path:
    sys.path.insert(0, str(PIPELINE_ROOT))

from run_pipeline import run_pipeline


def test_end_to_end_synthetic_horana_pipeline():
    report = run_pipeline(mode="synthetic", study_area="horana_kaluganga")

    # 1. Verify Terrain & SCS-CN rasters
    cn_path = Path(report["scs_cn_raster"])
    assert cn_path.exists()
    with rasterio.open(cn_path) as src:
        cn = src.read(1)
        assert float(np.min(cn)) >= 30.0
        assert float(np.max(cn)) <= 100.0

    proc_dir = cn_path.parent
    hand_path = proc_dir / "hand_m.tif"
    assert hand_path.exists()
    with rasterio.open(hand_path) as src:
        hand = src.read(1)
        assert float(np.min(hand)) >= 0.0
        assert float(np.max(hand)) > 5.0

    # 2. Verify Fluvial HAND scenarios are monotonically increasing with stage
    fluv = report["fluvial_scenarios"]
    a2 = fluv["minor_flood_2m"]["inundated_area_km2"]
    a4 = fluv["major_flood_4m"]["inundated_area_km2"]
    a6 = fluv["critical_flood_6m"]["inundated_area_km2"]
    assert 0.0 < a2 <= a4 <= a6

    # 3. Verify Pluvial ML Spatial Block CV metrics
    metrics = report["ml_metrics"]
    assert metrics["ensemble_roc_auc"] >= 0.80
    assert metrics["ensemble_f1_score"] >= 0.65
    assert "hand_m" in metrics["feature_importances"]

    # 4. Verify Exposure & Damage JSON/CSV reports
    summary_json = Path(report["exposure_summary_json"])
    summary_csv = Path(report["exposure_summary_csv"])
    assert summary_json.exists()
    assert summary_csv.exists()

    with open(summary_json, "r", encoding="utf-8") as fh:
        summary = json.load(fh)
    assert len(summary["compound_hazard_exposure"]) == 4
    assert len(summary["river_stage_scenarios"]) == 3

    df = pd.read_csv(summary_csv)
    assert {"scenario", "population_exposed", "buildings_flooded", "estimated_damage_usd", "roads_inundated_km"}.issubset(
        set(df.columns)
    )
    assert df["buildings_flooded"].max() > 0
    assert df["estimated_damage_usd"].max() > 0

    # 5. Verify Visualizations (Matplotlib PNG + Folium HTML)
    png_path = Path(report["static_map_png"])
    html_path = Path(report["interactive_dashboard_html"])
    assert png_path.exists() and png_path.stat().st_size > 20_000
    assert html_path.exists() and html_path.stat().st_size > 10_000
