"""LankaWeather FastAPI Application Entrypoint."""
from __future__ import annotations

import logging
import queue
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse

from app.config import settings
from app.db_sqlite import SessionLocal, init_sqlite_db
from app.models import ApiKey, ApiUsageLog, Dataset, ProcessingJob
from app.routers import auth, environmental, extended_hazards, geohazards, geospatial, hazards, hydrology, risk, validation, weather
from app.security import hash_api_key, rate_limiter
from pipeline.geohazards_aq_ingest import ingest_air_quality, ingest_earthquakes_and_tsunami
from pipeline.hazards_satellite import ingest_active_fires_firms, ingest_power_outage_proxy
from pipeline.scheduler import start_scheduler, stop_scheduler
from pipeline.weather_ingest import run_weather_ingestion

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [%(name)s] %(message)s")


def _bootstrap_duckdb_from_parquet() -> None:
    """Register all committed Parquet snapshots into DuckDB on startup so fresh ephemeral disks serve data at second 0."""
    try:
        from app.db_duckdb import get_duckdb

        parquet_table_map = [
            ("weather_current", settings.analytics_dir / "weather_current.parquet"),
            ("weather_history_daily", settings.analytics_dir / "weather_history_daily.parquet"),
            ("weather_forecasts", settings.forecast_dir / "weather_forecasts.parquet"),
            ("rainfall_accumulations", settings.analytics_dir / "rainfall_accumulations.parquet"),
            ("ground_rain_gauges_live", settings.analytics_dir / "ground_rain_gauges_live.parquet"),
            ("basin_ground_rainfall_live", settings.analytics_dir / "basin_ground_rainfall_live.parquet"),
            ("soil_moisture", settings.analytics_dir / "soil_moisture.parquet"),
            ("ditwah_landslides_clean", settings.analytics_dir / "ditwah_landslides_clean.parquet"),
            ("sri_lanka_gn_master", settings.analytics_dir / "sri_lanka_gn_master.parquet"),
            ("river_gauges_live", settings.analytics_dir / "river_gauges_live.parquet"),
            ("navy_river_trends_live", settings.analytics_dir / "navy_river_trends_live.parquet"),
            ("navy_reservoirs_live", settings.analytics_dir / "navy_reservoirs_live.parquet"),
            ("navy_flood_incidents_live", settings.analytics_dir / "navy_flood_incidents_live.parquet"),
            ("irrigation_reservoirs_live", settings.analytics_dir / "irrigation_reservoirs_live.parquet"),
            ("mahaweli_reservoirs_live", settings.analytics_dir / "mahaweli_reservoirs_live.parquet"),
            ("active_fires", settings.analytics_dir / "active_fires.parquet"),
            ("power_outage_proxy_live", settings.analytics_dir / "power_outage_proxy.parquet"),
            ("earthquakes_live", settings.analytics_dir / "earthquakes_live.parquet"),
            ("air_quality_live", settings.analytics_dir / "air_quality_live.parquet"),
            ("cyclones_live", settings.analytics_dir / "cyclones_live.parquet"),
            ("lightning_risk_live", settings.analytics_dir / "lightning_risk_live.parquet"),
            ("lightning_risk_ds_live", settings.analytics_dir / "lightning_risk_ds_live.parquet"),
            ("urban_flash_flood_live", settings.analytics_dir / "urban_flash_flood_live.parquet"),
            ("urban_flash_flood_gn_live", settings.analytics_dir / "urban_flash_flood_gn_live.parquet"),
            ("reservoir_spillway_live", settings.analytics_dir / "reservoir_spillway_live.parquet"),
            ("coastal_waves_live", settings.analytics_dir / "coastal_waves_live.parquet"),
            ("coastal_erosion_marine_live", settings.analytics_dir / "coastal_erosion_marine_live.parquet"),
            ("dengue_climate_live", settings.analytics_dir / "dengue_climate_live.parquet"),
            ("space_weather_live", settings.analytics_dir / "space_weather_live.parquet"),
        ]
        with get_duckdb(read_only=False) as conn:
            existing = {r[0] for r in conn.execute("SHOW TABLES").fetchall()}
            for tbl, p in parquet_table_map:
                if tbl not in existing and p.exists():
                    conn.execute(f"CREATE OR REPLACE TABLE {tbl} AS SELECT * FROM read_parquet('{p.as_posix()}')")
    except Exception as exc:
        logging.getLogger("lankaweather.startup").warning("Parquet DuckDB bootstrap warning: %s", exc)


def _background_startup_warmup() -> None:
    """Refresh live feeds asynchronously after startup (isolating each job so one 429 never blocks others)."""
    from pipeline.extended_hazards_ingest import run_all_extended_hazards
    from pipeline.geohazards_aq_ingest import ingest_cyclone_risk
    from pipeline.glofas_ingest import ingest_glofas_7day_discharge
    from pipeline.ground_rainfall_ingest import ingest_unified_ground_rainfall
    from pipeline.hydrology_ingest import run_all_hydrology_ingestion

    for name, fn in [
        ("ground_rainfall", ingest_unified_ground_rainfall),
        ("hydrology", run_all_hydrology_ingestion),
        ("glofas_7day", ingest_glofas_7day_discharge),
        ("fires", ingest_active_fires_firms),
        ("power_outages", ingest_power_outage_proxy),
        ("earthquakes_tsunami", ingest_earthquakes_and_tsunami),
        ("weather", run_weather_ingestion),
        ("air_quality", ingest_air_quality),
        ("cyclone", ingest_cyclone_risk),
        ("extended_hazards", run_all_extended_hazards),
    ]:
        try:
            fn()
        except Exception as exc:
            logging.getLogger("lankaweather.startup").warning("Startup job %s partial/skipped: %s", name, exc)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings.raw_dir.mkdir(parents=True, exist_ok=True)
    settings.analytics_dir.mkdir(parents=True, exist_ok=True)
    settings.forecast_dir.mkdir(parents=True, exist_ok=True)
    init_sqlite_db()
    _bootstrap_duckdb_from_parquet()
    start_scheduler()
    if settings.environment.lower() == "production":
        threading.Thread(target=_background_startup_warmup, daemon=True).start()
    yield
    stop_scheduler()


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description=(
        "Commercial Sri Lanka Weather & Environmental Intelligence Platform powered by embedded databases "
        "(SQLite, DuckDB, GeoPackage), Cloud-Optimized GeoTIFFs (COGs), and spatially validated ML models."
    ),
    lifespan=lifespan,
)

_USAGE_LOG_QUEUE: "queue.Queue[dict[str, Any]]" = queue.Queue(maxsize=2000)
_USAGE_WRITER_STARTED = False
_USAGE_WRITER_LOCK = threading.Lock()


def _usage_log_writer_loop() -> None:
    """Single-writer background thread for ApiUsageLog so concurrent GET bursts never contend on SQLite locks."""
    while True:
        item = _USAGE_LOG_QUEUE.get()
        batch = [item]
        try:
            while len(batch) < 25:
                batch.append(_USAGE_LOG_QUEUE.get_nowait())
        except queue.Empty:
            pass
        db = SessionLocal()
        try:
            for rec in batch:
                db.add(ApiUsageLog(**rec))
            db.commit()
        except Exception:
            db.rollback()
        finally:
            db.close()


def _enqueue_api_usage(rec: dict[str, Any]) -> None:
    global _USAGE_WRITER_STARTED
    if not _USAGE_WRITER_STARTED:
        with _USAGE_WRITER_LOCK:
            if not _USAGE_WRITER_STARTED:
                threading.Thread(target=_usage_log_writer_loop, name="sqlite-usage-log", daemon=True).start()
                _USAGE_WRITER_STARTED = True
    try:
        _USAGE_LOG_QUEUE.put_nowait(rec)
    except queue.Full:
        pass


app.add_middleware(GZipMiddleware, minimum_size=1000)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.effective_cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def api_security_and_usage_middleware(request: Request, call_next):
    start = time.perf_counter()
    client_ip = request.client.host if request.client else "unknown"
    api_key_header = request.headers.get("X-API-Key")
    api_key_id: int | None = None
    user_id: int | None = None

    # In production mode, block unauthenticated browser POST /*/refresh calls so APScheduler owns ingestion
    if (
        request.method == "POST"
        and request.url.path.endswith("/refresh")
        and settings.environment.lower() == "production"
        and not settings.allow_public_refresh_endpoints
        and not api_key_header
    ):
        return JSONResponse(
            status_code=403,
            content={"detail": "Public refresh disabled in production. Data auto-syncs on server schedule."},
        )

    if api_key_header:
        key_hash = hash_api_key(api_key_header.strip())
        db = SessionLocal()
        try:
            key_row = db.query(ApiKey).filter_by(key_hash=key_hash, is_active=True).first()
            if not key_row:
                return JSONResponse(status_code=401, content={"detail": "Invalid or revoked API key"})
            api_key_id = key_row.id
            user_id = key_row.user_id
            key_row.last_used_at = datetime.now(timezone.utc)
            db.commit()
        finally:
            db.close()
        rl_key = f"key:{api_key_id}"
        limit = settings.default_apikey_rate_limit_per_min
    else:
        rl_key = f"ip:{client_ip}"
        limit = settings.default_public_rate_limit_per_min

    allowed, remaining = rate_limiter.check(rl_key, limit)
    if not allowed:
        return JSONResponse(
            status_code=429,
            content={"detail": "Rate limit exceeded. Upgrade tier or retry in 60 seconds."},
            headers={"X-RateLimit-Limit": str(limit), "X-RateLimit-Remaining": "0"},
        )

    response = await call_next(request)
    latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
    response.headers["X-RateLimit-Limit"] = str(limit)
    response.headers["X-RateLimit-Remaining"] = str(remaining)
    response.headers["X-Response-Time-Ms"] = str(latency_ms)

    # Cloudflare CDN & Browser Cache-Control headers for high-concurrency read-only GET endpoints
    if request.method == "GET" and response.status_code == 200 and request.url.path.startswith(settings.api_prefix):
        path = request.url.path
        if path.endswith("/health") or "/auth/" in path or "/validation/field-reports" in path or "/validation/location-risk" in path:
            response.headers["Cache-Control"] = "no-store"
        elif path.endswith("/hazards/extended/aviation"):
            # Near-real-time Colombo FIR aircraft emergencies: 30s edge cache
            response.headers["Cache-Control"] = "public, max-age=20, s-maxage=30, stale-while-revalidate=15"
            response.headers["CDN-Cache-Control"] = "public, max-age=30, stale-while-revalidate=15"
        elif (
            "/map/geojson/" in path
            or "/hydrology/flood-footprints" in path
            or "/landslide/susceptibility" in path
            or "/landslide/inventory" in path
        ):
            # Heavy GeoJSON / static layers: cache 10 min on Cloudflare edge, 2 min in browser
            response.headers["Cache-Control"] = "public, max-age=120, s-maxage=600, stale-while-revalidate=300"
            response.headers["CDN-Cache-Control"] = "public, max-age=600, stale-while-revalidate=300"
        else:
            # Live hazard & weather feeds: cache 3 min on Cloudflare edge, 1 min in browser
            response.headers["Cache-Control"] = "public, max-age=60, s-maxage=180, stale-while-revalidate=120"
            response.headers["CDN-Cache-Control"] = "public, max-age=180, stale-while-revalidate=120"

    if request.url.path.startswith(settings.api_prefix):
        _enqueue_api_usage(
            {
                "api_key_id": api_key_id,
                "user_id": user_id,
                "endpoint": request.url.path,
                "method": request.method,
                "status_code": response.status_code,
                "latency_ms": latency_ms,
                "client_ip": client_ip,
            }
        )

    return response


# Register v1 routers
app.include_router(auth.router, prefix=settings.api_prefix)
app.include_router(weather.router, prefix=settings.api_prefix)
app.include_router(environmental.router, prefix=settings.api_prefix)
app.include_router(risk.router, prefix=settings.api_prefix)
app.include_router(hazards.router, prefix=settings.api_prefix)
app.include_router(extended_hazards.router, prefix=settings.api_prefix)
app.include_router(geohazards.router, prefix=settings.api_prefix)
app.include_router(hydrology.router, prefix=settings.api_prefix)
app.include_router(validation.router, prefix=settings.api_prefix)
app.include_router(geospatial.router, prefix=settings.api_prefix)


@app.get("/", tags=["System"])
def root() -> dict[str, Any]:
    return {
        "service": settings.app_name,
        "status": "ok",
        "health": f"{settings.api_prefix}/health",
        "docs": "/docs",
    }


@app.get(f"{settings.api_prefix}/health", tags=["System"])
def health_check() -> dict[str, Any]:
    db = SessionLocal()
    try:
        datasets = db.query(Dataset).all()
        recent_jobs = db.query(ProcessingJob).order_by(ProcessingJob.started_at.desc()).limit(5).all()
        return {
            "status": "ok",
            "service": settings.app_name,
            "version": settings.app_version,
            "storage": {
                "sqlite_exists": settings.sqlite_path.exists(),
                "duckdb_exists": settings.duckdb_path.exists(),
                "geopackage_exists": settings.gpkg_path.exists(),
                "ml_models_exists": (settings.models_dir / "landslide_models.joblib").exists(),
            },
            "datasets_registered": len(datasets),
            "freshness": {d.slug: d.freshness_status for d in datasets},
            "recent_jobs": [
                {
                    "job_name": j.job_name,
                    "status": j.status,
                    "records_processed": j.records_processed,
                    "started_at": j.started_at.isoformat(),
                }
                for j in recent_jobs
            ],
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
    finally:
        db.close()


@app.post(f"{settings.api_prefix}/pipeline/refresh", tags=["System"])
def trigger_weather_refresh() -> dict[str, Any]:
    """Manually trigger live weather, fires, power outages, earthquakes/tsunami, and air quality refresh."""
    return {
        "weather": run_weather_ingestion(),
        "fires": ingest_active_fires_firms(),
        "power_outages": ingest_power_outage_proxy(),
        "earthquakes_tsunami": ingest_earthquakes_and_tsunami(),
        "air_quality": ingest_air_quality(),
    }
