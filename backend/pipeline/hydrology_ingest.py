"""Live Sri Lanka Hydrology Ingestion & Prediction Pipeline:
- RiverNet.lk automated telemetry (graceful fallback when upstream HTTP 500)
- Sri Lanka Irrigation Dept Manual River Gauges (ArcGIS gauges_2_view/FeatureServer/0)
- Sri Lanka Irrigation Dept Major & Medium Reservoirs (Live Google Sheet CSV + Scheme_Data_2 coordinates)
- Mahaweli Authority Daily WMS PDF (Menue-WMS - E.pdf) parser + 24h/72h reservoir storage & spill predictor
"""
from __future__ import annotations

import csv
import io
import json
import logging
import re
import ssl
import time
from datetime import datetime, timezone
from typing import Any

import geopandas as gpd
import httpx
import pandas as pd
from pypdf import PdfReader
from shapely.geometry import Point
from shapely.ops import nearest_points

from app.config import settings
from app.db_duckdb import get_duckdb, query_dicts
from app.db_sqlite import SessionLocal
from app.geodata import nearest_district
from app.models import Dataset, ProcessingJob

logger = logging.getLogger("lankaweather.pipeline.hydrology")

RIVERNET_DEVICES_URL = "https://api.rivernet.lk/api/devices/allowed-devices"
ARCGIS_GAUGES_URL = "https://services3.arcgis.com/J7ZFXmR8rSmQ3FGf/arcgis/rest/services/gauges_2_view/FeatureServer/0/query"
ARCGIS_HYDROSTATIONS_URL = "https://services3.arcgis.com/J7ZFXmR8rSmQ3FGf/arcgis/rest/services/Buffer_of_hydrostations/FeatureServer/0/query"
IRRIGATION_RESERVOIRS_CSV_URL = "https://docs.google.com/spreadsheets/d/e/2PACX-1vTcSGhi9RESl7CMCl1TQnrKe07Gx5Q696YiSB9jneIHqIP9lifpqSErgI3D5k9KtQXSdW5JpycIIr5e/pub?output=csv"
MAHAWELI_WMS_PDF_URL = "https://mahaweli.gov.lk/WMS%20DATA/Menue-WMS%20-%20E.pdf"
NAVY_RAINGAUGE_URL = "https://floodms.navy.lk/area_form/admin_raingauge_get.php"
NAVY_RESERVOIRS_URL = "https://floodms.navy.lk/area_form/admin_reserviors.php"
NAVY_INCIDENTS_URL = "https://floodms.navy.lk/area_form/admin_incident_get.php"
NAVY_CHART_URL = "https://floodms.navy.lk/area_form/get_chart_data.php"
NAVY_RIVER_IDS = list(range(1, 19))
DMC_STATIONS_API_URL = "https://lk-flood-api.vercel.app/stations"

_BASIN_NAME_NORMALIZE: dict[str, str] = {
    "kelani river": "Kelani Ganga",
    "kalu river": "Kalu Ganga",
    "kaluganga": "Kalu Ganga",
    "gin river": "Gin Ganga",
    "nilwala river": "Nilwala Ganga",
    "mahaweli river": "Mahaweli Ganga",
    "walawe river": "Walawe Ganga",
    "menik river": "Menik Ganga",
    "aththanagalu oya": "Attanagalu Oya",
    "kiridi oya": "Kirindi Oya",
    "kubukkan oya": "Kumbukkan Oya",
    "maa oya": "Ma Oya",
    "mi oya": "Mee Oya",
}


def _normalize_basin_name(raw_basin: str) -> str:
    s = str(raw_basin or "").replace("_", " ").strip()
    if not s:
        return ""
    return _BASIN_NAME_NORMALIZE.get(s.lower(), s)


def _load_osm_rivers_for_snapping() -> tuple[gpd.GeoDataFrame | None, gpd.GeoDataFrame | None]:
    """Load OSM meandering rivers in WGS84 and EPSG:32644 for accurate gauge-to-river snapping."""
    try:
        if settings.gpkg_path.exists():
            rivers_wgs = gpd.read_file(settings.gpkg_path, layer="rivers").to_crs("EPSG:4326")
            rivers_utm = rivers_wgs.to_crs("EPSG:32644")
            return rivers_wgs, rivers_utm
    except Exception as exc:
        logger.warning("Could not load OSM rivers for snapping: %s", exc)
    return None, None


# Complete Upstream -> Downstream Sri Lanka River Flood-Wave Routing Network (All 8 Multi-Gauge Basins)
# Maps downstream_station_key -> list of (upstream_station_key, lag_hr_min, lag_hr_max, gain, branch_id)
# Same branch_id = serial gauges along one stem (take strongest arriving wave, never double-count);
# different branch_id = independent tributaries meeting at a confluence (dominant + 35% tributary).
_RIVER_ROUTING_LINKS: dict[str, list[tuple[str, int, int, float, str]]] = {
    # 1. Mahaweli Ganga (Nawalapitiya -> Peradeniya -> Weraganthota <- Thaldena [Badulu Oya] -> Manampitiya)
    "peradeniya": [("nawalapitiya", 5, 8, 0.72, "mahaweli_main")],
    "weragantota": [
        ("peradeniya", 10, 15, 0.65, "mahaweli_main"),
        ("nawalapitiya", 16, 23, 0.50, "mahaweli_main"),
        ("taldena", 4, 7, 0.55, "badulu_oya"),
    ],
    "manampitiya": [
        ("weragantota", 12, 18, 0.68, "mahaweli_main"),
        ("peradeniya", 22, 32, 0.48, "mahaweli_main"),
        ("nawalapitiya", 28, 38, 0.36, "mahaweli_main"),
        ("taldena", 16, 24, 0.42, "badulu_oya"),
    ],
    # 2. Kelani Ganga (Norwood -> Kithulgala -> Glencourse <- Deraniyagala [Sitawaka] & Holombuwa [Gurugoda] -> Hanwella -> Nagalagam St)
    "kitulgala": [("norwood", 4, 6, 0.68, "kelani_main")],
    "glencourse": [
        ("kitulgala", 6, 8, 0.72, "kelani_main"),
        ("norwood", 10, 14, 0.50, "kelani_main"),
        ("deraniyagala", 4, 6, 0.58, "sitawaka_oya"),
        ("holombuwa", 4, 6, 0.55, "gurugoda_oya"),
    ],
    "hanwella": [
        ("glencourse", 5, 8, 0.75, "kelani_main"),
        ("kitulgala", 11, 16, 0.58, "kelani_main"),
        ("norwood", 15, 22, 0.42, "kelani_main"),
        ("deraniyagala", 9, 14, 0.48, "sitawaka_oya"),
        ("holombuwa", 9, 14, 0.45, "gurugoda_oya"),
    ],
    "nagalagamstreet": [
        ("hanwella", 9, 14, 0.48, "kelani_main"),
        ("glencourse", 14, 22, 0.38, "kelani_main"),
        ("kitulgala", 20, 28, 0.30, "kelani_main"),
        ("norwood", 24, 34, 0.24, "kelani_main"),
        ("deraniyagala", 18, 28, 0.28, "sitawaka_oya"),
        ("holombuwa", 18, 28, 0.26, "gurugoda_oya"),
    ],
    # 3. Kalu Ganga (Rathnapura -> Ellagawa -> Putupaula <- Kalawellawa [Kuda Ganga] <- Magura)
    "ellagawa": [("ratnapura", 6, 10, 0.78, "kalu_main")],
    "kalawellawa": [("magura", 5, 8, 0.72, "kuda_ganga")],
    "putupaula": [
        ("ellagawa", 10, 14, 0.58, "kalu_main"),
        ("ratnapura", 16, 24, 0.46, "kalu_main"),
        ("kalawellawa", 4, 7, 0.62, "kuda_ganga"),
        ("magura", 9, 15, 0.44, "kuda_ganga"),
    ],
    # 4. Nilwala Ganga (Urawa -> Pitabeddara -> Panadugama -> Thalgahagoda)
    "pitabeddara": [("urawa", 2, 3, 0.80, "nilwala_main")],
    "panadugama": [
        ("pitabeddara", 4, 7, 0.75, "nilwala_main"),
        ("urawa", 6, 9, 0.68, "nilwala_main"),
    ],
    "talgahagoda": [
        ("panadugama", 5, 8, 0.75, "nilwala_main"),
        ("pitabeddara", 9, 15, 0.58, "nilwala_main"),
        ("urawa", 11, 18, 0.48, "nilwala_main"),
    ],
    # 5. Kirindi Oya (Wellawaya -> Kuda Oya -> Thanamalwila)
    "kudaoya": [("wellawaya", 5, 8, 0.72, "kirindi_main")],
    "tanamalwila": [
        ("kudaoya", 3, 5, 0.75, "kirindi_main"),
        ("wellawaya", 8, 13, 0.65, "kirindi_main"),
    ],
    # 6. Gin Ganga (Thawalama -> Baddegama)
    "baddegama": [("tawalama", 9, 14, 0.72, "gin_main")],
    # 7. Maha Oya (Giriulla -> Badalgama)
    "badalgama": [("giriulla", 6, 9, 0.72, "maha_oya_main")],
    # 8. Deduru Oya (RidibendiElla -> Moragaswewa)
    "moragaswewa": [("ridibendiella", 7, 11, 0.68, "deduru_main")],
}


def _apply_upstream_wave_routing(latest_by_gauge: dict[str, dict[str, Any]]) -> None:
    """Propagate upstream river surges across all Sri Lankan multi-gauge basins with travel-time ETAs."""
    for g_rec in latest_by_gauge.values():
        g_rec["upstream_routed_rise_m"] = 0.0
        g_rec["routing_eta_min_hr"] = None
        g_rec["routing_eta_max_hr"] = None
        g_rec["routing_eta_summary"] = ""

    # Collect active upstream wave contributions per independent branch (prevents serial double-counting)
    for ds_key, links in _RIVER_ROUTING_LINKS.items():
        ds = latest_by_gauge.get(ds_key)
        if not ds:
            continue
        best_by_branch_24h: dict[str, tuple[float, str, int, int]] = {}
        best_by_branch_72h: dict[str, tuple[float, str, int, int]] = {}
        for up_key, lag_min, lag_max, gain, branch_id in links:
            up = latest_by_gauge.get(up_key)
            if not up:
                continue
            up_delta = float(up.get("delta_24h_m") or 0.0)
            up_lvl = up.get("water_level_m")
            up_alert = up.get("alert_level_m")
            up_stage = str(up.get("current_stage") or "Normal")
            excess = max(0.0, float(up_lvl) - float(up_alert)) if (up_lvl is not None and up_alert) else 0.0

            up_frac_alert = (float(up_lvl) / float(up_alert)) if (up_lvl is not None and up_alert and float(up_alert) > 0) else 0.0
            is_significant_surge = (up_delta >= 0.50 and up_frac_alert >= 0.55) or (up_delta >= 1.0 and float(up_lvl or 0) > 0)
            if up_stage in ("Alert", "Minor Flood", "Major Flood") or is_significant_surge:
                routed = round(min(2.5, max(0.0, up_delta) * gain + excess * 0.40 * gain), 2)
                if routed > 0.0:
                    trigger_desc = f"+{up_delta:.2f}m rise" if up_delta >= 0.20 else f"{up_stage} ({up_lvl}m)"
                    msg = f"{up['gauge']} ({trigger_desc}, ~{lag_min}-{lag_max}h)"
                    # Always track peak arriving wave in the 72h forecast window
                    prev72 = best_by_branch_72h.get(branch_id)
                    if prev72 is None or routed > prev72[0]:
                        best_by_branch_72h[branch_id] = (routed, msg, lag_min, lag_max)
                    # Only apply to 24h projection if the wave front arrives within 24 hours
                    if lag_min <= 24:
                        prev24 = best_by_branch_24h.get(branch_id)
                        if prev24 is None or routed > prev24[0]:
                            best_by_branch_24h[branch_id] = (routed, msg, lag_min, lag_max)

        if best_by_branch_72h:
            # Combine independent tributary branches at confluence: dominant + 35% secondary branches (cap 2.8m)
            branches_72 = sorted(best_by_branch_72h.values(), key=lambda x: -x[0])
            routed_72 = round(min(2.8, branches_72[0][0] + sum(w[0] * 0.35 for w in branches_72[1:])), 2)

            if best_by_branch_24h:
                branches_24 = sorted(best_by_branch_24h.values(), key=lambda x: -x[0])
                routed_24 = round(min(2.8, branches_24[0][0] + sum(w[0] * 0.35 for w in branches_24[1:])), 2)
                top_msgs = " + ".join(w[1] for w in branches_24[:2])
                display_rise = routed_24
                eta_min_h, eta_max_h = int(branches_24[0][2]), int(branches_24[0][3])
            else:
                routed_24 = 0.0
                top_msgs = " + ".join(w[1] for w in branches_72[:2])
                display_rise = routed_72
                eta_min_h, eta_max_h = int(branches_72[0][2]), int(branches_72[0][3])

            ds["upstream_routed_rise_m"] = display_rise
            ds["routing_eta_min_hr"] = eta_min_h
            ds["routing_eta_max_hr"] = eta_max_h
            ds["routing_eta_summary"] = f"Upstream {top_msgs} -> +{display_rise:.2f}m wave at {ds['gauge']}"
            if routed_24 > 0.0 and ds.get("projected_level_24h_m") is not None:
                new_proj_24 = round(float(ds["projected_level_24h_m"]) + routed_24, 2)
                ds["projected_level_24h_m"] = new_proj_24
                ds["projected_stage_24h"] = _classify_river_stage(
                    new_proj_24, ds.get("alert_level_m"), ds.get("minor_flood_m"), ds.get("major_flood_m")
                )
            if routed_72 > 0.0 and ds.get("projected_level_72h_m") is not None:
                new_proj_72 = round(float(ds["projected_level_72h_m"]) + routed_72, 2)
                ds["projected_level_72h_m"] = new_proj_72
                ds["projected_stage_72h"] = _classify_river_stage(
                    new_proj_72, ds.get("alert_level_m"), ds.get("minor_flood_m"), ds.get("major_flood_m")
                )


def _station_dedup_key(name: str) -> str:
    """Canonical station key so spelling variants merge cleanly across ArcGIS, Navy & DMC."""
    s = re.sub(r"\(.*?\)", "", str(name or ""))
    s = re.sub(r"[^a-z0-9]", "", s.lower())
    s = s.replace("th", "t").replace("ph", "p").replace("dh", "d")
    aliases = {
        "nstreet": "nagalagamstreet",
        "tanamalvila": "tanamalwila",
        "horowpatana": "horowpotana",
        "kithulgala": "kitulgala",
        "millakanda": "kalawellawa",
    }
    return aliases.get(s, s)


def _snap_gauge_to_river(
    lat: float | None,
    lon: float | None,
    basin: str,
    rivers_wgs: gpd.GeoDataFrame | None,
    rivers_utm: gpd.GeoDataFrame | None,
    max_snap_m: float = 20000.0,
) -> tuple[float | None, float | None]:
    """Snap a river gauge coordinate onto its matching OSM river polyline (up to 20 km for exact basin match)."""
    if lat is None or lon is None or rivers_wgs is None or rivers_utm is None or rivers_utm.empty:
        return lat, lon
    try:
        pt_utm = gpd.GeoSeries([Point(lon, lat)], crs="EPSG:4326").to_crs("EPSG:32644").iloc[0]
        # 1. Prefer snapping to the exact matching basin river polyline
        b_low = basin.lower().replace(" ganga", "").replace(" oya", "").replace(" river", "").strip()
        cand_idx = []
        if b_low and len(b_low) >= 2:
            for idx, rname in enumerate(rivers_wgs["name"].astype(str)):
                if b_low in rname.lower():
                    cand_idx.append(idx)

        target_geom_wgs = None
        if cand_idx:
            sub_dists = rivers_utm.iloc[cand_idx].geometry.distance(pt_utm)
            best_pos = int(sub_dists.idxmin())
            if float(sub_dists.loc[best_pos]) <= max_snap_m:
                target_geom_wgs = rivers_wgs.loc[best_pos, "geometry"]

        # 2. Fallback: snap to nearest OSM river within 8 km (for unnamed headwater tributaries like Padiyathalawa)
        if target_geom_wgs is None:
            all_dists = rivers_utm.geometry.distance(pt_utm)
            best_pos = int(all_dists.idxmin())
            if float(all_dists.loc[best_pos]) <= 8000.0:
                target_geom_wgs = rivers_wgs.loc[best_pos, "geometry"]

        if target_geom_wgs is not None:
            _, snapped_pt = nearest_points(Point(lon, lat), target_geom_wgs)
            return round(float(snapped_pt.y), 6), round(float(snapped_pt.x), 6)
    except Exception:
        pass
    return lat, lon

# Approximate district mapping for Mahaweli reservoirs to link with live 7-day forecast rainfall
MAHAWELI_CATCHMENT_DISTRICT: dict[str, str] = {
    "Samanalawewa": "Ratnapura",
    "Castlereigh": "Nuwara Eliya",
    "Moussakele": "Nuwara Eliya",
    "Upper Kotmale": "Nuwara Eliya",
    "Kotmale": "Nuwara Eliya",
    "Polgolla": "Kandy",
    "Victoria": "Kandy",
    "Randenigala": "Kandy",
    "Rantambe": "Kandy",
    "Dayaraba": "Badulla",
    "Bowatenna": "Matale",
    "Udawalawa": "Ratnapura",
    "Maduruoya": "Ampara",
    "Dambuluoya": "Matale",
    "Moragahakanda": "Matale",
    "Chandrikawewa": "Ratnapura",
    "Puhulpola": "Badulla",
    "Loggaloya": "Badulla",
    "Hepolaoya": "Badulla",
    "Diyabana": "Matale",
    "Ulhitiya": "Badulla",
    "NDK": "Polonnaruwa",
    "Kandalama": "Matale",
    "Kalawewa": "Anuradhapura",
    "Kaluganga": "Matale",
    "Ridiyagama": "Hambantota",
    "Mapakada": "Badulla",
    "Dambarawa": "Badulla",
    "Sorabora": "Badulla",
    "Vakaneri": "Batticaloa",
    "Huruluwewa": "Anuradhapura",
    "Thuruvila": "Anuradhapura",
    "Nachchaduwa": "Anuradhapura",
    "Nuwarawewa": "Anuradhapura",
    "Tissawewa": "Anuradhapura",
    "Basawakkulama": "Anuradhapura",
    "Rajanganaya": "Anuradhapura",
    "Angamuwa": "Anuradhapura",
    "PSS": "Polonnaruwa",
    "Giritale": "Polonnaruwa",
    "Minneriya": "Polonnaruwa",
    "Kaudulla": "Polonnaruwa",
    "Kantale": "Trincomalee",
    "Vendrason": "Trincomalee",
    "Alikotaara": "Monaragala",
    "Hadapanagala": "Monaragala",
    "Lunugamwehera": "Hambantota",
}


def _to_float(val: Any) -> float | None:
    if val is None:
        return None
    s = str(val).strip().replace(",", "").replace("%", "")
    if not s or s in ("-", "—", "N/A", "nan", "None"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _get_forecast_rain_by_district() -> dict[str, tuple[float, float]]:
    """Return {district: (next_24h_mm, next_72h_mm)} from DuckDB weather_forecasts."""
    rows = query_dicts("SELECT district, date, rainfall_mm FROM weather_forecasts ORDER BY district, date ASC")
    grouped: dict[str, list[float]] = {}
    for r in rows:
        grouped.setdefault(r["district"], []).append(float(r["rainfall_mm"] or 0.0))
    out: dict[str, tuple[float, float]] = {}
    for dist, vals in grouped.items():
        r24 = round(vals[0], 2) if len(vals) >= 1 else 0.0
        r72 = round(sum(vals[:3]), 2) if vals else 0.0
        out[dist] = (r24, r72)
    return out


def _classify_river_stage(level: float | None, alert: float | None, minor: float | None, major: float | None) -> str:
    if level is None:
        return "Unknown"
    if major and major > 0 and level >= major:
        return "Major Flood"
    if minor and minor > 0 and level >= minor:
        return "Minor Flood"
    if alert and alert > 0 and level >= alert:
        return "Alert"
    return "Normal"


def _navy_ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    ctx.options |= getattr(ssl, "OP_LEGACY_SERVER_CONNECT", 0x4)
    return ctx


def _navy_get_json(url: str, params: dict[str, Any] | None = None, timeout: float = 15.0) -> Any:
    """Resilient GET for floodms.navy.lk (handles legacy TLS / abrupt EOF with polite retry)."""
    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; SriLankaSOS/1.0; +https://sri-lanka-sos.dharmasiriwickrama.workers.dev)",
        "Accept": "application/json, */*",
        "Connection": "close",
    }
    last_err: Exception | None = None
    for attempt in range(3):
        try:
            with httpx.Client(timeout=timeout, verify=_navy_ssl_context(), headers=headers) as client:
                r = client.get(url, params=params)
                if r.status_code == 200:
                    return r.json()
        except Exception as exc:
            last_err = exc
            time.sleep(0.35 * (attempt + 1))
    if last_err:
        raise last_err
    return None


def _parse_navy_dt(date_str: Any, time_str: Any = None) -> tuple[str, bool]:
    """Parse Sri Lanka Navy FloodMS date/time (SLST UTC+05:30) into ISO UTC + is_fresh_48h flag."""
    now = datetime.now(timezone.utc)
    raw = f"{str(date_str or '').strip()} {str(time_str or '').strip()}".strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            dt_local = datetime.strptime(raw, fmt)
            # SLST is UTC+05:30
            dt_utc = dt_local.replace(tzinfo=timezone.utc) - pd.Timedelta(hours=5, minutes=30)
            age_h = (now - dt_utc).total_seconds() / 3600.0
            return dt_utc.isoformat(), (-6.0 <= age_h <= 48.0)
        except Exception:
            continue
    return now.isoformat(), False


def ingest_navy_floodms() -> dict[str, Any]:
    """Ingest live river gauges, 7-day hydrograph trends (18 basins), reservoir open spill gates,
    and active crowdsourced flood incidents from Sri Lanka Navy FloodMS (https://floodms.navy.lk/).
    """
    now = datetime.now(timezone.utc)
    station_trends_by_key: dict[str, dict[str, Any]] = {}
    trend_rows: list[dict[str, Any]] = []

    # 1. Fetch 7-day per-station river hydrograph trends across all 18 Sri Lankan river basins
    for rid in NAVY_RIVER_IDS:
        try:
            payload = _navy_get_json(NAVY_CHART_URL, params={"river_id": rid}, timeout=12.0)
            if not isinstance(payload, dict):
                continue
            river_info = payload.get("riverInfo") or {}
            river_slug = str(river_info.get("name") or f"river_{rid}").strip()
            river_label = river_slug.replace("_", " ").title()
            for st in payload.get("stationTrends") or []:
                st_name = str(st.get("station") or "").strip()
                if not st_name:
                    continue
                vals = [_to_float(v) for v in (st.get("trendData") or [])]
                vals_clean = [v for v in vals if v is not None]
                labels = [str(x) for x in (st.get("trendLabels") or [])]
                latest_m = vals_clean[-1] if vals_clean else None
                prev_m = vals_clean[-2] if len(vals_clean) >= 2 else latest_m
                peak_7d_m = max(vals_clean) if vals_clean else None
                delta_24h = round(latest_m - prev_m, 3) if (latest_m is not None and prev_m is not None) else 0.0
                rate_hr = round(delta_24h / 24.0, 4)

                alert_m = _to_float(st.get("alert"))
                minor_m = _to_float(st.get("miner_level"))
                major_m = _to_float(st.get("major"))

                if delta_24h >= 0.15:
                    trend_state = "Rising"
                elif delta_24h <= -0.15:
                    trend_state = "Receding"
                elif (
                    latest_m is not None
                    and peak_7d_m is not None
                    and alert_m
                    and latest_m >= 0.6 * alert_m
                    and latest_m >= 0.95 * peak_7d_m
                ):
                    trend_state = "Peaking"
                else:
                    trend_state = "Steady"

                obs_iso, _ = _parse_navy_dt(st.get("lastUpdateTime"))
                series_pairs = [
                    {"date": lbl, "level_m": v}
                    for lbl, v in zip(labels[-7:], vals[-7:])
                    if v is not None
                ]
                rec = {
                    "river_id": rid,
                    "river_slug": river_slug,
                    "basin": river_label,
                    "station": st_name,
                    "water_level_m": latest_m,
                    "prev_water_level_m": prev_m,
                    "delta_24h_m": delta_24h,
                    "rate_of_rise_m_per_hr": rate_hr,
                    "peak_7d_m": peak_7d_m,
                    "hydrograph_trend": trend_state,
                    "alert_level_m": alert_m,
                    "minor_flood_m": minor_m,
                    "major_flood_m": major_m,
                    "last_update_relative": str(st.get("lastUpdateRelative") or ""),
                    "observed_at": obs_iso,
                    "trend_series_json": json.dumps(series_pairs),
                    "source": "Sri Lanka Navy FloodMS (floodms.navy.lk)",
                }
                station_trends_by_key[st_name.lower()] = rec
                trend_rows.append(rec)
            time.sleep(0.08)
        except Exception:
            continue

    # 2. Fetch live station gauges + rainfall (admin_raingauge_get.php) and merge coordinates + rain into trends
    raingauge_rows: list[dict[str, Any]] = []
    try:
        rg_json = _navy_get_json(NAVY_RAINGAUGE_URL, timeout=15.0)
        if isinstance(rg_json, list):
            for item in rg_json:
                st_name = str(item.get("station") or "").strip()
                if not st_name:
                    continue
                lat = _to_float(item.get("lat"))
                lon = _to_float(item.get("lng"))
                water_m = _to_float(item.get("water"))
                rain_mm = _to_float(item.get("rain"))
                obs_iso, is_fresh = _parse_navy_dt(item.get("date"), item.get("time"))
                river_slug = str(item.get("river") or "").strip()
                basin_lbl = river_slug.replace("_", " ").title()
                dist = nearest_district(lat, lon)["name"] if (lat is not None and lon is not None) else "Colombo"

                tr = station_trends_by_key.get(st_name.lower())
                if tr:
                    tr["lat"] = lat
                    tr["lon"] = lon
                    tr["district"] = dist
                    tr["station_rain_mm"] = rain_mm
                    tr["status"] = str(item.get("status") or "Normal")
                    if water_m is not None:
                        tr["water_level_m"] = water_m
                    tr["observed_at"] = obs_iso
                    tr["is_fresh_48h"] = is_fresh
                else:
                    rec = {
                        "river_id": None,
                        "river_slug": river_slug,
                        "basin": basin_lbl,
                        "station": st_name,
                        "lat": lat,
                        "lon": lon,
                        "district": dist,
                        "water_level_m": water_m,
                        "prev_water_level_m": water_m,
                        "delta_24h_m": 0.0,
                        "rate_of_rise_m_per_hr": 0.0,
                        "peak_7d_m": water_m,
                        "hydrograph_trend": "Steady",
                        "station_rain_mm": rain_mm,
                        "alert_level_m": _to_float(item.get("alert_threshold")),
                        "minor_flood_m": _to_float(item.get("minor_threshold")),
                        "major_flood_m": _to_float(item.get("major_threshold")),
                        "status": str(item.get("status") or "Normal"),
                        "last_update_relative": "",
                        "observed_at": obs_iso,
                        "is_fresh_48h": is_fresh,
                        "trend_series_json": "[]",
                        "source": "Sri Lanka Navy FloodMS (floodms.navy.lk)",
                    }
                    station_trends_by_key[st_name.lower()] = rec
                    trend_rows.append(rec)
                raingauge_rows.append(item)
    except Exception as exc:
        logger.warning("Navy FloodMS admin_raingauge_get failed: %s", exc)

    # 3. Fetch reservoirs & open spill gate counts (admin_reserviors.php)
    res_rows: list[dict[str, Any]] = []
    try:
        res_json = _navy_get_json(NAVY_RESERVOIRS_URL, timeout=18.0)
        if isinstance(res_json, list):
            for item in res_json:
                r_name = str(item.get("reservoir") or "").strip()
                if not r_name:
                    continue
                lat = _to_float(item.get("lat"))
                lon = _to_float(item.get("lng"))
                lvl_pct = _to_float(item.get("water_level"))
                gates_open = int(_to_float(item.get("gates")) or 0)
                obs_iso, is_fresh = _parse_navy_dt(item.get("date"), item.get("time"))
                dist = nearest_district(lat, lon)["name"] if (lat is not None and lon is not None) else "Colombo"
                res_rows.append(
                    {
                        "reservoir": r_name,
                        "district": dist,
                        "lat": lat,
                        "lon": lon,
                        "water_level_pct": lvl_pct,
                        "open_gates": gates_open,
                        "risk_level": str(item.get("risk_level") or "No Risk"),
                        "is_fresh_48h": is_fresh,
                        "observed_at": obs_iso,
                        "source": "Sri Lanka Navy FloodMS (floodms.navy.lk)",
                    }
                )
    except Exception as exc:
        logger.warning("Navy FloodMS admin_reserviors failed: %s", exc)

    # 4. Fetch active crowdsourced / Navy-verified flood incidents (admin_incident_get.php)
    inc_rows: list[dict[str, Any]] = []
    try:
        inc_json = _navy_get_json(NAVY_INCIDENTS_URL, timeout=15.0)
        if isinstance(inc_json, list):
            for item in inc_json:
                lat = _to_float(item.get("lat") or item.get("latitude"))
                lon = _to_float(item.get("lng") or item.get("longitude"))
                obs_iso, _ = _parse_navy_dt(item.get("date") or item.get("created_at"), item.get("time"))
                dist = nearest_district(lat, lon)["name"] if (lat is not None and lon is not None) else "Colombo"
                inc_rows.append(
                    {
                        "incident_id": str(item.get("id") or ""),
                        "title": str(item.get("title") or item.get("incident_type") or "Flood Incident"),
                        "description": str(item.get("description") or item.get("details") or ""),
                        "location": str(item.get("location") or item.get("loc") or ""),
                        "district": dist,
                        "lat": lat,
                        "lon": lon,
                        "severity": str(item.get("severity") or item.get("status") or "Reported"),
                        "observed_at": obs_iso,
                        "source": "Sri Lanka Navy FloodMS (floodms.navy.lk)",
                    }
                )
    except Exception as exc:
        logger.warning("Navy FloodMS admin_incident_get failed: %s", exc)

    # Persist all 3 Navy FloodMS tables to Parquet + DuckDB
    with get_duckdb(read_only=False) as conn:
        if trend_rows:
            p_tr = settings.analytics_dir / "navy_river_trends_live.parquet"
            pd.DataFrame(trend_rows).to_parquet(p_tr, index=False)
            conn.execute(f"CREATE OR REPLACE TABLE navy_river_trends_live AS SELECT * FROM read_parquet('{p_tr.as_posix()}')")
        if res_rows:
            p_res = settings.analytics_dir / "navy_reservoirs_live.parquet"
            pd.DataFrame(res_rows).to_parquet(p_res, index=False)
            conn.execute(f"CREATE OR REPLACE TABLE navy_reservoirs_live AS SELECT * FROM read_parquet('{p_res.as_posix()}')")
        p_inc = settings.analytics_dir / "navy_flood_incidents_live.parquet"
        inc_df = (
            pd.DataFrame(inc_rows)
            if inc_rows
            else pd.DataFrame(
                columns=["incident_id", "title", "description", "location", "district", "lat", "lon", "severity", "observed_at", "source"]
            )
        )
        inc_df.to_parquet(p_inc, index=False)
        conn.execute(f"CREATE OR REPLACE TABLE navy_flood_incidents_live AS SELECT * FROM read_parquet('{p_inc.as_posix()}')")

    fresh_spilling = sum(1 for r in res_rows if r["is_fresh_48h"] and r["open_gates"] > 0)
    return {
        "status": "fresh" if (trend_rows or res_rows) else "unavailable",
        "navy_river_stations": len(trend_rows),
        "navy_raingauges": len(raingauge_rows),
        "navy_reservoirs": len(res_rows),
        "navy_fresh_open_gate_reservoirs": fresh_spilling,
        "navy_active_incidents": len(inc_rows),
    }


def _apply_river_gauge_sensor_qc(
    latest_by_gauge: dict[str, dict[str, Any]],
    now: datetime,
) -> tuple[dict[str, int], int]:
    """Maintain a rolling 72h river gauge snapshot history and quarantine physically impossible sensor spikes.

    Prevents single-reading telemetry glitches (e.g., an uncorroborated +2.5m jump in <2h while the catchment
    is dry and upstream gauges are normal) from triggering downstream wave routing or public flood alerts.
    Returns (consecutive_elevated_count_by_gkey, quarantined_spikes_count).
    """
    snap_path = settings.analytics_dir / "river_gauge_snapshots.parquet"
    now_ts = int(now.timestamp())
    cutoff_ts = now_ts - 72 * 3600

    df_prev = pd.DataFrame(columns=["g_key", "ts", "lvl", "stage"])
    if snap_path.exists():
        try:
            df_prev = pd.read_parquet(snap_path)
            df_prev = df_prev[df_prev["ts"] >= cutoff_ts]
        except Exception:
            df_prev = pd.DataFrame(columns=["g_key", "ts", "lvl", "stage"])

    prev_by_key: dict[str, list[tuple[int, float, str]]] = {}
    if not df_prev.empty:
        for gk, grp in df_prev.sort_values("ts").groupby("g_key", sort=False):
            prev_by_key[str(gk)] = [
                (int(r.ts), float(r.lvl), str(r.stage))
                for r in grp.itertuples(index=False)
                if pd.notna(r.lvl)
            ]

    consecutive_elev: dict[str, int] = {}
    quarantined_n = 0
    new_snaps: list[dict[str, Any]] = []

    for g_key, rec in latest_by_gauge.items():
        wl = rec.get("water_level_m")
        alert = rec.get("alert_level_m")
        minor = rec.get("minor_flood_m")
        major = rec.get("major_flood_m")
        rec["raw_water_level_m"] = wl
        rec["sensor_qc_flag"] = "verified"

        if wl is None:
            consecutive_elev[g_key] = 0
            continue

        wl_f = float(wl)
        hist = prev_by_key.get(g_key, [])
        prev_ts, prev_lvl, prev_stage = hist[-1] if hist else (None, None, "Normal")

        # Count how many recent consecutive snapshots were already at Alert/Minor/Major
        streak = 0
        for _, _, st_h in reversed(hist[-4:]):
            if st_h in ("Alert", "Minor Flood", "Major Flood"):
                streak += 1
            else:
                break

        # 1. Hard physical bounds QC (corrupt sensor values like 99m, -20m, or >2.8x Major Flood)
        is_hard_glitch = (
            wl_f > 35.0
            or wl_f < -5.0
            or (major is not None and float(major) > 1.0 and wl_f > float(major) * 2.8)
        )

        # 2. Sudden uncorroborated jump QC vs previous verified snapshot
        is_uncorroborated_spike = False
        if not is_hard_glitch and prev_lvl is not None and prev_ts is not None:
            dt_hr = max(0.25, (now_ts - prev_ts) / 3600.0)
            jump_m = wl_f - prev_lvl
            # Lowland gauge (alert < 8m): >=2.2m jump in <=2.5h OR >=3.0m in 1 poll from Normal
            max_plausible_jump = 2.2 if (alert is not None and float(alert) < 8.0) else 3.2
            has_hydro_support = (
                float(rec.get("basin_ground_rain_max_mm") or 0.0) >= 20.0
                or float(rec.get("station_rain_mm") or 0.0) >= 20.0
                or bool(rec.get("upstream_spill_active"))
                or streak >= 1
            )
            if prev_stage == "Normal" and jump_m >= max_plausible_jump and dt_hr <= 3.0 and not has_hydro_support:
                is_uncorroborated_spike = True

        if is_hard_glitch or is_uncorroborated_spike:
            quarantined_n += 1
            rec["sensor_qc_flag"] = "suspected_sensor_spike"
            logger.warning(
                "River gauge sensor QC quarantined spike at %s (%s): raw=%.2fm vs prev=%s (basin max rain=%.1fmm)",
                rec.get("gauge"),
                rec.get("basin"),
                wl_f,
                f"{prev_lvl:.2f}m" if prev_lvl is not None else "None",
                float(rec.get("basin_ground_rain_max_mm") or 0.0),
            )
            if prev_lvl is not None:
                rec["water_level_m"] = round(prev_lvl, 2)
                rec["current_stage"] = _classify_river_stage(prev_lvl, alert, minor, major)
                rec["pct_of_minor_flood"] = round((prev_lvl / float(minor)) * 100.0, 1) if (minor and float(minor) > 0) else None
                rec["projected_level_24h_m"] = round(prev_lvl, 2)
                rec["projected_stage_24h"] = rec["current_stage"]
            else:
                rec["current_stage"] = "Normal"
                rec["projected_stage_24h"] = "Normal"
            consecutive_elev[g_key] = 0
            # Still record the raw level in snapshot history ONLY if not a hard corrupt value (>35m) so a 2nd real consecutive reading passes!
            if not is_hard_glitch:
                new_snaps.append({"g_key": g_key, "ts": now_ts, "lvl": round(wl_f, 3), "stage": _classify_river_stage(wl_f, alert, minor, major)})
        else:
            st_cur = str(rec.get("current_stage") or "Normal")
            consecutive_elev[g_key] = (streak + 1) if st_cur in ("Alert", "Minor Flood", "Major Flood") else 0
            if prev_ts is None or (now_ts - prev_ts) >= 600:
                new_snaps.append({"g_key": g_key, "ts": now_ts, "lvl": round(wl_f, 3), "stage": st_cur})

    if new_snaps:
        try:
            df_new = pd.DataFrame(new_snaps)
            df_all = pd.concat([df_prev, df_new], ignore_index=True).sort_values(["g_key", "ts"]).reset_index(drop=True)
            settings.analytics_dir.mkdir(parents=True, exist_ok=True)
            df_all.to_parquet(snap_path, index=False)
        except Exception as exc:
            logger.warning("Could not write river_gauge_snapshots.parquet: %s", exc)

    return consecutive_elev, quarantined_n


def _apply_multi_source_corroboration(
    latest_by_gauge: dict[str, dict[str, Any]],
    consecutive_elev: dict[str, int],
    quarantined_n: int,
    now: datetime,
) -> dict[str, Any]:
    """2-of-3 Multi-Source Corroboration Gate for river flood alerts (prevents single-sensor panic)."""
    # Load GloFAS 7-day elevated basins
    glofas_elevated_rivers: set[str] = set()
    try:
        from pipeline.glofas_ingest import load_glofas_7day_cache

        g_cache = load_glofas_7day_cache()
        for cobj in (g_cache.get("corridors") or {}).values():
            if str(cobj.get("return_period_outlook") or "Normal") != "Normal":
                rname = str(cobj.get("river_name") or "").strip().lower()
                if rname:
                    glofas_elevated_rivers.add(rname)
    except Exception:
        pass

    # Load active Navy FloodMS incidents & verified 24h citizen flood reports by district
    ground_truth_dists: set[str] = set()
    try:
        for ni in query_dicts("SELECT district FROM navy_flood_incidents_live"):
            if ni.get("district"):
                ground_truth_dists.add(str(ni["district"]).strip().lower())
    except Exception:
        pass
    try:
        from app.models import FloodFieldReport

        cutoff_24h = now - timedelta(hours=24)
        db = SessionLocal()
        try:
            reps = (
                db.query(FloodFieldReport)
                .filter(FloodFieldReport.created_at >= cutoff_24h, FloodFieldReport.depth_class != "dry")
                .all()
            )
            for rp in reps:
                if int(rp.confirm_count or 0) >= int(rp.dispute_count or 0) and rp.district:
                    ground_truth_dists.add(str(rp.district).strip().lower())
        finally:
            db.close()
    except Exception:
        pass

    corroborated_n = 0
    single_watch_n = 0

    for g_key, rec in latest_by_gauge.items():
        sources: list[str] = []
        st_cur = str(rec.get("current_stage") or "Normal")
        st_24 = str(rec.get("projected_stage_24h") or "Normal")
        qc_flag = str(rec.get("sensor_qc_flag") or "verified")
        streak = int(consecutive_elev.get(g_key, 0))

        if qc_flag != "suspected_sensor_spike" and (st_cur in ("Alert", "Minor Flood", "Major Flood") or st_24 in ("Minor Flood", "Major Flood")):
            sources.append("Live River Gauge")
        if (
            float(rec.get("basin_ground_rain_24h_mm") or 0.0) >= 25.0
            or float(rec.get("basin_ground_rain_max_mm") or 0.0) >= 45.0
            or float(rec.get("station_rain_mm") or 0.0) >= 30.0
        ):
            sources.append("Ground Rain Mesh")
        if (
            float(rec.get("upstream_routed_rise_m") or 0.0) >= 0.30
            or (bool(rec.get("upstream_spill_active")) and float(rec.get("upstream_spill_m3s") or 0.0) >= 50.0)
            or int(rec.get("navy_open_gates_in_district") or 0) > 0
        ):
            sources.append("Upstream Wave / Spillway")
        basin_low = str(rec.get("basin") or "").strip().lower()
        if any(r_g in basin_low or basin_low in r_g for r_g in glofas_elevated_rivers):
            sources.append("ECMWF GloFAS 7d")
        dist_low = str(rec.get("district") or "").strip().lower()
        if dist_low and dist_low in ground_truth_dists:
            sources.append("Verified Field / Navy Report")

        c_cnt = len(sources)
        rec["corroboration_count"] = c_cnt
        rec["corroboration_sources"] = ", ".join(sources)
        rec["consecutive_alert_readings"] = streak

        if qc_flag == "suspected_sensor_spike":
            rec["alert_confidence"] = "Quarantined (Sensor Spike QC)"
        elif st_cur in ("Alert", "Minor Flood", "Major Flood") or st_24 in ("Minor Flood", "Major Flood"):
            if c_cnt >= 2 or streak >= 2:
                rec["alert_confidence"] = "Corroborated (High Confidence)"
                corroborated_n += 1
            else:
                rec["alert_confidence"] = "Single-Source Watch (Verifying)"
                single_watch_n += 1
        else:
            rec["alert_confidence"] = "Normal"

    qc_summary = {
        "updated_at": now.isoformat(),
        "sensor_spikes_quarantined": int(quarantined_n),
        "corroborated_flood_alerts": int(corroborated_n),
        "single_source_watches": int(single_watch_n),
        "corroboration_rule": "2-of-5 independent signals (Gauge, Ground Rain Mesh, Upstream/Spillway, GloFAS 7d, Field/Navy) OR >=2 consecutive gauge readings",
    }
    try:
        settings.analytics_dir.mkdir(parents=True, exist_ok=True)
        (settings.analytics_dir / "flood_qc_summary_live.json").write_text(json.dumps(qc_summary), encoding="utf-8")
    except Exception:
        pass
    return qc_summary


def ingest_river_gauges() -> dict[str, Any]:
    """Ingest live river water levels from Irrigation Dept ArcGIS gauges + check RiverNet.lk telemetry."""
    now = datetime.now(timezone.utc)
    rivernet_status = "unavailable"
    rivernet_count = 0

    # 1. Check RiverNet.lk automated telemetry gracefully
    try:
        r_rn = httpx.get(RIVERNET_DEVICES_URL, headers={"Origin": "https://rivernet.lk"}, timeout=12.0)
        if r_rn.status_code == 200:
            rn_data = r_rn.json()
            if isinstance(rn_data, list):
                rivernet_count = len(rn_data)
                rivernet_status = "fresh"
        else:
            rivernet_status = f"upstream_http_{r_rn.status_code}"
    except Exception as exc:
        rivernet_status = f"unavailable:{type(exc).__name__}"

    # 2. Fetch station coordinates: Irrigation Dept ArcGIS + official DMC coordinates (lk-flood-api.vercel.app/stations)
    station_coords: dict[str, tuple[float, float]] = {}
    station_dmc_basin: dict[str, str] = {}
    try:
        r_st = httpx.get(
            ARCGIS_HYDROSTATIONS_URL,
            params={"where": "1=1", "outFields": "station,latitude,longitude,basin", "resultRecordCount": 500, "f": "json"},
            timeout=20.0,
        )
        for feat in r_st.json().get("features", []):
            a = feat.get("attributes", {})
            st = str(a.get("station") or "").strip().lower()
            lat, lon = _to_float(a.get("latitude")), _to_float(a.get("longitude"))
            if st and lat is not None and lon is not None:
                station_coords[st] = (lat, lon)
    except Exception as exc:
        logger.warning("Hydrostation coordinates fetch failed: %s", exc)

    # Prefer official DMC station coordinates (includes Moragaswewa & accurate bridge coordinates)
    try:
        r_dmc = httpx.get(DMC_STATIONS_API_URL, timeout=12.0)
        if r_dmc.status_code == 200 and isinstance(r_dmc.json(), list):
            for st_obj in r_dmc.json():
                st_name = str(st_obj.get("name") or "").strip().lower()
                ll = st_obj.get("lat_lng")
                if st_name and isinstance(ll, list) and len(ll) == 2:
                    d_lat, d_lon = _to_float(ll[0]), _to_float(ll[1])
                    if d_lat is not None and d_lon is not None:
                        station_coords[st_name] = (d_lat, d_lon)
                        # Common spelling aliases (Rathnapura/Ratnapura, Kithulgala/Kitulgala, Thanthirimale/Tantirimale)
                        station_coords[st_name.replace("th", "t")] = (d_lat, d_lon)
                        station_coords[st_name.replace(" ", "")] = (d_lat, d_lon)
                if st_name and st_obj.get("river_name"):
                    station_dmc_basin[st_name] = _normalize_basin_name(str(st_obj["river_name"]))
    except Exception as exc:
        logger.warning("DMC station coordinates fetch skipped: %s", exc)

    rivers_wgs, rivers_utm = _load_osm_rivers_for_snapping()

    # 3. Fetch latest manual river water level readings from gauges_2_view/FeatureServer/0
    fc_rain = _get_forecast_rain_by_district()
    # Pull live soil moisture & upstream reservoir spillway releases by receiving river basin
    sm_by_dist: dict[str, float] = {}
    spilling_dists: set[str] = set()
    spill_by_basin: dict[str, dict[str, Any]] = {}
    try:
        for sr in query_dicts("SELECT district, sm_rootzone_m3m3 FROM soil_moisture"):
            if sr.get("sm_rootzone_m3m3") is not None:
                sm_by_dist[str(sr["district"])] = float(sr["sm_rootzone_m3m3"])
    except Exception:
        pass
    try:
        for sp in query_dicts(
            "SELECT reservoir, district, receiving_river_basin, storage_pct, spill_m3s, est_downstream_rise_m, spill_status, last_detected_at "
            "FROM reservoir_spillway_live WHERE spill_m3s >= 25.0"
        ):
            # Enforce strict recency check so stale dam reports never inflate downstream river rises
            sp_dt_s = str(sp.get("last_detected_at") or "").strip()
            if sp_dt_s:
                try:
                    sp_d = datetime.strptime(sp_dt_s[:10], "%Y-%m-%d").date()
                    if (now.date() - sp_d).days > 1:
                        continue
                except Exception:
                    pass
            d_sp = str(sp.get("district") or "")
            if d_sp:
                spilling_dists.add(d_sp)
            b_key = str(sp.get("receiving_river_basin") or "").strip().lower()
            if not b_key:
                continue
            entry = spill_by_basin.setdefault(b_key, {"spill_m3s": 0.0, "max_rise_m": 0.0, "reservoirs": []})
            q_sp = float(sp.get("spill_m3s") or 0.0)
            r_sp = float(sp.get("est_downstream_rise_m") or 0.0)
            entry["spill_m3s"] += q_sp
            entry["max_rise_m"] = max(entry["max_rise_m"], r_sp)
            tag = f"{sp['reservoir']} ({q_sp:.0f} m³/s)"
            if len(entry["reservoirs"]) < 3:
                entry["reservoirs"].append(tag)
    except Exception:
        pass
    _headwater_no_downstream_spill = {
        "nawalapitiya",
        "peradeniya",
        "thaldena",
        "norwood",
        "deraniyagala",
        "kitulgala",
        "rathnapura",
        "ratnapura",
        "thawalama",
        "urawa",
        "holombuwa",
        "glencourse",
    }
    latest_by_gauge: dict[str, dict[str, Any]] = {}

    # Load Sri Lanka Navy FloodMS 7-day hydrograph trends & fresh open spill gate counts
    navy_trends_map: dict[str, dict[str, Any]] = {}
    navy_open_gates_by_dist: dict[str, int] = {}
    try:
        for tr in query_dicts("SELECT * FROM navy_river_trends_live"):
            st_k = _station_dedup_key(str(tr.get("station") or ""))
            if st_k:
                navy_trends_map[st_k] = tr
    except Exception:
        pass
    try:
        for nr in query_dicts("SELECT district, open_gates, observed_at FROM navy_reservoirs_live WHERE open_gates > 0"):
            d_k = str(nr.get("district") or "")
            obs_s = str(nr.get("observed_at") or "")
            if not d_k or not obs_s:
                continue
            try:
                obs_dt = datetime.fromisoformat(obs_s.replace("Z", "+00:00"))
                if obs_dt.tzinfo is None:
                    obs_dt = obs_dt.replace(tzinfo=timezone.utc)
                if (now - obs_dt).total_seconds() > 36 * 3600:
                    continue
            except Exception:
                continue
            navy_open_gates_by_dist[d_k] = navy_open_gates_by_dist.get(d_k, 0) + int(nr.get("open_gates") or 0)
    except Exception:
        pass

    # Load unified live upper-catchment ground rainfall per river basin (NBRO 251 + Met Dept 114 ARG + 24 Synoptic + Navy/Irrig)
    basin_ground_rain: dict[str, dict[str, Any]] = {}
    try:
        for br in query_dicts("SELECT * FROM basin_ground_rainfall_live"):
            bk = str(br.get("basin") or "").strip().lower()
            if bk:
                basin_ground_rain[bk] = br
    except Exception:
        pass

    arcgis_features: list[dict[str, Any]] = []
    try:
        r_g = httpx.get(
            ARCGIS_GAUGES_URL,
            params={
                "where": "1=1",
                "outFields": "basin,gauge,water_level,rain_fall,EditDate,CreationDate,alertpull,minorpull,majorpull",
                "orderByFields": "EditDate DESC",
                "resultRecordCount": 400,
                "f": "json",
            },
            timeout=25.0,
        )
        r_g.raise_for_status()
        arcgis_features = r_g.json().get("features", [])
    except Exception as exc:
        logger.warning("Irrigation Dept ArcGIS gauges failed (%s) — activating Navy FloodMS failover.", exc)

    # Build unified feature stream (Irrigation Dept primary, Navy FloodMS automatic failover)
    raw_station_records: list[dict[str, Any]] = []
    for feat in arcgis_features:
        a = feat.get("attributes", {})
        gauge = str(a.get("gauge") or "").strip()
        if not gauge:
            continue
        ts_ms = a.get("EditDate") or a.get("CreationDate")
        obs_iso = datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc).isoformat() if ts_ms else now.isoformat()
        lat, lon = station_coords.get(gauge.lower(), (None, None))
        raw_station_records.append(
            {
                "gauge": gauge,
                "basin": str(a.get("basin") or "").strip(),
                "lat": lat,
                "lon": lon,
                "water_level_m": _to_float(a.get("water_level")),
                "rain_mm": _to_float(a.get("rain_fall")),
                "alert": _to_float(a.get("alertpull")),
                "minor": _to_float(a.get("minorpull")),
                "major": _to_float(a.get("majorpull")),
                "observed_at": obs_iso,
                "ts_ms": ts_ms,
                "source": "Sri Lanka Irrigation Dept (ArcGIS) + Navy FloodMS Trends",
            }
        )

    # Compute recent Irrigation Dept ArcGIS water-level deltas (dual-source fallback if Navy lags ArcGIS)
    arcgis_series: dict[str, list[tuple[float, float]]] = {}
    for rec in raw_station_records:
        lvl_v = rec.get("water_level_m")
        ts_v = rec.get("ts_ms")
        if lvl_v is not None and ts_v is not None:
            arcgis_series.setdefault(_station_dedup_key(rec["gauge"]), []).append((float(ts_v), float(lvl_v)))
    arcgis_delta_map: dict[str, tuple[float, float]] = {}
    for st_k, pts in arcgis_series.items():
        if len(pts) >= 2:
            latest_ts, latest_lvl = pts[0]
            # Find oldest reading within ~30 hours of latest reading
            ref_ts, ref_lvl = pts[-1]
            for cand_ts, cand_lvl in pts[1:]:
                if (latest_ts - cand_ts) <= 30.0 * 3600.0 * 1000.0:
                    ref_ts, ref_lvl = cand_ts, cand_lvl
            dt_hrs = max(0.5, (latest_ts - ref_ts) / 3_600_000.0)
            if latest_ts > ref_ts:
                d_m = round(latest_lvl - ref_lvl, 3)
                arcgis_delta_map[st_k] = (d_m, round(d_m / dt_hrs, 4))

    # Failover or supplement with Navy FloodMS stations when ArcGIS is empty or missing stations
    seen_keys = {_station_dedup_key(r["gauge"]) for r in raw_station_records}
    for st_k, tr in navy_trends_map.items():
        if not arcgis_features or st_k not in seen_keys:
            raw_station_records.append(
                {
                    "gauge": str(tr.get("station") or ""),
                    "basin": str(tr.get("basin") or ""),
                    "lat": _to_float(tr.get("lat")),
                    "lon": _to_float(tr.get("lon")),
                    "water_level_m": _to_float(tr.get("water_level_m")),
                    "rain_mm": _to_float(tr.get("station_rain_mm")),
                    "alert": _to_float(tr.get("alert_level_m")),
                    "minor": _to_float(tr.get("minor_flood_m")),
                    "major": _to_float(tr.get("major_flood_m")),
                    "observed_at": str(tr.get("observed_at") or now.isoformat()),
                    "source": "Sri Lanka Navy FloodMS (floodms.navy.lk failover)",
                }
            )

    for rec in raw_station_records:
        gauge = rec["gauge"]
        g_low = gauge.lower()
        g_key = _station_dedup_key(gauge)
        basin = _normalize_basin_name(rec["basin"] or station_dmc_basin.get(g_low, ""))
        if not gauge or g_key in latest_by_gauge:
            continue

        level = rec["water_level_m"]
        rain = rec["rain_mm"]
        alert = rec["alert"]
        minor = rec["minor"]
        major = rec["major"]
        obs_iso = rec["observed_at"]
        lat, lon = rec["lat"], rec["lon"]
        if lat is None or lon is None:
            lat, lon = station_coords.get(g_low) or station_coords.get(g_low.replace("th", "t")) or station_coords.get(g_low.replace(" ", "")) or (None, None)
        # Snap gauge marker onto its true OSM river polyline so dots sit directly on the river
        lat, lon = _snap_gauge_to_river(lat, lon, basin, rivers_wgs, rivers_utm)
        dist = nearest_district(lat, lon)["name"] if lat is not None and lon is not None else "Colombo"
        r24_fc, r72_fc = fc_rain.get(dist, (0.0, 0.0))

        # Merge Navy FloodMS 7-day hydrograph momentum (rate of rise) + Irrigation Dept ArcGIS recent delta fallback
        tr = navy_trends_map.get(g_key, {})
        hydrograph_trend = str(tr.get("hydrograph_trend") or "Steady")
        delta_24h_m = float(tr.get("delta_24h_m") or 0.0)
        rate_hr = float(tr.get("rate_of_rise_m_per_hr") or 0.0)
        if g_key in arcgis_delta_map:
            arc_delta, arc_rate = arcgis_delta_map[g_key]
            if abs(delta_24h_m) < 0.05 and abs(arc_delta) >= 0.05:
                delta_24h_m = arc_delta
                rate_hr = arc_rate
            elif arc_delta > delta_24h_m + 0.10:
                # ArcGIS captured a fresher surge not yet reflected in Navy's 7-day chart
                delta_24h_m = arc_delta
                rate_hr = max(rate_hr, arc_rate)
            if delta_24h_m >= 0.15 and hydrograph_trend == "Steady":
                hydrograph_trend = "Rising"
            elif delta_24h_m <= -0.15 and hydrograph_trend == "Steady":
                hydrograph_trend = "Falling"
        peak_7d_m = _to_float(tr.get("peak_7d_m"))
        open_gates_dist = int(navy_open_gates_by_dist.get(dist, 0))
        if rain is None and tr.get("station_rain_mm") is not None:
            rain = _to_float(tr.get("station_rain_mm"))

        # Physically-bounded SCS-CN antecedent soil-moisture runoff + hydrograph momentum + spillway routing
        # Coupled with live upper-catchment ground rainfall (NBRO + Met Dept ARGs + Synoptic)
        bg = basin_ground_rain.get(basin.lower(), {})
        basin_p90_24h = float(bg.get("p90_rain_24h_mm") or 0.0)
        basin_max_24h = float(bg.get("max_rain_24h_mm") or 0.0)
        basin_gauges_n = int(bg.get("active_gauges") or 0)
        basin_wettest_st = str(bg.get("wettest_station") or "")

        stage_now = _classify_river_stage(level, alert, minor, major)
        sm_val = sm_by_dist.get(dist, 0.30)
        cn = max(65.0, min(92.0, 62.0 + sm_val * 68.0))
        s_ret = (25400.0 / cn) - 254.0
        ia = 0.2 * s_ret
        obs_catchment_rain = max(float(rain or 0.0), basin_p90_24h)
        eff_rain_24 = r24_fc + obs_catchment_rain * 0.30
        runoff_24_mm = ((eff_rain_24 - ia) ** 2 / (eff_rain_24 - ia + s_ret)) if eff_rain_24 > ia else 0.0
        eff_rain_72 = r72_fc + obs_catchment_rain * 0.30
        runoff_72_mm = ((eff_rain_72 - ia) ** 2 / (eff_rain_72 - ia + s_ret)) if eff_rain_72 > ia else 0.0

        # Add direct downstream stage contribution ONLY to downstream gauges (never headwaters above dams!)
        # and attenuate steady existing spills on falling/steady rivers so steady flow isn't double-counted.
        is_headwater = g_key in _headwater_no_downstream_spill
        basin_spill = {} if is_headwater else spill_by_basin.get(basin.lower(), {})
        upstream_spill_m3s = round(float(basin_spill.get("spill_m3s") or 0.0), 1)
        upstream_res_list = ", ".join(basin_spill.get("reservoirs") or [])
        gate_rise_m = 0.0 if is_headwater else min(0.8, open_gates_dist * 0.12)
        raw_spill_rise = max(float(basin_spill.get("max_rise_m") or 0.0), gate_rise_m)
        if delta_24h_m <= -0.10 and open_gates_dist == 0:
            # River is actively falling: steady operational spills are already in channel unless major emergency spill (>=250 m3/s)
            spillway_stage_rise_m = round(min(1.2, raw_spill_rise * 0.35), 2) if upstream_spill_m3s >= 250.0 else 0.0
        elif delta_24h_m < 0.15 and open_gates_dist == 0:
            spillway_stage_rise_m = round(min(1.4, raw_spill_rise * 0.40), 2) if upstream_spill_m3s >= 120.0 else 0.0
        else:
            spillway_stage_rise_m = round(min(2.0, raw_spill_rise), 2)
        spill_active = (spillway_stage_rise_m > 0.0) or (not is_headwater and open_gates_dist > 0)

        momentum_24_m = max(0.0, min(1.2, delta_24h_m * 0.35))
        est_rise_24_m = round(min(4.5, runoff_24_mm * 0.018 + spillway_stage_rise_m + momentum_24_m), 2)
        est_rise_72_m = round(min(6.5, runoff_72_mm * 0.014 + spillway_stage_rise_m * 0.85 + momentum_24_m * 0.5), 2)
        proj_level_24h = round(level + est_rise_24_m, 2) if level is not None else None
        proj_level_72h = round(level + est_rise_72_m, 2) if level is not None else None
        stage_24h = _classify_river_stage(proj_level_24h, alert, minor, major)
        stage_72h = _classify_river_stage(proj_level_72h, alert, minor, major)
        pct_to_minor = round((level / minor) * 100.0, 1) if (level is not None and minor and minor > 0) else None

        latest_by_gauge[g_key] = {
            "gauge": gauge,
            "basin": basin,
            "district": dist,
            "lat": lat,
            "lon": lon,
            "water_level_m": level,
            "station_rain_mm": rain,
            "alert_level_m": alert,
            "minor_flood_m": minor,
            "major_flood_m": major,
            "pct_of_minor_flood": pct_to_minor,
            "current_stage": stage_now,
            "hydrograph_trend": hydrograph_trend,
            "delta_24h_m": round(delta_24h_m, 2),
            "rate_of_rise_m_per_hr": round(rate_hr, 4),
            "peak_7d_m": peak_7d_m,
            "navy_open_gates_in_district": open_gates_dist,
            "basin_ground_rain_24h_mm": round(basin_p90_24h, 1),
            "basin_ground_rain_max_mm": round(basin_max_24h, 1),
            "basin_ground_gauges": basin_gauges_n,
            "basin_wettest_station": basin_wettest_st or None,
            "forecast_rain_24h_mm": r24_fc,
            "forecast_rain_72h_mm": r72_fc,
            "scs_runoff_24h_mm": round(runoff_24_mm, 1),
            "upstream_spill_active": spill_active,
            "upstream_spill_m3s": upstream_spill_m3s,
            "upstream_spilling_reservoirs": upstream_res_list,
            "spillway_stage_rise_m": spillway_stage_rise_m,
            "projected_level_24h_m": proj_level_24h,
            "projected_stage_24h": stage_24h,
            "projected_level_72h_m": proj_level_72h,
            "projected_stage_72h": stage_72h,
            "observed_at": obs_iso,
            "source": rec["source"],
        }

    consecutive_elev, quarantined_n = _apply_river_gauge_sensor_qc(latest_by_gauge, now)
    _apply_upstream_wave_routing(latest_by_gauge)
    qc_summary = _apply_multi_source_corroboration(latest_by_gauge, consecutive_elev, quarantined_n, now)
    rows = sorted(latest_by_gauge.values(), key=lambda x: x["pct_of_minor_flood"] or 0.0, reverse=True)
    p_out = settings.analytics_dir / "river_gauges_live.parquet"
    pd.DataFrame(rows).to_parquet(p_out, index=False)
    with get_duckdb(read_only=False) as conn:
        conn.execute(f"CREATE OR REPLACE TABLE river_gauges_live AS SELECT * FROM read_parquet('{p_out.as_posix()}')")

    return {
        "status": "success",
        "sensor_spikes_quarantined": quarantined_n,
        "corroborated_flood_alerts": qc_summary.get("corroborated_flood_alerts", 0),
        "irrigation_gauges_count": len(rows),
        "rivernet_status": rivernet_status,
        "rivernet_devices_count": rivernet_count,
    }


def ingest_irrigation_reservoirs() -> dict[str, Any]:
    """Ingest live Major/Medium reservoir daily storage from Irrigation Dept Google Sheet CSV."""
    now = datetime.now(timezone.utc)
    fc_rain = _get_forecast_rain_by_district()

    r = httpx.get(IRRIGATION_RESERVOIRS_CSV_URL, timeout=20.0, follow_redirects=True)
    r.raise_for_status()
    raw_rows = list(csv.reader(io.StringIO(r.text)))

    DISTRICT_ALIASES = {
        "Anuradapura": "Anuradhapura",
        "Moneragala": "Monaragala",
        "Nuwaraeliya": "Nuwara Eliya",
        "Mullativu": "Mullaitivu",
        "Hambanthota": "Hambantota",
        "Polonnaruva": "Polonnaruwa",
    }

    parsed: list[dict[str, Any]] = []
    for row in raw_rows[5:]:
        if len(row) < 13:
            continue
        no_str = row[0].strip()
        if not no_str.isdigit():
            continue
        name = row[1].strip()
        raw_dist = row[2].strip().title()
        # Skip district summary/total rows at the bottom of the sheet where col 2 is a reservoir count digit
        if not raw_dist or raw_dist.isdigit():
            continue
        district = DISTRICT_ALIASES.get(raw_dist, raw_dist)
        rng = row[3].strip().title()
        fsd_ft = _to_float(row[5])
        gross_cap_acft = _to_float(row[6])
        report_date = row[8].strip()
        depth_ft = _to_float(row[9])
        gross_storage_acft = _to_float(row[10])
        eff_storage_acft = _to_float(row[11])
        storage_pct = _to_float(row[12])
        if storage_pct is None:
            continue

        # Forecast 72h storage projection using catchment rainfall
        r24, r72 = fc_rain.get(district, (0.0, 0.0))
        est_gain_pct = round(min(12.0, r72 * 0.06), 1)
        proj_72h_pct = round(min(110.0, (storage_pct or 0.0) + est_gain_pct), 1) if storage_pct is not None else None
        spill_risk = (
            "Spilling / Full" if (storage_pct or 0) >= 98.0
            else "High Spill Risk" if (proj_72h_pct or 0) >= 95.0
            else "Watch" if (storage_pct or 0) >= 85.0
            else "Normal"
        )

        parsed.append(
            {
                "reservoir": name,
                "category": "Major",
                "district": district,
                "range": rng,
                "report_date": report_date,
                "fsd_ft": fsd_ft,
                "water_depth_ft": depth_ft,
                "gross_capacity_acft": gross_cap_acft,
                "gross_storage_acft": gross_storage_acft,
                "effective_storage_acft": eff_storage_acft,
                "storage_pct": storage_pct,
                "forecast_rain_72h_mm": r72,
                "projected_storage_72h_pct": proj_72h_pct,
                "spill_outlook": spill_risk,
                "source": "Sri Lanka Irrigation Dept (Water Management Branch Live Sheet)",
                "fetched_at": now.isoformat(),
            }
        )

    p_out = settings.analytics_dir / "irrigation_reservoirs_live.parquet"
    pd.DataFrame(parsed).to_parquet(p_out, index=False)
    with get_duckdb(read_only=False) as conn:
        conn.execute(f"CREATE OR REPLACE TABLE irrigation_reservoirs_live AS SELECT * FROM read_parquet('{p_out.as_posix()}')")

    return {"status": "success", "irrigation_reservoirs_count": len(parsed)}


def ingest_mahaweli_wms_pdf() -> dict[str, Any]:
    """Download & parse Mahaweli Authority Daily WMS PDF (48 reservoirs) + predict 24h/72h reservoir levels."""
    now = datetime.now(timezone.utc)
    fc_rain = _get_forecast_rain_by_district()

    pdf_path = settings.raw_dir / "mahaweli_wms_latest.pdf"
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    r = httpx.get(MAHAWELI_WMS_PDF_URL, timeout=25.0, follow_redirects=True)
    r.raise_for_status()
    pdf_path.write_bytes(r.content)

    reader = PdfReader(str(pdf_path))
    full_text = "\n".join(page.extract_text() or "" for page in reader.pages)

    date_match = re.search(r"LATEST STATUS OF RESERVOIRS\s+(\d{4}/\d{2}/\d{2})", full_text)
    report_date = date_match.group(1) if date_match else now.strftime("%Y/%m/%d")

    # Parse numbered reservoir rows: "<No> <Name> <GrossCapMCM> <GrossCapAcft> <Date> <WL_MSL> <StorMCM> <StorAcft> <Pct%>"
    row_re = re.compile(
        r"^(\d{1,2})\s+([A-Za-z][A-Za-z\s]+?)\s+([\d,.]+)\s+([\d,]+)\s+(\d{1,2}-[A-Za-z]{3})\s+([\d,.]+)\s+([\d,.]+)\s+([\d,]+)\s+(\d+)%(.*)$"
    )

    parsed: list[dict[str, Any]] = []
    for line in full_text.splitlines():
        line = " ".join(line.split())
        m = row_re.match(line)
        if not m:
            continue
        no_id = int(m.group(1))
        name = m.group(2).strip()
        gross_mcm = _to_float(m.group(3))
        obs_date = m.group(5).strip()
        wl_msl = _to_float(m.group(6))
        stor_mcm = _to_float(m.group(7))
        stor_pct = _to_float(m.group(9))
        tail = m.group(10).strip()

        # Parse tail tokens cleanly: [Command_ha, Command_Acs] [Rainfall_24h_mm or '-'] [Spill_m3s or '-'] [Spill_ft3s or '-']
        # Every active spill entry ends with exact pair (m3/s, ft3/s) where ft3/s ~= m3/s * 35.3147!
        tokens = [tok.replace(",", "") for tok in tail.split()]
        rain_24h = None
        spill_m3s = None
        remaining = list(tokens)

        if len(remaining) >= 2 and remaining[-1] == "-" and remaining[-2] == "-":
            # Explicitly no spilling ('- -')
            spill_m3s = 0.0
            remaining = remaining[:-2]
        elif len(remaining) >= 2:
            v_cfs = _to_float(remaining[-1])
            v_cms = _to_float(remaining[-2])
            if v_cms is not None and v_cfs is not None and v_cms > 0:
                expected_cfs = v_cms * 35.3147
                if abs(v_cfs - expected_cfs) <= max(2.5, expected_cfs * 0.04):
                    spill_m3s = round(v_cms, 2)
                    remaining = remaining[:-2]

        # Rainfall (mm) is the last token right before the spill columns (typically a decimal like 1.7, 0.4, 18.8, or '-')
        if remaining and remaining[-1] != "-":
            # Only treat as rainfall if it's a decimal (Command Area ha/Acs are integers)
            if "." in remaining[-1]:
                rain_24h = _to_float(remaining[-1])

        dist = MAHAWELI_CATCHMENT_DISTRICT.get(name, "Kandy")
        r24_fc, r72_fc = fc_rain.get(dist, (0.0, 0.0))

        # Predict 24h & 72h storage % based on live catchment forecast rainfall & current spilling
        inflow_24h_pct = min(6.0, r24_fc * 0.08)
        inflow_72h_pct = min(14.0, r72_fc * 0.07)
        outflow_24h_pct = 2.0 if (spill_m3s and spill_m3s > 0) else 0.4
        proj_24h = round(max(0.0, min(110.0, (stor_pct or 0.0) + inflow_24h_pct - outflow_24h_pct)), 1)
        proj_72h = round(max(0.0, min(110.0, (stor_pct or 0.0) + inflow_72h_pct - outflow_24h_pct * 2.5)), 1)

        if spill_m3s and spill_m3s > 0:
            spill_outlook = "Spilling Now"
        elif (stor_pct or 0) >= 98.0 or proj_24h >= 99.0:
            spill_outlook = "Imminent Spill Risk"
        elif proj_72h >= 93.0:
            spill_outlook = "High Spill Watch"
        else:
            spill_outlook = "Normal"

        parsed.append(
            {
                "no": no_id,
                "reservoir": name,
                "catchment_district": dist,
                "report_date": report_date,
                "obs_day": obs_date,
                "gross_capacity_mcm": gross_mcm,
                "water_level_msl": wl_msl,
                "storage_mcm": stor_mcm,
                "storage_pct": stor_pct,
                "rainfall_24h_mm": rain_24h,
                "spilling_m3s": spill_m3s,
                "forecast_rain_24h_mm": r24_fc,
                "forecast_rain_72h_mm": r72_fc,
                "projected_storage_24h_pct": proj_24h,
                "projected_storage_72h_pct": proj_72h,
                "spill_outlook": spill_outlook,
                "source": "Mahaweli Authority WMS Daily PDF",
                "fetched_at": now.isoformat(),
            }
        )

    p_out = settings.analytics_dir / "mahaweli_reservoirs_live.parquet"
    pd.DataFrame(parsed).to_parquet(p_out, index=False)
    with get_duckdb(read_only=False) as conn:
        conn.execute(f"CREATE OR REPLACE TABLE mahaweli_reservoirs_live AS SELECT * FROM read_parquet('{p_out.as_posix()}')")

    return {"status": "success", "report_date": report_date, "mahaweli_reservoirs_count": len(parsed)}


def run_all_hydrology_ingestion() -> dict[str, Any]:
    """Run all live Sri Lanka river gauge & reservoir ingestion jobs and log to SQLite."""
    started_at = datetime.now(timezone.utc)
    db = SessionLocal()
    job = ProcessingJob(
        job_name="hydrology_rivers_reservoirs_ingestion",
        dataset_slug="sri_lanka_hydrology_live",
        status="running",
        started_at=started_at,
    )
    db.add(job)
    db.commit()

    results: dict[str, Any] = {}
    errors: list[str] = []
    try:
        for key, fn, default_val in [
            ("navy_floodms", ingest_navy_floodms, {"status": "failed"}),
            ("rivers", ingest_river_gauges, {"status": "failed", "irrigation_gauges_count": 0, "rivernet_status": "error"}),
            ("irrigation_reservoirs", ingest_irrigation_reservoirs, {"status": "failed", "irrigation_reservoirs_count": 0}),
            ("mahaweli_wms", ingest_mahaweli_wms_pdf, {"status": "failed", "mahaweli_reservoirs_count": 0}),
        ]:
            try:
                results[key] = fn()
            except Exception as sub_exc:
                logger.warning("Hydrology sub-job %s failed (continuing others): %s", key, sub_exc)
                errors.append(f"{key}: {sub_exc}")
                results[key] = {**default_val, "error": str(sub_exc)}

        now = datetime.now(timezone.utc)
        for slug, name, provider in [
            ("irrigation_river_gauges", "Sri Lanka Irrigation Dept Manual River Water Levels", "Department of Irrigation (ArcGIS)"),
            ("navy_floodms_live", "Sri Lanka Navy FloodMS (18-Basin Trends, Open Gates & Incidents)", "Sri Lanka Navy (floodms.navy.lk)"),
            ("irrigation_reservoirs_live", "Sri Lanka Irrigation Dept Major & Medium Reservoirs", "Department of Irrigation (Water Management Branch)"),
            ("mahaweli_wms_reservoirs", "Mahaweli Authority Daily Reservoir Status (WMS PDF)", "Mahaweli Authority of Sri Lanka"),
            ("rivernet_telemetry", "RiverNet.lk Automated River Level Telemetry", "RiverNet.lk"),
        ]:
            ds = db.query(Dataset).filter_by(slug=slug).first()
            fresh = "fresh" if slug != "rivernet_telemetry" else results["rivers"].get("rivernet_status", "stale")
            if ds is None:
                db.add(
                    Dataset(
                        slug=slug,
                        name=name,
                        category="hydrology",
                        provider=provider,
                        license="Official Government Public Data",
                        native_resolution_m=100,
                        temporal_resolution="daily / hourly",
                        crs="EPSG:4326",
                        last_observed_at=now,
                        last_updated_at=now,
                        freshness_status=fresh,
                    )
                )
            else:
                ds.last_observed_at = now
                ds.last_updated_at = now
                ds.freshness_status = fresh

        total_rec = (
            int(results["rivers"].get("irrigation_gauges_count", 0))
            + int(results["irrigation_reservoirs"].get("irrigation_reservoirs_count", 0))
            + int(results["mahaweli_wms"].get("mahaweli_reservoirs_count", 0))
        )
        job.status = "success" if not errors else "partial"
        job.finished_at = now
        job.records_processed = total_rec
        job.error_message = "; ".join(errors) if errors else None
        job.details_json = json.dumps(results)
        db.commit()
        return results
    except Exception as exc:
        job.status = "failed"
        job.finished_at = datetime.now(timezone.utc)
        job.error_message = str(exc)
        db.commit()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    print(json.dumps(run_all_hydrology_ingestion(), indent=2))
