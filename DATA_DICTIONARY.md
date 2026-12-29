# Data Dictionary (`DATA_DICTIONARY.md`)

## 1. Weather & Rainfall Variables

| Variable | Field Name | Units | Temporal Convention | Native Source / Resolution | Notes |
|---|---|---|---|---|---|
| Temperature (2m) | `temperature_c` | °C | Instantaneous / hourly mean | NOAA GFS / Open-Meteo (~9–25 km) | Standard WMO 2m height |
| Relative Humidity | `relative_humidity_pct` | % | Instantaneous / hourly | NOAA GFS / Open-Meteo | Range 0–100% |
| Wind Speed (10m) | `wind_speed_kmh` / `wind_speed_ms` | km/h (or m/s) | 10-min / hourly mean | NOAA GFS / Open-Meteo | Derived from U/V components where applicable |
| Wind Direction | `wind_direction_deg` | degrees (°) | Meteorological (from-direction, 0°=N, 90°=E) | NOAA GFS / Open-Meteo | `0–360°` |
| Atmospheric Pressure | `pressure_hpa` | hPa (mbar) | Mean sea-level pressure (MSLP) | NOAA GFS / Open-Meteo | Typical SL range 1000–1018 hPa |
| Cloud Cover | `cloud_cover_pct` | % | Total column cloud fraction | NOAA GFS / Open-Meteo | Range 0–100% |
| Rainfall Rate | `rainfall_mm_hr` | mm/hr | Instantaneous or 30-min/1-hr rate | NASA GPM IMERG (0.1° / 30-min) | Distinct from accumulated depth |
| Rainfall Accumulation | `rain_1h_mm`, `rain_3h_mm`, `rain_6h_mm`, `rain_12h_mm`, `rain_24h_mm`, `rain_48h_mm`, `rain_72h_mm`, `rain_7d_mm`, `rain_14d_mm`, `rain_30d_mm` | mm | Trailing sum over stated window ending at `observed_at` | GPM IMERG / Open-Meteo | Windows unsupported by source return `null` |

## 2. Environmental & Satellite Variables

| Variable | Field Name | Units | Range | Native Source / Resolution | Notes |
|---|---|---|---|---|---|
| Surface Soil Moisture | `sm_surface_m3m3` | $\text{m}^3/\text{m}^3$ | 0.0–0.65 | NASA SMAP SPL4SMGP (9 km, 3-hr) | Top 0–5 cm volumetric water content |
| Root-Zone Soil Moisture | `sm_rootzone_m3m3` | $\text{m}^3/\text{m}^3$ | 0.0–0.65 | NASA SMAP SPL4SMGP (9 km, 3-hr) | 0–100 cm profile volumetric water content |
| Sentinel-1 VV Backscatter | `vv_db` | dB | -30 to +5 | Sentinel-1 GRD IW (10 m) | Co-polarized SAR backscatter |
| Sentinel-1 VH Backscatter | `vh_db` | dB | -35 to 0 | Sentinel-1 GRD IW (10 m) | Cross-polarized SAR backscatter |
| Backscatter Change | `delta_vv_db`, `delta_vh_db` | dB | -15 to +15 | Sentinel-1 multi-temporal | Surface-change indicator only; **not** a confirmed landslide |
| NDVI | `ndvi` | Dimensionless | -1.0 to +1.0 | Sentinel-2 L2A (10 m) | `(B08 - B04) / (B08 + B04)` after SCL cloud/shadow masking |
| Bare Soil Index (BSI) | `bsi` | Dimensionless | -1.0 to +1.0 | Sentinel-2 L2A (10 m / 20 m B11) | `((B11 + B04) - (B08 + B02)) / ((B11 + B04) + (B08 + B02))` |
| Elevation (DSM) | `elevation_m` | m (EGM96/WGS84) | -5 to 2524 | ALOS AW3D30 / SRTM (~30 m) | **Digital Surface Model (DSM)**, includes canopy/buildings |
| Slope | `slope_deg` | degrees (°) | 0–90 | Derived from DSM (~30 m) | Horn's method in metric CRS (`EPSG:5234` / `EPSG:32644`) |
| Aspect | `aspect_deg` | degrees (°) | 0–360 | Derived from DSM (~30 m) | Clockwise from North; -1 or `null` for flat |

## 3. Cyclone Ditwah Landslide Inventory (`landslide_results_final.csv`)

| Column | Type | Units / Domain | Description |
|---|---|---|---|
| `Location` | string | ID | Sample label (`Location 1` .. `Location 2922`) |
| `Lat`, `Lon` | float | ° (EPSG:4326) | WGS84 coordinates (QC bounds: `5.85–9.90°N`, `79.50–81.95°E`) |
| `Raw_Slope_Value`, `Raw_SRTM_Slope` | float | degrees (°) | Local DEM and SRTM 30m terrain slope |
| `Raw_IMERG_48hr`, `Raw_IMERG_7day` | float | mm | GPM IMERG 48-hour and 7-day antecedent rainfall |
| `Raw_SMAP_Moisture` | float | $\text{m}^3/\text{m}^3$ | SMAP volumetric soil moisture |
| `Raw_Aspect` | float | degrees (°) | Terrain slope aspect |
| `Raw_U_Wind`, `Raw_V_Wind` | float | m/s | Zonal (U) and meridional (V) wind components |
| `Raw_NDVI` | float | 0–1 (clamped) | Optical vegetation index from source research extraction |
| `Raw_Plan_Curvature`, `Raw_Profile_Curvature` | float | $\text{m}^{-1}$ | Terrain planform and profile curvature |
| `Raw_Sand`, `Raw_Clay`, `Raw_Silt` | float | % | Soil texture fractions |
| `Raw_BD` | float | $\text{g/cm}^3$ | Soil bulk density |
| `Raw_Soil_Depth` | float | cm | Estimated depth to bedrock / regolith depth |
| `Raw_Road_Distance` | float | 0–1 (normalized) | Road proximity factor |
| `Raw_SRTM_Elevation`, `Raw_Local_Elevation` | float | m | SRTM and local DEM elevation |
| `S_Factor` .. `WII_Factor`, `LRI_Score` | float | Dimensionless | Heuristic sub-indices and composite Landslide Risk Index |
| `y` | int | `{0, 1}` | Binary target (`1` = landslide event, `0` = non-landslide sample) |

## 4. Risk Classification Taxonomy

- **`static_susceptibility`**: Long-term terrain/geology/soil/vegetation predisposition (`Low`, `Moderate`, `High`, `Very High`; score `0.0–1.0`).
- **`dynamic_risk_indicator`**: Time-varying modelled estimate combining static susceptibility with antecedent rainfall & soil moisture (`0.0–1.0`).
- **`official_warning`**: Strictly reserved for authoritative government bulletins (NBRO / DMC / Irrigation Dept). LankaWeather **never** labels modelled outputs as official warnings.
