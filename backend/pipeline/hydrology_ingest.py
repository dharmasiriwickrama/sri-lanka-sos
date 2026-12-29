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
from datetime import datetime, timezone
from typing import Any

import httpx
import pandas as pd
from pypdf import PdfReader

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

    # 2. Fetch Irrigation Dept hydrostation coordinates
    station_coords: dict[str, tuple[float, float]] = {}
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
            "SELECT reservoir, district, receiving_river_basin, storage_pct, spill_m3s, est_downstream_rise_m, spill_status "
            "FROM reservoir_spillway_live WHERE spill_risk_score >= 80 OR spill_m3s > 0 OR est_downstream_rise_m > 0"
        ):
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
            tag = f"{sp['reservoir']} ({q_sp:.0f} m³/s)" if q_sp > 0 else f"{sp['reservoir']} ({sp['storage_pct']}%)"
            if len(entry["reservoirs"]) < 3:
                entry["reservoirs"].append(tag)
    except Exception:
        pass
    for tbl in ("irrigation_reservoirs_live", "mahaweli_reservoirs_live"):
        try:
            for rr in query_dicts(f"SELECT district, storage_pct FROM {tbl} WHERE storage_pct >= 95.0"):
                if rr.get("district"):
                    spilling_dists.add(str(rr["district"]))
        except Exception:
            pass
    latest_by_gauge: dict[str, dict[str, Any]] = {}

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
    for feat in r_g.json().get("features", []):
        a = feat.get("attributes", {})
        gauge = str(a.get("gauge") or "").strip()
        basin = str(a.get("basin") or "").strip()
        if not gauge or gauge in latest_by_gauge:
            continue

        level = _to_float(a.get("water_level"))
        rain = _to_float(a.get("rain_fall"))
        alert = _to_float(a.get("alertpull"))
        minor = _to_float(a.get("minorpull"))
        major = _to_float(a.get("majorpull"))
        ts_ms = a.get("EditDate") or a.get("CreationDate")
        obs_iso = datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc).isoformat() if ts_ms else now.isoformat()

        lat, lon = station_coords.get(gauge.lower(), (None, None))
        dist = nearest_district(lat, lon)["name"] if lat is not None and lon is not None else "Colombo"
        r24_fc, r72_fc = fc_rain.get(dist, (0.0, 0.0))

        # Physically-bounded SCS-CN antecedent soil-moisture runoff + upstream reservoir spillway release routing
        stage_now = _classify_river_stage(level, alert, minor, major)
        sm_val = sm_by_dist.get(dist, 0.30)
        cn = max(65.0, min(92.0, 62.0 + sm_val * 68.0))
        s_ret = (25400.0 / cn) - 254.0
        ia = 0.2 * s_ret
        eff_rain_24 = r24_fc + (rain or 0.0) * 0.25
        runoff_24_mm = ((eff_rain_24 - ia) ** 2 / (eff_rain_24 - ia + s_ret)) if eff_rain_24 > ia else 0.0
        eff_rain_72 = r72_fc + (rain or 0.0) * 0.25
        runoff_72_mm = ((eff_rain_72 - ia) ** 2 / (eff_rain_72 - ia + s_ret)) if eff_rain_72 > ia else 0.0

        # Add direct downstream stage contribution from upstream spilling reservoirs on the same river basin
        basin_spill = spill_by_basin.get(basin.lower(), {})
        upstream_spill_m3s = round(float(basin_spill.get("spill_m3s") or 0.0), 1)
        upstream_res_list = ", ".join(basin_spill.get("reservoirs") or [])
        spillway_stage_rise_m = round(min(2.2, float(basin_spill.get("max_rise_m") or 0.0)), 2)
        spill_active = bool(basin_spill) or (dist in spilling_dists)

        est_rise_24_m = round(min(4.5, runoff_24_mm * 0.018 + spillway_stage_rise_m), 2)
        est_rise_72_m = round(min(6.5, runoff_72_mm * 0.014 + spillway_stage_rise_m * 0.85), 2)
        proj_level_24h = round(level + est_rise_24_m, 2) if level is not None else None
        proj_level_72h = round(level + est_rise_72_m, 2) if level is not None else None
        stage_24h = _classify_river_stage(proj_level_24h, alert, minor, major)
        stage_72h = _classify_river_stage(proj_level_72h, alert, minor, major)
        pct_to_minor = round((level / minor) * 100.0, 1) if (level is not None and minor and minor > 0) else None

        latest_by_gauge[gauge] = {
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
            "source": "Sri Lanka Irrigation Dept (ArcGIS gauges_2_view)",
        }

    rows = sorted(latest_by_gauge.values(), key=lambda x: x["pct_of_minor_flood"] or 0.0, reverse=True)
    p_out = settings.analytics_dir / "river_gauges_live.parquet"
    pd.DataFrame(rows).to_parquet(p_out, index=False)
    with get_duckdb(read_only=False) as conn:
        conn.execute(f"CREATE OR REPLACE TABLE river_gauges_live AS SELECT * FROM read_parquet('{p_out.as_posix()}')")

    return {
        "status": "success",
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

        # Extract optional 24h rainfall and spilling m3/s from tail tokens
        nums = re.findall(r"\d+(?:\.\d+)?", tail)
        rain_24h = None
        spill_m3s = None
        # Look for decimal numbers (rainfall mm & discharge m3/s) after command area integers
        decimals = [float(x) for x in re.findall(r"\d+\.\d+", tail)]
        if len(decimals) == 1:
            # Either rainfall or spilling (if > 30 with no rain, could be spill; Polgolla has both 8.5 and 30.44)
            rain_24h = decimals[0]
        elif len(decimals) >= 2:
            rain_24h = decimals[0]
            spill_m3s = decimals[1]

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
    try:
        results["rivers"] = ingest_river_gauges()
        results["irrigation_reservoirs"] = ingest_irrigation_reservoirs()
        results["mahaweli_wms"] = ingest_mahaweli_wms_pdf()

        now = datetime.now(timezone.utc)
        for slug, name, provider in [
            ("irrigation_river_gauges", "Sri Lanka Irrigation Dept Manual River Water Levels", "Department of Irrigation (ArcGIS)"),
            ("irrigation_reservoirs_live", "Sri Lanka Irrigation Dept Major & Medium Reservoirs", "Department of Irrigation (Water Management Branch)"),
            ("mahaweli_wms_reservoirs", "Mahaweli Authority Daily Reservoir Status (WMS PDF)", "Mahaweli Authority of Sri Lanka"),
            ("rivernet_telemetry", "RiverNet.lk Automated River Level Telemetry", "RiverNet.lk"),
        ]:
            ds = db.query(Dataset).filter_by(slug=slug).first()
            fresh = "fresh" if slug != "rivernet_telemetry" else results["rivers"]["rivernet_status"]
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
            results["rivers"]["irrigation_gauges_count"]
            + results["irrigation_reservoirs"]["irrigation_reservoirs_count"]
            + results["mahaweli_wms"]["mahaweli_reservoirs_count"]
        )
        job.status = "success"
        job.finished_at = now
        job.records_processed = total_rec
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
