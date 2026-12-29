"""Configuration loader for the Sri Lanka Compound Flood Risk Pipeline."""
from __future__ import annotations

from pathlib import Path
from typing import Any
import yaml

PIPELINE_ROOT = Path(__file__).resolve().parent


def load_config(config_path: str | Path | None = None) -> dict[str, Any]:
    path = Path(config_path) if config_path else (PIPELINE_ROOT / "config.yaml")
    with open(path, "r", encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh)
    area_key = cfg["active_study_area"]
    cfg["area"] = cfg["study_areas"][area_key]
    cfg["pipeline_root"] = PIPELINE_ROOT
    cfg["raw_dir"] = PIPELINE_ROOT / cfg["paths"]["raw_dir"] / area_key
    cfg["processed_dir"] = PIPELINE_ROOT / cfg["paths"]["processed_dir"] / area_key
    cfg["outputs_dir"] = PIPELINE_ROOT / cfg["paths"]["outputs_dir"] / area_key
    for d in (cfg["raw_dir"], cfg["processed_dir"], cfg["outputs_dir"]):
        d.mkdir(parents=True, exist_ok=True)
    return cfg
