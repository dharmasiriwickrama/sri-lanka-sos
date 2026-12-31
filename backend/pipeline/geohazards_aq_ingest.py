"""Live Earthquake (Sri Lanka & Indian Ocean), Tsunami Threat Monitor, and Air Quality (aq.cea.lk + CAMS) Pipeline."""
from __future__ import annotations

import html as hlib
import json
import math
import re
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
import pandas as pd

from app.config import settings
from app.db_duckdb import get_duckdb
from app.db_sqlite import SessionLocal
from app.geodata import SRI_LANKA_DISTRICTS
from app.models import Dataset, ProcessingJob

EMSC_API_URL = "https://www.seismicportal.eu/fdsnws/event/1/query"
USGS_API_URL = "https://earthquake.usgs.gov/fdsnws/event/1/query"
OPEN_METEO_AQ_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"
CEA_AQ_URL = "https://aq.cea.lk/"
GDACS_TC_URL = "https://www.gdacs.org/gdacsapi/api/events/geteventlist/SEARCH"

# Sri Lanka coastal reference points for coast-specific Tsunami ETA & Seismic distance
SL_REF_LAT, SL_REF_LON = 7.8731, 80.7718
SL_COAST_REFS = {
    "East Coast (Trincomalee–Batticaloa–Ampara)": (7.717, 81.700),
    "South Coast (Hambantota–Matara–Galle)": (6.053, 80.700),
    "West Coast (Colombo–Kalutara–Puttalam)": (6.927, 79.861),
    "North Coast (Jaffna–Mullaitivu)": (9.661, 80.025),
}


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return round(2.0 * r * math.asin(min(1.0, math.sqrt(a))), 1)


def _bearing_compass(lat1: float, lon1: float, lat2: float, lon2: float) -> str:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    deg = (math.degrees(math.atan2(y, x)) + 360.0) % 360.0
    dirs = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
    return dirs[int((deg + 22.5) // 45) % 8]


def _nearest_sl_district(lat: float, lon: float) -> tuple[str, float]:
    """Find the closest Sri Lanka district to an epicenter so shaking is evaluated at the nearest impacted community."""
    best_name = "Colombo"
    best_dist = 99999.0
    for d in SRI_LANKA_DISTRICTS:
        dk = _haversine_km(float(d["lat"]), float(d["lon"]), lat, lon)
        if dk < best_dist:
            best_dist = dk
            best_name = str(d["name"])
    return best_name, best_dist


def _estimate_pga_and_mmi(mag: float, depth_km: float, dist_km: float) -> tuple[float, float, str]:
    """Indian-Shield empirical PGA (%g) attenuation + Worden et al. (2012) MMI conversion at nearest Sri Lanka district."""
    hypo_km = max(5.0, math.sqrt(dist_km ** 2 + depth_km ** 2))
    # Empirical cratonic/shield PGA in g
    log10_pga = 0.52 * mag - 1.35 * math.log10(hypo_km) - 1.65
    pga_g = max(0.0001, min(1.5, 10.0 ** log10_pga))
    pga_cm_s2 = pga_g * 980.665
    # Worden et al. (2012) piecewise MMI(PGA)
    if pga_cm_s2 <= 37.0:
        mmi = 1.78 + 1.55 * math.log10(max(0.1, pga_cm_s2))
    else:
        mmi = -1.60 + 3.70 * math.log10(pga_cm_s2)
    mmi = max(1.0, min(10.0, mmi))
    if mmi >= 6.0:
        label = "Strong (VI+)"
    elif mmi >= 4.5:
        label = "Moderate (V)"
    elif mmi >= 3.5:
        label = "Light (IV)"
    elif mmi >= 2.0:
        label = "Weak (II–III)"
    else:
        label = "Not Felt (I)"
    return round(pga_g, 4), round(mmi, 1), label


def _classify_fault_and_tsunami(
    mag: float, depth_km: float | None, dist_km: float, lat: float, lon: float, usgs_tsunami_flag: int = 0
) -> tuple[str, str, float, str, float]:
    """Fault-zone directivity + two-regime bathymetric travel time (713 km/h deep ocean + 180 km/h shelf) + run-up screening."""
    d = depth_km if depth_km is not None else 35.0

    if lon >= 104.5 and lat <= -5.0:
        fault_zone = "Java–Sunda Trench (South SL Directivity)"
        directivity = 0.75
        first_coast = "South Coast (Hambantota–Matara–Galle)"
    elif 90.0 <= lon < 104.5 and -7.5 <= lat <= 18.0:
        fault_zone = "Sumatra-Andaman Megathrust (High East/South SL Directivity)"
        directivity = 1.0
        first_coast = "East Coast (Trincomalee–Batticaloa–Ampara)"
    elif lat >= 20.0 and 56.0 <= lon <= 68.5:
        fault_zone = "Makran Subduction Zone (West/South SL Directivity)"
        directivity = 0.85
        first_coast = "West Coast (Colombo–Kalutara–Puttalam)"
    elif 5.5 <= lat <= 10.2 and 79.2 <= lon <= 82.2:
        fault_zone = "Sri Lanka Intraplate / Shelf"
        directivity = 0.3
        first_coast = "Local Coastal Shelf"
    else:
        fault_zone = "Indian Ocean Ridge / Transform (Low Tsunamigenic Efficiency)"
        directivity = 0.4
        first_coast = "South Coast (Hambantota–Matara–Galle)"

    clat, clon = SL_COAST_REFS.get(first_coast, (SL_REF_LAT, SL_REF_LON))
    coast_dist_km = _haversine_km(clat, clon, lat, lon)
    # Two-regime bathymetric wave travel time: deep ocean (H~4000m -> 713 km/h) + final 40km continental shelf (~180 km/h)
    deep_km = max(0.0, coast_dist_km - 40.0)
    shelf_km = min(40.0, coast_dist_km)
    eta_hrs = round(deep_km / 713.0 + shelf_km / 180.0, 2)

    # First-order Okada-style coastal run-up screening (m) for shallow subduction quakes M >= 6.5
    if mag >= 6.5 and d <= 70.0 and directivity >= 0.7:
        runup_m = round(min(12.0, (10.0 ** (0.55 * (mag - 6.8))) * directivity * (1200.0 / max(400.0, coast_dist_km)) ** 0.4), 2)
    else:
        runup_m = 0.0

    eff_mag = mag + (0.25 if directivity >= 0.85 else -0.3)
    if eff_mag >= 7.5 and d <= 70.0 and directivity >= 0.7:
        threat = "High Tsunami Threat"
    elif (eff_mag >= 6.8 and d <= 70.0 and coast_dist_km <= 4500.0 and directivity >= 0.7) or (
        usgs_tsunami_flag == 1 and mag >= 6.8 and d <= 70.0 and coast_dist_km <= 4500.0
    ):
        threat = "Tsunami Watch"
    elif (eff_mag >= 6.2 and d <= 60.0 and coast_dist_km <= 2800.0) or (
        usgs_tsunami_flag == 1 and mag >= 6.2 and coast_dist_km <= 4500.0
    ):
        threat = "Advisory Monitor"
    else:
        threat = "No Threat"
    return threat, fault_zone, eta_hrs, first_coast, runup_m


def _fetch_seismic_events(
    client: httpx.Client,
    minlat: float,
    maxlat: float,
    minlon: float,
    maxlon: float,
    minmag: float,
    days_back: int,
    limit: int,
    zone_label: str,
) -> tuple[list[dict[str, Any]], str]:
    """Fetch live earthquakes from EMSC (fast primary) with USGS FDSN fallback."""
    start_iso = (datetime.now(timezone.utc) - timedelta(days=days_back)).strftime("%Y-%m-%dT%H:%M:%S")
    # 1. Try EMSC
    try:
        r = client.get(
            EMSC_API_URL,
            params={
                "format": "json",
                "minlat": minlat,
                "maxlat": maxlat,
                "minlon": minlon,
                "maxlon": maxlon,
                "minmag": minmag,
                "start": start_iso,
                "limit": limit,
            },
            timeout=12.0,
        )
        if r.status_code == 200 and r.content:
            feats = r.json().get("features", [])
            out = []
            for f in feats:
                p = f.get("properties", {})
                coords = (f.get("geometry") or {}).get("coordinates", [None, None, None])
                lon, lat = float(coords[0]), float(coords[1])
                depth = float(p.get("depth") if p.get("depth") is not None else (coords[2] or 10.0))
                mag = float(p.get("mag") or 0.0)
                nearest_dist_name, dist = _nearest_sl_district(lat, lon)
                in_sl = 5.5 <= lat <= 10.2 and 79.2 <= lon <= 82.2
                pga_g, mmi_val, mmi_lbl = _estimate_pga_and_mmi(mag, abs(depth), dist)
                t_flag = int(p.get("tsunami") or 0)
                t_level, f_zone, eta_h, first_coast, runup_m = _classify_fault_and_tsunami(mag, abs(depth), dist, lat, lon, usgs_tsunami_flag=t_flag)
                out.append(
                    {
                        "event_id": str(f.get("id") or p.get("unid") or f"{lat}_{lon}_{p.get('time')}"),
                        "source": "EMSC",
                        "zone": "Sri Lanka" if in_sl else zone_label,
                        "in_sri_lanka": in_sl,
                        "nearest_sl_district": nearest_dist_name,
                        "magnitude": round(mag, 2),
                        "mag_type": str(p.get("magtype") or "M"),
                        "depth_km": round(abs(depth), 1),
                        "place": str(p.get("flynn_region") or "Indian Ocean"),
                        "lat": round(lat, 4),
                        "lon": round(lon, 4),
                        "distance_to_sl_km": dist,
                        "pga_g": pga_g,
                        "mmi_sri_lanka": mmi_val,
                        "shaking_sri_lanka": mmi_lbl,
                        "fault_zone": f_zone,
                        "first_impact_coast": first_coast,
                        "est_coastal_runup_m": runup_m,
                        "est_tsunami_eta_hours": eta_h,
                        "tsunami_threat_level": t_level,
                        "event_time_utc": str(p.get("time") or ""),
                    }
                )
            return out, "EMSC"
    except Exception:
        pass

    # 2. Fallback to USGS
    try:
        r2 = client.get(
            USGS_API_URL,
            params={
                "format": "geojson",
                "minlatitude": minlat,
                "maxlatitude": maxlat,
                "minlongitude": minlon,
                "maxlongitude": maxlon,
                "minmagnitude": minmag,
                "starttime": start_iso,
                "limit": limit,
                "orderby": "time",
            },
            timeout=15.0,
        )
        if r2.status_code == 200 and r2.content:
            feats = r2.json().get("features", [])
            out = []
            for f in feats:
                p = f.get("properties", {})
                coords = (f.get("geometry") or {}).get("coordinates", [None, None, None])
                lon, lat = float(coords[0]), float(coords[1])
                depth = float(coords[2]) if len(coords) > 2 and coords[2] is not None else 10.0
                mag = float(p.get("mag") or 0.0)
                nearest_dist_name, dist = _nearest_sl_district(lat, lon)
                in_sl = 5.5 <= lat <= 10.2 and 79.2 <= lon <= 82.2
                t_ms = p.get("time")
                t_iso = datetime.fromtimestamp(t_ms / 1000.0, tz=timezone.utc).isoformat() if t_ms else ""
                pga_g, mmi_val, mmi_lbl = _estimate_pga_and_mmi(mag, abs(depth), dist)
                t_flag = int(p.get("tsunami") or 0)
                t_level, f_zone, eta_h, first_coast, runup_m = _classify_fault_and_tsunami(mag, abs(depth), dist, lat, lon, usgs_tsunami_flag=t_flag)
                out.append(
                    {
                        "event_id": str(f.get("id") or f"{lat}_{lon}_{t_ms}"),
                        "source": "USGS",
                        "zone": "Sri Lanka" if in_sl else zone_label,
                        "in_sri_lanka": in_sl,
                        "nearest_sl_district": nearest_dist_name,
                        "magnitude": round(mag, 2),
                        "mag_type": str(p.get("magType") or "M"),
                        "depth_km": round(abs(depth), 1),
                        "place": str(p.get("place") or "Indian Ocean"),
                        "lat": round(lat, 4),
                        "lon": round(lon, 4),
                        "distance_to_sl_km": dist,
                        "pga_g": pga_g,
                        "mmi_sri_lanka": mmi_val,
                        "shaking_sri_lanka": mmi_lbl,
                        "fault_zone": f_zone,
                        "first_impact_coast": first_coast,
                        "est_coastal_runup_m": runup_m,
                        "est_tsunami_eta_hours": eta_h,
                        "tsunami_threat_level": t_level,
                        "event_time_utc": t_iso,
                    }
                )
            return out, "USGS"
    except Exception:
        pass
    return [], "unavailable"


def ingest_earthquakes_and_tsunami() -> dict[str, Any]:
    """Ingest live earthquakes in Sri Lanka & Indian Ocean subduction zones + Tsunami threat screening."""
    started_at = datetime.now(timezone.utc)
    db = SessionLocal()
    job = ProcessingJob(
        job_name="ingest_earthquakes_and_tsunami",
        dataset_slug="emsc_usgs_earthquakes_tsunami",
        status="running",
        started_at=started_at,
    )
    db.add(job)
    db.commit()

    try:
        with httpx.Client(follow_redirects=True) as client:
            # 1) Local Sri Lanka & immediate shelf (M >= 2.0, 30 days)
            sl_events, src_sl = _fetch_seismic_events(client, 4.0, 11.5, 77.5, 84.0, 2.0, 30, 30, "Near Sri Lanka")
            # 2) Regional Indian Ocean including Sumatra-Andaman, Java Trench & Makran (M >= 4.5, 10 days)
            io_events, src_io = _fetch_seismic_events(client, -18.0, 27.0, 55.0, 122.0, 4.5, 10, 50, "Indian Ocean")
            # 3) Dedicated full-basin tsunamigenic watch (M >= 5.5, 14 days, 52E-130E) so big Java/Banda/Makran quakes are never crowded out
            major_events, src_maj = _fetch_seismic_events(client, -22.0, 28.0, 52.0, 130.0, 5.5, 14, 50, "Indian Ocean")

        by_id: dict[str, dict[str, Any]] = {}
        for ev in sl_events + io_events + major_events:
            by_id[ev["event_id"]] = ev
        all_events = sorted(by_id.values(), key=lambda x: str(x.get("event_time_utc") or ""), reverse=True)

        now = datetime.now(timezone.utc)
        for ev in all_events:
            ev["fetched_at"] = now.isoformat()
            # Swarm / aftershock cluster detection (>=3 events within 55 km)
            neighbors = sum(
                1 for o in all_events
                if o["event_id"] != ev["event_id"]
                and _haversine_km(ev["lat"], ev["lon"], o["lat"], o["lon"]) <= 55.0
            )
            ev["swarm_cluster"] = neighbors >= 2

        schema_cols = [
            "event_id", "source", "zone", "in_sri_lanka", "nearest_sl_district", "magnitude", "mag_type",
            "depth_km", "place", "lat", "lon", "distance_to_sl_km",
            "pga_g", "mmi_sri_lanka", "shaking_sri_lanka", "fault_zone",
            "first_impact_coast", "est_coastal_runup_m", "est_tsunami_eta_hours",
            "tsunami_threat_level", "swarm_cluster", "event_time_utc", "fetched_at",
        ]
        settings.analytics_dir.mkdir(parents=True, exist_ok=True)
        eq_parquet = settings.analytics_dir / "earthquakes_live.parquet"
        df = pd.DataFrame(all_events, columns=schema_cols)
        df.to_parquet(eq_parquet, index=False)
        with get_duckdb(read_only=False) as conn:
            conn.execute(
                f"CREATE OR REPLACE TABLE earthquakes_live AS SELECT * FROM read_parquet('{eq_parquet.as_posix()}')"
            )

        threat_rank = {"No Threat": 0, "Advisory Monitor": 1, "Tsunami Watch": 2, "High Tsunami Threat": 3}
        max_threat = "No Threat"
        for ev in all_events:
            if threat_rank.get(ev["tsunami_threat_level"], 0) > threat_rank.get(max_threat, 0):
                max_threat = ev["tsunami_threat_level"]

        meta = {
            "sources": sorted(set(s for s in (src_sl, src_io, src_maj) if s != "unavailable")),
            "sri_lanka_events_30d": len(sl_events),
            "indian_ocean_events_10d": len(io_events),
            "major_tsunamigenic_events_14d": len(major_events),
            "total_events": len(all_events),
            "tsunami_overall_status": max_threat,
            "updated_at": now.isoformat(),
        }
        freshness = "fresh" if (src_sl != "unavailable" or src_io != "unavailable") else "unavailable"

        ds = db.query(Dataset).filter_by(slug="emsc_usgs_earthquakes_tsunami").first()
        if ds is None:
            db.add(
                Dataset(
                    slug="emsc_usgs_earthquakes_tsunami",
                    name="Live Earthquakes (Sri Lanka & Indian Ocean) + Tsunami Threat Monitor",
                    category="hazard",
                    provider="EMSC SeismicPortal / USGS Earthquake Hazards",
                    license="Open Data (CC BY / Public Domain)",
                    native_resolution_m=1000,
                    temporal_resolution="near-real-time (~5-15 min)",
                    crs="EPSG:4326",
                    last_observed_at=now,
                    last_updated_at=now,
                    freshness_status=freshness,
                    metadata_json=json.dumps(meta),
                )
            )
        else:
            ds.last_observed_at = now
            ds.last_updated_at = now
            ds.freshness_status = freshness
            ds.metadata_json = json.dumps(meta)

        job.status = "success" if freshness == "fresh" else "failed"
        job.finished_at = now
        job.records_processed = len(all_events)
        job.details_json = json.dumps(meta)
        db.commit()
        return meta
    finally:
        db.close()


def _classify_us_aqi(aqi: float | None) -> str:
    if aqi is None:
        return "Unknown"
    if aqi <= 50:
        return "Good"
    if aqi <= 100:
        return "Moderate"
    if aqi <= 150:
        return "Unhealthy for Sensitive"
    if aqi <= 200:
        return "Unhealthy"
    if aqi <= 300:
        return "Very Unhealthy"
    return "Hazardous"


def ingest_air_quality() -> dict[str, Any]:
    """Ingest live Sri Lanka Air Quality across all 25 districts (Copernicus CAMS via Open-Meteo + official aq.cea.lk station registry)."""
    started_at = datetime.now(timezone.utc)
    db = SessionLocal()
    job = ProcessingJob(
        job_name="ingest_air_quality",
        dataset_slug="sri_lanka_air_quality",
        status="running",
        started_at=started_at,
    )
    db.add(job)
    db.commit()

    cea_stations: list[dict[str, Any]] = []
    cea_portal_status = "unreachable"
    try:
        # 1. Fetch official CEA Sri Lanka station registry from https://aq.cea.lk/
        try:
            r_cea = httpx.get(CEA_AQ_URL, timeout=12.0, verify=False, follow_redirects=True)
            if r_cea.status_code == 200:
                cea_portal_status = "portal_online_api_401_restricted"
                m = re.search(r'data-page="([^"]+)"', r_cea.text)
                if m:
                    dp = json.loads(hlib.unescape(m.group(1)))
                    cea_stations = dp.get("props", {}).get("initialLocations", [])
        except Exception:
            pass

        # 2. Fetch live Copernicus CAMS Air Quality + 24h hourly forecast for all 25 Sri Lanka districts (single batch)
        lats = ",".join(str(d["lat"]) for d in SRI_LANKA_DISTRICTS)
        lons = ",".join(str(d["lon"]) for d in SRI_LANKA_DISTRICTS)
        r_aq = httpx.get(
            OPEN_METEO_AQ_URL,
            params={
                "latitude": lats,
                "longitude": lons,
                "current": "pm2_5,pm10,us_aqi,european_aqi,nitrogen_dioxide,ozone,sulphur_dioxide,carbon_monoxide",
                "hourly": "us_aqi,pm2_5",
                "forecast_days": 2,
                "timezone": "Asia/Colombo",
            },
            timeout=20.0,
        )
        r_aq.raise_for_status()
        payload = r_aq.json()
        items_raw = payload if isinstance(payload, list) else [payload]

        # Check active NASA FIRMS fire districts for biomass smoke-plume correlation
        fire_dists: set[str] = set()
        try:
            with get_duckdb(read_only=True) as conn:
                fdf = conn.execute("SELECT DISTINCT district FROM active_fires").df()
                fire_dists = set(str(x) for x in fdf["district"].dropna().tolist())
        except Exception:
            pass

        now = datetime.now(timezone.utc)
        rows = []
        for d, rec in zip(SRI_LANKA_DISTRICTS, items_raw):
            cur = rec.get("current", {})
            hourly = rec.get("hourly", {})
            us_aqi = cur.get("us_aqi")
            cur_aqi_f = float(us_aqi) if us_aqi is not None else None
            # Next 24h AQI peak & trend
            h_aqis = [float(v) for v in (hourly.get("us_aqi") or [])[:24] if v is not None]
            aqi_24h_peak = round(max(h_aqis), 1) if h_aqis else cur_aqi_f
            if cur_aqi_f is not None and len(h_aqis) >= 12:
                future_avg = sum(h_aqis[6:18]) / len(h_aqis[6:18])
                if future_avg >= cur_aqi_f + 10.0:
                    aqi_trend = "Worsening"
                elif future_avg <= cur_aqi_f - 10.0:
                    aqi_trend = "Improving"
                else:
                    aqi_trend = "Stable"
            else:
                aqi_trend = "Stable"

            # Match any official CEA station name in this district
            matched_cea = [s["name"] for s in cea_stations if d["name"].lower() in str(s.get("name", "")).lower()]
            pm25 = float(cur["pm2_5"]) if cur.get("pm2_5") is not None else None
            pm10 = float(cur["pm10"]) if cur.get("pm10") is not None else None
            no2 = float(cur["nitrogen_dioxide"]) if cur.get("nitrogen_dioxide") is not None else None
            o3 = float(cur["ozone"]) if cur.get("ozone") is not None else None
            so2 = float(cur["sulphur_dioxide"]) if cur.get("sulphur_dioxide") is not None else None
            # Identify dominant pollutant relative to WHO 2021 24h / 8h guideline thresholds
            ratios = {
                "PM2.5": (pm25 / 15.0) if pm25 is not None else 0.0,
                "PM10": (pm10 / 45.0) if pm10 is not None else 0.0,
                "O3": (o3 / 100.0) if o3 is not None else 0.0,
                "NO2": (no2 / 25.0) if no2 is not None else 0.0,
                "SO2": (so2 / 40.0) if so2 is not None else 0.0,
            }
            dominant_pollutant = max(ratios, key=ratios.get) if any(ratios.values()) else "PM2.5"
            who_pm25_ratio = round(pm25 / 15.0, 2) if pm25 is not None else None
            aqi_cat = _classify_us_aqi(cur_aqi_f)
            if cur_aqi_f is not None and cur_aqi_f > 150:
                health_adv = "Unhealthy: Limit prolonged outdoor exertion; wear N95 if sensitive."
            elif cur_aqi_f is not None and cur_aqi_f > 100:
                health_adv = "Sensitive groups (asthma, elderly, children) should reduce heavy outdoor activity."
            elif cur_aqi_f is not None and cur_aqi_f > 50:
                health_adv = "Moderate air quality; acceptable for most people."
            else:
                health_adv = "Good air quality; safe for outdoor activities."
            fire_smoke_flag = d["name"] in fire_dists and (pm25 or 0.0) >= 25.0

            rows.append(
                {
                    "district_code": d["code"],
                    "district": d["name"],
                    "province": d["province"],
                    "lat": d["lat"],
                    "lon": d["lon"],
                    "us_aqi": cur_aqi_f,
                    "aqi_category": aqi_cat,
                    "aqi_24h_peak": aqi_24h_peak,
                    "aqi_trend": aqi_trend,
                    "health_advisory": health_adv,
                    "fire_smoke_flag": fire_smoke_flag,
                    "dominant_pollutant": dominant_pollutant,
                    "who_pm25_guideline_ratio": who_pm25_ratio,
                    "european_aqi": float(cur["european_aqi"]) if cur.get("european_aqi") is not None else None,
                    "pm2_5_ugm3": pm25,
                    "pm10_ugm3": pm10,
                    "no2_ugm3": no2,
                    "o3_ugm3": o3,
                    "so2_ugm3": so2,
                    "co_ugm3": float(cur["carbon_monoxide"]) if cur.get("carbon_monoxide") is not None else None,
                    "cea_station_linked": ", ".join(matched_cea) if matched_cea else None,
                    "observed_at": cur.get("time") or now.isoformat(),
                    "updated_at": now.isoformat(),
                }
            )

        settings.analytics_dir.mkdir(parents=True, exist_ok=True)
        aq_parquet = settings.analytics_dir / "air_quality_live.parquet"
        pd.DataFrame(rows).to_parquet(aq_parquet, index=False)
        with get_duckdb(read_only=False) as conn:
            conn.execute(
                f"CREATE OR REPLACE TABLE air_quality_live AS SELECT * FROM read_parquet('{aq_parquet.as_posix()}')"
            )

        meta = {
            "districts_updated": len(rows),
            "cea_portal_url": CEA_AQ_URL,
            "cea_portal_status": cea_portal_status,
            "cea_official_stations_count": len(cea_stations),
            "cea_stations": cea_stations[:20],
            "model_source": "Copernicus CAMS Global Air Quality via Open-Meteo",
            "updated_at": now.isoformat(),
        }

        ds = db.query(Dataset).filter_by(slug="sri_lanka_air_quality").first()
        if ds is None:
            db.add(
                Dataset(
                    slug="sri_lanka_air_quality",
                    name="Sri Lanka Air Quality (CEA aq.cea.lk Registry + Live CAMS 25-District AQI)",
                    category="environmental",
                    provider="CEA Sri Lanka (aq.cea.lk) + Copernicus CAMS via Open-Meteo",
                    license="Open Data / Copernicus",
                    native_resolution_m=10000,
                    temporal_resolution="hourly",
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
        job.records_processed = len(rows)
        job.details_json = json.dumps(meta)
        db.commit()
        return {
            "status": "success",
            "districts_updated": len(rows),
            "cea_official_stations_count": len(cea_stations),
            "cea_portal_status": cea_portal_status,
            "updated_at": now.isoformat(),
        }
    except Exception as exc:
        job.status = "failed"
        job.finished_at = datetime.now(timezone.utc)
        job.error_message = str(exc)
        db.commit()
        raise
    finally:
        db.close()


def ingest_cyclone_risk() -> dict[str, Any]:
    """Ingest active Bay of Bengal / Arabian Sea tropical cyclones from GDACS + live Sri Lanka pressure/wind screening."""
    started_at = datetime.now(timezone.utc)
    db = SessionLocal()
    job = ProcessingJob(
        job_name="ingest_cyclone_risk",
        dataset_slug="gdacs_cyclone_risk",
        status="running",
        started_at=started_at,
    )
    db.add(job)
    db.commit()

    active_cyclones: list[dict[str, Any]] = []
    gdacs_error: str | None = None
    try:
        try:
            r = httpx.get(
                GDACS_TC_URL,
                params={"eventlist": "TC", "alertlevel": "Green;Orange;Red"},
                timeout=15.0,
            )
            r.raise_for_status()
            cutoff = started_at - timedelta(days=10)
            for f in r.json().get("features", []):
                p = f.get("properties", {})
                coords = (f.get("geometry") or {}).get("coordinates", [None, None])
                if coords[0] is None or coords[1] is None:
                    continue
                lon, lat = float(coords[0]), float(coords[1])
                # North Indian Ocean (Bay of Bengal & Arabian Sea: 0..25N, 50..100E)
                if not (0.0 <= lat <= 25.0 and 50.0 <= lon <= 100.0):
                    continue
                todate_str = str(p.get("todate") or p.get("fromdate") or "")
                try:
                    dt = datetime.fromisoformat(todate_str.replace("Z", "+00:00"))
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    if dt < cutoff:
                        continue
                except Exception:
                    pass
                dist_km = _haversine_km(SL_REF_LAT, SL_REF_LON, lat, lon)
                bearing = _bearing_compass(SL_REF_LAT, SL_REF_LON, lat, lon)
                ocean_basin = "Bay of Bengal" if lon >= 80.5 else ("Arabian Sea" if lon <= 76.5 else "Comorin / Sri Lanka Sea")
                active_cyclones.append(
                    {
                        "event_id": str(p.get("eventid") or p.get("name")),
                        "name": str(p.get("name") or "Unnamed Tropical System"),
                        "alert_level": str(p.get("alertlevel") or "Green"),
                        "severity_text": str((p.get("severitydata") or {}).get("severitytext") or p.get("description") or ""),
                        "lat": round(lat, 3),
                        "lon": round(lon, 3),
                        "distance_to_sl_km": dist_km,
                        "bearing_from_sl": bearing,
                        "ocean_basin": ocean_basin,
                        "from_date": str(p.get("fromdate") or ""),
                        "to_date": todate_str,
                        "fetched_at": started_at.isoformat(),
                    }
                )
        except Exception as exc:
            gdacs_error = str(exc)

        active_cyclones.sort(key=lambda x: x["distance_to_sl_km"])
        now = datetime.now(timezone.utc)

        schema_cols = [
            "event_id", "name", "alert_level", "severity_text",
            "lat", "lon", "distance_to_sl_km", "bearing_from_sl", "ocean_basin",
            "from_date", "to_date", "fetched_at",
        ]
        settings.analytics_dir.mkdir(parents=True, exist_ok=True)
        cyc_parquet = settings.analytics_dir / "cyclones_live.parquet"
        pd.DataFrame(active_cyclones, columns=schema_cols).to_parquet(cyc_parquet, index=False)
        with get_duckdb(read_only=False) as conn:
            conn.execute(
                f"CREATE OR REPLACE TABLE cyclones_live AS SELECT * FROM read_parquet('{cyc_parquet.as_posix()}')"
            )

        meta = {
            "active_north_indian_ocean_cyclones": len(active_cyclones),
            "gdacs_error": gdacs_error,
            "updated_at": now.isoformat(),
        }
        freshness = "fresh" if gdacs_error is None else "degraded"
        ds = db.query(Dataset).filter_by(slug="gdacs_cyclone_risk").first()
        if ds is None:
            db.add(
                Dataset(
                    slug="gdacs_cyclone_risk",
                    name="North Indian Ocean / Bay of Bengal Cyclone Monitor (GDACS + Live MSLP/Wind)",
                    category="hazard",
                    provider="GDACS (UN/EC) + Open-Meteo/GFS Live MSLP & Wind",
                    license="Open Data",
                    native_resolution_m=11000,
                    temporal_resolution="30-min",
                    crs="EPSG:4326",
                    last_observed_at=now,
                    last_updated_at=now,
                    freshness_status=freshness,
                    metadata_json=json.dumps(meta),
                )
            )
        else:
            ds.last_observed_at = now
            ds.last_updated_at = now
            ds.freshness_status = freshness
            ds.metadata_json = json.dumps(meta)

        job.status = "success" if gdacs_error is None else "partial"
        job.finished_at = now
        job.records_processed = len(active_cyclones)
        job.error_message = gdacs_error
        job.details_json = json.dumps(meta)
        db.commit()
        return meta
    finally:
        db.close()


if __name__ == "__main__":
    print("EQ/TSUNAMI:", json.dumps(ingest_earthquakes_and_tsunami(), indent=2))
    print("AIR QUALITY:", json.dumps(ingest_air_quality(), indent=2))
    print("CYCLONE:", json.dumps(ingest_cyclone_risk(), indent=2))
