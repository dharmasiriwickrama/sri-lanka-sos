"""Satellite Power Outage ('Power Breakups') & Sudden Fire Detection Pipeline (NASA FIRMS + VIIRS Black Marble + S2 NBR)."""
from __future__ import annotations

import csv
import io
import json
import logging
import math
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
import numpy as np
import pandas as pd
from PIL import Image
from scipy.spatial import cKDTree

from app.config import settings
from app.db_duckdb import get_duckdb
from app.db_sqlite import SessionLocal
from app.geodata import SRI_LANKA_DISTRICTS, nearest_district
from app.models import Dataset, ProcessingJob

_GN_LOOKUP_CACHE: dict[str, Any] = {"df": None, "tree": None}


def _nearest_gn_admin(lat: float, lon: float) -> dict[str, str]:
    """Resolve any Sri Lanka (lat, lon) to its exact nearest official GN Division, DS Division, and District."""
    if _GN_LOOKUP_CACHE["tree"] is None:
        gn_parquet = settings.analytics_dir / "sri_lanka_gn_master.parquet"
        if gn_parquet.exists():
            df_gn = pd.read_parquet(gn_parquet, columns=["gn_code", "name", "ds_division", "district", "province", "lat", "lon"])
            _GN_LOOKUP_CACHE["df"] = df_gn
            _GN_LOOKUP_CACHE["tree"] = cKDTree(df_gn[["lat", "lon"]].to_numpy(dtype=float))
    if _GN_LOOKUP_CACHE["tree"] is not None:
        _, idx = _GN_LOOKUP_CACHE["tree"].query([float(lat), float(lon)], k=1)
        row = _GN_LOOKUP_CACHE["df"].iloc[int(idx)]
        return {
            "gn_code": str(row["gn_code"]),
            "gn_division": str(row["name"]),
            "ds_division": str(row["ds_division"]),
            "district": str(row["district"]),
            "province": str(row["province"]),
        }
    dist = nearest_district(lat, lon)
    return {
        "gn_code": "",
        "gn_division": dist["name"],
        "ds_division": dist["name"],
        "district": dist["name"],
        "province": dist["province"],
    }

logger = logging.getLogger("lankaweather.pipeline.hazards_satellite")

# Sri Lanka bounding box [west, south, east, north]
SL_BBOX = (79.50, 5.85, 81.95, 9.90)

# Public NASA FIRMS 24h South Asia CSV feeds (no API key required for regional 24h CSV)
FIRMS_SOUTH_ASIA_URLS = [
    ("VIIRS_SNPP_NRT", "https://firms.modaps.eosdis.nasa.gov/data/active_fire/suomi-npp-viirs-c2/csv/SUOMI_VIIRS_C2_South_Asia_24h.csv"),
    ("VIIRS_NOAA20_NRT", "https://firms.modaps.eosdis.nasa.gov/data/active_fire/noaa-20-viirs-c2/csv/J1_VIIRS_C2_South_Asia_24h.csv"),
    ("VIIRS_NOAA21_NRT", "https://firms.modaps.eosdis.nasa.gov/data/active_fire/noaa-21-viirs-c2/csv/J2_VIIRS_C2_South_Asia_24h.csv"),
    ("MODIS_C6_1_NRT", "https://firms.modaps.eosdis.nasa.gov/data/active_fire/modis-c6.1/csv/MODIS_C6_1_South_Asia_24h.csv"),
]

NASA_CMR_VNP46A1_URL = "https://cmr.earthdata.nasa.gov/search/granules.json"
NASA_GIBS_DNB_LAYER = "VIIRS_NOAA20_DayNightBand_At_Sensor_Radiance"
NASA_GIBS_TILE_URL = (
    "https://gibs.earthdata.nasa.gov/wmts/epsg3857/best/"
    f"{NASA_GIBS_DNB_LAYER}/default/{{date}}/GoogleMapsCompatible_Level8/{{z}}/{{y}}/{{x}}.png"
)


def _latlon_to_tile_pixel(lat: float, lon: float, zoom: int = 8) -> tuple[int, int, int, int]:
    """Convert WGS84 lat/lon to WebMercator tile (tx, ty) and pixel (px, py) within a 256x256 tile."""
    lat_r = math.radians(lat)
    n = 2.0 ** zoom
    x_float = (lon + 180.0) / 360.0 * n
    y_float = (1.0 - math.asinh(math.tan(lat_r)) / math.pi) / 2.0 * n
    tx, ty = int(x_float), int(y_float)
    px = min(255, max(0, int((x_float - tx) * 256)))
    py = min(255, max(0, int((y_float - ty) * 256)))
    return tx, ty, px, py


def _sample_gibs_viirs_date(client: httpx.Client, date_str: str, zoom: int = 7) -> dict[str, float]:
    """Download NASA GIBS NOAA-20 VIIRS Day/Night Band PNG tiles for date_str and sample 3x3 urban luminance (0-255 DN).

    Strictly checks the PNG alpha channel (no-data / swath-gap transparency) and rejects unpublished all-zero tiles
    so empty NASA GIBS placeholder tiles are NEVER misclassified as a -100% nationwide blackout.
    """
    needed_tiles: set[tuple[int, int]] = set()
    district_coords: dict[str, tuple[int, int, int, int]] = {}
    for d in SRI_LANKA_DISTRICTS:
        tx, ty, px, py = _latlon_to_tile_pixel(float(d["lat"]), float(d["lon"]), zoom)
        needed_tiles.add((tx, ty))
        district_coords[d["name"]] = (tx, ty, px, py)

    tile_data: dict[tuple[int, int], tuple[np.ndarray, np.ndarray]] = {}
    for tx, ty in needed_tiles:
        url = NASA_GIBS_TILE_URL.format(date=date_str, z=zoom, y=ty, x=tx)
        try:
            r = client.get(url)
            if r.status_code == 200 and r.content:
                rgba = np.asarray(Image.open(io.BytesIO(r.content)).convert("RGBA"), dtype=np.float32)
                lum = 0.299 * rgba[:, :, 0] + 0.587 * rgba[:, :, 1] + 0.114 * rgba[:, :, 2]
                alpha = rgba[:, :, 3]
                tile_data[(tx, ty)] = (lum, alpha)
        except Exception:
            continue

    if not tile_data:
        return {}

    samples: dict[str, float] = {}
    for name, (tx, ty, px, py) in district_coords.items():
        pair = tile_data.get((tx, ty))
        if pair is None:
            continue
        lum, alpha = pair
        x0, x1 = max(0, px - 1), min(256, px + 2)
        y0, y1 = max(0, py - 1), min(256, py + 2)
        patch_lum = lum[y0:y1, x0:x1]
        patch_alpha = alpha[y0:y1, x0:x1]
        valid_pixels = patch_lum[patch_alpha >= 128.0]
        if valid_pixels.size > 0:
            # 75th percentile of opaque valid pixels in 3x3 urban window (~3.6 km core at z=7)
            samples[name] = round(float(np.percentile(valid_pixels, 75)), 2)

    # Reject unpublished / blank placeholder nights (where entire island is dark/all-zero)
    lit_districts = sum(1 for v in samples.values() if v >= 15.0)
    if lit_districts < 5:
        return {}
    return samples


def _classify_fire_intensity(frp_mw: float | None) -> str:
    if frp_mw is None:
        return "Unknown"
    if frp_mw >= 50.0:
        return "Extreme"
    if frp_mw >= 15.0:
        return "High"
    if frp_mw >= 5.0:
        return "Moderate"
    return "Low"


def _compute_fire_spread_risk(temp_c: float | None, rh_pct: float | None, wind_kmh: float | None) -> tuple[float | None, str]:
    """Compute Vapor Pressure Deficit (VPD, kPa) + wind-driven Fire Weather Spread Risk."""
    if temp_c is None or rh_pct is None:
        return None, "Unknown"
    es = 0.6108 * math.exp((17.27 * temp_c) / (temp_c + 237.3))
    vpd = round(max(0.0, es * (1.0 - max(0.0, min(100.0, rh_pct)) / 100.0)), 2)
    w = float(wind_kmh or 0.0)
    # Composite Fire Weather Danger Index (VPD + wind)
    fwi_proxy = vpd * 1.4 + (w / 15.0)
    if fwi_proxy >= 3.8 or (vpd >= 2.2 and w >= 25.0):
        return vpd, "Extreme"
    if fwi_proxy >= 2.6 or vpd >= 1.6:
        return vpd, "High"
    if fwi_proxy >= 1.5 or vpd >= 0.9:
        return vpd, "Moderate"
    return vpd, "Low"


def _fire_confidence_score(conf_raw: str, frp_mw: float | None, multi_sat: bool) -> int:
    c = conf_raw.strip().lower()
    if c in ("h", "high"):
        base = 82
    elif c in ("n", "nominal"):
        base = 65
    elif c in ("l", "low"):
        base = 35
    else:
        try:
            base = int(max(20, min(95, float(c))))
        except ValueError:
            base = 60
    if multi_sat:
        base += 15
    if frp_mw is not None and frp_mw >= 15.0:
        base += 8
    return int(max(10, min(99, base)))


def ingest_active_fires_firms() -> dict[str, Any]:
    """Fetch live NASA FIRMS 24h South Asia active-fire CSVs and clip to Sri Lanka bounding box."""
    started_at = datetime.now(timezone.utc)
    db = SessionLocal()
    job = ProcessingJob(
        job_name="ingest_nasa_firms_fires",
        dataset_slug="nasa_firms_active_fires",
        status="running",
        started_at=started_at,
    )
    db.add(job)
    db.commit()

    # Load live district weather for Fire Weather Spread Risk (VPD + Wind)
    fire_wx: dict[str, dict[str, Any]] = {}
    try:
        with get_duckdb(read_only=True) as conn:
            wdf = conn.execute("SELECT district, temperature_c, humidity_pct, wind_speed_kmh FROM weather_current").df()
            for rec in wdf.to_dict(orient="records"):
                fire_wx[str(rec["district"])] = rec
    except Exception:
        pass

    west, south, east, north = SL_BBOX
    rows: list[dict[str, Any]] = []
    sources_ok: list[str] = []
    errors: list[str] = []

    try:
        with httpx.Client(timeout=25.0, follow_redirects=True) as client:
            cutoff_24h = started_at - timedelta(hours=24)
            for sensor_name, url in FIRMS_SOUTH_ASIA_URLS:
                resp = None
                last_exc: Exception | None = None
                for _attempt in range(2):
                    try:
                        r_try = client.get(url)
                        r_try.raise_for_status()
                        resp = r_try
                        break
                    except Exception as exc:
                        last_exc = exc
                if resp is None:
                    errors.append(f"{sensor_name}: {last_exc}")
                    continue
                try:
                    sources_ok.append(sensor_name)
                    reader = csv.DictReader(io.StringIO(resp.text))
                    for rec in reader:
                        try:
                            lat = float(rec.get("latitude", ""))
                            lon = float(rec.get("longitude", ""))
                        except ValueError:
                            continue
                        if not (south <= lat <= north and west <= lon <= east):
                            continue
                        # Enforce strict rolling 24h window so outdated detections never linger
                        acq_d = str(rec.get("acq_date") or "").strip()
                        acq_t = str(rec.get("acq_time") or "0000").strip().zfill(4)
                        if acq_d:
                            try:
                                acq_dt = datetime.strptime(f"{acq_d} {acq_t}", "%Y-%m-%d %H%M").replace(tzinfo=timezone.utc)
                                if acq_dt < cutoff_24h:
                                    continue
                            except ValueError:
                                pass
                        frp_raw = rec.get("frp")
                        frp = float(frp_raw) if frp_raw not in (None, "") else None
                        conf_str = str(rec.get("confidence", "nominal")).strip()
                        # Reject noisy low-confidence micro-anomalies (FRP < 2 MW)
                        if conf_str.lower() in ("l", "low") and (frp is None or frp < 2.0):
                            continue
                        try:
                            if float(conf_str) < 30.0 and (frp is None or frp < 2.0):
                                continue
                        except ValueError:
                            pass
                        bright_raw = rec.get("bright_ti4") or rec.get("brightness")
                        bright = float(bright_raw) if bright_raw not in (None, "") else None
                        admin = _nearest_gn_admin(lat, lon)
                        wx = fire_wx.get(admin["district"], {})
                        vpd_kpa, spread_cls = _compute_fire_spread_risk(
                            float(wx["temperature_c"]) if wx.get("temperature_c") is not None else None,
                            float(wx["humidity_pct"]) if wx.get("humidity_pct") is not None else None,
                            float(wx["wind_speed_kmh"]) if wx.get("wind_speed_kmh") is not None else None,
                        )
                        rows.append(
                            {
                                "sensor": sensor_name,
                                "lat": round(lat, 5),
                                "lon": round(lon, 5),
                                "gn_code": admin["gn_code"],
                                "gn_division": admin["gn_division"],
                                "ds_division": admin["ds_division"],
                                "district": admin["district"],
                                "province": admin["province"],
                                "brightness_k": round(bright, 2) if bright is not None else None,
                                "frp_mw": round(frp, 2) if frp is not None else None,
                                "intensity_class": _classify_fire_intensity(frp),
                                "confidence": conf_str,
                                "vpd_kpa": vpd_kpa,
                                "wind_speed_kmh": round(float(wx["wind_speed_kmh"]), 1) if wx.get("wind_speed_kmh") is not None else None,
                                "spread_risk_class": spread_cls,
                                "acq_date": rec.get("acq_date", ""),
                                "acq_time_utc": rec.get("acq_time", ""),
                                "daynight": rec.get("daynight", ""),
                                "native_resolution_m": 375 if "VIIRS" in sensor_name else 1000,
                                "fetched_at": started_at.isoformat(),
                            }
                        )
                except Exception as exc:
                    errors.append(f"{sensor_name}: {exc}")

        # Cross-satellite spatial deduplication (~900m) + multi-sensor confirmation confidence
        deduped: list[dict[str, Any]] = []
        for rec in sorted(rows, key=lambda x: float(x.get("frp_mw") or 0.0), reverse=True):
            merged = False
            for existing in deduped:
                if abs(existing["lat"] - rec["lat"]) <= 0.008 and abs(existing["lon"] - rec["lon"]) <= 0.008:
                    if rec["sensor"] not in existing["sensor"]:
                        existing["sensor"] = f"{existing['sensor']} + {rec['sensor']}"
                        existing["confirmation_status"] = "multi_satellite_confirmed"
                    merged = True
                    break
            if not merged:
                rec["confirmation_status"] = "single_satellite_pass"
                deduped.append(rec)
        for rec in deduped:
            rec["confidence_score"] = _fire_confidence_score(
                rec["confidence"], rec.get("frp_mw"), rec["confirmation_status"] == "multi_satellite_confirmed"
            )
        rows = deduped

        now = datetime.now(timezone.utc)
        freshness = "fresh" if sources_ok else "unavailable"

        settings.analytics_dir.mkdir(parents=True, exist_ok=True)
        fire_parquet = settings.analytics_dir / "active_fires.parquet"

        schema_cols = [
            "sensor", "lat", "lon", "gn_code", "gn_division", "ds_division", "district", "province",
            "brightness_k", "frp_mw", "intensity_class", "confidence", "confidence_score", "confirmation_status",
            "vpd_kpa", "wind_speed_kmh", "spread_risk_class",
            "acq_date", "acq_time_utc", "daynight", "native_resolution_m", "fetched_at",
        ]
        df = pd.DataFrame(rows, columns=schema_cols)
        if sources_ok or not fire_parquet.exists():
            df.to_parquet(fire_parquet, index=False)
            with get_duckdb(read_only=False) as conn:
                conn.execute(
                    f"CREATE OR REPLACE TABLE active_fires AS SELECT * FROM read_parquet('{fire_parquet.as_posix()}')"
                )

        ds = db.query(Dataset).filter_by(slug="nasa_firms_active_fires").first()
        meta = {"sources_ok": sources_ok, "errors": errors, "active_fire_count_24h": len(rows)}
        if ds is None:
            db.add(
                Dataset(
                    slug="nasa_firms_active_fires",
                    name="NASA FIRMS Active Fire / Thermal Anomalies (VIIRS 375m & MODIS 1km)",
                    category="hazard",
                    provider="NASA LANCE FIRMS",
                    license="Public Domain (NASA Open Data)",
                    native_resolution_m=375,
                    temporal_resolution="near-real-time (~3h)",
                    crs="EPSG:4326",
                    last_observed_at=now if sources_ok else None,
                    last_updated_at=now,
                    freshness_status=freshness,
                    metadata_json=json.dumps(meta),
                )
            )
        else:
            if sources_ok:
                ds.last_observed_at = now
            ds.last_updated_at = now
            ds.freshness_status = freshness
            ds.metadata_json = json.dumps(meta)

        job.status = "success" if sources_ok else "failed"
        job.finished_at = now
        job.records_processed = len(rows)
        job.error_message = "; ".join(errors) if errors else None
        job.details_json = json.dumps(meta)
        db.commit()
        return {"status": job.status, "active_fire_count_24h": len(rows), "sources_ok": sources_ok, "errors": errors}
    finally:
        db.close()


def ingest_power_outage_proxy() -> dict[str, Any]:
    """Refresh live NASA CMR VNP46A1 Black Marble granule index & district cloud-visibility QC for Sri Lanka.

    Never fabricates radiance drops when HDF5 VNP46A1 granules are not locally downloaded.
    """
    started_at = datetime.now(timezone.utc)
    db = SessionLocal()
    job = ProcessingJob(
        job_name="ingest_viirs_power_outage_proxy",
        dataset_slug="viirs_black_marble_ntl",
        status="running",
        started_at=started_at,
    )
    db.add(job)
    db.commit()

    granules: list[dict[str, Any]] = []
    cmr_errors: list[str] = []
    # Query nighttime-only NASA LANCE Black Marble NRT products (NOAA-20 VJ146A1_NRT, NOAA-21 VJ246A1_NRT)
    # Exclude daytime VJ102DNB_NRT passes so we never display a daytime overpass timestamp for nighttime-light outage detection.
    nrt_collections = ["VJ146A1_NRT", "VJ246A1_NRT"]
    try:
        with httpx.Client(timeout=8.0) as client:
            for short_name in nrt_collections:
                try:
                    resp = client.get(
                        NASA_CMR_VNP46A1_URL,
                        params={
                            "short_name": short_name,
                            "bounding_box": "79.5,5.85,81.95,9.90",
                            "sort_key": "-start_date",
                            "page_size": 2,
                        },
                    )
                    resp.raise_for_status()
                    for e in resp.json().get("feed", {}).get("entry", []):
                        granules.append(
                            {
                                "collection": short_name,
                                "granule_id": e.get("title"),
                                "time_start": e.get("time_start"),
                                "time_end": e.get("time_end"),
                                "updated": e.get("updated"),
                            }
                        )
                except Exception as exc:
                    cmr_errors.append(f"{short_name}: {exc}")
        granules.sort(key=lambda g: str(g.get("time_start") or ""), reverse=True)
        cmr_error = "; ".join(cmr_errors) if cmr_errors and not granules else None

        # Pull latest cloud cover, wind speed, and 24h rain from DuckDB for optical QC & severe-weather cause attribution
        weather_map: dict[str, dict[str, Any]] = {}
        rain_map: dict[str, float] = {}
        flood_dists: set[str] = set()
        try:
            with get_duckdb(read_only=True) as conn:
                wdf = conn.execute("SELECT district, cloud_cover_pct, wind_speed_kmh, observed_at FROM weather_current").df()
                for rec in wdf.to_dict(orient="records"):
                    weather_map[str(rec["district"])] = rec
                try:
                    rdf = conn.execute("SELECT district, rain_24h_mm FROM rainfall_accumulations").df()
                    for rec in rdf.to_dict(orient="records"):
                        if rec.get("rain_24h_mm") is not None:
                            rain_map[str(rec["district"])] = float(rec["rain_24h_mm"])
                except Exception:
                    pass
                try:
                    fdf = conn.execute(
                        "SELECT DISTINCT district FROM river_gauges_live WHERE current_stage IN ('Alert', 'Minor Flood', 'Major Flood')"
                    ).df()
                    flood_dists = set(str(x) for x in fdf["district"].dropna().tolist())
                except Exception:
                    pass
        except Exception:
            pass

        now = datetime.now(timezone.utc)
        latest_granule_time = granules[0]["time_start"] if granules else None

        # Sample LIVE NASA GIBS NOAA-20 VIIRS Day/Night Band At-Sensor Radiance tiles at zoom=8 (~550m native)
        viirs_image_date: str | None = None
        latest_samples: dict[str, float] = {}
        baseline_history: dict[str, list[float]] = {d["name"]: [] for d in SRI_LANKA_DISTRICTS}
        baseline_dates_used: list[str] = []

        def _fetch_date(dstr: str) -> tuple[str, dict[str, float]]:
            with httpx.Client(timeout=10.0) as c:
                return dstr, _sample_gibs_viirs_date(c, dstr, zoom=7)

        # Find freshest truly populated NOAA-20 DNB night (auto-skips unpublished/blank GIBS dates)
        for back_days in (1, 2, 3, 4):
            cand_date = (now - timedelta(days=back_days)).strftime("%Y-%m-%d")
            _, samp = _fetch_date(cand_date)
            if samp:
                viirs_image_date = cand_date
                latest_samples = samp
                break

        # Sample 4 historical nights in parallel for a fast, clear-sky-resilient 75th-percentile baseline
        if viirs_image_date:
            base_anchor = datetime.strptime(viirs_image_date, "%Y-%m-%d")
            base_dates = [(base_anchor - timedelta(days=offset)).strftime("%Y-%m-%d") for offset in (7, 14, 21, 28)]
            with ThreadPoolExecutor(max_workers=4) as pool:
                for bdate, bsamp in pool.map(_fetch_date, base_dates):
                    if bsamp:
                        baseline_dates_used.append(bdate)
                        for k, v in bsamp.items():
                            baseline_history[k].append(v)

        # Compute island-wide clear-sky ADDITIVE lunar/ambient brightness offset (moonlight adds radiance, not multiplies)
        clear_deltas: list[float] = []
        for d in SRI_LANKA_DISTRICTS:
            w = weather_map.get(d["name"], {})
            cp = w.get("cloud_cover_pct")
            ldn = latest_samples.get(d["name"])
            bvs = baseline_history.get(d["name"], [])
            bdn = float(np.percentile(bvs, 75)) if bvs else None
            # Use non-saturated districts (<210 DN) to estimate additive moonlight offset accurately
            if (cp is None or float(cp) < 65.0) and ldn is not None and bdn is not None and 15.0 <= bdn < 190.0 and ldn < 220.0:
                clear_deltas.append(ldn - bdn)
        moonlight_offset_dn = round(float(np.median(clear_deltas)), 2) if clear_deltas else 0.0

        rows = []
        for d in SRI_LANKA_DISTRICTS:
            w = weather_map.get(d["name"], {})
            cloud_pct = w.get("cloud_cover_pct")
            wind_kmh = float(w["wind_speed_kmh"]) if w.get("wind_speed_kmh") is not None and pd.notna(w.get("wind_speed_kmh")) else 0.0
            r24_mm = float(rain_map.get(d["name"], 0.0))
            if cloud_pct is not None and pd.notna(cloud_pct):
                cloud_pct = float(cloud_pct)
                visibility_qc = "cloud_obscured" if cloud_pct >= 65.0 else "clear_for_viirs_overpass"
            else:
                cloud_pct = None
                visibility_qc = "unknown"

            latest_dn = latest_samples.get(d["name"])
            bvals = baseline_history.get(d["name"], [])
            # 75th percentile across 5 baseline nights prevents 1-2 cloudy baseline nights from suppressing normal luminance
            baseline_dn = round(float(np.percentile(bvals, 75)), 2) if bvals else None

            # Compute both raw drop and additive lunar-adjusted drop.
            # Guardrail: never flag a blackout if raw urban brightness did not actually decrease vs. baseline
            radiance_drop_pct: float | None = None
            raw_drop_pct: float | None = None
            if latest_dn is not None and baseline_dn is not None and baseline_dn >= 15.0:
                raw_drop_pct = round(((baseline_dn - latest_dn) / baseline_dn) * 100.0, 1)
                if latest_dn >= 210.0 or raw_drop_pct < 10.0:
                    radiance_drop_pct = max(-50.0, raw_drop_pct)
                else:
                    adj_latest = max(0.0, latest_dn - max(0.0, moonlight_offset_dn))
                    adj_drop = ((baseline_dn - adj_latest) / baseline_dn) * 100.0
                    radiance_drop_pct = round(max(-50.0, min(100.0, min(adj_drop, raw_drop_pct + 15.0))), 1)

            if latest_dn is None or baseline_dn is None:
                status = "awaiting_viirs_granule"
            elif visibility_qc == "cloud_obscured":
                status = "cloud_obscured"
            elif radiance_drop_pct is not None and raw_drop_pct is not None and raw_drop_pct >= 20.0 and radiance_drop_pct >= 35.0:
                status = "possible_outage_drop"
            elif radiance_drop_pct is not None and raw_drop_pct is not None and raw_drop_pct >= 12.0 and radiance_drop_pct >= 20.0:
                status = "dimmed_watch"
            else:
                status = "normal_illumination"

            # Confidence score (0-100) + severe-weather cause attribution
            if status in ("possible_outage_drop", "dimmed_watch"):
                base_conf = 55 + min(25, len(bvals) * 5) + (12 if (cloud_pct is not None and cloud_pct < 30.0) else 0)
                if radiance_drop_pct is not None and radiance_drop_pct >= 50.0:
                    base_conf += 8
                outage_conf = int(min(96, base_conf))
                if d["name"] in flood_dists:
                    likely_cause = "Flood / River Corridor Feeder Trip"
                elif wind_kmh >= 38.0 or r24_mm >= 40.0:
                    likely_cause = f"Severe Weather Trigger (Wind {wind_kmh:.0f} km/h, Rain {r24_mm:.0f} mm)"
                else:
                    likely_cause = "Grid Fault / Scheduled Maintenance / Local Dimming"
            elif status == "cloud_obscured":
                outage_conf = 15
                likely_cause = "Cloud Cover Obscuring VIIRS Optical Sensor"
            else:
                outage_conf = 0
                likely_cause = "Normal Grid Illumination"

            admin = _nearest_gn_admin(float(d["lat"]), float(d["lon"]))
            rows.append(
                {
                    "district_code": d["code"],
                    "district": d["name"],
                    "ds_division": admin["ds_division"],
                    "gn_division": admin["gn_division"],
                    "gn_code": admin["gn_code"],
                    "province": d["province"],
                    "lat": round(float(d["lat"]), 5),
                    "lon": round(float(d["lon"]), 5),
                    "current_cloud_cover_pct": cloud_pct,
                    "viirs_visibility_qc": visibility_qc,
                    "viirs_image_date": viirs_image_date,
                    "latest_ntl_dn": latest_dn,
                    "baseline_ntl_dn": baseline_dn,
                    "baseline_nights_count": len(bvals),
                    "radiance_drop_pct": radiance_drop_pct,
                    "outage_confidence_pct": outage_conf,
                    "likely_cause": likely_cause,
                    "outage_proxy_status": status,
                    "latest_cmr_granule_id": granules[0]["granule_id"] if granules else None,
                    "latest_cmr_granule_time": latest_granule_time,
                    "observed_at": w.get("observed_at") or now.isoformat(),
                    "updated_at": now.isoformat(),
                }
            )

        settings.analytics_dir.mkdir(parents=True, exist_ok=True)
        po_parquet = settings.analytics_dir / "power_outage_proxy.parquet"
        # Resilience guard: if NASA GIBS temporarily timed out, preserve last valid VIIRS snapshot if it already has the upgraded schema
        keep_existing = False
        if viirs_image_date is None and po_parquet.exists():
            try:
                prev_df = pd.read_parquet(po_parquet)
                if "likely_cause" in prev_df.columns and prev_df["latest_ntl_dn"].notna().any():
                    keep_existing = True
            except Exception:
                keep_existing = False
        if not keep_existing:
            pd.DataFrame(rows).to_parquet(po_parquet, index=False)
            with get_duckdb(read_only=False) as conn:
                conn.execute(
                    f"CREATE OR REPLACE TABLE power_outage_proxy_live AS SELECT * FROM read_parquet('{po_parquet.as_posix()}')"
                )

        gibs_tile_template = (
            NASA_GIBS_TILE_URL.replace("{date}", viirs_image_date) if viirs_image_date else None
        )
        meta = {
            "products": ["NASA GIBS VIIRS NOAA-20 Day/Night Band (500m-750m)", "VJ146A1_NRT", "VJ246A1_NRT", "VJ102DNB_NRT"],
            "viirs_image_date": viirs_image_date,
            "baseline_dates_used": baseline_dates_used,
            "gibs_tile_url_template": gibs_tile_template,
            "overpass_local_time": "~01:30 Asia/Colombo",
            "outage_detection_formula": "radiance_drop_pct = ((baseline_median_dn - latest_dn) / baseline_median_dn) * 100; flag if drop >= 35% and cloud_cover < 65%",
            "gee_script": "backend/pipeline/satellite_power_fire_gee.py",
            "latest_cmr_granules": granules,
            "cmr_error": cmr_error,
            "clear_districts_count": sum(1 for r in rows if r["viirs_visibility_qc"] == "clear_for_viirs_overpass"),
            "cloud_obscured_districts_count": sum(1 for r in rows if r["viirs_visibility_qc"] == "cloud_obscured"),
            "possible_outage_districts_count": sum(1 for r in rows if r["outage_proxy_status"] == "possible_outage_drop"),
            "updated_at": now.isoformat(),
        }

        freshness = "fresh" if viirs_image_date else ("fresh_cmr_metadata_awaiting_hdf5" if granules else "unavailable")
        ds = db.query(Dataset).filter_by(slug="viirs_black_marble_ntl").first()
        if ds is None:
            db.add(
                Dataset(
                    slug="viirs_black_marble_ntl",
                    name="NASA VIIRS Black Marble Nighttime Lights (Power Outage Proxy)",
                    category="hazard",
                    provider="NASA LAADS DAAC / VIIRS Black Marble (CMR Live Index)",
                    license="Public Domain (NASA Open Data)",
                    native_resolution_m=500,
                    temporal_resolution="daily (~01:30 LT)",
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

        job.status = "success" if granules or not cmr_error else "partial"
        job.finished_at = now
        job.records_processed = len(rows)
        job.error_message = cmr_error
        job.details_json = json.dumps(meta)
        db.commit()
        return {
            "status": job.status,
            "districts_updated": len(rows),
            "cmr_granules_found": len(granules),
            "latest_cmr_granule": granules[0] if granules else None,
            "updated_at": now.isoformat(),
        }
    finally:
        db.close()


def register_viirs_black_marble_metadata() -> dict[str, Any]:
    """Backward-compatible wrapper that runs live NASA CMR VIIRS Black Marble power-outage proxy sync."""
    return ingest_power_outage_proxy()


if __name__ == "__main__":
    print("FIRMS:", json.dumps(ingest_active_fires_firms(), indent=2))
    print("VIIRS NTL:", json.dumps(ingest_power_outage_proxy(), indent=2))
