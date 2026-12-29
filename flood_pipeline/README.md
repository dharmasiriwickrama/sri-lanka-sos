# Sri Lanka Compound Pluvial + Fluvial Flood Risk Modeling Pipeline

A modular, reproducible Python geospatial pipeline that quantifies combined **urban flash flood (pluvial)** and **river water-level (fluvial)** flood risk for urban river basins in Sri Lanka using **100% open-access internet datasets**.

Default study area: **Horana / Kalu Ganga Lower-Middle Basin (`horana_kaluganga`)**, with one-line config switching to **Colombo / Kelani (`colombo_kelani`)** or **Kandy / Akurana (`kandy_mahaweli`)**.

---

## Project Architecture

```text
flood_pipeline/
├── config.yaml                         # Study areas, CRS, river stages, datasets, depth-damage curves
├── config_loader.py                    # YAML loader & path resolver
├── requirements.txt                    # Python dependencies
├── run_pipeline.py                     # End-to-end CLI runner (--mode synthetic|live|existing)
├── data_fetch/
│   ├── gee_fetch.py                    # Google Earth Engine open raster ingestion (GLO-30, WorldCover, S2, S1, GPM, SoilGrids, WorldPop)
│   ├── osm_buildings_fetch.py          # OpenStreetMap waterways, roads, critical facilities & buildings via osmnx
│   └── synthetic_sample.py             # Offline 30m Horana / Kalu Ganga benchmark generator for verification
├── preprocessing/
│   ├── terrain_hydro.py                # 30m grid alignment, Priority-Flood/Whitebox DEM conditioning, Slope, D8, TWI, SPI, HAND, Drainage Density
│   └── scs_cn_grid.py                  # ISRIC SoilGrids -> USDA HSG + ESA WorldCover -> NRCS TR-55 SCS Curve Number (AMC I/II/III)
├── modeling/
│   ├── fluvial_hand_model.py           # Depth = max(0, River_Stage_Rise - HAND) for +2m/+4m/+6m + GeoPackage/GeoJSON polygons
│   └── pluvial_ml_model.py             # Spatial Block CV Random Forest + Gradient Boosting ensemble + Compound Hazard Map
├── risk_quantification/
│   └── exposure_damage.py              # WorldPop population, Google Open Buildings depth-damage (USD & LKR), OSM road km & critical facilities
├── outputs/
│   └── visualize.py                    # Publication-ready 4-panel Matplotlib PNG + Interactive Folium HTML dashboard
└── tests/
    └── test_pipeline.py                # End-to-end pytest verification suite
```

---

## 1. Environment Setup

```bash
cd flood_pipeline
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# Linux / macOS:
# source .venv/bin/activate

pip install -r requirements.txt
```

---

## 2. Quick Verification (Offline Synthetic 30m Benchmark)

Verify every module end-to-end without requiring Google Earth Engine credentials:

```bash
python run_pipeline.py --mode synthetic
pytest tests/test_pipeline.py -v
```

Outputs are saved to `outputs/artifacts/horana_kaluganga/`:
- `flood_risk_dashboard.html` — Interactive Folium web map with toggleable layers
- `compound_flood_hazard_map.png` — 4-panel publication-ready static map
- `exposure_risk_summary.json` & `exposure_risk_summary.csv` — Population, building count, USD/LKR structural damage, flooded road km, and exposed critical facilities
- `ml_validation_metrics.json` — Spatial Block CV ROC-AUC, PR-AUC, F1-score, and feature importances

---

## 3. Running with Live Open-Access Satellite & OSM Data

### Step A: Authenticate Google Earth Engine
1. Register a free non-commercial/research GEE project at https://code.earthengine.google.com/
2. Run in your terminal:
   ```bash
   earthengine authenticate
   ```
3. Set your GEE cloud project (if required):
   ```bash
   set EE_PROJECT=your-gee-project-id
   ```

### Step B: Run Live Ingestion + Full Modeling Pipeline
```bash
# Default: Horana / Kalu Ganga Lower-Middle Basin
python run_pipeline.py --mode live

# Switch to Colombo / Kelani Lower Basin
python run_pipeline.py --mode live --study-area colombo_kelani

# Switch to Kandy / Akurana Urban Valley
python run_pipeline.py --mode live --study-area kandy_mahaweli
```

If you have already downloaded the rasters into `data/raw/<study_area>/`, run:
```bash
python run_pipeline.py --mode existing --study-area horana_kaluganga
```

---

## 4. Scientific Methodology & Open Datasets

| Component | Dataset / Method | Resolution |
|---|---|---|
| **Terrain & HAND** | Copernicus GLO-30 DEM → Depression conditioning → D8 Flow → Height Above Nearest Drainage (Nobre et al., 2011) | 30 m (`EPSG:32644` / `EPSG:5235`) |
| **Runoff Potential** | ISRIC SoilGrids (clay/sand/silt → USDA HSG A–D) + ESA WorldCover v200 → NRCS TR-55 SCS Curve Number | 30 m aligned |
| **Extreme Rainfall** | NASA GPM IMERG V07 extreme storm accumulation | 0.1° resampled to 30 m |
| **Fluvial Inundation** | `Depth = max(0, River_Stage_Rise - HAND)` for `+2m`, `+4m`, `+6m` gauge scenarios | 30 m + GeoPackage/GeoJSON |
| **Pluvial Susceptibility** | Random Forest + Gradient Boosting ensemble trained on Sentinel-1 SAR historical flood masks (`May 2024`, `Dec 2026`) with **5-fold Spatial Block GroupKFold CV** | 30 m probability (0–1) |
| **Exposure & Damage** | WorldPop 100m population + Google Open Buildings footprints + Huizinga/JRC Asian residential/commercial depth-damage curve + OSM roads & critical facilities | Building & road-segment level |
