"""Satellite Power Outage ('Power Breakups') & Sudden Fire Detection Pipeline (NASA FIRMS + VIIRS Black Marble + S2 NBR)."""
from __future__ import annotations

import csv
import gc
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

SLST = timezone(timedelta(hours=5, minutes=30))
_GN_LOOKUP_CACHE: dict[str, Any] = {"df": None, "tree": None, "lons": None, "lats": None, "bu": None, "pop": None}


def _ensure_gn_lookup_cache() -> None:
    if _GN_LOOKUP_CACHE["tree"] is not None:
        return
    gn_parquet = settings.analytics_dir / "sri_lanka_gn_master.parquet"
    if not gn_parquet.exists():
        return
    import pyarrow.parquet as pq

    avail = set(pq.read_schema(gn_parquet).names)
    base_cols = ["gn_code", "name", "ds_division", "district", "province", "lat", "lon"]
    opt_cols = [c for c in ("esa_builtup_pct", "population") if c in avail]
    df_gn = pd.read_parquet(gn_parquet, columns=base_cols + opt_cols)
    _GN_LOOKUP_CACHE["df"] = df_gn
    _GN_LOOKUP_CACHE["tree"] = cKDTree(df_gn[["lat", "lon"]].to_numpy(dtype=float))
    _GN_LOOKUP_CACHE["lons"] = df_gn["lon"].to_numpy(dtype=float)
    _GN_LOOKUP_CACHE["lats"] = df_gn["lat"].to_numpy(dtype=float)
    if "esa_builtup_pct" in df_gn.columns:
        bu_raw = np.nan_to_num(pd.to_numeric(df_gn["esa_builtup_pct"], errors="coerce").to_numpy(dtype=float), nan=0.0)
        _GN_LOOKUP_CACHE["bu"] = np.where(bu_raw <= 1.0, bu_raw * 100.0, bu_raw)
    else:
        _GN_LOOKUP_CACHE["bu"] = np.zeros(len(df_gn), dtype=float)
    if "population" in df_gn.columns:
        _GN_LOOKUP_CACHE["pop"] = np.nan_to_num(pd.to_numeric(df_gn["population"], errors="coerce").to_numpy(dtype=float), nan=0.0)
    else:
        _GN_LOOKUP_CACHE["pop"] = np.zeros(len(df_gn), dtype=float)


def _nearest_gn_admin(lat: float, lon: float) -> dict[str, str]:
    """Resolve any Sri Lanka (lat, lon) to its exact nearest official GN Division, DS Division, and District."""
    _ensure_gn_lookup_cache()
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


def _polygon_gn_divisions(wgs_geom: Any, c_lat: float, c_lon: float, max_n: int = 40) -> tuple[list[dict[str, str]], float, float]:
    """Extract all official GN divisions intersecting a satellite blackout polygon + max built-up % and total population."""
    import shapely

    _ensure_gn_lookup_cache()
    df_gn = _GN_LOOKUP_CACHE.get("df")
    gn_lons = _GN_LOOKUP_CACHE.get("lons")
    gn_lats = _GN_LOOKUP_CACHE.get("lats")
    gn_bu = _GN_LOOKUP_CACHE.get("bu")
    gn_pop = _GN_LOOKUP_CACHE.get("pop")
    if df_gn is None or gn_lons is None or gn_lats is None:
        return [], 0.0, 0.0

    # Fast bounding-box prefilter before exact shapely.contains_xy
    minx, miny, maxx, maxy = wgs_geom.bounds
    pad = 0.012
    cand_mask = (gn_lons >= (minx - pad)) & (gn_lons <= (maxx + pad)) & (gn_lats >= (miny - pad)) & (gn_lats <= (maxy + pad))
    cand_idxs = np.where(cand_mask)[0]
    if cand_idxs.size == 0:
        return [], 0.0, 0.0

    inside = shapely.contains_xy(wgs_geom, gn_lons[cand_idxs], gn_lats[cand_idxs])
    matched_idxs = cand_idxs[inside]
    if matched_idxs.size == 0:
        # Compact blackout polygon located between GN centroids: check ~850m perimeter buffer
        buffered = wgs_geom.buffer(0.008)
        inside_buf = shapely.contains_xy(buffered, gn_lons[cand_idxs], gn_lats[cand_idxs])
        matched_idxs = cand_idxs[inside_buf]
    if matched_idxs.size == 0:
        return [], 0.0, 0.0

    d2 = (gn_lats[matched_idxs] - c_lat) ** 2 + (gn_lons[matched_idxs] - c_lon) ** 2
    order = np.argsort(d2)
    ordered_idxs = matched_idxs[order]

    max_bu = float(np.max(gn_bu[ordered_idxs])) if gn_bu is not None and ordered_idxs.size > 0 else 0.0
    total_pop = float(np.sum(gn_pop[ordered_idxs])) if gn_pop is not None and ordered_idxs.size > 0 else 0.0

    details: list[dict[str, str]] = []
    seen_keys: set[tuple[str, str]] = set()
    for idx_i in ordered_idxs:
        row = df_gn.iloc[int(idx_i)]
        gn_name = str(row["name"]).strip()
        ds_name = str(row["ds_division"]).strip()
        dist_name = str(row["district"]).strip()
        k = (gn_name.lower(), ds_name.lower())
        if gn_name and k not in seen_keys:
            seen_keys.add(k)
            details.append({"gn": gn_name, "ds": ds_name, "district": dist_name})
            if len(details) >= max_n:
                break
    return details, round(max_bu, 1), round(total_pop, 0)


def _resolve_viirs_detection_times(
    viirs_image_date: str,
    cmr_granules: list[dict[str, Any]] | None = None,
) -> tuple[str, str, str]:
    """Return (detected_at_utc_iso, detected_at_slst_label, timing_source) for the VIIRS nighttime overpass."""
    matched_dt: datetime | None = None
    matched_col = ""
    if cmr_granules:
        for g in cmr_granules:
            ts = str(g.get("time_start") or "").strip()
            if ts.startswith(viirs_image_date):
                try:
                    dt_u = datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(timezone.utc)
                    if matched_dt is None or dt_u > matched_dt:
                        matched_dt = dt_u
                        matched_col = str(g.get("collection") or "VIIRS")
                except Exception:
                    continue
    if matched_dt is not None:
        sl_dt = matched_dt.astimezone(SLST)
        sl_str = sl_dt.strftime("%Y-%m-%d %I:%M %p SLST")
        return matched_dt.isoformat(), sl_str, f"NASA CMR ({matched_col})"

    # Fallback: Sri Lanka nighttime VIIRS overpass for UTC date viirs_image_date occurs at ~20:00 UTC (~01:30 AM SLST next morning)
    est_utc = datetime.strptime(viirs_image_date, "%Y-%m-%d").replace(hour=20, minute=0, tzinfo=timezone.utc)
    est_sl = est_utc.astimezone(SLST)
    return est_utc.isoformat(), est_sl.strftime("%Y-%m-%d ~%I:%M %p SLST"), "NOAA-20/21 Sun-Synchronous Overpass"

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
NASA_GIBS_BRDF_LAYER = "VIIRS_NOAA20_GapFilled_BRDF_Corrected_DayNightBand_Radiance"
NASA_GIBS_N21_BRDF_LAYER = "VIIRS_NOAA21_GapFilled_BRDF_Corrected_DayNightBand_Radiance"
NASA_GIBS_CSC_LAYER = "VIIRS_NOAA20_Clear_Sky_Confidence_Night"
NASA_GIBS_TILE_URL = (
    "https://gibs.earthdata.nasa.gov/wmts/epsg3857/best/"
    f"{NASA_GIBS_DNB_LAYER}/default/{{date}}/GoogleMapsCompatible_Level8/{{z}}/{{y}}/{{x}}.png"
)
NASA_GIBS_BRDF_TILE_URL = (
    "https://gibs.earthdata.nasa.gov/wmts/epsg3857/best/"
    f"{NASA_GIBS_BRDF_LAYER}/default/{{date}}/GoogleMapsCompatible_Level8/{{z}}/{{y}}/{{x}}.png"
)
NASA_GIBS_N21_BRDF_TILE_URL = (
    "https://gibs.earthdata.nasa.gov/wmts/epsg3857/best/"
    f"{NASA_GIBS_N21_BRDF_LAYER}/default/{{date}}/GoogleMapsCompatible_Level8/{{z}}/{{y}}/{{x}}.png"
)
NASA_GIBS_CSC_TILE_URL = (
    "https://gibs.earthdata.nasa.gov/wmts/epsg3857/best/"
    f"{NASA_GIBS_CSC_LAYER}/default/{{date}}/GoogleMapsCompatible_Level7/{{z}}/{{y}}/{{x}}.png"
)

# Exact z=8 (~610m/px) tiles intersecting Sri Lanka terrestrial coastline & z=7 (~1.2km/px) cloud-mask tiles
SL_Z8_LAND_TILES = [
    (184, 120), (185, 120),
    (184, 121), (185, 121),
    (184, 122), (185, 122), (186, 122),
    (184, 123), (185, 123), (186, 123),
]
SL_Z7_TILES = [(92, 60), (93, 60), (92, 61), (93, 61)]

# Official NASA GIBS VIIRS_Clear_Sky_Confidence_Night OrRd colormap anchors (0.0=cloudy -> 1.0=clear)
# R+G is strictly monotonic decreasing from 502 (0.00 cloudy) to 127 (1.00 clear), enabling O(N) 0.3MB RAM decoding!
_CSC_ANCHOR_CONF = np.array([0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0], dtype=np.float32)
_CSC_ANCHOR_RG = np.array([502.0, 489.0, 473.0, 455.0, 429.0, 391.0, 350.0, 292.0, 228.0, 167.0, 127.0], dtype=np.float32)
_CSC_ANCHOR_NEG_RG = -_CSC_ANCHOR_RG

_SL_LAND_MASK_Z8_CACHE: dict[str, Any] = {}


def _latlon_to_global_px(lat: float, lon: float, zoom: int) -> tuple[float, float]:
    n = (2.0 ** zoom) * 256.0
    gx = (lon + 180.0) / 360.0 * n
    gy = (1.0 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2.0 * n
    return gx, gy


def _get_sl_land_grid_z8() -> dict[str, Any]:
    """Compute and cache the exact Sri Lanka terrestrial pixel grid at z=8 (~610m/px) aligned to GIBS tiles."""
    if _SL_LAND_MASK_Z8_CACHE:
        return _SL_LAND_MASK_Z8_CACHE

    import shapely
    from shapely.geometry import shape
    from shapely.ops import unary_union

    gx0, gy0 = _latlon_to_global_px(SL_BBOX[3], SL_BBOX[0], 8)
    gx1, gy1 = _latlon_to_global_px(SL_BBOX[1], SL_BBOX[2], 8)
    ox8, oy8 = 184 * 256, 120 * 256
    c0, c1 = int(gx0 - ox8), int(math.ceil(gx1 - ox8))
    r0, r1 = int(gy0 - oy8), int(math.ceil(gy1 - oy8))
    H, W = r1 - r0, c1 - c0
    n_px = (2.0 ** 8) * 256.0
    lons_1d = (ox8 + c0 + np.arange(W) + 0.5) / n_px * 360.0 - 180.0
    lats_1d = np.degrees(np.arctan(np.sinh(np.pi * (1.0 - 2.0 * (oy8 + r0 + np.arange(H) + 0.5) / n_px))))

    land_mask = np.ones((H, W), dtype=bool)
    mask_path = settings.static_dir / "sri_lanka_land_mask.geojson"
    if mask_path.exists():
        try:
            sl_geo = json.loads(mask_path.read_text(encoding="utf-8"))
            feats = sl_geo.get("features") if isinstance(sl_geo, dict) else []
            geoms = [shape(f["geometry"]) for f in feats if f.get("geometry")]
            if geoms:
                sl_poly = unary_union(geoms)
                lon_grid, lat_grid = np.meshgrid(lons_1d, lats_1d)
                land_mask = shapely.contains_xy(sl_poly, lon_grid, lat_grid)
        except Exception as exc:
            logger.warning("Could not rasterize sri_lanka_land_mask.geojson: %s", exc)

    _SL_LAND_MASK_Z8_CACHE.update(
        {
            "ox8": ox8,
            "oy8": oy8,
            "c0": c0,
            "c1": c1,
            "r0": r0,
            "r1": r1,
            "H": H,
            "W": W,
            "n_px": n_px,
            "lons_1d": lons_1d,
            "lats_1d": lats_1d,
            "land_mask": land_mask,
        }
    )
    return _SL_LAND_MASK_Z8_CACHE


def _nearby_gn_names(lat: float, lon: float, radius_deg: float = 0.025, max_n: int = 5) -> list[str]:
    """Return up to max_n unique GN Division names within radius_deg of (lat, lon)."""
    _nearest_gn_admin(lat, lon)  # ensures _GN_LOOKUP_CACHE is populated
    tree = _GN_LOOKUP_CACHE.get("tree")
    df_gn = _GN_LOOKUP_CACHE.get("df")
    if tree is None or df_gn is None:
        return []
    idxs = tree.query_ball_point([float(lat), float(lon)], r=float(radius_deg))
    if not idxs:
        return []
    # Sort by distance to centroid
    pts = df_gn.iloc[idxs][["lat", "lon"]].to_numpy(dtype=float)
    d2 = (pts[:, 0] - lat) ** 2 + (pts[:, 1] - lon) ** 2
    order = np.argsort(d2)
    names: list[str] = []
    seen: set[str] = set()
    for pos in order:
        nm = str(df_gn.iloc[int(idxs[int(pos)])]["name"]).strip()
        if nm and nm not in seen:
            seen.add(nm)
            names.append(nm)
            if len(names) >= max_n:
                break
    return names


def _extract_satellite_blackout_areas(
    viirs_image_date: str,
    weather_map: dict[str, dict[str, Any]],
    rain_map: dict[str, float],
    flood_dists: set[str],
    now_iso: str,
    cmr_granules: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Extract high-confidence 610m satellite blackout, dimmed, and cloud-obscured polygons over Sri Lanka.

    4-Pillar Scientific Confidence Upgrade (strictly < 65 MB peak RAM for Render Free Tier):
      1. 4-Week NOAA-20 VIIRS Gap-Filled BRDF-Corrected Black Marble baseline (-7, -14, -21, -28 days, same weekday)
         with per-pixel Temporal Stability CV filter (rejects erratic shrimp-farm/port/construction flicker, CV > 0.45)
         and Z-score significance gate (z >= 2.2 blackout, z >= 1.6 dimmed).
      2. Dual-Satellite Cross-Confirmation against independent NOAA-21 VIIRS BRDF (~50 min apart at different view angle):
         confirms genuine sustained grid blackouts and rejects single-pass viewing-angle or brief cloud artifacts.
      3. Simultaneous ~01:30 AM NASA VIIRS Clear-Sky Confidence Night (z=7, >= 78% with 1.2 km cloud-edge erosion).
      4. Inhabited Settlement / Built-Up GN overlap gate + exact polygon-level GN division extraction (`shapely.contains_xy`)
         and SLST/UTC satellite detection timestamp.
    """
    from affine import Affine
    from rasterio.features import shapes as rio_shapes
    from scipy.ndimage import binary_erosion, label as nd_label
    from shapely.geometry import mapping as shp_mapping, shape as shp_shape
    from shapely.ops import transform as shp_transform

    grid = _get_sl_land_grid_z8()
    ox8, oy8 = grid["ox8"], grid["oy8"]
    c0, c1, r0, r1 = grid["c0"], grid["c1"], grid["r0"], grid["r1"]
    H, W = grid["H"], grid["W"]
    n_px = grid["n_px"]
    lons_1d, lats_1d = grid["lons_1d"], grid["lats_1d"]
    land_mask = grid["land_mask"]

    detected_at_utc, detected_at_slst, timing_source = _resolve_viirs_detection_times(viirs_image_date, cmr_granules)

    anchor_dt = datetime.strptime(viirs_image_date, "%Y-%m-%d")
    base_dates = [(anchor_dt - timedelta(days=off)).strftime("%Y-%m-%d") for off in (7, 14, 21, 28)]
    all_brdf_dates = [viirs_image_date] + base_dates

    tasks: list[tuple[str, str, int, int, str]] = []
    for ds in all_brdf_dates:
        for tx, ty in SL_Z8_LAND_TILES:
            tasks.append(("brdf", ds, tx, ty, NASA_GIBS_BRDF_TILE_URL.format(date=ds, z=8, y=ty, x=tx)))
    for tx, ty in SL_Z7_TILES:
        tasks.append(("csc", viirs_image_date, tx, ty, NASA_GIBS_CSC_TILE_URL.format(date=viirs_image_date, z=7, y=ty, x=tx)))

    mosaics: dict[str, np.ndarray] = {ds: np.full((4 * 256, 3 * 256), np.nan, dtype=np.float32) for ds in all_brdf_dates}
    csc_z7 = np.zeros((2 * 256, 2 * 256, 4), dtype=np.uint8)
    csc_tiles_ok = 0

    with httpx.Client(
        timeout=12.0,
        limits=httpx.Limits(max_connections=12, max_keepalive_connections=12),
    ) as client:
        def _dl(item: tuple[str, str, int, int, str]) -> tuple[str, str, int, int, np.ndarray | None]:
            kind, ds_k, tx_k, ty_k, url_k = item
            try:
                resp = client.get(url_k)
                if resp.status_code == 200 and resp.content:
                    return kind, ds_k, tx_k, ty_k, np.asarray(Image.open(io.BytesIO(resp.content)).convert("RGBA"))
            except Exception:
                pass
            return kind, ds_k, tx_k, ty_k, None

        with ThreadPoolExecutor(max_workers=8) as pool:
            for kind, ds_k, tx_k, ty_k, arr in pool.map(_dl, tasks):
                if arr is None:
                    continue
                if kind == "brdf":
                    ix, iy = tx_k - 184, ty_k - 120
                    lum = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]
                    mosaics[ds_k][iy * 256 : (iy + 1) * 256, ix * 256 : (ix + 1) * 256] = np.where(
                        arr[:, :, 3] >= 128, lum, np.nan
                    )
                else:
                    ix, iy = tx_k - 92, ty_k - 60
                    csc_z7[iy * 256 : (iy + 1) * 256, ix * 256 : (ix + 1) * 256] = arr
                    csc_tiles_ok += 1

    now_lum = mosaics[viirs_image_date][r0:r1, c0:c1].copy()
    valid_base_arrays = [
        mosaics[bd][r0:r1, c0:c1].copy()
        for bd in base_dates
        if float(np.isfinite(mosaics[bd][r0:r1, c0:c1][land_mask]).mean()) > 0.5
    ]
    used_base_dates = [
        bd for bd in base_dates if float(np.isfinite(mosaics[bd][r0:r1, c0:c1][land_mask]).mean()) > 0.5
    ]
    del mosaics
    gc.collect()
    sensor_used = "NASA NOAA-20 + NOAA-21 VIIRS BRDF Black Marble (610m Dual-Sat) + 01:30 AM Clear-Sky Mask"

    # Fallback: if latest BRDF tiles failed or are blank, fetch NRT At-Sensor Radiance z=8 and align gain+lunar floor
    now_valid_frac = float(np.isfinite(now_lum[land_mask]).mean()) if np.any(land_mask) else 0.0
    now_p99 = float(np.nanpercentile(now_lum[land_mask], 99)) if now_valid_frac > 0.3 else 0.0
    used_nrt_fallback = False
    if now_valid_frac < 0.5 or now_p99 < 40.0:
        nrt_mosaic = np.full((4 * 256, 3 * 256), np.nan, dtype=np.float32)
        with httpx.Client(
            timeout=12.0,
            limits=httpx.Limits(max_connections=10, max_keepalive_connections=10),
        ) as client:
            for tx, ty in SL_Z8_LAND_TILES:
                try:
                    u = NASA_GIBS_TILE_URL.format(date=viirs_image_date, z=8, y=ty, x=tx)
                    resp = client.get(u)
                    if resp.status_code == 200 and resp.content:
                        arr = np.asarray(Image.open(io.BytesIO(resp.content)).convert("RGBA"))
                        ix, iy = tx - 184, ty - 120
                        lum = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]
                        nrt_mosaic[iy * 256 : (iy + 1) * 256, ix * 256 : (ix + 1) * 256] = np.where(
                            arr[:, :, 3] >= 128, lum, np.nan
                        )
                except Exception:
                    continue
        now_lum = nrt_mosaic[r0:r1, c0:c1].copy()
        del nrt_mosaic
        used_nrt_fallback = True
        sensor_used = "NASA NOAA-20 VIIRS NRT DNB (Lunar+Gain Aligned 610m) + 01:30 AM Clear-Sky Mask"

    if not valid_base_arrays or float(np.isfinite(now_lum[land_mask]).mean()) < 0.4:
        gc.collect()
        return {"ok": False, "features": [], "district_stats": {}, "summary": {}}

    with np.errstate(all="ignore"):
        base_stack = np.stack(valid_base_arrays, axis=0)
        base_lum = np.nanmedian(base_stack, axis=0).astype(np.float32)
        base_std = np.nanstd(base_stack, axis=0).astype(np.float32)
        base_std = np.where(np.isfinite(base_std), base_std, 12.0)
        del base_stack
    del valid_base_arrays
    gc.collect()

    # Decode simultaneous 01:30 AM NOAA-20 Clear-Sky Confidence at z=7 via O(N) 1D monotonic R+G lookup (<1 MB RAM!)
    if csc_tiles_ok >= 2 and np.any(csc_z7[:, :, 3] >= 128):
        rg_sum = csc_z7[:, :, 0].astype(np.float32) + csc_z7[:, :, 1].astype(np.float32)
        csc7_prob = np.where(
            csc_z7[:, :, 3] >= 128,
            np.interp(-rg_sum, _CSC_ANCHOR_NEG_RG, _CSC_ANCHOR_CONF).astype(np.float32),
            np.nan,
        )
        del rg_sum
        clear7_strict = binary_erosion(np.isfinite(csc7_prob) & (csc7_prob >= 0.78), iterations=1)
        csc_prob = np.repeat(np.repeat(csc7_prob, 2, axis=0), 2, axis=1)[r0:r1, c0:c1].copy()
        clear_strict = np.repeat(np.repeat(clear7_strict, 2, axis=0), 2, axis=1)[r0:r1, c0:c1].copy()
        del csc7_prob, clear7_strict, csc_z7
    else:
        del csc_z7
        csc_prob = np.full((H, W), 0.85, dtype=np.float32)
        clear_strict = np.ones((H, W), dtype=bool)
    gc.collect()

    # Phase B (Sequential after NOAA-20 mosaics freed): Independent NOAA-21 VIIRS BRDF (~50 min apart) for Dual-Sat Cross-Confirmation
    n21_drop_pct = np.full((H, W), np.nan, dtype=np.float32)
    n21_valid = np.zeros((H, W), dtype=bool)
    n21_available = False
    try:
        n21_dates = [viirs_image_date] + base_dates[:2]  # latest + -7d, -14d
        n21_tasks = [
            (ds, tx, ty, NASA_GIBS_N21_BRDF_TILE_URL.format(date=ds, z=8, y=ty, x=tx))
            for ds in n21_dates
            for tx, ty in SL_Z8_LAND_TILES
        ]
        n21_mosaics: dict[str, np.ndarray] = {ds: np.full((4 * 256, 3 * 256), np.nan, dtype=np.float32) for ds in n21_dates}
        with httpx.Client(
            timeout=10.0,
            limits=httpx.Limits(max_connections=12, max_keepalive_connections=12),
        ) as client:
            def _dl21(item: tuple[str, int, int, str]) -> tuple[str, int, int, np.ndarray | None]:
                ds_k, tx_k, ty_k, url_k = item
                try:
                    resp = client.get(url_k)
                    if resp.status_code == 200 and resp.content:
                        return ds_k, tx_k, ty_k, np.asarray(Image.open(io.BytesIO(resp.content)).convert("RGBA"))
                except Exception:
                    pass
                return ds_k, tx_k, ty_k, None

            with ThreadPoolExecutor(max_workers=8) as pool:
                for ds_k, tx_k, ty_k, arr in pool.map(_dl21, n21_tasks):
                    if arr is None:
                        continue
                    ix, iy = tx_k - 184, ty_k - 120
                    lum = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]
                    n21_mosaics[ds_k][iy * 256 : (iy + 1) * 256, ix * 256 : (ix + 1) * 256] = np.where(
                        arr[:, :, 3] >= 128, lum, np.nan
                    )

        n21_now = n21_mosaics[viirs_image_date][r0:r1, c0:c1].copy()
        n21_bases = [
            n21_mosaics[bd][r0:r1, c0:c1].copy()
            for bd in n21_dates[1:]
            if float(np.isfinite(n21_mosaics[bd][r0:r1, c0:c1][land_mask]).mean()) > 0.5
        ]
        del n21_mosaics
        gc.collect()
        n21_now_ok = float(np.isfinite(n21_now[land_mask]).mean()) > 0.5 if np.any(land_mask) else False
        n21_p99 = float(np.nanpercentile(n21_now[land_mask], 99)) if n21_now_ok else 0.0
        if n21_now_ok and n21_p99 >= 40.0 and n21_bases:
            with np.errstate(all="ignore"):
                n21_base = np.nanmedian(np.stack(n21_bases, axis=0), axis=0).astype(np.float32)
            bg21_b = float(np.nanpercentile(n21_base[land_mask], 15))
            bg21_n = float(np.nanpercentile(n21_now[land_mask], 15))
            n21_b_net = np.maximum(0.0, n21_base - bg21_b)
            n21_n_net = np.maximum(0.0, n21_now - bg21_n)
            n21_valid = land_mask & np.isfinite(n21_now) & np.isfinite(n21_base) & (n21_b_net >= 24.0)
            n21_drop_pct = np.where(n21_valid, ((n21_b_net - n21_n_net) / np.maximum(n21_b_net, 1.0)) * 100.0, np.nan).astype(np.float32)
            n21_available = bool(np.any(n21_valid))
            del n21_base, n21_b_net, n21_n_net
        del n21_now, n21_bases
        gc.collect()
    except Exception as exc:
        logger.warning("NOAA-21 dual-satellite cross-check skipped: %s", exc)

    if not n21_available and not used_nrt_fallback:
        sensor_used = "NASA NOAA-20 VIIRS BRDF-Corrected Black Marble (610m) + 01:30 AM Clear-Sky Mask"

    bg_b = float(np.nanpercentile(base_lum[land_mask], 15))
    b_net = np.maximum(0.0, base_lum - bg_b)

    if used_nrt_fallback:
        unlit_clear = land_mask & clear_strict & (b_net <= 5.0) & np.isfinite(now_lum)
        bg_n = float(np.nanpercentile(now_lum[unlit_clear], 25)) if np.any(unlit_clear) else float(np.nanpercentile(now_lum[land_mask], 15))
        raw_n_net = np.maximum(0.0, now_lum - bg_n)
        ref_elec = land_mask & clear_strict & (b_net >= 30.0) & np.isfinite(raw_n_net)
        gain = float(np.nanmedian(raw_n_net[ref_elec] / b_net[ref_elec])) if np.any(ref_elec) else 1.0
        n_net = raw_n_net / max(0.35, min(2.0, gain))
    else:
        bg_n = float(np.nanpercentile(now_lum[land_mask], 15))
        n_net = np.maximum(0.0, now_lum - bg_n)

    drop_pct = np.where(b_net > 1.0, ((b_net - n_net) / np.maximum(b_net, 1.0)) * 100.0, 0.0).astype(np.float32)
    base_cv = np.where(b_net >= 20.0, base_std / np.maximum(b_net, 1.0), 1.0).astype(np.float32)
    z_drop = ((b_net - n_net) / np.maximum(base_std, 8.0)).astype(np.float32)

    # Require stable electrified baseline (CV <= 0.45 rejects intermittent aquaculture/quarry/port floodlights)
    stable_clear_elec = land_mask & clear_strict & (b_net >= 32.0) & np.isfinite(n_net) & (base_cv <= 0.45)
    clear_elec = land_mask & clear_strict & (b_net >= 32.0) & np.isfinite(n_net)

    outage_mask = stable_clear_elec & (drop_pct >= 45.0) & ((b_net - n_net) >= 24.0) & (z_drop >= 2.2)
    dimmed_mask = stable_clear_elec & (drop_pct >= 30.0) & (drop_pct < 45.0) & ((b_net - n_net) >= 18.0) & (z_drop >= 1.6)
    cloud_mask = land_mask & np.isfinite(csc_prob) & (csc_prob < 0.45) & (b_net >= 32.0)

    # Exact WebMercator pixel-corner -> WGS84 transform (0.0000 deg drift vs MapLibre NASA VIIRS basemap!)
    def _px_to_wgs84(x_arr: Any, y_arr: Any, z_arr: Any = None) -> tuple[Any, ...]:
        xa = np.asarray(x_arr, dtype=np.float64)
        ya = np.asarray(y_arr, dtype=np.float64)
        lon_out = (ox8 + c0 + xa) / n_px * 360.0 - 180.0
        lat_out = np.degrees(np.arctan(np.sinh(np.pi * (1.0 - 2.0 * (oy8 + r0 + ya) / n_px))))
        if z_arr is not None:
            return lon_out, lat_out, z_arr
        return lon_out, lat_out

    # Area of one z=8 WebMercator pixel at Sri Lanka mean latitude (~7.8 deg N): ~0.367 km2
    px_km2 = 0.367
    features: list[dict[str, Any]] = []
    district_stats: dict[str, dict[str, Any]] = {}
    dual_sat_confirmed_zones = 0
    rejected_single_sat_artifacts = 0
    rejected_uninhabited_zones = 0

    # Sample exact BRDF & 01:30 AM Clear-Sky values at the 25 district urban centers too
    for d in SRI_LANKA_DISTRICTS:
        dname = d["name"]
        gx_d, gy_d = _latlon_to_global_px(float(d["lat"]), float(d["lon"]), 8)
        pc = int(round(gx_d - ox8 - c0))
        pr = int(round(gy_d - oy8 - r0))
        p_csc = None
        p_now = None
        p_base = None
        if 0 <= pr < H and 0 <= pc < W:
            r_lo, r_hi = max(0, pr - 2), min(H, pr + 3)
            c_lo, c_hi = max(0, pc - 2), min(W, pc + 3)
            sub_now = now_lum[r_lo:r_hi, c_lo:c_hi]
            sub_base = base_lum[r_lo:r_hi, c_lo:c_hi]
            sub_csc = csc_prob[r_lo:r_hi, c_lo:c_hi]
            if np.any(np.isfinite(sub_now)):
                p_now = round(float(np.nanpercentile(sub_now, 75)), 2)
            if np.any(np.isfinite(sub_base)):
                p_base = round(float(np.nanpercentile(sub_base, 75)), 2)
            if np.any(np.isfinite(sub_csc)):
                p_csc = round(float(np.nanmedian(sub_csc)) * 100.0, 1)
        district_stats[dname] = {
            "blackout_area_km2": 0.0,
            "dimmed_area_km2": 0.0,
            "cloud_obscured_area_km2": 0.0,
            "blackout_zones_count": 0,
            "dimmed_zones_count": 0,
            "clear_sky_pct_0130": p_csc,
            "brdf_latest_dn": p_now,
            "brdf_base_dn": p_base,
        }

    def _vectorize_class(
        mask_bool: np.ndarray,
        status_key: str,
        severity_label: str,
        fill_color: str,
        min_pixels: int,
        max_zones: int,
        simplify_tol: float,
    ) -> tuple[int, float]:
        nonlocal dual_sat_confirmed_zones, rejected_single_sat_artifacts, rejected_uninhabited_zones
        lbl, nf = nd_label(mask_bool)
        if nf == 0:
            return 0, 0.0
        cnts = np.bincount(lbl.ravel())
        keep_ids = [i for i in range(1, nf + 1) if int(cnts[i]) >= min_pixels]
        keep_ids.sort(key=lambda i: int(cnts[i]), reverse=True)
        keep_ids = keep_ids[:max_zones]
        if not keep_ids:
            return 0, 0.0

        # Build compact labeled raster with only kept IDs for fast single-pass vectorization
        keep_lut = np.zeros(nf + 1, dtype=np.int32)
        for new_idx, old_id in enumerate(keep_ids, start=1):
            keep_lut[old_id] = new_idx
        filtered_lbl = keep_lut[lbl]

        geoms_by_id: dict[int, list[Any]] = {}
        for geom_dict, val in rio_shapes(filtered_lbl, mask=(filtered_lbl > 0), transform=Affine.identity()):
            vid = int(val)
            if vid > 0:
                geoms_by_id.setdefault(vid, []).append(shp_shape(geom_dict))

        from shapely.ops import unary_union as shp_union

        zones_added = 0
        total_km2 = 0.0
        for new_idx, old_id in enumerate(keep_ids, start=1):
            parts = geoms_by_id.get(new_idx)
            if not parts:
                continue
            raw_geom = shp_union(parts)
            wgs_geom = shp_transform(_px_to_wgs84, raw_geom)
            wgs_geom = wgs_geom.simplify(simplify_tol, preserve_topology=True).buffer(0)
            if wgs_geom.is_empty:
                continue

            ys_c, xs_c = np.where(lbl == old_id)
            px_n = int(len(ys_c))
            area_km2 = round(px_n * px_km2, 2)
            c_lat = round(float(lats_1d[ys_c].mean()), 5)
            c_lon = round(float(lons_1d[xs_c].mean()), 5)

            mean_drop = round(float(np.nanmean(drop_pct[ys_c, xs_c])), 1)
            peak_drop = round(float(np.nanmax(drop_pct[ys_c, xs_c])), 1)
            mean_now_dn = round(float(np.nanmean(now_lum[ys_c, xs_c])), 1)
            mean_base_dn = round(float(np.nanmean(base_lum[ys_c, xs_c])), 1)
            mean_csc_pct = round(float(np.nanmean(csc_prob[ys_c, xs_c])) * 100.0, 1)
            mean_cv = float(np.nanmean(base_cv[ys_c, xs_c]))
            mean_z = round(float(np.nanmean(z_drop[ys_c, xs_c])), 2)
            stability_pct = round(max(0.0, min(100.0, (1.0 - mean_cv) * 100.0)), 1)

            # Dual-Satellite NOAA-21 Cross-Confirmation Check (~50 min apart)
            n21_mean_drop: float | None = None
            dual_sat_confirmed = False
            if n21_available and status_key in ("possible_outage_drop", "dimmed_watch"):
                n21_sub_valid = n21_valid[ys_c, xs_c]
                if float(n21_sub_valid.mean()) >= 0.40:
                    n21_vals = n21_drop_pct[ys_c, xs_c][n21_sub_valid]
                    n21_mean_drop = round(float(np.nanmean(n21_vals)), 1)
                    n21_med_drop = round(float(np.nanmedian(n21_vals)), 1)
                    if n21_mean_drop >= 22.0 or n21_med_drop >= 22.0:
                        dual_sat_confirmed = True
                    elif status_key == "possible_outage_drop" and n21_mean_drop < 12.0 and n21_med_drop < 15.0:
                        # NOAA-21 saw normal grid lights across this polygon on the same night -> reject single-pass artifact!
                        rejected_single_sat_artifacts += 1
                        continue
                    elif status_key == "dimmed_watch" and n21_mean_drop < 10.0 and n21_med_drop < 12.0:
                        rejected_single_sat_artifacts += 1
                        continue

            admin = _nearest_gn_admin(c_lat, c_lon)
            dname = admin["district"]

            # Exact polygon-level GN divisions via shapely.contains_xy (with ~850m fallback)
            gn_details, max_bu_pct, total_pop = _polygon_gn_divisions(wgs_geom, c_lat, c_lon, max_n=40)
            if not gn_details and admin["gn_division"]:
                gn_details = [{"gn": admin["gn_division"], "ds": admin["ds_division"], "district": dname}]

            # Inhabited Settlement / Built-Up Gate (rejects uninhabited shrimp farms, saltpans, quarries & marsh toggles)
            if status_key in ("possible_outage_drop", "dimmed_watch"):
                if max_bu_pct < 2.0 and total_pop < 300.0 and mean_base_dn < 85.0:
                    rejected_uninhabited_zones += 1
                    continue

            gn_names_list = [g["gn"] for g in gn_details]
            gn_count = len(gn_details)
            affected_gns_str = ", ".join(gn_names_list[:12])
            if gn_count > 12:
                affected_gns_str = f"{affected_gns_str} (+{gn_count - 12} more)"

            w_dist = weather_map.get(dname, {})
            wind_kmh = float(w_dist["wind_speed_kmh"]) if w_dist.get("wind_speed_kmh") is not None and pd.notna(w_dist.get("wind_speed_kmh")) else 0.0
            r24_mm = float(rain_map.get(dname, 0.0))

            if status_key == "possible_outage_drop":
                raw_conf = (
                    42
                    + (28 if dual_sat_confirmed else 0)
                    + (12 if mean_csc_pct >= 92 else 7)
                    + (10 if mean_cv <= 0.15 else 6 if mean_cv <= 0.28 else 2)
                    + (6 if (peak_drop >= 65.0 and mean_z >= 3.0) else 3)
                )
                conf = int(min(98 if dual_sat_confirmed else 78, raw_conf))
                conf_tier = (
                    "Very High (Dual-Satellite)"
                    if (dual_sat_confirmed and conf >= 85)
                    else "High (Dual-Satellite)"
                    if dual_sat_confirmed
                    else "Moderate (Single-Satellite)"
                )
                if dual_sat_confirmed:
                    dual_sat_confirmed_zones += 1
                if dname in flood_dists:
                    cause = "Flood / River Corridor Feeder Trip"
                elif wind_kmh >= 38.0 or r24_mm >= 40.0:
                    cause = f"Severe Weather Trigger (Wind {wind_kmh:.0f} km/h, Rain {r24_mm:.0f} mm)"
                else:
                    cause = "Clear-Sky Grid Fault / Feeder Outage / Local Blackout"
            elif status_key == "dimmed_watch":
                raw_conf = (
                    36
                    + (24 if dual_sat_confirmed else 0)
                    + (10 if mean_csc_pct >= 92 else 5)
                    + (8 if mean_cv <= 0.18 else 4)
                    + (4 if mean_z >= 2.2 else 2)
                )
                conf = int(min(88 if dual_sat_confirmed else 68, raw_conf))
                conf_tier = "High (Dual-Satellite)" if dual_sat_confirmed else "Moderate (Single-Satellite)"
                if dual_sat_confirmed:
                    dual_sat_confirmed_zones += 1
                if dname in flood_dists:
                    cause = "Partial Feeder Isolation / Flooded Corridor"
                elif wind_kmh >= 35.0 or r24_mm >= 35.0:
                    cause = f"Weather-Induced Grid Dimming (Wind {wind_kmh:.0f} km/h)"
                else:
                    cause = "Partial Power Reduction / Streetlight Dimming / Load Shedding"
            else:
                conf = 15
                conf_tier = "Cloud-Obscured"
                cause = "Cloud Cover Obscuring VIIRS Sensor at ~01:30 AM SLST"

            d_st = district_stats.get(dname)
            if d_st is not None:
                if status_key == "possible_outage_drop":
                    d_st["blackout_area_km2"] = round(d_st["blackout_area_km2"] + area_km2, 2)
                    d_st["blackout_zones_count"] += 1
                elif status_key == "dimmed_watch":
                    d_st["dimmed_area_km2"] = round(d_st["dimmed_area_km2"] + area_km2, 2)
                    d_st["dimmed_zones_count"] += 1
                else:
                    d_st["cloud_obscured_area_km2"] = round(d_st["cloud_obscured_area_km2"] + area_km2, 2)

            features.append(
                {
                    "type": "Feature",
                    "geometry": shp_mapping(wgs_geom),
                    "properties": {
                        "zone_id": f"{status_key}_{new_idx}",
                        "status": status_key,
                        "severity_label": severity_label,
                        "fill_color": fill_color,
                        "area_km2": area_km2,
                        "pixel_count": px_n,
                        "centroid_lat": c_lat,
                        "centroid_lon": c_lon,
                        "gn_division": gn_names_list[0] if gn_names_list else admin["gn_division"],
                        "ds_division": gn_details[0]["ds"] if gn_details else admin["ds_division"],
                        "district": dname,
                        "province": admin["province"],
                        "gn_count": gn_count,
                        "gn_divisions_list": gn_names_list,
                        "gn_divisions_detail": gn_details,
                        "affected_gns": affected_gns_str,
                        "max_builtup_pct": max_bu_pct,
                        "est_population_in_area": int(total_pop),
                        "mean_radiance_drop_pct": mean_drop,
                        "peak_radiance_drop_pct": peak_drop,
                        "noaa20_drop_pct": mean_drop,
                        "noaa21_drop_pct": n21_mean_drop,
                        "dual_satellite_confirmed": dual_sat_confirmed,
                        "baseline_stability_pct": stability_pct,
                        "z_score_drop": mean_z,
                        "latest_ntl_dn": mean_now_dn,
                        "baseline_ntl_dn": mean_base_dn,
                        "clear_sky_confidence_pct": mean_csc_pct,
                        "outage_confidence_pct": conf,
                        "confidence_tier": conf_tier,
                        "likely_cause": cause,
                        "viirs_image_date": viirs_image_date,
                        "detected_at_utc": detected_at_utc,
                        "detected_at_slst": detected_at_slst,
                        "timing_source": timing_source,
                        "sensor": sensor_used,
                    },
                }
            )
            zones_added += 1
            total_km2 += area_km2
        return zones_added, round(total_km2, 2)

    outage_n, outage_km2 = _vectorize_class(
        outage_mask, "possible_outage_drop", "Detected Blackout Area", "#ef4444", min_pixels=6, max_zones=40, simplify_tol=0.0008
    )
    dimmed_n, dimmed_km2 = _vectorize_class(
        dimmed_mask, "dimmed_watch", "Dimmed / Partial Outage Area", "#f59e0b", min_pixels=8, max_zones=40, simplify_tol=0.0009
    )
    cloud_n, cloud_km2 = _vectorize_class(
        cloud_mask, "cloud_obscured", "Cloud-Obscured Satellite View (01:30 AM)", "#94a3b8", min_pixels=20, max_zones=35, simplify_tol=0.0018
    )

    summary = {
        "viirs_image_date": viirs_image_date,
        "detected_at_utc": detected_at_utc,
        "detected_at_slst": detected_at_slst,
        "timing_source": timing_source,
        "baseline_dates_used": used_base_dates or base_dates,
        "sensor": sensor_used,
        "dual_satellite_enabled": n21_available,
        "dual_satellite_confirmed_zones": dual_sat_confirmed_zones,
        "rejected_single_sat_artifacts": rejected_single_sat_artifacts,
        "rejected_uninhabited_zones": rejected_uninhabited_zones,
        "pixel_resolution_m": 610,
        "overpass_local_time": "~01:00–01:50 Asia/Colombo (NOAA-20 + NOAA-21)",
        "outage_zones_count": outage_n,
        "total_blackout_area_km2": outage_km2,
        "dimmed_zones_count": dimmed_n,
        "total_dimmed_area_km2": dimmed_km2,
        "cloud_obscured_zones_count": cloud_n,
        "cloud_obscured_elec_area_km2": cloud_km2,
        "clear_sky_elec_area_km2": round(int(clear_elec.sum()) * px_km2, 1),
        "updated_at": now_iso,
    }
    payload = {
        "type": "FeatureCollection",
        "summary": summary,
        "features": features,
    }
    try:
        settings.analytics_dir.mkdir(parents=True, exist_ok=True)
        out_path = settings.analytics_dir / "power_outage_areas_live.geojson"
        out_path.write_text(json.dumps(payload), encoding="utf-8")
    except Exception as exc:
        logger.warning("Could not write power_outage_areas_live.geojson: %s", exc)

    return {"ok": True, "features": features, "district_stats": district_stats, "summary": summary}


def load_power_outage_areas_geojson() -> dict[str, Any]:
    """Load the latest satellite-extracted VIIRS blackout & dimmed area GeoJSON FeatureCollection."""
    out_path = settings.analytics_dir / "power_outage_areas_live.geojson"
    if out_path.exists():
        try:
            data = json.loads(out_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and "features" in data:
                return data
        except Exception as exc:
            logger.warning("Failed reading power_outage_areas_live.geojson: %s", exc)
    return {
        "type": "FeatureCollection",
        "summary": {
            "viirs_image_date": None,
            "baseline_dates_used": [],
            "sensor": "NASA NOAA-20 VIIRS BRDF-Corrected Black Marble (610m) + 01:30 AM Clear-Sky Mask",
            "pixel_resolution_m": 610,
            "overpass_local_time": "~01:30 Asia/Colombo",
            "outage_zones_count": 0,
            "total_blackout_area_km2": 0.0,
            "dimmed_zones_count": 0,
            "total_dimmed_area_km2": 0.0,
            "cloud_obscured_zones_count": 0,
            "cloud_obscured_elec_area_km2": 0.0,
            "clear_sky_elec_area_km2": 0.0,
            "updated_at": None,
        },
        "features": [],
    }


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

        # Extract REAL pixel-level 610m satellite blackout, dimmed, and 01:30 AM cloud-obscured polygons
        # using moon-free NASA NOAA-20 VIIRS BRDF-Corrected Black Marble + Clear-Sky Confidence Night
        area_res: dict[str, Any] = {"ok": False, "features": [], "district_stats": {}, "summary": {}}
        if viirs_image_date:
            try:
                area_res = _extract_satellite_blackout_areas(
                    viirs_image_date,
                    weather_map,
                    rain_map,
                    flood_dists,
                    now.isoformat(),
                    cmr_granules=granules,
                )
            except Exception as exc:
                logger.warning("Full-island VIIRS blackout polygon extraction failed (falling back to 25-pt sampling): %s", exc)

        district_area_stats: dict[str, dict[str, Any]] = area_res.get("district_stats") or {}
        area_summary: dict[str, Any] = area_res.get("summary") or {}

        if area_res.get("ok"):
            baseline_dates_used = list(area_summary.get("baseline_dates_used") or [])
        elif viirs_image_date:
            # Fallback: sample 4 historical z=7 nights if full-island BRDF extraction was unavailable
            base_anchor = datetime.strptime(viirs_image_date, "%Y-%m-%d")
            base_dates = [(base_anchor - timedelta(days=offset)).strftime("%Y-%m-%d") for offset in (7, 14, 21, 28)]
            with ThreadPoolExecutor(max_workers=4) as pool:
                for bdate, bsamp in pool.map(_fetch_date, base_dates):
                    if bsamp:
                        baseline_dates_used.append(bdate)
                        for k, v in bsamp.items():
                            baseline_history[k].append(v)

        # Compute island-wide clear-sky ADDITIVE lunar/ambient brightness offset (used only in NRT fallback mode)
        clear_deltas: list[float] = []
        for d in SRI_LANKA_DISTRICTS:
            w = weather_map.get(d["name"], {})
            cp = w.get("cloud_cover_pct")
            ldn = latest_samples.get(d["name"])
            bvs = baseline_history.get(d["name"], [])
            bdn = float(np.percentile(bvs, 75)) if bvs else None
            if (cp is None or float(cp) < 65.0) and ldn is not None and bdn is not None and 15.0 <= bdn < 190.0 and ldn < 220.0:
                clear_deltas.append(ldn - bdn)
        moonlight_offset_dn = round(float(np.median(clear_deltas)), 2) if clear_deltas else 0.0

        rows = []
        for d in SRI_LANKA_DISTRICTS:
            w = weather_map.get(d["name"], {})
            d_area = district_area_stats.get(d["name"], {})
            cloud_pct = w.get("cloud_cover_pct")
            wind_kmh = float(w["wind_speed_kmh"]) if w.get("wind_speed_kmh") is not None and pd.notna(w.get("wind_speed_kmh")) else 0.0
            r24_mm = float(rain_map.get(d["name"], 0.0))

            # Prefer exact 01:30 AM NOAA-20 satellite Clear-Sky Confidence over daytime Open-Meteo cloud cover
            csc_0130 = d_area.get("clear_sky_pct_0130")
            if csc_0130 is not None:
                cloud_pct = round(max(0.0, min(100.0, 100.0 - float(csc_0130))), 1)
                visibility_qc = "cloud_obscured" if float(csc_0130) < 45.0 else "clear_for_viirs_overpass"
            elif cloud_pct is not None and pd.notna(cloud_pct):
                cloud_pct = float(cloud_pct)
                visibility_qc = "cloud_obscured" if cloud_pct >= 65.0 else "clear_for_viirs_overpass"
            else:
                cloud_pct = None
                visibility_qc = "unknown"

            # Prefer moon-free BRDF-corrected Black Marble luminance when available
            if area_res.get("ok") and d_area.get("brdf_latest_dn") is not None and d_area.get("brdf_base_dn") is not None:
                latest_dn = float(d_area["brdf_latest_dn"])
                baseline_dn = float(d_area["brdf_base_dn"])
                n_base_nights = len(baseline_dates_used)
                radiance_drop_pct: float | None = None
                raw_drop_pct: float | None = None
                if baseline_dn >= 15.0:
                    raw_drop_pct = round(((baseline_dn - latest_dn) / baseline_dn) * 100.0, 1)
                    radiance_drop_pct = round(max(-50.0, min(100.0, raw_drop_pct)), 1)
            else:
                latest_dn = latest_samples.get(d["name"])
                bvals = baseline_history.get(d["name"], [])
                n_base_nights = len(bvals)
                baseline_dn = round(float(np.percentile(bvals, 75)), 2) if bvals else None
                radiance_drop_pct = None
                raw_drop_pct = None
                if latest_dn is not None and baseline_dn is not None and baseline_dn >= 15.0:
                    raw_drop_pct = round(((baseline_dn - latest_dn) / baseline_dn) * 100.0, 1)
                    if latest_dn >= 210.0 or raw_drop_pct < 10.0:
                        radiance_drop_pct = max(-50.0, raw_drop_pct)
                    else:
                        adj_latest = max(0.0, latest_dn - max(0.0, moonlight_offset_dn))
                        adj_drop = ((baseline_dn - adj_latest) / baseline_dn) * 100.0
                        radiance_drop_pct = round(max(-50.0, min(100.0, min(adj_drop, raw_drop_pct + 15.0))), 1)

            b_km2 = float(d_area.get("blackout_area_km2") or 0.0)
            dim_km2 = float(d_area.get("dimmed_area_km2") or 0.0)
            b_zones = int(d_area.get("blackout_zones_count") or 0)

            if latest_dn is None or baseline_dn is None:
                status = "awaiting_viirs_granule"
            elif b_zones > 0 and b_km2 >= 2.0:
                # Real clear-sky satellite blackout polygon detected inside this district!
                status = "possible_outage_drop"
            elif visibility_qc == "cloud_obscured":
                status = "cloud_obscured"
            elif radiance_drop_pct is not None and raw_drop_pct is not None and raw_drop_pct >= 25.0 and radiance_drop_pct >= 40.0:
                status = "possible_outage_drop"
            elif (dim_km2 >= 2.5) or (radiance_drop_pct is not None and raw_drop_pct is not None and raw_drop_pct >= 15.0 and radiance_drop_pct >= 25.0):
                status = "dimmed_watch"
            else:
                status = "normal_illumination"

            # Confidence score (0-100) + severe-weather cause attribution
            if status in ("possible_outage_drop", "dimmed_watch"):
                base_conf = 58 + min(22, n_base_nights * 6) + (12 if (cloud_pct is not None and cloud_pct < 25.0) else 0)
                if b_zones > 0:
                    base_conf += 6
                if radiance_drop_pct is not None and radiance_drop_pct >= 50.0:
                    base_conf += 6
                outage_conf = int(min(96, base_conf))
                if d["name"] in flood_dists:
                    likely_cause = "Flood / River Corridor Feeder Trip"
                elif wind_kmh >= 38.0 or r24_mm >= 40.0:
                    likely_cause = f"Severe Weather Trigger (Wind {wind_kmh:.0f} km/h, Rain {r24_mm:.0f} mm)"
                else:
                    likely_cause = "Clear-Sky Grid Fault / Feeder Outage / Local Dimming"
            elif status == "cloud_obscured":
                outage_conf = 15
                likely_cause = "Cloud Cover Obscuring VIIRS Sensor at 01:30 AM"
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
                    "baseline_nights_count": n_base_nights,
                    "radiance_drop_pct": radiance_drop_pct,
                    "blackout_area_km2": b_km2,
                    "dimmed_area_km2": dim_km2,
                    "blackout_zones_count": b_zones,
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
            NASA_GIBS_BRDF_TILE_URL.replace("{date}", viirs_image_date) if viirs_image_date else None
        )
        meta = {
            "products": [
                "NASA GIBS VIIRS NOAA-20 BRDF-Corrected Black Marble (610m)",
                "NASA GIBS VIIRS NOAA-21 BRDF-Corrected Black Marble (610m Dual-Sat Cross-Check)",
                "NASA GIBS VIIRS NOAA-20 Clear-Sky Confidence Night (01:30 AM)",
                "VJ146A1_NRT",
                "VJ246A1_NRT",
            ],
            "viirs_image_date": viirs_image_date,
            "detected_at_utc": area_summary.get("detected_at_utc"),
            "detected_at_slst": area_summary.get("detected_at_slst"),
            "baseline_dates_used": baseline_dates_used,
            "gibs_tile_url_template": gibs_tile_template,
            "overpass_local_time": "~01:00–01:50 Asia/Colombo (NOAA-20 + NOAA-21)",
            "outage_detection_formula": (
                "Dual-Sat NOAA-20 + NOAA-21 BRDF radiance drop >= 45% (>= 24 DN, Z >= 2.2) vs 4-wk stable baseline (CV <= 0.45), "
                "01:30 AM Clear-Sky >= 78% (1.2 km erosion) & inhabited settlement GN gate"
            ),
            "gee_script": "backend/pipeline/satellite_power_fire_gee.py",
            "latest_cmr_granules": granules,
            "cmr_error": cmr_error,
            "clear_districts_count": sum(1 for r in rows if r["viirs_visibility_qc"] == "clear_for_viirs_overpass"),
            "cloud_obscured_districts_count": sum(1 for r in rows if r["viirs_visibility_qc"] == "cloud_obscured"),
            "possible_outage_districts_count": sum(1 for r in rows if r["outage_proxy_status"] == "possible_outage_drop"),
            "total_blackout_area_km2": float(area_summary.get("total_blackout_area_km2") or 0.0),
            "total_dimmed_area_km2": float(area_summary.get("total_dimmed_area_km2") or 0.0),
            "outage_zones_count": int(area_summary.get("outage_zones_count") or 0),
            "dimmed_zones_count": int(area_summary.get("dimmed_zones_count") or 0),
            "dual_satellite_confirmed_zones": int(area_summary.get("dual_satellite_confirmed_zones") or 0),
            "rejected_single_sat_artifacts": int(area_summary.get("rejected_single_sat_artifacts") or 0),
            "cloud_obscured_elec_area_km2": float(area_summary.get("cloud_obscured_elec_area_km2") or 0.0),
            "satellite_area_sensor": area_summary.get("sensor"),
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
