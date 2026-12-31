"""Lightweight APScheduler background automation for weather refresh and SQLite hot backups."""
from __future__ import annotations

import logging
from apscheduler.schedulers.background import BackgroundScheduler

from app.config import settings
from app.db_sqlite import backup_sqlite_database
from pipeline.extended_hazards_ingest import run_all_extended_hazards
from pipeline.geohazards_aq_ingest import ingest_air_quality, ingest_cyclone_risk, ingest_earthquakes_and_tsunami
from pipeline.glofas_ingest import ingest_glofas_7day_discharge
from pipeline.ground_rainfall_ingest import ingest_unified_ground_rainfall
from pipeline.hazards_satellite import ingest_active_fires_firms, ingest_power_outage_proxy
from pipeline.hydrology_ingest import run_all_hydrology_ingestion
from pipeline.weather_ingest import run_weather_ingestion

logger = logging.getLogger("lankaweather.scheduler")
_scheduler: BackgroundScheduler | None = None


def start_scheduler() -> BackgroundScheduler | None:
    global _scheduler
    if not settings.enable_scheduler:
        return None
    if _scheduler is not None and _scheduler.running:
        return _scheduler

    sched = BackgroundScheduler(timezone="UTC")
    sched.add_job(
        run_weather_ingestion,
        "interval",
        minutes=settings.weather_refresh_minutes,
        id="weather_refresh",
        replace_existing=True,
        max_instances=1,
    )
    sched.add_job(
        ingest_unified_ground_rainfall,
        "interval",
        minutes=10,
        id="unified_ground_rainfall_refresh",
        replace_existing=True,
        max_instances=1,
    )
    sched.add_job(
        ingest_active_fires_firms,
        "interval",
        minutes=10,
        id="nasa_firms_fires_refresh",
        replace_existing=True,
        max_instances=1,
    )
    sched.add_job(
        ingest_power_outage_proxy,
        "interval",
        minutes=30,
        id="viirs_power_outages_refresh",
        replace_existing=True,
        max_instances=1,
    )
    sched.add_job(
        run_all_hydrology_ingestion,
        "interval",
        minutes=30,
        id="hydrology_rivers_reservoirs_refresh",
        replace_existing=True,
        max_instances=1,
    )
    sched.add_job(
        ingest_glofas_7day_discharge,
        "interval",
        hours=6,
        id="glofas_7day_discharge_refresh",
        replace_existing=True,
        max_instances=1,
    )
    sched.add_job(
        ingest_earthquakes_and_tsunami,
        "interval",
        minutes=5,
        id="earthquakes_tsunami_refresh",
        replace_existing=True,
        max_instances=1,
    )
    sched.add_job(
        ingest_air_quality,
        "interval",
        minutes=30,
        id="air_quality_refresh",
        replace_existing=True,
        max_instances=1,
    )
    sched.add_job(
        ingest_cyclone_risk,
        "interval",
        minutes=30,
        id="cyclone_risk_refresh",
        replace_existing=True,
        max_instances=1,
    )
    sched.add_job(
        run_all_extended_hazards,
        "interval",
        minutes=30,
        id="extended_hazards_refresh",
        replace_existing=True,
        max_instances=1,
    )
    sched.add_job(
        backup_sqlite_database,
        "interval",
        hours=settings.backup_interval_hours,
        id="sqlite_hot_backup",
        replace_existing=True,
        max_instances=1,
    )
    sched.start()
    _scheduler = sched
    logger.info(
        "APScheduler started (weather=%dm, fires=30m, power_outages=60m, hydrology=30m, backup=%dh)",
        settings.weather_refresh_minutes,
        settings.backup_interval_hours,
    )
    return sched


def stop_scheduler() -> None:
    global _scheduler
    if _scheduler is not None and _scheduler.running:
        _scheduler.shutdown(wait=False)
        _scheduler = None
