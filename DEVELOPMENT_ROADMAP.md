# Development Roadmap (`DEVELOPMENT_ROADMAP.md`)

## Phase 1: Foundation, Audit & Embedded Storage (Completed in Initial Release)
- Audit workspace artifacts (`landslide_results_final.csv`, coordinate QC, feature profiling) and publish architecture & governance docs.
- Create object-storage-ready `data/` directory hierarchy (`raw`, `intermediate`, `processed`, `static`, `forecast`, `analytics`, `backups`).
- Initialize SQLite (WAL, FK, Alembic migrations), DuckDB analytical store + Parquet outputs, and Sri Lanka GeoPackage (`districts`, `provinces`, `ds_divisions`, `gn_divisions`, `rivers`, `watersheds`).

## Phase 2: Data Pipeline, Live Weather & Spatially Validated ML
- Implement modular 12-stage Python pipeline with retry logic, deduplication, QC, freshness monitoring, APScheduler automation, and SQLite hot backups.
- Integrate live Open-Meteo / NOAA GFS weather & rainfall feeds across all 25 Sri Lankan districts with graceful offline degradation.
- Train and spatially cross-validate Random Forest and XGBoost models on QC-cleaned Cyclone Ditwah landslide data (`GroupKFold` spatial blocks), separating static susceptibility from dynamic monitoring.
- Implement terrain-based flood susceptibility & river basin analytics.

## Phase 3: Commercial FastAPI Service & Next.js National Portal
- Deliver all `/api/v1/*` endpoints (Weather, Rainfall, Environmental, Landslide, Flood, Geospatial, Analytics, Auth/API Keys, Rate Limiting, Usage Logging).
- Build Next.js + React + TypeScript + Tailwind CSS + MapLibre GL JS + Recharts portal with all 11 navigation sections, interactive layer switcher, opacity controls, legends, and analytics charts.

## Phase 4: Production Satellite Automation & Scale-Up (Post-MVP Expansion)
- Connect NASA Earthdata credentials (`netrc`/token) for automated 30-min GPM IMERG and 3-hourly SMAP SPL4SMGP GeoTIFF/COG ingestion via `rasterio` + `rio-cogeo`.
- Connect Copernicus Data Space / Microsoft Planetary Computer STAC (`pystac-client`) for automated Sentinel-1 GRD VV/VH and Sentinel-2 L2A NDVI/BSI national COG mosaics.
- Integrate full Survey Department / HDX 14,022 GN-division GeoPackage and official NBRO / Irrigation Dept RSS/CAP warning feeds.
- Add TiTiler COG dynamic tile server and optional S3/Cloudflare R2 storage adapter (zero application rewrite required via `StorageBackend`).
