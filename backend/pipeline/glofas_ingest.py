"""ECMWF Copernicus GloFAS v4 7-Day Ensemble River Discharge Forecast Ingestion for Sri Lanka's 8 Major Rivers.

Snaps each river corridor to its verified 0.05-deg (~5 km) GloFAS mainstem channel cell and compares the
live 7-day ensemble forecast (median, p75, max) against empirical 31-year (1995-2025) GloFAS v4 annual-maximum
return-period flood thresholds (Q2 = 2-yr, Q5 = 5-yr, Q20 = 20-yr).

Runs in ONE lightweight 8-point batch call every 6 hours (~0 MB overhead on Render Free Tier).
"""
from __future__ import annotations

import json
import logging
import random
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from app.config import settings
from app.db_sqlite import SessionLocal
from app.models import Dataset, ProcessingJob

logger = logging.getLogger("lankaweather.pipeline.glofas")

GLOFAS_API_URL = "https://flood-api.open-meteo.com/v1/flood"
SLST = timezone(timedelta(hours=5, minutes=30))

# Exact 0.05-deg GloFAS v4 mainstem cells & empirical 31-year (1995-2025) return periods for Sri Lanka's 8 corridors
GLOFAS_CORRIDOR_STATIONS: dict[str, dict[str, Any]] = {
    "kalu_ganga": {
        "river_name": "Kalu Ganga",
        "outlet_label": "Putupaula / Kalutara Mainstem",
        "lat": 6.625,
        "lon": 79.975,
        "q2_m3s": 603.0,
        "q5_m3s": 863.8,
        "q20_m3s": 1203.7,
        "hist_max_m3s": 1366.7,
    },
    "kelani_ganga": {
        "river_name": "Kelani Ganga",
        "outlet_label": "Hanwella / Colombo Lower Mainstem",
        "lat": 6.925,
        "lon": 79.975,
        "q2_m3s": 497.9,
        "q5_m3s": 654.3,
        "q20_m3s": 966.6,
        "hist_max_m3s": 1376.2,
    },
    "mahaweli_ganga": {
        "river_name": "Mahaweli Ganga",
        "outlet_label": "Manampitiya / Lower Mahaweli Mainstem",
        "lat": 7.975,
        "lon": 81.075,
        "q2_m3s": 723.4,
        "q5_m3s": 2090.6,
        "q20_m3s": 3076.3,
        "hist_max_m3s": 3836.1,
    },
    "nilwala_ganga": {
        "river_name": "Nilwala Ganga",
        "outlet_label": "Thalgahagoda / Matara Lower Mainstem",
        "lat": 5.975,
        "lon": 80.525,
        "q2_m3s": 132.3,
        "q5_m3s": 198.5,
        "q20_m3s": 308.4,
        "hist_max_m3s": 330.1,
    },
    "gin_ganga": {
        "river_name": "Gin Ganga",
        "outlet_label": "Baddegama / Galle Lower Mainstem",
        "lat": 6.125,
        "lon": 80.125,
        "q2_m3s": 141.2,
        "q5_m3s": 204.7,
        "q20_m3s": 292.1,
        "hist_max_m3s": 341.8,
    },
    "maha_oya": {
        "river_name": "Maha Oya",
        "outlet_label": "Badalgama / Negombo Lower Mainstem",
        "lat": 7.275,
        "lon": 79.875,
        "q2_m3s": 316.7,
        "q5_m3s": 396.6,
        "q20_m3s": 864.3,
        "hist_max_m3s": 1366.7,
    },
    "deduru_oya": {
        "river_name": "Deduru Oya",
        "outlet_label": "Chilaw / Puttalam Lower Mainstem",
        "lat": 7.625,
        "lon": 79.825,
        "q2_m3s": 342.6,
        "q5_m3s": 583.3,
        "q20_m3s": 1243.8,
        "hist_max_m3s": 2746.9,
    },
    "malwathu_oya": {
        "river_name": "Malwathu Oya",
        "outlet_label": "Thanthirimale / Aruvi Aru Mainstem",
        "lat": 8.725,
        "lon": 80.125,
        "q2_m3s": 232.9,
        "q5_m3s": 335.2,
        "q20_m3s": 964.2,
        "hist_max_m3s": 1379.4,
    },
}


def _classify_glofas_outlook(peak_q: float, peak_p75: float, q2: float, q5: float, q20: float) -> str:
    if peak_q >= q20:
        return "20-Yr Severe Flood"
    if peak_q >= q5:
        return "5-Yr Major Flood"
    if peak_q >= q2:
        return "2-Yr Flood Watch"
    if peak_q >= 0.75 * q2 or peak_p75 >= q2:
        return "Elevated Flow Watch"
    return "Normal"


def load_glofas_7day_cache() -> dict[str, Any]:
    """Read cached GloFAS 7-day forecast JSON from disk (fast <1ms read for API endpoints)."""
    p = settings.analytics_dir / "glofas_7day_live.json"
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"updated_at_utc": None, "source": "ECMWF Copernicus GloFAS v4", "corridors": {}}


def ingest_glofas_7day_discharge(force: bool = False) -> dict[str, Any]:
    """Fetch 7-day GloFAS v4 ensemble river discharge forecasts for all 8 Sri Lanka Full River Corridors."""
    out_path = settings.analytics_dir / "glofas_7day_live.json"
    if not force and out_path.exists() and (time.time() - out_path.stat().st_mtime) < 3 * 3600:
        existing = load_glofas_7day_cache()
        if existing.get("corridors"):
            return {"status": "skipped_fresh_within_3h", "corridors_count": len(existing["corridors"])}

    now = datetime.now(timezone.utc)
    today_sl = now.astimezone(SLST).date().isoformat()
    db = SessionLocal()
    job = ProcessingJob(
        job_name="ingest_glofas_7day_discharge",
        dataset_slug="ecmwf_glofas_7day_discharge",
        status="running",
        started_at=now,
    )
    db.add(job)
    db.commit()

    try:
        keys = list(GLOFAS_CORRIDOR_STATIONS.keys())
        params = {
            "latitude": ",".join(str(GLOFAS_CORRIDOR_STATIONS[k]["lat"]) for k in keys),
            "longitude": ",".join(str(GLOFAS_CORRIDOR_STATIONS[k]["lon"]) for k in keys),
            "daily": "river_discharge,river_discharge_mean,river_discharge_median,river_discharge_max,river_discharge_p75",
            "past_days": 3,
            "forecast_days": 7,
        }

        payload = None
        last_exc: Exception | None = None
        for attempt in range(1, 4):
            try:
                r = httpx.get(GLOFAS_API_URL, params=params, timeout=25.0)
                if r.status_code == 429:
                    ra = r.headers.get("Retry-After")
                    wait_s = min(20.0, float(ra)) if (ra and ra.isdigit()) else (4.0 * attempt + random.uniform(0.5, 2.0))
                    if attempt < 3:
                        time.sleep(wait_s)
                        continue
                r.raise_for_status()
                payload = r.json()
                break
            except Exception as exc:
                last_exc = exc
                if attempt < 3:
                    time.sleep(3.0 * attempt)

        if payload is None:
            raise RuntimeError(f"GloFAS v4 API unavailable: {last_exc}")

        items = payload if isinstance(payload, list) else [payload]
        corridors_out: dict[str, dict[str, Any]] = {}
        elevated_count = 0

        for k, rec in zip(keys, items):
            spec = GLOFAS_CORRIDOR_STATIONS[k]
            daily = rec.get("daily") or {}
            dates = [str(t) for t in (daily.get("time") or [])]
            q_det = [float(v) if v is not None else 0.0 for v in (daily.get("river_discharge") or [])]
            q_med = [float(v) if v is not None else q_det[i] for i, v in enumerate(daily.get("river_discharge_median") or q_det)]
            q_p75 = [float(v) if v is not None else q_det[i] for i, v in enumerate(daily.get("river_discharge_p75") or q_det)]
            q_max = [float(v) if v is not None else q_det[i] for i, v in enumerate(daily.get("river_discharge_max") or q_det)]

            # Split past vs forecast (>= today SLST)
            today_idx = 0
            for idx_d, d_str in enumerate(dates):
                if d_str >= today_sl:
                    today_idx = idx_d
                    break
            else:
                today_idx = max(0, len(dates) - 7)

            fc_dates = dates[today_idx : today_idx + 7]
            fc_q = q_det[today_idx : today_idx + 7]
            fc_med = q_med[today_idx : today_idx + 7]
            fc_p75 = q_p75[today_idx : today_idx + 7]
            fc_max = q_max[today_idx : today_idx + 7]

            q_today = round(fc_q[0], 1) if fc_q else 0.0
            if fc_q:
                peak_rel_i = max(range(len(fc_q)), key=lambda i: fc_q[i])
                peak_q = round(fc_q[peak_rel_i], 1)
                peak_date = fc_dates[peak_rel_i]
                peak_lead_days = peak_rel_i
            else:
                peak_q, peak_date, peak_lead_days = q_today, today_sl, 0

            peak_p75 = round(max(fc_p75), 1) if fc_p75 else peak_q
            peak_ens_max = round(max(fc_max), 1) if fc_max else peak_q
            q_end = round(fc_q[-1], 1) if fc_q else q_today

            if peak_q >= q_today * 1.18 and peak_lead_days >= 1:
                trend = "Rising"
            elif peak_lead_days == 0 and q_end < q_today * 0.85:
                trend = "Receding"
            elif peak_q >= q_today * 1.08:
                trend = "Peaking"
            else:
                trend = "Steady"

            q2, q5, q20 = float(spec["q2_m3s"]), float(spec["q5_m3s"]), float(spec["q20_m3s"])
            outlook = _classify_glofas_outlook(peak_q, peak_p75, q2, q5, q20)
            if outlook != "Normal":
                elevated_count += 1

            daily_series = [
                {
                    "date": d_s,
                    "q_m3s": round(q_v, 1),
                    "q_median_m3s": round(m_v, 1),
                    "q_p75_m3s": round(p75_v, 1),
                    "q_max_m3s": round(mx_v, 1),
                }
                for d_s, q_v, m_v, p75_v, mx_v in zip(fc_dates, fc_q, fc_med, fc_p75, fc_max)
            ]

            corridors_out[k] = {
                "corridor_key": k,
                "river_name": spec["river_name"],
                "outlet_label": spec["outlet_label"],
                "snapped_lat": spec["lat"],
                "snapped_lon": spec["lon"],
                "discharge_today_m3s": q_today,
                "peak_7d_m3s": peak_q,
                "peak_7d_date": peak_date,
                "peak_lead_days": peak_lead_days,
                "ensemble_p75_peak_m3s": peak_p75,
                "ensemble_max_peak_m3s": peak_ens_max,
                "trend_7d": trend,
                "return_period_outlook": outlook,
                "q2_m3s": q2,
                "q5_m3s": q5,
                "q20_m3s": q20,
                "hist_max_m3s": float(spec["hist_max_m3s"]),
                "pct_of_q2": round((peak_q / q2) * 100.0, 1) if q2 > 0 else 0.0,
                "pct_of_q5": round((peak_q / q5) * 100.0, 1) if q5 > 0 else 0.0,
                "pct_of_q20": round((peak_q / q20) * 100.0, 1) if q20 > 0 else 0.0,
                "daily_series": daily_series,
            }

        bundle = {
            "updated_at_utc": now.isoformat(),
            "source": "ECMWF Copernicus GloFAS v4 (0.05° / ~5 km Ensemble River Discharge)",
            "return_period_baseline": "1995-2025 empirical annual-maximum GloFAS v4 reanalysis (31 years)",
            "corridors_count": len(corridors_out),
            "elevated_corridors_count": elevated_count,
            "corridors": corridors_out,
        }
        settings.analytics_dir.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(bundle, indent=2), encoding="utf-8")

        ds = db.query(Dataset).filter_by(slug="ecmwf_glofas_7day_discharge").first()
        meta = {"corridors_count": len(corridors_out), "elevated_corridors_count": elevated_count}
        if ds is None:
            db.add(
                Dataset(
                    slug="ecmwf_glofas_7day_discharge",
                    name="ECMWF Copernicus GloFAS v4 7-Day Ensemble River Discharge",
                    category="hydrology",
                    provider="ECMWF Copernicus EMS / Open-Meteo Flood API",
                    license="CC BY 4.0 (Copernicus EMS)",
                    native_resolution_m=5000,
                    temporal_resolution="daily (7-day ensemble forecast)",
                    crs="EPSG:4326",
                    last_observed_at=now,
                    last_updated_at=now,
                    freshness_status="fresh",
                    metadata_json=json.dumps(meta),
                )
            )
        else:
            ds.last_observed_at = now
            ds.last_updated_at = now
            ds.freshness_status = "fresh"
            ds.metadata_json = json.dumps(meta)

        job.status = "success"
        job.finished_at = now
        job.records_processed = len(corridors_out)
        job.details_json = json.dumps(meta)
        db.commit()
        logger.info("GloFAS v4 7-day discharge ingested for %d Sri Lanka rivers (%d elevated)", len(corridors_out), elevated_count)
        return {"status": "success", **meta}
    except Exception as exc:
        logger.warning("GloFAS 7-day discharge ingestion skipped/failed: %s", exc)
        db.rollback()
        job.status = "failed"
        job.finished_at = datetime.now(timezone.utc)
        job.error_message = str(exc)
        db.commit()
        return {"status": "failed", "error": str(exc)}
    finally:
        db.close()
