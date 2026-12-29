# REST API Specification (`API_SPECIFICATION.md`)

- **Base URL**: `/api/v1`
- **Format**: JSON (`application/json`) and GeoJSON (`application/geo+json`)
- **OpenAPI Docs**: `/docs` (Swagger UI), `/redoc`
- **Authentication**:
  - Public/Demo read endpoints: Rate-limited by client IP (60 req/min).
  - Authenticated commercial endpoints: `X-API-Key: lw_live_...` header or `Authorization: Bearer <JWT>`.
  - All API requests are logged asynchronously to SQLite `api_usage_logs`.

## Standard Metadata Envelope

Every environmental/weather response includes explicit provenance and freshness fields:
```json
{
  "source": "Open-Meteo / NOAA GFS 0.25°",
  "native_resolution_m": 25000,
  "observed_at": "2026-12-23T18:00:00Z",
  "processed_at": "2026-12-23T18:05:12Z",
  "freshness_status": "fresh",
  "disclaimer": null
}
```

## Endpoints

### Health & System
- `GET /api/v1/health` — Service status, SQLite/DuckDB/GeoPackage connectivity, dataset freshness summary.

### Auth & Commercial API Keys
- `POST /api/v1/auth/register` — Create user account (PBKDF2/bcrypt password hashing).
- `POST /api/v1/auth/login` — Issue JWT access token.
- `POST /api/v1/auth/api-keys` — Generate a new API key (returned once; stored SHA-256 hashed).
- `GET /api/v1/auth/api-keys` — List user's API key prefixes, scopes, and usage counts.
- `GET /api/v1/auth/usage` — API call volume & latency metrics from SQLite.

### Weather
- `GET /api/v1/weather/current` — Nationwide or district/point current weather (`?district=Kandy` or `?lat=7.29&lon=80.63`).
- `GET /api/v1/weather/forecast` — 7-day hourly/daily weather forecast (`?district=Colombo&days=7`).
- `GET /api/v1/weather/history` — Historical weather time-series from DuckDB (`?district=Ratnapura&days=30`).

### Rainfall
- `GET /api/v1/rainfall/latest` — Latest rainfall rates across all 25 Sri Lankan districts.
- `GET /api/v1/rainfall/accumulation` — Multi-window accumulation (`1h`, `3h`, `6h`, `12h`, `24h`, `48h`, `72h`, `7d`, `14d`, `30d`) with unit/window provenance.
- `GET /api/v1/rainfall/history` — Historical daily/multi-day rainfall trends from DuckDB.

### Environmental & Satellite
- `GET /api/v1/soil-moisture/latest` — SMAP SPL4SMGP surface & root-zone soil moisture (`native_resolution_m: 9000`) + trend history.
- `GET /api/v1/satellite/sentinel1` — Sentinel-1 GRD VV/VH backscatter and temporal change indicators (explicitly flagged as non-confirmed surface change).
- `GET /api/v1/satellite/sentinel2` — Sentinel-2 L2A NDVI & Bare Soil Index (BSI) statistics with cloud-mask metadata.
- `GET /api/v1/terrain` — Elevation, slope, aspect, and DSM provenance (`ALOS AW3D30 / SRTM DSM`).

### Hazard & Risk Intelligence
- `GET /api/v1/landslide/susceptibility` — **Static** landslide susceptibility by district or point + spatially validated RF/XGBoost model metrics.
- `GET /api/v1/landslide/monitoring` — **Dynamic** landslide risk indicator combining antecedent rainfall, SMAP soil moisture, and static susceptibility (explicitly separated from official NBRO warnings).
- `POST /api/v1/landslide/predict` — On-demand ML risk scoring for custom terrain/weather/soil inputs using the trained Random Forest / XGBoost models.
- `GET /api/v1/landslide/inventory` — GeoJSON of QC-validated Cyclone Ditwah landslide inventory points (`?limit=500&only_landslides=true`).
- `GET /api/v1/flood/susceptibility` — Terrain-based **flood susceptibility**, river basins, and rainfall accumulation context (explicitly separated from flood forecasting).

### Geospatial & Map Layers
- `GET /api/v1/map/layers` — Catalog of available MapLibre vector/GeoJSON/raster/COG layers, styles, legends, and opacity defaults.
- `GET /api/v1/map/metadata` — Raster/COG asset metadata, CRS, bounding boxes, and freshness timestamps from SQLite.
- `GET /api/v1/map/geojson/{layer_id}` — GeoJSON vector overlays (`districts`, `provinces`, `rivers`, `watersheds`, `ditwah_landslides`, `weather_stations`).
- `GET /api/v1/location/search` — Search Sri Lankan districts, DS divisions, GN divisions, and cities (`?q=Kandy`).

### Analytics
- `GET /api/v1/analytics/district` — District-level multi-variable weather, rainfall, soil moisture, and risk summary (DuckDB).
- `GET /api/v1/analytics/divisional-secretariat` — DS-division statistics with resolution provenance.
- `GET /api/v1/analytics/gn-division` — GN-division statistics with explicit coarse-satellite resolution warnings (`coarse_source_downscaled`).
