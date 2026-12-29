# Notebook & Research Dataset Audit (`NOTEBOOK_AUDIT.md`)

## 1. Executive Summary

Both research artifacts are now present and audited in `c:\Users\bhash\Desktop\My_Projects\SOS`:
1. **[`earth_slip.ipynb`](file:///c:/Users/bhash/Desktop/My_Projects/SOS/earth_slip.ipynb)**: 22-cell Google Earth Engine (`earthengine-api` + `geemap`) experimental notebook extracting point time-series for **Ampara (`81.67°E, 7.29°N`)** and **Badulla (`81.05°E, 6.99°N`)**.
2. **[`landslide_results_final.csv`](file:///c:/Users/bhash/Desktop/My_Projects/SOS/landslide_results_final.csv)**: 2,922-row, 32-column Cyclone Ditwah landslide inventory (`1,460` positive `y=1`, `1,462` negative `y=0`).

---

## 2. Cell-by-Cell Audit of `earth_slip.ipynb`

| Cells | Purpose | Datasets / GEE Asset IDs | Findings & Issues |
|---|---|---|---|
| **0–3** | Install, import, authenticate & initialize GEE (`quantum-potion-479907-v9`) | — | Hardcoded personal GEE project ID; must be moved to env config. |
| **4** | 3-hourly GPM IMERG rainfall extraction for Ampara (`2025-11-19` to `2025-12-13`) | `NASA/GPM_L3/IMERG_V07` | Correctly converts 30-min `mm/hr` rate to `mm` via `image.multiply(0.5)` before 3-hour summation. Single-point only. |
| **5–7, 18** | Empty cells | — | Unused scratch cells; remove in production. |
| **8 & 21** | ALOS AW3D30 elevation, slope & aspect for Badulla (`81.05, 6.99`) | `JAXA/ALOS/AW3D30_V4_1` | **Exact duplicate**: Cell 8 and Cell 21 are byte-for-byte identical (4,270 chars). |
| **9–13** | SMAP root-zone soil moisture extraction + Pearson & Spearman correlation with 3h IMERG rainfall | `NASA/SMAP/SPL4SMGP/008` | Relies on implicit global DataFrames `df` / `df1` from earlier cells; useful exploratory correlation but no lag-window optimization or spatial generalization. |
| **14** | Attempted unified 5-dataset pipeline (`2025-09-01` to `2025-11-09`) | `IMERG_V07`, `SPL4SMGP/008`, `S1_GRD`, `S2_SR_HARMONIZED`, `JAXA/ALOS/AW3D30/V4_1` | **Runtime Error**: `AttributeError: 'function' object has no attribute 'name'`. Also uses inconsistent asset ID (`AW3D30/V4_1` with `/` instead of `_V4_1`). |
| **15, 16, 17, 19, 20** | Sentinel-2 NDVI & Bare Soil Index (BSI) time-series for Badulla | `COPERNICUS/S2_SR_HARMONIZED` | **5 duplicated iterations** of the same S2 script. Contains a **BSI formula discrepancy** (see Section 3). |

---

## 3. Scientific Formula Audit (Documented Changes — No Silent Edits)

1. **Bare Soil Index (BSI) Band & Scaling Discrepancy (`earth_slip.ipynb` Cells 15–20)**:
   - **Notebook implementation**: `((B11 + B4) - (B8 + B3)) / ((B11 + B4) + (B8 + B3)) * 10000`
   - **Issues identified**:
     - Substituted **B3 (Green)** instead of standard **B2 (Blue)** based on an incorrect comment claiming *"B2 is often 20m"* (in Sentinel-2 L2A, **B2, B3, B4, B8 are all 10 m**; **B11 is 20 m**).
     - Multiplied BSI by `10000` while leaving NDVI dimensionless `[-1, 1]`.
   - **LankaWeather Production Formula**: Standard dimensionless BSI using Blue (`B02`), with `B11` bilinearly resampled 20 m → 10 m:
     $$\text{BSI} = \frac{(\text{B11} + \text{B04}) - (\text{B08} + \text{B02})}{(\text{B11} + \text{B04}) + (\text{B08} + \text{B02})} \in [-1, 1]$$
2. **NDVI (`earth_slip.ipynb` Cells 15–20 vs. `landslide_results_final.csv`)**:
   - Standard `(B08 - B04) / (B08 + B04)` in `[-1, 1]`. Note that `landslide_results_final.csv` clamped `Raw_NDVI` to `[0, 1]`; production retains true `[-1, 1]` with SCL cloud/shadow masking.
3. **IMERG Precipitation Rate → Accumulation (`earth_slip.ipynb` Cell 4)**:
   - Retained `mm/hr * 0.5 hr = mm` per 30-minute IMERG granule before summing into 3h, 6h, 12h, 24h, 48h, 72h, 7d, 14d, and 30d totals.
4. **Terrain Source**:
   - `JAXA/ALOS/AW3D30_V4_1` is explicitly tagged as a **DSM (Digital Surface Model)**, not a bare-earth DTM.

---

## 4. Data Quality Findings in `landslide_results_final.csv`

- **Total rows**: `2,922` (`1,460` landslide `y=1`, `1,462` non-landslide `y=0`).
- **4 Out-of-Sri-Lanka Coordinate Errors** (all `y=1`, null raster features):
  - `Location 141` (`4.497, 80.482`), `Location 227` (`6.807, 8.5`), `Location 367` (`80.893, 80.753`), `Location 982` (`7.043, 8.664`).
- **8 Total Quarantined Rows** (7 rows missing all raster extractions + 1 row missing `Raw_Soil_Depth`). Quarantined in `data/analytics/ditwah_landslides_quarantine.parquet`; `2,914` QC-passed rows stored in `ditwah_landslides_clean.parquet`.

---

## 5. Reuse vs. National-Scale Redesign

| Component | Decision | Production Implementation |
|---|---|---|
| IMERG 30-min → multi-window accumulation | **Reuse formula, redesign scale** | Automated 25-district pipeline (`1h`–`30d`) in DuckDB + Parquet. |
| SMAP SPL4SMGP & S1/S2/ALOS datasets | **Reuse datasets, redesign pipeline** | Replace single-point GEE loops with national COG + STAC + DuckDB workflows. |
| Sentinel-2 BSI (`B3` & `* 10000`) | **Correct & document** | Standard dimensionless `B02` BSI formula documented above. |
| Extension: Satellite Power Outages & Sudden Fires | **New module added** | VIIRS Black Marble (`VNP46A1`/`VNP46A2`) power-breakup proxy + NASA FIRMS (VIIRS 375 m / MODIS 1 km) & Sentinel-2 NBR/dNBR sudden fire detection (`backend/pipeline/hazards_satellite.py` & `backend/pipeline/satellite_power_fire_gee.py`). |
