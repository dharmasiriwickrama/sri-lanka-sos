# Embedded Database Design (`DATABASE_DESIGN.md`)

LankaWeather uses **three embedded storage engines** with strict separation of concerns and **zero external database servers**.

---

## 1. SQLite – Application & Metadata Database (`data/lankaweather.db`)

Managed with **SQLAlchemy 2.0 + Alembic** migrations.

### SQLite Pragmas (Applied on Every Connection)
```sql
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;
PRAGMA synchronous = NORMAL;
PRAGMA busy_timeout = 5000;
PRAGMA cache_size = -16000;
```

### Core Tables

| Table | Purpose | Key Columns & Indexes |
|---|---|---|
| `users` | User accounts & authentication | `id`, `email` (UNIQUE), `password_hash` (PBKDF2/bcrypt), `full_name`, `organization`, `role`, `is_active`, `created_at` |
| `subscriptions` | Commercial plan & quota limits | `id`, `user_id` (FK), `tier` (`free`/`pro`/`enterprise`), `rate_limit_per_min`, `daily_quota`, `status`, `valid_until` |
| `api_keys` | Hashed commercial API keys | `id`, `user_id` (FK), `key_prefix` (INDEX), `key_hash` (SHA-256, UNIQUE), `name`, `scopes`, `is_active`, `last_used_at`, `expires_at` |
| `saved_locations` | User bookmarked points/districts | `id`, `user_id` (FK), `name`, `lat`, `lon`, `district`, `ds_division`, `created_at` |
| `user_preferences` | Units, default layers, alert prefs | `user_id` (PK/FK), `temp_unit`, `default_layers_json`, `updated_at` |
| `datasets` | Authoritative dataset registry | `id`, `slug` (UNIQUE), `name`, `category`, `provider`, `license`, `native_resolution_m`, `temporal_resolution`, `crs`, `last_observed_at`, `last_updated_at`, `freshness_status`, `metadata_json` |
| `raster_assets` | COG & raw raster file references | `id`, `dataset_id` (FK), `storage_uri`, `asset_type` (`cog`/`raw`), `crs`, `bbox_json`, `resolution_m`, `observed_at`, `processed_at`, `version`, `checksum_sha256`, `qc_status` |
| `processing_jobs` | Pipeline execution history | `id`, `job_name`, `dataset_slug`, `status` (`running`/`success`/`failed`/`partial`), `started_at`, `finished_at`, `records_processed`, `error_message`, `details_json` |
| `alert_configurations` | User threshold alert rules | `id`, `user_id` (FK), `location_id` (FK), `metric`, `threshold_value`, `comparison_op`, `is_enabled` |
| `api_usage_logs` | Commercial billing & rate audit | `id`, `api_key_id` (FK nullable), `user_id` (FK nullable), `endpoint`, `method`, `status_code`, `latency_ms`, `client_ip`, `created_at` (INDEX) |
| `audit_logs` | Security & admin change trail | `id`, `actor_id`, `action`, `resource_type`, `resource_id`, `details_json`, `created_at` |
| `system_config` | Key-value runtime settings | `key` (PK), `value_json`, `updated_at` |

### Backup Procedure
Hot online backups run via SQLite `VACUUM INTO 'data/backups/lankaweather_YYYYMMDD_HHMMSS.db'`, ensuring transactionally consistent snapshots without blocking concurrent readers.

---

## 2. DuckDB – Analytical & Time-Series Database (`data/analytics/lankaweather.duckdb`)

DuckDB queries partitioned **Parquet** files in `data/analytics/` and `data/forecast/` directly without loading entire national datasets into RAM.

### Analytical Tables / Parquet Datasets
1. `weather_observations` (`data/analytics/weather_observations.parquet`): Hourly/current district & station weather time-series (`location_id`, `district`, `observed_at`, `temperature_c`, `humidity_pct`, `wind_speed_kmh`, `wind_dir_deg`, `pressure_hpa`, `cloud_cover_pct`, `rainfall_mm`, `source`, `native_resolution_m`).
2. `weather_forecasts` (`data/forecast/weather_forecasts.parquet`): Multi-day hourly/daily GFS/Open-Meteo forecast series by district/grid point.
3. `rainfall_accumulations` (`data/analytics/rainfall_accumulations.parquet`): Precomputed 1h, 3h, 6h, 12h, 24h, 48h, 72h, 7d, 14d, 30d rainfall totals with `observed_at`, `processed_at`, and `source`.
4. `soil_moisture_series` (`data/analytics/soil_moisture.parquet`): SMAP SPL4SMGP surface & root-zone volumetric soil moisture time-series (`native_resolution_m = 9000`).
5. `ditwah_landslide_inventory` (`data/analytics/ditwah_landslides_clean.parquet`): QC-validated Cyclone Ditwah inventory (2,914 valid rows) + `ditwah_landslides_quarantine.parquet` (8 QC-flagged rows).
6. `district_environmental_stats` (`data/analytics/district_stats.parquet`): Aggregated district, DS-division, and resolution-annotated GN-division weather, rainfall, soil moisture, NDVI, BSI, terrain, landslide susceptibility, and flood susceptibility summaries.

---

## 3. GeoPackage – Geospatial Vector Store (`data/static/sri_lanka_vectors.gpkg`)

Authoritative vector layers stored in OGC GeoPackage (`EPSG:4326` interchange; projected to `EPSG:5234` / `EPSG:32644` for metric computations):
- `provinces`: 9 Sri Lankan Provinces.
- `districts`: 25 Sri Lankan Districts with centroids, area ($\text{km}^2$), population metadata, and province codes.
- `ds_divisions`: Divisional Secretariat divisions linked to parent districts.
- `gn_divisions`: Grama Niladhari divisions (with area $\text{km}^2$ to enforce resolution-gating checks).
- `rivers`: Major Sri Lankan river networks (Mahaweli, Kelani, Kalu, Walawe, Gin, Nilwala, Deduru Oya, Maha Oya, Yan Oya, Malwathu Oya, etc.).
- `watersheds`: Major river basin polygons for terrain-based flood susceptibility context.
