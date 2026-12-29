"""LankaWeather FastAPI Application Entrypoint."""
from __future__ import annotations

import logging
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.config import settings
from app.db_sqlite import SessionLocal, init_sqlite_db
from app.models import ApiKey, ApiUsageLog, Dataset, ProcessingJob
from app.routers import auth, environmental, extended_hazards, geohazards, geospatial, hazards, hydrology, risk, weather
from app.security import hash_api_key, rate_limiter
from pipeline.geohazards_aq_ingest import ingest_air_quality, ingest_earthquakes_and_tsunami
from pipeline.hazards_satellite import ingest_active_fires_firms, ingest_power_outage_proxy
from pipeline.scheduler import start_scheduler, stop_scheduler
from pipeline.weather_ingest import run_weather_ingestion

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [%(name)s] %(message)s")


def _background_startup_warmup() -> None:
    """Populate live DuckDB tables asynchronously if running on a fresh ephemeral disk (e.g., Render)."""
    try:
        from app.db_duckdb import query_dicts
        from pipeline.extended_hazards_ingest import run_all_extended_hazards
        from pipeline.geohazards_aq_ingest import ingest_cyclone_risk
        from pipeline.hydrology_ingest import run_all_hydrology_ingestion

        needs_weather = not query_dicts("SELECT 1 FROM weather_current LIMIT 1")
        if needs_weather:
            run_weather_ingestion()
        needs_ext = not query_dicts("SELECT 1 FROM lightning_risk_ds_live LIMIT 1")
        if needs_ext:
            run_all_hydrology_ingestion()
            ingest_active_fires_firms()
            ingest_power_outage_proxy()
            ingest_earthquakes_and_tsunami()
            ingest_air_quality()
            ingest_cyclone_risk()
            run_all_extended_hazards()
    except Exception as exc:
        logging.getLogger("lankaweather.startup").warning("Startup warmup skipped/partial: %s", exc)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_sqlite_db()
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
        if path.endswith("/health") or "/auth/" in path:
            response.headers["Cache-Control"] = "no-store"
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
        db = SessionLocal()
        try:
            db.add(
                ApiUsageLog(
                    api_key_id=api_key_id,
                    user_id=user_id,
                    endpoint=request.url.path,
                    method=request.method,
                    status_code=response.status_code,
                    latency_ms=latency_ms,
                    client_ip=client_ip,
                )
            )
            db.commit()
        except Exception:
            db.rollback()
        finally:
            db.close()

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
app.include_router(geospatial.router, prefix=settings.api_prefix)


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
