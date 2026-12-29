# LankaWeather – Commercial Sri Lanka Weather & Environmental Intelligence Platform (`PROJECT_PLAN.md`)

## 1. Mission & Product Vision

**LankaWeather** is a commercial-grade national weather, satellite environmental monitoring, and geo-hazard intelligence platform for **Sri Lanka** (`5.85°N–9.90°N, 79.50°E–81.95°E`). It unifies weather forecasting, multi-window rainfall accumulation, soil moisture, optical/SAR satellite indicators, terrain analytics, and scientifically rigorous landslide and flood intelligence inside a simple, affordable, maintainable **embedded-database architecture**.

## 2. Architectural Principles

1. **Zero Separate Database Servers**: Use **SQLite** (application metadata/auth/audit), **DuckDB** (analytical Parquet & spatial time-series), and **GeoPackage** (authoritative administrative/hydrological vectors). No PostgreSQL, PostGIS, MySQL, MongoDB, Redis, or Celery.
2. **Object-Storage-Ready Filesystem Layout**: All rasters (COGs), Parquet analytics, and backups are referenced via abstract storage URIs rooted at `data/`, enabling future migration to S3/R2 without application rewrites.
3. **Scientific Integrity & Transparency**:
   - Preserve native spatial resolutions and observation timestamps.
   - Separate **static susceptibility**, **dynamic risk indicators**, **modelled risk estimates**, and **official warnings** (NBRO / DMC / Met Dept).
   - Separate **flood susceptibility** from **flood forecasting**.
   - Never fabricate missing sensor data; degrade gracefully when an upstream feed is unavailable.
4. **Commercial Readiness**:
   - Versioned FastAPI (`/api/v1/`) with API key hashing (SHA-256 + prefix), JWT user auth (bcrypt/PBKDF2), per-key rate limiting, and API usage logging.
   - Clean Next.js + TypeScript + Tailwind CSS + MapLibre GL JS + Recharts web application covering all 11 navigation sections.

## 3. Core Platform Modules

| Module | Responsibilities | Primary Storage |
|---|---|---|
| **Weather Intelligence Engine** | Nationwide current weather, 7-day forecasts, 1h–30d rainfall accumulation, freshness monitoring | DuckDB + Parquet + SQLite metadata |
| **Environmental Intelligence Engine** | SMAP soil moisture, Sentinel-1 VV/VH backscatter change, Sentinel-2 NDVI/BSI, ALOS AW3D30 / SRTM DSM terrain | COG rasters + DuckDB + SQLite |
| **Landslide Intelligence System** | Static susceptibility (terrain/soil/NDVI), Dynamic monitoring (48h/7d rainfall + SMAP + terrain), RF & XGBoost spatially validated models, Ditwah inventory overlay | Model artifacts (`data/processed/models/`) + DuckDB + SQLite |
| **Flood Intelligence System** | Terrain-based flood susceptibility (elevation, slope, TWI/river proximity), river networks, watersheds, rainfall accumulation context | GeoPackage + DuckDB + COG metadata |
| **National Geospatial Processing** | District, DS-division, and resolution-gated GN-division statistics; clipping, reprojection (`EPSG:4326`, `EPSG:3857`, `EPSG:5234`), COG generation | GeoPackage + Rasterio/Shapely + DuckDB |
| **Pipeline & Automation** | Modular 12-stage ingestion pipeline, retries, duplicate prevention, APScheduler jobs, automated SQLite backups | `backend/pipeline/` + `data/backups/` |
| **Commercial API & Web Portal** | FastAPI `/api/v1/*`, Next.js interactive dashboard & MapLibre GL JS national map | `backend/app/` + `frontend/` |

## 4. Target Deliverables

1. Architecture & governance docs (`NOTEBOOK_AUDIT.md`, `PROJECT_PLAN.md`, `ARCHITECTURE.md`, `DATA_SOURCES.md`, `DATA_DICTIONARY.md`, `DATABASE_DESIGN.md`, `API_SPECIFICATION.md`, `DEVELOPMENT_ROADMAP.md`).
2. Initialized `data/` hierarchy with SQLite (Alembic-managed), DuckDB analytical store, Parquet datasets, and Sri Lanka GeoPackage boundaries.
3. Spatially cross-validated Random Forest & XGBoost landslide models trained on QC-cleaned Cyclone Ditwah data.
4. Production FastAPI service with all weather, rainfall, environmental, risk, geospatial, analytics, and auth endpoints.
5. Modern Next.js + MapLibre GL JS + Recharts frontend with all 11 navigation sections.
6. Automated test suite verifying API contracts, database integrity, ML spatial validation, and frontend build.
