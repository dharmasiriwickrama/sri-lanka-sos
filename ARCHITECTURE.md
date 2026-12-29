# System Architecture (`ARCHITECTURE.md`)

## 1. High-Level Architecture

LankaWeather follows a modular monolith architecture with **embedded databases** and **file-based geospatial storage**, minimizing operational cost and infrastructure complexity while remaining cloud-storage-ready.

```mermaid
flowchart TB
    subgraph External["External Data Sources"]
        IMERG["NASA GPM IMERG / NASA POWER"]
        GFS["NOAA GFS / Open-Meteo"]
        SMAP["NASA SMAP SPL4SMGP"]
        SAT["Sentinel-1 GRD & Sentinel-2 L2A (STAC)"]
        DEM["ALOS AW3D30 / SRTM DSM"]
    end

    subgraph Pipeline["Python Processing Pipeline (APScheduler)"]
        DISC["1. Discovery & Dedup"]
        DL["2. Download & Retry"]
        QC["3. Validation & QC"]
        GEO["4. Geospatial / COG / Parquet"]
        ML["5. RF & XGBoost Inference"]
        REG["6. Metadata & Analytics Registration"]
    end

    subgraph Storage["Embedded Storage Layer (data/)"]
        SQLITE[("SQLite (WAL)\nApp, Auth, API Keys,\nJobs, Raster Metadata")]
        DUCKDB[("DuckDB + Parquet\nWeather TS, Rainfall,\nDistrict/DS/GN Stats")]
        GPKG[("GeoPackage (.gpkg)\nProvinces, Districts,\nDS/GN, Rivers, Basins")]
        COG["Cloud-Optimized GeoTIFFs\n(data/processed/)"]
    end

    subgraph API["FastAPI Backend (/api/v1)"]
        AUTH["Auth / API Keys / Rate Limiter"]
        ROUTES["Weather, Rainfall, Env, Risk,\nGeo, Analytics Routers"]
        TILES["Raster / COG & GeoJSON Serving"]
    end

    subgraph Web["Next.js Frontend"]
        NAV["11-Section Navigation Shell"]
        MAP["MapLibre GL JS National Map"]
        CHARTS["Recharts Time-Series & Analytics"]
    end

    External --> Pipeline
    DISC --> DL --> QC --> GEO --> ML --> REG
    REG --> SQLITE
    REG --> DUCKDB
    GEO --> COG
    GPKG --> GEO
    SQLITE --> API
    DUCKDB --> API
    GPKG --> API
    COG --> TILES
    API --> Web
```

## 2. Coordinate Reference Systems (CRS)

| Use Case | EPSG Code | Rationale |
|---|---|---|
| Geographic Interchange & API GeoJSON | `EPSG:4326` (WGS 84) | Standard GPS / GeoJSON / STAC interchange. |
| Web Map Display & Slippy Tiles | `EPSG:3857` (Web Mercator) | Native projection for MapLibre GL JS & XYZ raster tiles. |
| National Metric Analytical Processing | `EPSG:5234` (Kandawala / Sri Lanka Grid) or `EPSG:32644` (WGS 84 / UTM Zone 44N) | Accurate metric distance, slope, area, and watershed computations across Sri Lanka (`~79.5°E–81.9°E`). |

## 3. Storage Directory Layout

All paths are resolved via a storage abstraction (`StorageBackend`) rooted at `DATA_ROOT` (`./data/`), allowing seamless migration to S3/Cloudflare R2/GCS:

```text
data/
├── raw/              # Original downloaded feeds, CSV inventories, raw satellite scenes
├── intermediate/     # Reprojected, clipped, cloud-masked working rasters & staging tables
├── processed/        # Cloud-Optimized GeoTIFFs (COGs) & trained ML model artifacts (.joblib)
├── static/           # Authoritative GeoPackages (Sri Lanka admin boundaries, rivers, watersheds)
├── forecast/         # Cached NOAA GFS / Open-Meteo gridded & station forecast Parquet files
├── analytics/        # DuckDB database (lankaweather.duckdb) & partitioned Parquet time-series
└── backups/          # Timestamped online SQLite backups (VACUUM INTO) & metadata snapshots
```

## 4. Resilience & Graceful Degradation

- **Per-Source Isolation**: If NASA SMAP or Sentinel-2 STAC is temporarily unreachable, the weather, rainfall, and terrain endpoints continue serving cached data with explicit `freshness_status` (`fresh`, `stale`, `degraded`, `unavailable`) and `observed_at` timestamps.
- **No Fabricated Data**: Missing observations are returned as `null` with an explicit `data_status` reason rather than synthetic placeholders.
- **SQLite Concurrency**: Configured with `PRAGMA journal_mode=WAL`, `PRAGMA foreign_keys=ON`, `PRAGMA busy_timeout=5000`, and `PRAGMA synchronous=NORMAL`.
- **Backup Strategy**: Online hot backups via SQLite `VACUUM INTO` into `data/backups/lankaweather_YYYYMMDD_HHMMSS.db` scheduled by APScheduler.
