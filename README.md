# LankaWeather – Sri Lanka Weather & Environmental Intelligence Platform

Commercial-grade nationwide weather, rainfall accumulation, soil moisture, satellite monitoring, and landslide/flood intelligence platform for **Sri Lanka**, built on **embedded databases** (SQLite + DuckDB + OGC GeoPackage) and Cloud-Optimized GeoTIFFs (COGs).

## Architecture & Documentation

- [NOTEBOOK_AUDIT.md](NOTEBOOK_AUDIT.md) — Audit of `landslide_results_final.csv` & status of `earth_slip.ipynb`
- [PROJECT_PLAN.md](PROJECT_PLAN.md) — Objectives, modules, and governance
- [ARCHITECTURE.md](ARCHITECTURE.md) — System architecture, CRS policy, and storage layout
- [DATA_SOURCES.md](DATA_SOURCES.md) — Data providers, resolutions, and licensing
- [DATA_DICTIONARY.md](DATA_DICTIONARY.md) — Scientific variables, units, and risk taxonomy
- [DATABASE_DESIGN.md](DATABASE_DESIGN.md) — SQLite (WAL/Alembic), DuckDB/Parquet, and GeoPackage schemas
- [API_SPECIFICATION.md](API_SPECIFICATION.md) — Versioned `/api/v1` REST & GeoJSON contract
- [DEVELOPMENT_ROADMAP.md](DEVELOPMENT_ROADMAP.md) — Phased delivery & scale-up plan

## Quick Start

### 1. Run the FastAPI Backend (`http://127.0.0.1:8000`)
```powershell
cd backend
python -m uvicorn app.main:app --reload --port 8000
```
- Swagger API docs: `http://127.0.0.1:8000/docs`
- Health & storage status: `http://127.0.0.1:8000/api/v1/health`

### 2. Run the Next.js Frontend (`http://localhost:3000`)
```powershell
cd frontend
npm run dev
```

### 3. Re-run Pipeline & Automated Tests
```powershell
cd backend
python -m pipeline.ingest_ditwah
python -m pipeline.train_landslide_models
python -m pipeline.weather_ingest
python -m pytest -v
```
