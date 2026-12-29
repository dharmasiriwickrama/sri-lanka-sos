# Data Sources & Licensing Registry (`DATA_SOURCES.md`)

## 1. Meteorological & Weather Forecast Sources

| Dataset | Provider | Variables | Native Resolution | Update Frequency | Access & Auth | License / Redistribution |
|---|---|---|---|---|---|---|
| **GPM IMERG (Early / Late / Final)** | NASA GES DISC | Precipitation rate (mm/hr), multi-window accumulation | 0.1° (~10 km) | 30-minute (4h / 14h / 3.5mo latency) | Free NASA Earthdata Login (`netrc` / Bearer token) | Public Domain (US Govt / NASA Open Data); attribution required |
| **NOAA GFS (0.25°)** | NOAA NCEP / AWS Open Data / Open-Meteo | Temp, RH, Wind U/V, Pressure, Cloud Cover, Precip | 0.25° (~25 km) | 6-hourly (00/06/12/18 UTC), 1h–3h steps | Open HTTP / S3 / Open-Meteo API | Public Domain (NOAA); Open-Meteo CC BY 4.0 (commercial tier required for high-volume commercial redistribution) |
| **Open-Meteo Weather API** | Open-Meteo (aggregating NOAA GFS, ECMWF IFS, ICON) | Live & 7-day forecast weather, hourly rainfall, soil moisture | ~9–25 km | Hourly | No key for dev/testing; Commercial API key for production | CC BY 4.0 (non-commercial free; commercial license for commercial SaaS) |
| **NASA POWER** | NASA LaRC | Historical daily/hourly rainfall, temp, humidity, wind | 0.5° (~50 km) | Daily (2–3 day lag) | Open REST API | Public Domain (NASA Open Data) |

## 2. Satellite & Environmental Observation Sources

| Dataset | Provider | Variables | Native Resolution | Update Frequency | Access & Auth | License / Redistribution |
|---|---|---|---|---|---|---|
| **SMAP SPL4SMGP (L4 Global 3-hourly)** | NASA NSIDC | Surface (0–5 cm) & Root-zone (0–100 cm) soil moisture ($\text{m}^3/\text{m}^3$) | 9 km EASE-Grid 2.0 | 3-hourly (~2.5 day latency) | NASA Earthdata Login | Public Domain (NASA); attribution required |
| **Sentinel-1 GRD (IW)** | ESA Copernicus (via Planetary Computer / CDSE STAC) | VV & VH backscatter ($\sigma^0$ dB), temporal change | 10 m | 6–12 days | Free STAC API (CDSE OAuth / PC SAS token) | Free & Open (Copernicus Regulation, commercial use permitted with attribution) |
| **Sentinel-2 L2A Surface Reflectance** | ESA Copernicus (via Planetary Computer / CDSE STAC) | B02, B04, B08, B11, SCL cloud mask → NDVI, BSI | 10 m (B02/04/08), 20 m (B11/SCL) | 5 days | Free STAC API | Free & Open (Copernicus, commercial use permitted with attribution) |
| **ALOS AW3D30 (v3.2/v4)** | JAXA | Elevation (**DSM** — Digital Surface Model), derived Slope & Aspect | ~30 m (1 arc-second) | Static | Free JAXA registration / OpenTopography / Planetary Computer | Free for commercial & non-commercial use with JAXA attribution |
| **SRTM GL1 (30 m)** | NASA / USGS | Elevation (**DSM**), Slope, Aspect | ~30 m (1 arc-second) | Static | OpenTopography / Earthdata | Public Domain |

## 3. Geospatial Vector & Hazard Inventory Sources

| Dataset | Provider | Coverage | Format | License / Notes |
|---|---|---|---|---|
| **Sri Lanka Administrative Boundaries** | Survey Department of Sri Lanka / HDX (OCHA COD-AB) | 9 Provinces, 25 Districts, 331 DS Divisions, ~14,022 GN Divisions | GeoPackage (`.gpkg`) | CC BY-IGO (HDX COD-AB) / Official Survey Dept attribution. Initial bootstrap includes all 25 Districts & 9 Provinces with provenance metadata; full HDX DS/GN GeoPackage drop-in supported. |
| **HydroSHEDS / OSM River Networks & Watersheds** | WWF HydroSHEDS / OpenStreetMap | National Sri Lanka major river basins (103 basins; Mahaweli, Kelani, Kalu, Gin, Nilwala, Walawe, etc.) | GeoPackage (`.gpkg`) | HydroSHEDS (free for research/non-commercial; commercial license for redistribution) / OSM ODbL |
| **Cyclone Ditwah Landslide Inventory** | Local Research Dataset (`landslide_results_final.csv`) | 2,922 labeled points (1,460 landslides, 1,462 non-landslides; 2,914 valid after QC) | CSV → Parquet + DuckDB | Local project dataset; provenance logged in SQLite `datasets` table |
| **Official Hazard Warnings (Reference Only)** | NBRO (Landslides), Irrigation Dept (Floods), Dept. of Meteorology | Nationwide advisories | External reference links | LankaWeather explicitly separates modelled risk indicators from official government warnings. |

## 4. Resolution Honesty Policy

- **Coarse products (IMERG ~10 km, SMAP ~9 km, GFS ~25 km)** MUST retain their native resolution in API responses (`native_resolution_m`).
- **GN-division analytics**: Where a GN division area is smaller than a satellite pixel (typical GN area ~1–5 $\text{km}^2$ vs. IMERG ~100 $\text{km}^2$), the API returns `resolution_warning` and marks `coarse_source_downscaled: true` so users never mistake coarse satellite values for hyper-local ground measurements.
