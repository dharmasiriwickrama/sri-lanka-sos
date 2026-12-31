"""Unified Sri Lanka Ground Rainfall, NBRO ARGS, Met Dept ARGs, 3-Hourly Synoptic,
Official Met Dept Warnings, and Real-Time Lightning Strike Ingestion Pipeline.

Fuses 4 independent real ground-station networks into one QC-filtered mesh (~400 gauges):
  1. NBRO Automated Rain Gauges (251 hill-country/landslide stations, ~5-min update, native 24H + 15m Diff + Warning 1/2/3)
  2. Sri Lanka Dept. of Meteorology Automatic Rain Gauges (114 ARGs, ~10-min update, basin-tagged)
  3. Sri Lanka Dept. of Meteorology 3-Hourly Synoptic Stations (24 stations filling Kandy/Badulla/Polonnaruwa/Hambantota)
  4. Existing Live Irrigation Dept, Sri Lanka Navy FloodMS & Mahaweli WMS station rainfall in DuckDB

Also ingests:
  - Real-time Met Dept Lightning Strike Detector (`meteo.gov.lk/api/lightning/public/recent`)
  - Official Met Dept Public Warnings (`meteo.gov.lk/api/warnings/public`)
"""
from __future__ import annotations

import json
import logging
import math
import re
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
import numpy as np
import pandas as pd

from app.config import settings
from app.db_duckdb import get_duckdb, query_dicts
from app.db_sqlite import SessionLocal
from app.geodata import SRI_LANKA_DISTRICTS, nearest_district
from app.models import Dataset, ProcessingJob

logger = logging.getLogger("lankaweather.pipeline.ground_rainfall")

NBRO_MAP_JS_URL = "http://www.rainfall.nbro.gov.lk:8080/mapforweb/JS/map/map_show.js"
METEO_ARG_URL = "https://meteo.gov.lk/api/rain-gauge/public/latest"
METEO_3H_SYNOPTIC_URL = "https://meteo.gov.lk/api/observations/three-hourly/latest"
METEO_LIGHTNING_URL = "https://meteo.gov.lk/api/lightning/public/recent"
METEO_WARNINGS_URL = "https://meteo.gov.lk/api/warnings/public"

SLST = timezone(timedelta(hours=5, minutes=30))

_HTTP_HEADERS = {
    "User-Agent": "SriLankaSOS/2.0 (Public Multi-Hazard Platform; +https://sri-lanka-sos.dharmasiriwickrama.workers.dev)",
    "Accept": "application/json, text/javascript, */*;q=0.8",
}

# Canonical Sri Lanka district spelling normalizer
_DISTRICT_ALIASES: dict[str, str] = {
    "rathnapura": "Ratnapura",
    "ratnapura": "Ratnapura",
    "kaluthara": "Kalutara",
    "kalutara": "Kalutara",
    "anuradapura": "Anuradhapura",
    "anuradhapura": "Anuradhapura",
    "nuwaraeliya": "Nuwara Eliya",
    "nuwara eliya": "Nuwara Eliya",
    "moneragala": "Monaragala",
    "monaragala": "Monaragala",
    "mulativu": "Mullaitivu",
    "mullaitivu": "Mullaitivu",
    "mullativu": "Mullaitivu",
    "kilinochchi": "Kilinochchi",
    "killinochchi": "Kilinochchi",
    "vavuniya": "Vavuniya",
    "batticaloa": "Batticaloa",
    "trincomalee": "Trincomalee",
    "polonnaruwa": "Polonnaruwa",
    "hambantota": "Hambantota",
    "hambanthota": "Hambantota",
    "kurunegala": "Kurunegala",
    "puttalam": "Puttalam",
    "matara": "Matara",
    "galle": "Galle",
    "kandy": "Kandy",
    "matale": "Matale",
    "badulla": "Badulla",
    "kegalle": "Kegalle",
    "colombo": "Colombo",
    "gampaha": "Gampaha",
    "ampara": "Ampara",
    "jaffna": "Jaffna",
    "mannar": "Mannar",
}

# Static coordinate patch for the 8 Met Dept ARG stations that return lat=null, lon=null
_METEO_ARG_COORD_PATCH: dict[str, tuple[float, float]] = {
    "gampaha technical college": (7.0917, 79.9994),
    "piduruthalagala aws": (7.0008, 80.7733),
    "karandana tea factory": (6.7436, 80.2494),
    "horton plains aws": (6.8096, 80.8023),
    "land commissoner's genaral department": (6.8980, 79.9182),
    "land commissioner's general department": (6.8980, 79.9182),
    "dom - aws": (6.9044, 79.8719),
    "district hospital, meegahatenna": (6.4339, 80.1753),
    "eladuwa estate, eladuwa.": (6.5789, 80.0683),
    "eladuwa estate, eladuwa": (6.5789, 80.0683),
}

# Mahaweli reservoir catchment coordinates for WMS daily rainfall assimilation
_MAHAWELI_RESERVOIR_COORDS: dict[str, tuple[float, float, str]] = {
    "kotmale": (7.0617, 80.5975, "Mahaweli Ganga"),
    "victoria": (7.2414, 80.7850, "Mahaweli Ganga"),
    "randenigala": (7.2025, 80.9236, "Mahaweli Ganga"),
    "rantambe": (7.2008, 80.9514, "Mahaweli Ganga"),
    "polgolla": (7.3228, 80.6442, "Mahaweli Ganga"),
    "bowatenna": (7.6656, 80.6650, "Mahaweli Ganga"),
    "moragahakanda": (7.7022, 80.7728, "Mahaweli Ganga"),
    "kalu ganga": (7.6514, 80.8542, "Mahaweli Ganga"),
    "castlereagh": (6.8731, 80.5736, "Kelani Ganga"),
    "maussakele": (6.8350, 80.5567, "Kelani Ganga"),
    "ulhitiya": (7.4600, 81.0642, "Mahaweli Ganga"),
    "maduru oya": (7.6461, 81.2094, "Maduru Oya"),
    "senanayake samudraya": (7.2117, 81.5311, "Gal Oya"),
}

# River basin centroid / polygon-box heuristic for assigning NBRO & Synoptic gauges without an explicit river tag
_BASIN_BBOXES: list[tuple[str, float, float, float, float]] = [
    # (basin_name, south, north, west, east) — ordered specific-to-general
    ("Kelani Ganga", 6.80, 7.16, 79.85, 80.65),
    ("Kalu Ganga", 6.42, 6.85, 79.92, 80.68),
    ("Attanagalu Oya", 7.02, 7.22, 79.85, 80.22),
    ("Bentara Ganga", 6.32, 6.50, 79.98, 80.28),
    ("Gin Ganga", 6.02, 6.42, 80.12, 80.56),
    ("Nilwala Ganga", 5.93, 6.36, 80.42, 80.72),
    ("Walawe Ganga", 6.10, 6.82, 80.68, 81.12),
    ("Kirindi Oya", 6.18, 6.85, 81.05, 81.36),
    ("Maha Oya", 7.16, 7.45, 79.82, 80.52),
    ("Deduru Oya", 7.44, 7.82, 79.78, 80.58),
    ("Mahaweli Ganga", 6.82, 8.55, 80.48, 81.28),
    ("Malwathu Oya", 8.10, 8.95, 79.90, 80.75),
]

_NBRO_MARKER_RE = re.compile(
    r'L\.marker\(\[\s*([-\d.]+)\s*,\s*([-\d.]+)\s*\]\s*,\s*\{\s*icon:\s*(\w+)\s*\}\)\.bindPopup\("([^"]+)"\)'
)


def _normalize_district(raw: str | None, lat: float | None = None, lon: float | None = None) -> str:
    s = re.sub(r"\s+", " ", str(raw or "")).strip()
    if s:
        hit = _DISTRICT_ALIASES.get(s.lower())
        if hit:
            return hit
        # Partial match fallback
        sl = s.lower()
        for k, v in _DISTRICT_ALIASES.items():
            if k in sl:
                return v
    if lat is not None and lon is not None:
        return str(nearest_district(lat, lon)["name"])
    return "Colombo"


def _infer_basin(raw_river: str | None, lat: float | None, lon: float | None) -> str:
    rv = str(raw_river or "").strip()
    if rv and rv.lower() not in ("other", "none", "null", "unknown"):
        return rv
    if lat is None or lon is None:
        return "Other"
    for b_name, south, north, west, east in _BASIN_BBOXES:
        if south <= lat <= north and west <= lon <= east:
            return b_name
    return "Other"


def _to_float(val: Any) -> float | None:
    if val is None:
        return None
    s = str(val).strip().replace("mm", "").strip()
    if not s or s in ("-", "--", "N/A", "null", "None"):
        return None
    try:
        v = float(s)
        return v if math.isfinite(v) else None
    except Exception:
        return None


def _parse_iso_utc(raw: Any, now_utc: datetime) -> tuple[datetime | None, float | None]:
    if not raw:
        return None, None
    try:
        s = str(raw).strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        dt_utc = dt.astimezone(timezone.utc)
        # Clamp mild upstream clock skew (up to +25 min ahead of UTC)
        if dt_utc > now_utc + timedelta(minutes=25):
            return None, None
        if dt_utc > now_utc:
            dt_utc = now_utc
        age_hr = max(0.0, (now_utc - dt_utc).total_seconds() / 3600.0)
        return dt_utc, round(age_hr, 2)
    except Exception:
        return None, None


def _parse_nbro_slst_dt(raw: str | None, now_utc: datetime) -> tuple[datetime | None, float | None]:
    if not raw:
        return None, None
    s = raw.strip()
    for fmt in ("%d-%m-%Y %I:%M:%S %p", "%d-%m-%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            dt_local = datetime.strptime(s, fmt).replace(tzinfo=SLST)
            dt_utc = dt_local.astimezone(timezone.utc)
            if dt_utc > now_utc + timedelta(minutes=25):
                return None, None
            if dt_utc > now_utc:
                dt_utc = now_utc
            age_hr = max(0.0, (now_utc - dt_utc).total_seconds() / 3600.0)
            return dt_utc, round(age_hr, 2)
        except Exception:
            continue
    return None, None


def _hours_since_last_0830_slst(now_utc: datetime) -> tuple[datetime, float]:
    now_slst = now_utc.astimezone(SLST)
    reset_today = now_slst.replace(hour=8, minute=30, second=0, microsecond=0)
    if now_slst < reset_today:
        reset_slst = reset_today - timedelta(days=1)
    else:
        reset_slst = reset_today
    reset_utc = reset_slst.astimezone(timezone.utc)
    hrs = max(0.05, (now_utc - reset_utc).total_seconds() / 3600.0)
    return reset_utc, hrs


def _fetch_nbro_gauges(now_utc: datetime) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fetch & parse all ~251 NBRO Automated Rain Gauges from map_show.js (raw rainfall telemetry only; no NBRO alert tiers)."""
    rows: list[dict[str, Any]] = []
    meta: dict[str, Any] = {"source": "NBRO ARGS", "total": 0, "active": 0, "status": "ok"}
    try:
        resp = httpx.get(NBRO_MAP_JS_URL, headers=_HTTP_HEADERS, timeout=16.0)
        resp.raise_for_status()
        matches = _NBRO_MARKER_RE.findall(resp.text)
        meta["total"] = len(matches)

        for lat_s, lon_s, icon, popup in matches:
            lat = _to_float(lat_s)
            lon = _to_float(lon_s)
            if lat is None or lon is None:
                continue
            # Auto-fix known swapped [lon, lat] bug (e.g. Minna Tamil Vidayalaya M46: [80.629, 6.784])
            if lat > 50.0 and lon < 20.0:
                lat, lon = lon, lat
            if not (5.5 <= lat <= 10.2 and 79.2 <= lon <= 82.2):
                continue

            m_head = re.search(r"<b>(.*?)</b>", popup)
            header = m_head.group(1).strip() if m_head else ""
            # Handle double-hyphen station names like "DO - Kandy - Kandy  (L72)" by splitting on LAST " - "
            m_id = re.search(r"\(([A-Za-z0-9_-]+)\)\s*$", header)
            st_code = m_id.group(1).strip() if m_id else ""
            before_id = header[: m_id.start()].strip() if m_id else header
            if " - " in before_id:
                st_name, raw_dist = before_id.rsplit(" - ", 1)
                st_name, raw_dist = st_name.strip(), raw_dist.strip()
            else:
                st_name, raw_dist = before_id.strip(), ""

            district = _normalize_district(raw_dist, lat, lon)
            basin = _infer_basin(None, lat, lon)

            m_cur = re.search(r"Current\s*:\s*([-\d.]+)", popup, re.I)
            m_diff = re.search(r"Diff\.\s*:\s*([-\d.]+)", popup, re.I)
            m_24h = re.search(r"24H\s*:\s*([-\d.]+)", popup, re.I)
            m_last = re.search(r"Last data\s*:\s*([^<]+)", popup, re.I)

            cur_mm = _to_float(m_cur.group(1)) if m_cur else None
            diff_15m = _to_float(m_diff.group(1)) if m_diff else None
            rain_24h = _to_float(m_24h.group(1)) if m_24h else None
            dt_utc, age_hr = _parse_nbro_slst_dt(m_last.group(1) if m_last else None, now_utc)

            icon_low = icon.lower()
            is_stale_icon = any(k in icon_low for k in ("inactive", "exc", "windy", "disabled"))
            is_active = (not is_stale_icon) and (age_hr is not None and age_hr <= 3.5)
            is_raining_now = ("raining" in icon_low) or ((diff_15m or 0.0) >= 0.2)

            if is_active:
                meta["active"] += 1

            uid = f"nbro:{st_code or st_name.lower().replace(' ', '_')}"
            rows.append(
                {
                    "station_uid": uid,
                    "station_id": st_code or uid,
                    "station_name": st_name or st_code or "NBRO Station",
                    "source": "NBRO ARGS",
                    "district": district,
                    "basin": basin,
                    "lat": round(lat, 5),
                    "lon": round(lon, 5),
                    "rain_15m_mm": round(max(0.0, diff_15m), 2) if diff_15m is not None else None,
                    "rain_1h_mm": None,  # Populated via snapshot buffer or conservative 15m burst floor
                    "rain_3h_mm": None,
                    "rain_since_830_mm": round(max(0.0, cur_mm), 2) if cur_mm is not None else None,
                    "rain_24h_mm": round(max(0.0, rain_24h), 2) if rain_24h is not None else (round(max(0.0, cur_mm), 2) if cur_mm is not None else None),
                    "rain_72h_mm": None,
                    "prev_24h_mm": None,
                    "is_raining_now": bool(is_raining_now and is_active),
                    "is_active": bool(is_active),
                    "observed_at": dt_utc.isoformat() if dt_utc else None,
                    "age_hours": age_hr,
                }
            )
    except Exception as exc:
        logger.warning("NBRO ARGS fetch failed (non-fatal): %s", exc)
        meta["status"] = f"error: {exc}"
    return rows, meta


def _fetch_meteo_arg_gauges(now_utc: datetime) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fetch & QC all ~114 Sri Lanka Dept. of Meteorology Automatic Rain Gauges."""
    rows: list[dict[str, Any]] = []
    meta: dict[str, Any] = {"source": "Met Dept ARG", "total": 0, "active": 0, "patched_coords": 0, "status": "ok"}
    reset_utc, hrs_since_reset = _hours_since_last_0830_slst(now_utc)
    # Smooth carry-over fraction of prior 24h cycle so rolling 24h doesn't drop to 0 mm at 08:31 SLST on cold start
    carry_frac = max(0.0, min(0.95, (24.0 - hrs_since_reset) / 24.0))

    try:
        resp = httpx.get(METEO_ARG_URL, headers=_HTTP_HEADERS, timeout=15.0)
        resp.raise_for_status()
        payload = resp.json()
        stations = payload.get("stations") or []
        meta["total"] = len(stations)

        for st in stations:
            st_id = str(st.get("id") or "").strip()
            loc = str(st.get("location") or st_id).strip()
            lat = _to_float(st.get("lat"))
            lon = _to_float(st.get("lon"))
            if lat is None or lon is None:
                patch = _METEO_ARG_COORD_PATCH.get(loc.lower())
                if patch:
                    lat, lon = patch
                    meta["patched_coords"] += 1
            if lat is None or lon is None or not (5.5 <= lat <= 10.2 and 79.2 <= lon <= 82.2):
                continue

            district = _normalize_district(st.get("district"), lat, lon)
            basin = _infer_basin(st.get("river"), lat, lon)
            cur_mm = _to_float(st.get("currentMm"))
            prev_24h = _to_float(st.get("mm24h"))
            dt_utc, age_hr = _parse_iso_utc(st.get("lastRecAt"), now_utc)

            # Active if reported after last 08:30 SLST reset and within 12 hours
            is_active = (dt_utc is not None) and (dt_utc >= reset_utc) and (age_hr is not None and age_hr <= 12.0)
            if is_active:
                meta["active"] += 1

            est_24h = None
            if cur_mm is not None:
                est_24h = round(max(0.0, cur_mm) + max(0.0, prev_24h or 0.0) * carry_frac, 2)
            elif prev_24h is not None:
                est_24h = round(max(0.0, prev_24h) * carry_frac, 2)

            uid_slug = re.sub(r"\s+", "_", st_id or loc.lower())
            uid = f"meteo_arg:{uid_slug}"
            rows.append(
                {
                    "station_uid": uid,
                    "station_id": st_id or uid,
                    "station_name": loc,
                    "source": "Met Dept ARG",
                    "district": district,
                    "basin": basin,
                    "lat": round(lat, 5),
                    "lon": round(lon, 5),
                    "rain_15m_mm": None,
                    "rain_1h_mm": None,
                    "rain_3h_mm": None,
                    "rain_since_830_mm": round(max(0.0, cur_mm), 2) if cur_mm is not None else None,
                    "rain_24h_mm": est_24h,
                    "rain_72h_mm": None,
                    "prev_24h_mm": round(max(0.0, prev_24h), 2) if prev_24h is not None else None,
                    "is_raining_now": bool(is_active and (cur_mm or 0.0) > 0 and (age_hr or 99.0) <= 1.0),
                    "is_active": bool(is_active),
                    "observed_at": dt_utc.isoformat() if dt_utc else None,
                    "age_hours": age_hr,
                }
            )
    except Exception as exc:
        logger.warning("Met Dept ARG fetch failed (non-fatal): %s", exc)
        meta["status"] = f"error: {exc}"
    return rows, meta


def _fetch_meteo_3h_synoptic(now_utc: datetime) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fetch 24 official Met Dept 3-hourly synoptic weather stations (fills Kandy/Badulla/Polonnaruwa/Hambantota)."""
    rows: list[dict[str, Any]] = []
    meta: dict[str, Any] = {"source": "Met Dept 3h Synoptic", "total": 0, "active": 0, "status": "ok"}
    try:
        resp = httpx.get(METEO_3H_SYNOPTIC_URL, headers=_HTTP_HEADERS, timeout=15.0)
        resp.raise_for_status()
        stations = resp.json()
        if not isinstance(stations, list):
            stations = []
        meta["total"] = len(stations)

        for st in stations:
            lat = _to_float(st.get("lat"))
            lon = _to_float(st.get("lon"))
            if lat is None or lon is None or not (5.5 <= lat <= 10.2 and 79.2 <= lon <= 82.2):
                continue
            st_id = str(st.get("stationId") or "").strip()
            name = str(st.get("stationName") or st_id).strip()
            district = _normalize_district(st.get("district"), lat, lon)
            basin = _infer_basin(None, lat, lon)
            r_3h = _to_float(st.get("rainfall"))
            r_830 = _to_float(st.get("totalRfSince830"))
            dt_utc, age_hr = _parse_iso_utc(st.get("reportTime"), now_utc)
            is_active = (age_hr is not None) and (age_hr <= 9.0)
            if is_active:
                meta["active"] += 1

            uid = f"meteo_syn:{st_id or name.lower()}"
            rows.append(
                {
                    "station_uid": uid,
                    "station_id": st_id or uid,
                    "station_name": f"{name} (Synoptic)",
                    "source": "Met Dept 3h Synoptic",
                    "district": district,
                    "basin": basin,
                    "lat": round(lat, 5),
                    "lon": round(lon, 5),
                    "rain_15m_mm": None,
                    "rain_1h_mm": round(max(0.0, r_3h) / 3.0, 2) if r_3h is not None else None,
                    "rain_3h_mm": round(max(0.0, r_3h), 2) if r_3h is not None else None,
                    "rain_since_830_mm": round(max(0.0, r_830), 2) if r_830 is not None else None,
                    "rain_24h_mm": round(max(r_830 or 0.0, r_3h or 0.0), 2) if (r_830 is not None or r_3h is not None) else None,
                    "rain_72h_mm": None,
                    "prev_24h_mm": None,
                    "is_raining_now": bool(is_active and ((r_3h or 0.0) >= 0.5 or "rain" in str(st.get("weatherType") or "").lower())),
                    "is_active": bool(is_active),
                    "observed_at": dt_utc.isoformat() if dt_utc else None,
                    "age_hours": age_hr,
                }
            )
    except Exception as exc:
        logger.warning("Met Dept 3h synoptic fetch failed (non-fatal): %s", exc)
        meta["status"] = f"error: {exc}"
    return rows, meta


def _collect_existing_hydro_rain_gauges(now_utc: datetime) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Incorporate already-ingested Irrigation Dept, Navy FloodMS & Mahaweli WMS station rainfall from DuckDB."""
    rows: list[dict[str, Any]] = []
    meta: dict[str, Any] = {"source": "Irrigation/Navy/Mahaweli", "total": 0, "active": 0, "status": "ok"}
    seen_names: set[str] = set()
    try:
        for g in query_dicts("SELECT gauge, basin, district, lat, lon, station_rain_mm, observed_at FROM river_gauges_live"):
            rain_v = _to_float(g.get("station_rain_mm"))
            lat, lon = _to_float(g.get("lat")), _to_float(g.get("lon"))
            if rain_v is None or lat is None or lon is None:
                continue
            name = str(g.get("gauge") or "").strip()
            k = name.lower()
            if k in seen_names:
                continue
            seen_names.add(k)
            dt_utc, age_hr = _parse_iso_utc(g.get("observed_at"), now_utc)
            is_active = age_hr is None or age_hr <= 24.0
            if is_active:
                meta["active"] += 1
            irrig_slug = re.sub(r"\s+", "_", k)
            rows.append(
                {
                    "station_uid": f"irrig:{irrig_slug}",
                    "station_id": name,
                    "station_name": f"{name} (River Gauge)",
                    "source": "Irrigation Dept / Navy FloodMS",
                    "district": _normalize_district(g.get("district"), lat, lon),
                    "basin": _infer_basin(g.get("basin"), lat, lon),
                    "lat": round(lat, 5),
                    "lon": round(lon, 5),
                    "rain_15m_mm": None,
                    "rain_1h_mm": None,
                    "rain_3h_mm": None,
                    "rain_since_830_mm": round(max(0.0, rain_v), 2),
                    "rain_24h_mm": round(max(0.0, rain_v), 2),
                    "rain_72h_mm": None,
                    "prev_24h_mm": None,
                    "is_raining_now": bool(is_active and rain_v >= 2.0),
                    "is_active": bool(is_active),
                    "observed_at": dt_utc.isoformat() if dt_utc else now_utc.isoformat(),
                    "age_hours": age_hr if age_hr is not None else 1.0,
                }
            )
    except Exception:
        pass

    try:
        for m in query_dicts("SELECT reservoir, catchment_district, rainfall_24h_mm, fetched_at FROM mahaweli_reservoirs_live"):
            rain_v = _to_float(m.get("rainfall_24h_mm"))
            rname = str(m.get("reservoir") or "").strip()
            coord = _MAHAWELI_RESERVOIR_COORDS.get(rname.lower())
            if rain_v is None or not coord:
                continue
            lat, lon, basin = coord
            meta["active"] += 1
            mah_slug = re.sub(r"\s+", "_", rname.lower())
            rows.append(
                {
                    "station_uid": f"mahaweli:{mah_slug}",
                    "station_id": rname,
                    "station_name": f"{rname} Dam (Mahaweli WMS)",
                    "source": "Mahaweli WMS",
                    "district": _normalize_district(m.get("catchment_district"), lat, lon),
                    "basin": basin,
                    "lat": round(lat, 5),
                    "lon": round(lon, 5),
                    "rain_15m_mm": None,
                    "rain_1h_mm": None,
                    "rain_3h_mm": None,
                    "rain_since_830_mm": round(max(0.0, rain_v), 2),
                    "rain_24h_mm": round(max(0.0, rain_v), 2),
                    "rain_72h_mm": None,
                    "prev_24h_mm": None,
                    "is_raining_now": bool(rain_v >= 5.0),
                    "is_active": True,
                    "observed_at": str(m.get("fetched_at") or now_utc.isoformat()),
                    "age_hours": 1.0,
                }
            )
    except Exception:
        pass

    meta["total"] = len(rows)
    return rows, meta


def _apply_rolling_snapshot_deltas(rows: list[dict[str, Any]], now_utc: datetime) -> list[dict[str, Any]]:
    """Maintain a compact 74-hour Parquet rolling snapshot buffer so cumulative-since-08:30 gauges
    yield exact reset-safe 1h, 3h, 24h, and 72h observed rainfall intensities & totals."""
    snap_path = settings.analytics_dir / "ground_rain_snapshots.parquet"
    now_ts = int(now_utc.timestamp())
    cutoff_ts = now_ts - 74 * 3600

    new_snaps: list[dict[str, Any]] = []
    for r in rows:
        if not r["is_active"]:
            continue
        if r["rain_since_830_mm"] is None and r["rain_24h_mm"] is None:
            continue
        new_snaps.append(
            {
                "station_uid": r["station_uid"],
                "ts": now_ts,
                "c830": float(r["rain_since_830_mm"]) if r["rain_since_830_mm"] is not None else -1.0,
                "r24": float(r["rain_24h_mm"]) if r["rain_24h_mm"] is not None else -1.0,
            }
        )

    df_prev = pd.DataFrame(columns=["station_uid", "ts", "c830", "r24"])
    if snap_path.exists():
        try:
            df_prev = pd.read_parquet(snap_path)
            df_prev = df_prev[df_prev["ts"] >= cutoff_ts]
        except Exception:
            df_prev = pd.DataFrame(columns=["station_uid", "ts", "c830", "r24"])

    df_new = pd.DataFrame(new_snaps) if new_snaps else pd.DataFrame(columns=["station_uid", "ts", "c830", "r24"])
    # Deduplicate same station within 4 minutes
    if not df_prev.empty and not df_new.empty:
        last_ts_by_uid = df_prev.groupby("station_uid")["ts"].max().to_dict()
        df_new = df_new[df_new.apply(lambda x: (x["ts"] - last_ts_by_uid.get(x["station_uid"], 0)) >= 240, axis=1)]

    df_all = pd.concat([df_prev, df_new], ignore_index=True)
    if not df_all.empty:
        df_all = df_all.sort_values(["station_uid", "ts"]).reset_index(drop=True)
        try:
            settings.analytics_dir.mkdir(parents=True, exist_ok=True)
            df_all.to_parquet(snap_path, index=False)
        except Exception as exc:
            logger.warning("Could not write ground_rain_snapshots.parquet: %s", exc)

    # Compute exact reset-safe step deltas per station across 1h / 3h / 24h / 72h windows
    stats_by_uid: dict[str, dict[str, float | None]] = {}
    if not df_all.empty:
        for uid, grp in df_all.groupby("station_uid", sort=False):
            ts_arr = grp["ts"].to_numpy(dtype=np.int64)
            c_arr = grp["c830"].to_numpy(dtype=float)
            valid = c_arr >= 0.0
            ts_v, c_v = ts_arr[valid], c_arr[valid]
            if len(ts_v) < 2:
                continue
            span_hr = (ts_v[-1] - ts_v[0]) / 3600.0
            # Sequential reset-safe step increments:
            # if c[i] >= c[i-1]: inc = c[i] - c[i-1]; else (08:30 SLST reset): inc = c[i]
            diffs = np.zeros(len(c_v), dtype=float)
            for k in range(1, len(c_v)):
                dt_hr = max(0.05, (ts_v[k] - ts_v[k - 1]) / 3600.0)
                inc = (c_v[k] - c_v[k - 1]) if c_v[k] >= c_v[k - 1] else c_v[k]
                # Reject impossible telemetry spikes (> 140 mm/hr)
                inc = max(0.0, min(inc, 140.0 * dt_hr))
                diffs[k] = inc

            t_end = ts_v[-1]
            r1 = float(diffs[ts_v > (t_end - 3900)].sum()) if span_hr >= 0.25 else None
            r3 = float(diffs[ts_v > (t_end - 11100)].sum()) if span_hr >= 0.75 else None
            r24 = float(diffs[ts_v > (t_end - 86700)].sum()) if span_hr >= 18.0 else None
            r72 = float(diffs[ts_v > (t_end - 259500)].sum()) if span_hr >= 40.0 else None
            stats_by_uid[str(uid)] = {"r1": r1, "r3": r3, "r24": r24, "r72": r72}

    for r in rows:
        st = stats_by_uid.get(r["station_uid"])
        if st:
            if st["r1"] is not None:
                r["rain_1h_mm"] = round(max(r["rain_1h_mm"] or 0.0, st["r1"]), 2)
            if st["r3"] is not None:
                r["rain_3h_mm"] = round(max(r["rain_3h_mm"] or 0.0, st["r3"]), 2)
            if st["r24"] is not None and r["source"] != "NBRO ARGS":
                # Keep NBRO's native 24H, upgrade Met Dept ARGs once >=18h of snapshots exist
                r["rain_24h_mm"] = round(max(r["rain_since_830_mm"] or 0.0, st["r24"]), 2)
            if st["r72"] is not None:
                r["rain_72h_mm"] = round(max(r["rain_24h_mm"] or 0.0, st["r72"]), 2)

        # Cold-start 1h burst floor for NBRO gauges with live 15-min Diff > 0:
        # NEVER extrapolate phantom rain (old 2.5x multiplier fabricated 35mm/h when 24h total was only 23.6mm!).
        # Use actual observed 15-min rainfall (capped strictly to <= observed 24h rainfall).
        if r["rain_15m_mm"] is not None and r["rain_15m_mm"] > 0:
            obs_15m = float(r["rain_15m_mm"])
            r["rain_1h_mm"] = round(max(r["rain_1h_mm"] or 0.0, obs_15m), 2)
            r["rain_3h_mm"] = round(max(r["rain_3h_mm"] or 0.0, r["rain_1h_mm"]), 2)

        # Physical consistency invariants: rain_1h <= rain_3h <= rain_24h (prevents sensor/snapshot impossibility)
        if r["rain_24h_mm"] is not None:
            r24_cap = max(0.0, float(r["rain_24h_mm"]))
            if r["rain_1h_mm"] is not None and float(r["rain_1h_mm"]) > r24_cap:
                r["rain_1h_mm"] = round(r24_cap, 2)
            if r["rain_3h_mm"] is not None and float(r["rain_3h_mm"]) > r24_cap:
                r["rain_3h_mm"] = round(r24_cap, 2)
            # Active gauge with virtually zero 24h rain (<= 0.5mm) is confirmed dry in the last 1h/3h too;
            # filling 0.0 lets dry gauges properly bound local IDW around isolated foothill showers.
            if r["is_active"] and r24_cap <= 0.5:
                if r["rain_1h_mm"] is None:
                    r["rain_1h_mm"] = 0.0
                if r["rain_3h_mm"] is None:
                    r["rain_3h_mm"] = 0.0
        if r["rain_1h_mm"] is not None and r["rain_3h_mm"] is not None and float(r["rain_1h_mm"]) > float(r["rain_3h_mm"]):
            r["rain_3h_mm"] = r["rain_1h_mm"]

        # Cold-start 72h floor from current + previous 24h cycle (for Met Dept ARGs)
        if r["rain_72h_mm"] is None and r["rain_24h_mm"] is not None:
            if r["prev_24h_mm"] is not None:
                r["rain_72h_mm"] = round((r["rain_since_830_mm"] or 0.0) + r["prev_24h_mm"], 2)
            else:
                r["rain_72h_mm"] = r["rain_24h_mm"]

    return rows


def _apply_spatial_buddy_check(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """Spatial Buddy-Check QC across the ~400-gauge Sri Lanka rainfall mesh.

    Detects single-station tipping-bucket clogs/dumps or telemetry spikes where one gauge reports
    >=30 mm/1h (or >=85 mm/24h) while >=2 active neighboring gauges within ~18 km all read dry
    (<=1.0 mm/1h and <=3.0 mm/24h). Dampens isolated unconfirmed spikes so they cannot trigger false alarms.
    """
    for r in rows:
        r["qc_flag"] = "verified"
        r["raw_rain_1h_mm"] = r.get("rain_1h_mm")
        r["raw_rain_24h_mm"] = r.get("rain_24h_mm")

    active_idxs = [
        i
        for i, r in enumerate(rows)
        if r.get("is_active") and r.get("lat") is not None and r.get("lon") is not None
    ]
    if len(active_idxs) < 4:
        return rows, 0

    try:
        from scipy.spatial import cKDTree

        pts = np.asarray([[float(rows[i]["lat"]), float(rows[i]["lon"])] for i in active_idxs], dtype=float)
        tree = cKDTree(pts)
        k_q = min(5, len(active_idxs))
        outliers_count = 0

        for pos, idx in enumerate(active_idxs):
            r = rows[idx]
            r1 = float(r["rain_1h_mm"]) if r.get("rain_1h_mm") is not None else 0.0
            r24 = float(r["rain_24h_mm"]) if r.get("rain_24h_mm") is not None else 0.0
            if r1 < 30.0 and r24 < 85.0:
                continue

            dists, n_pos = tree.query(pts[pos], k=k_q)
            if k_q == 1:
                continue
            dry_neighbors = 0
            checked_neighbors = 0
            for d_deg, np_i in zip(dists[1:], n_pos[1:]):
                if float(d_deg) > 0.165:  # ~18 km buddy radius
                    continue
                nb = rows[active_idxs[int(np_i)]]
                if float(d_deg) < 0.004:
                    continue
                checked_neighbors += 1
                nb_r1 = float(nb["rain_1h_mm"]) if nb.get("rain_1h_mm") is not None else 0.0
                nb_r24 = float(nb["rain_24h_mm"]) if nb.get("rain_24h_mm") is not None else 0.0
                if nb_r1 <= 1.0 and nb_r24 <= 3.0:
                    dry_neighbors += 1

            if checked_neighbors >= 2 and dry_neighbors == checked_neighbors:
                r["qc_flag"] = "isolated_outlier"
                if r.get("rain_1h_mm") is not None and r1 > 15.0:
                    r["rain_1h_mm"] = 15.0
                if r.get("rain_3h_mm") is not None and float(r["rain_3h_mm"]) > 20.0:
                    r["rain_3h_mm"] = 20.0
                if r.get("rain_24h_mm") is not None and r24 > 30.0:
                    r["rain_24h_mm"] = 30.0
                outliers_count += 1
                logger.warning(
                    "Rain spatial buddy-check dampened isolated outlier %s (%s): raw 1h=%.1fmm, 24h=%.1fmm (%d/%d neighbors dry within 18km)",
                    r.get("station_name"),
                    r.get("district"),
                    r1,
                    r24,
                    dry_neighbors,
                    checked_neighbors,
                )
        return rows, outliers_count
    except Exception as exc:
        logger.warning("Rain spatial buddy-check skipped: %s", exc)
        return rows, 0


def fetch_meteo_live_lightning_and_warnings(now_utc: datetime) -> dict[str, Any]:
    """Fetch real-time Sri Lanka Met Dept lightning strike detections + official public warnings."""
    lightning_out: dict[str, Any] = {
        "fetched_at": now_utc.isoformat(),
        "source": "Sri Lanka Dept. of Meteorology Lightning Network (meteo.gov.lk)",
        "window_min": 60,
        "count_60m": 0,
        "land_strikes_60m": 0,
        "cg_strikes_60m": 0,
        "land_cg_strikes_60m": 0,
        "count_6h": 0,
        "latest_strike_utc": None,
        "latest_strike_slst": None,
        "strikes": [],
        "status": "ok",
    }
    warnings_out: list[dict[str, Any]] = []

    try:
        r60 = httpx.get(f"{METEO_LIGHTNING_URL}?window=60", headers=_HTTP_HEADERS, timeout=12.0)
        r60.raise_for_status()
        d60 = r60.json()
        raw_strikes = d60.get("strikes") or []
        parsed_strikes: list[dict[str, Any]] = []
        for s in raw_strikes:
            if not isinstance(s, list) or len(s) < 5:
                continue
            t_ms = int(s[0])
            lat = float(s[1])
            lon = float(s[2])
            intens = float(s[3])
            stype = str(s[4] or "IC").upper()
            place = str(s[5] or "").strip() if len(s) > 5 else ""
            dt_s = datetime.fromtimestamp(t_ms / 1000.0, tz=timezone.utc)
            age_min = max(0.0, round((now_utc - dt_s).total_seconds() / 60.0, 1))
            in_sl_land = (5.82 <= lat <= 9.95) and (79.48 <= lon <= 82.02)
            near_dist = str(nearest_district(lat, lon)["name"]) if in_sl_land else "Offshore"
            parsed_strikes.append(
                {
                    "timestamp_utc": dt_s.isoformat(),
                    "timestamp_slst": dt_s.astimezone(SLST).strftime("%I:%M %p SLST").lstrip("0"),
                    "age_min": age_min,
                    "lat": round(lat, 4),
                    "lon": round(lon, 4),
                    "intensity_ka": round(intens, 1),
                    "strike_type": stype,
                    "place": place or near_dist,
                    "district": near_dist,
                    "over_sri_lanka": in_sl_land,
                }
            )
        parsed_strikes.sort(key=lambda x: x["age_min"])
        lightning_out["count_60m"] = len(parsed_strikes)
        lightning_out["land_strikes_60m"] = sum(1 for x in parsed_strikes if x["over_sri_lanka"])
        lightning_out["cg_strikes_60m"] = sum(1 for x in parsed_strikes if x["strike_type"] == "CG")
        lightning_out["land_cg_strikes_60m"] = sum(1 for x in parsed_strikes if x["over_sri_lanka"] and x["strike_type"] == "CG")
        if parsed_strikes:
            lightning_out["latest_strike_utc"] = parsed_strikes[0]["timestamp_utc"]
            lightning_out["latest_strike_slst"] = parsed_strikes[0]["timestamp_slst"]
        # Keep up to 250 most recent strikes for fast frontend rendering
        lightning_out["strikes"] = parsed_strikes[:250]
    except Exception as exc:
        logger.warning("Met Dept live lightning fetch failed (non-fatal): %s", exc)
        lightning_out["status"] = f"error: {exc}"

    try:
        r360 = httpx.get(f"{METEO_LIGHTNING_URL}?window=360", headers=_HTTP_HEADERS, timeout=10.0)
        if r360.status_code == 200:
            lightning_out["count_6h"] = int(r360.json().get("count") or 0)
    except Exception:
        pass

    try:
        rw = httpx.get(METEO_WARNINGS_URL, headers=_HTTP_HEADERS, timeout=10.0)
        if rw.status_code == 200:
            raw_w = rw.json()
            if isinstance(raw_w, list):
                warnings_out = raw_w
            elif isinstance(raw_w, dict) and isinstance(raw_w.get("warnings"), list):
                warnings_out = raw_w["warnings"]
    except Exception as exc:
        logger.warning("Met Dept public warnings fetch failed (non-fatal): %s", exc)

    settings.analytics_dir.mkdir(parents=True, exist_ok=True)
    try:
        (settings.analytics_dir / "meteo_lightning_strikes_live.json").write_text(
            json.dumps(lightning_out), encoding="utf-8"
        )
        (settings.analytics_dir / "meteo_public_warnings_live.json").write_text(
            json.dumps({"fetched_at": now_utc.isoformat(), "count": len(warnings_out), "warnings": warnings_out}),
            encoding="utf-8",
        )
    except Exception:
        pass

    return {"lightning": lightning_out, "warnings_count": len(warnings_out), "warnings": warnings_out}


def ingest_unified_ground_rainfall() -> dict[str, Any]:
    """Ingest and fuse all Sri Lanka ground rain gauge networks + Met Dept live lightning & warnings."""
    now = datetime.now(timezone.utc)
    db = SessionLocal()
    job = ProcessingJob(
        job_name="ingest_unified_ground_rainfall",
        dataset_slug="unified_ground_rainfall_sri_lanka",
        status="running",
        started_at=now,
    )
    db.add(job)
    db.commit()

    try:
        nbro_rows, nbro_meta = _fetch_nbro_gauges(now)
        arg_rows, arg_meta = _fetch_meteo_arg_gauges(now)
        syn_rows, syn_meta = _fetch_meteo_3h_synoptic(now)
        hydro_rows, hydro_meta = _collect_existing_hydro_rain_gauges(now)
        lt_warn = fetch_meteo_live_lightning_and_warnings(now)

        all_rows = nbro_rows + arg_rows + syn_rows + hydro_rows
        all_rows = _apply_rolling_snapshot_deltas(all_rows, now)
        all_rows, qc_outliers_dampened = _apply_spatial_buddy_check(all_rows)

        for r in all_rows:
            r["updated_at"] = now.isoformat()

        all_rows.sort(
            key=lambda x: (
                1 if x.get("is_active") else 0,
                float(x.get("rain_24h_mm") or 0.0),
                float(x.get("rain_1h_mm") or 0.0),
            ),
            reverse=True,
        )

        settings.analytics_dir.mkdir(parents=True, exist_ok=True)
        p_gauges = settings.analytics_dir / "ground_rain_gauges_live.parquet"
        df_g = pd.DataFrame(all_rows)
        if not df_g.empty:
            df_g.to_parquet(p_gauges, index=False)
            with get_duckdb(read_only=False) as conn:
                conn.execute(
                    f"CREATE OR REPLACE TABLE ground_rain_gauges_live AS SELECT * FROM read_parquet('{p_gauges.as_posix()}')"
                )

        # Build per-river-basin live observed upper/catchment rainfall summary for River Flood coupling
        basin_rows: list[dict[str, Any]] = []
        active_df = df_g[df_g["is_active"] == True] if not df_g.empty else pd.DataFrame()  # noqa: E712
        if not active_df.empty:
            for b_name, grp in active_df.groupby("basin"):
                r24_vals = pd.to_numeric(grp["rain_24h_mm"], errors="coerce").dropna().to_numpy(dtype=float)
                r1_vals = pd.to_numeric(grp["rain_1h_mm"], errors="coerce").dropna().to_numpy(dtype=float)
                r3_vals = pd.to_numeric(grp["rain_3h_mm"], errors="coerce").dropna().to_numpy(dtype=float)
                top_row = grp.sort_values(by=["rain_24h_mm", "rain_1h_mm"], ascending=[False, False]).iloc[0]
                basin_rows.append(
                    {
                        "basin": str(b_name),
                        "active_gauges": int(len(grp)),
                        "raining_gauges": int(grp["is_raining_now"].sum()),
                        "mean_rain_24h_mm": round(float(np.mean(r24_vals)), 1) if len(r24_vals) else 0.0,
                        "p90_rain_24h_mm": round(float(np.percentile(r24_vals, 90)), 1) if len(r24_vals) else 0.0,
                        "max_rain_24h_mm": round(float(np.max(r24_vals)), 1) if len(r24_vals) else 0.0,
                        "max_rain_1h_mm": round(float(np.max(r1_vals)), 1) if len(r1_vals) else 0.0,
                        "max_rain_3h_mm": round(float(np.max(r3_vals)), 1) if len(r3_vals) else 0.0,
                        "wettest_station": str(top_row["station_name"]),
                        "wettest_district": str(top_row["district"]),
                        "updated_at": now.isoformat(),
                    }
                )
            basin_rows.sort(key=lambda x: (x["p90_rain_24h_mm"], x["max_rain_24h_mm"]), reverse=True)

        p_basin = settings.analytics_dir / "basin_ground_rainfall_live.parquet"
        if basin_rows:
            pd.DataFrame(basin_rows).to_parquet(p_basin, index=False)
            with get_duckdb(read_only=False) as conn:
                conn.execute(
                    f"CREATE OR REPLACE TABLE basin_ground_rainfall_live AS SELECT * FROM read_parquet('{p_basin.as_posix()}')"
                )

        summary = {
            "updated_at": now.isoformat(),
            "total_gauges": len(all_rows),
            "active_gauges": int(len(active_df)),
            "raining_now_gauges": int(active_df["is_raining_now"].sum()) if not active_df.empty else 0,
            "districts_covered": int(active_df["district"].nunique()) if not active_df.empty else 0,
            "qc_outliers_dampened": int(qc_outliers_dampened),
            "sources": [nbro_meta, arg_meta, syn_meta, hydro_meta],
            "meteo_lightning_60m": lt_warn["lightning"]["count_60m"],
            "meteo_lightning_land_60m": lt_warn["lightning"]["land_strikes_60m"],
            "meteo_public_warnings_count": lt_warn["warnings_count"],
        }
        try:
            (settings.analytics_dir / "ground_rain_summary_live.json").write_text(
                json.dumps(summary), encoding="utf-8"
            )
        except Exception:
            pass

        ds = db.query(Dataset).filter_by(slug="unified_ground_rainfall_sri_lanka").first()
        if ds is None:
            db.add(
                Dataset(
                    slug="unified_ground_rainfall_sri_lanka",
                    name="Unified Sri Lanka Ground Rain Gauges (NBRO 251 + Met Dept 114 ARG + 24 Synoptic + Irrigation/Navy)",
                    category="rainfall",
                    provider="NBRO ARGS + Sri Lanka Dept. of Meteorology + Irrigation Dept + SL Navy FloodMS",
                    license="Open Government / Public Observation",
                    native_resolution_m=5000,
                    temporal_resolution="5-15 min",
                    freshness_status="fresh",
                    last_observed_at=now,
                    last_updated_at=now,
                    metadata_json=json.dumps(summary),
                )
            )
        else:
            ds.freshness_status = "fresh" if len(active_df) >= 50 else "degraded"
            ds.last_observed_at = now
            ds.last_updated_at = now
            ds.metadata_json = json.dumps(summary)

        job.status = "success"
        job.finished_at = now
        job.records_processed = len(all_rows)
        job.details_json = json.dumps(summary)
        db.commit()
        logger.info(
            "Unified ground rainfall ingested: %d/%d active gauges across %d districts (%d live strikes/60m)",
            len(active_df),
            len(all_rows),
            summary["districts_covered"],
            lt_warn["lightning"]["count_60m"],
        )
        return summary
    except Exception as exc:
        logger.exception("Unified ground rainfall ingestion failed")
        db.rollback()
        job.status = "failed"
        job.finished_at = datetime.now(timezone.utc)
        job.error_message = str(exc)
        db.commit()
        return {"status": "failed", "error": str(exc)}
    finally:
        db.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    print(json.dumps(ingest_unified_ground_rainfall(), indent=2))
