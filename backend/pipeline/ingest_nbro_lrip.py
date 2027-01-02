"""Ingest Official NBRO Landslide Risk Information Portal (LRIP) GIS datasets & 1:10k/1:50k Hazard Zonation tiles.

Source portal: https://lrip.nbro.gov.lk/portal/apps/webappviewer/index.html?id=7524ad70c98e4124a6f4dfed6ea615fe

Extracts:
  1. Multi-year dated NBRO Landslide Incidents (2021-2025, Incident_Reporting_view2/FeatureServer/0)
  2. Official NBRO Site-Specific Landslide Investigations (7,645 pts, SPI_Public_New/MapServer/0)
  3. Official NBRO Post-Ditwah Landslide Points (1,436 pts, Hosted/LSP_12_15_3PM_BJ/FeatureServer/0)
  4. Official NBRO 1:10,000 (LHazard10K_U3) & 1:50,000 (Hazard_50_District) Landslide Hazard Zonation
     sampled from public ArcGIS MapServer tiles at z=11 (~76 m/px) onto all 14,043 GN divisions and training points.

NOTE: Uses NBRO static geological hazard zonation and historical inventories purely for ML model training
and static susceptibility enrichment. Live dynamic alerts remain 100% driven by our ML ensemble.
"""
from __future__ import annotations

import io
import logging
import math
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pandas as pd
from PIL import Image
from scipy.spatial import cKDTree

from app.config import settings
from app.db_duckdb import get_duckdb

logger = logging.getLogger("lankaweather.pipeline.ingest_nbro_lrip")

NBRO_LRIP_BASE = "https://lrip.nbro.gov.lk/arcgis/rest/services"
NBRO_INCIDENTS_URL = f"{NBRO_LRIP_BASE}/Hosted/Incident_Reporting_view2/FeatureServer/0/query"
NBRO_SPI_URL = f"{NBRO_LRIP_BASE}/SPI_Public_New/SPI_Public_New/MapServer/0/query"
NBRO_DITWAH_PTS_URL = f"{NBRO_LRIP_BASE}/Hosted/LSP_12_15_3PM_BJ/FeatureServer/0/query"
NBRO_HAZARD_50K_TILE = f"{NBRO_LRIP_BASE}/Hosted/Hazard_50_District/MapServer/tile/{{z}}/{{y}}/{{x}}"
NBRO_HAZARD_10K_TILE = f"{NBRO_LRIP_BASE}/Hosted/LHazard10K_U3/MapServer/tile/{{z}}/{{y}}/{{x}}"

# Official NBRO 1:50,000 & 1:10,000 legend RGB palette -> quantitative geological hazard prior [0.05..1.00]
_NBRO_PALETTE_RGB = np.array(
    [
        [165, 254, 164],  # 0: Landslides not likely to occur (light green)
        [254, 244, 141],  # 1: Modest level of landslide hazard exist (yellow)
        [254, 172, 0],    # 2: Landslides are to be expected (orange)
        [99, 0, 0],       # 3: Landslides most likely to occur (dark maroon)
        [230, 0, 0],      # 4: Landslides have occurred in the Past (bright red, 1:10k)
        [169, 0, 230],    # 5: Subsidence & Rockfall (purple, 1:10k)
        [225, 225, 225],  # 6: Inaccessible steep slopes (gray, 1:10k)
        [227, 242, 187],  # 7: <all other values> / low background (pale green)
        [0, 112, 255],    # 8: Streams / Reservoir (water - ignore)
        [255, 255, 255],  # 9: White border / stream fill (ignore)
    ],
    dtype=np.float32,
)
_NBRO_PALETTE_SCORES = np.array(
    [0.10, 0.40, 0.72, 0.95, 1.00, 0.92, 0.60, 0.12, np.nan, np.nan],
    dtype=np.float32,
)


def _latlon_to_tile_px(lat: float, lon: float, zoom: int = 11) -> tuple[int, int, int, int]:
    n = 2.0 ** zoom
    xf = (lon + 180.0) / 360.0 * n
    yf = (1.0 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2.0 * n
    tx, ty = int(xf), int(yf)
    px = min(255, max(0, int((xf - tx) * 256)))
    py = min(255, max(0, int((yf - ty) * 256)))
    return tx, ty, px, py


def _decode_nbro_tile_to_score(rgba: np.ndarray) -> np.ndarray:
    """Map an RGBA 256x256 NBRO Hazard Zonation tile to float32 susceptibility scores [0.10..1.00] (NaN if transparent/water)."""
    alpha = rgba[:, :, 3]
    out = np.full((256, 256), np.nan, dtype=np.float32)
    mask = alpha >= 128
    if not np.any(mask):
        return out
    rgb = rgba[mask, :3].astype(np.float32)
    # Vectorized nearest palette color lookup (10 classes -> tiny memory footprint < 3 MB)
    diffs = rgb[:, None, :] - _NBRO_PALETTE_RGB[None, :, :]
    d2 = np.sum(diffs * diffs, axis=2)
    best_idx = np.argmin(d2, axis=1)
    min_d2 = d2[np.arange(len(rgb)), best_idx]
    scores = _NBRO_PALETTE_SCORES[best_idx]
    # Reject anti-aliased / legend-foreign RGBs far from every official class (> 85^2 RGB distance)
    scores = np.where(min_d2 <= 7225.0, scores, np.nan)
    out[mask] = scores
    return out


def _score_to_nbro_label(val: float) -> str:
    if not np.isfinite(val) or val <= 0.08:
        return "Unmapped / Lowland"
    if val >= 0.90:
        return "Most Likely / Past Landslide"
    if val >= 0.65:
        return "Landslides Expected"
    if val >= 0.30:
        return "Modest Hazard"
    return "Not Likely"


def _paginate_arcgis_features(
    client: httpx.Client,
    url: str,
    out_fields: str = "*",
    page_size: int = 1000,
    max_records: int = 15000,
) -> list[dict[str, Any]]:
    """Fetch all features from an ArcGIS FeatureServer/MapServer layer via resultOffset pagination."""
    all_feats: list[dict[str, Any]] = []
    offset = 0
    while offset < max_records:
        resp = client.get(
            url,
            params={
                "where": "1=1",
                "outFields": out_fields,
                "outSR": 4326,
                "resultOffset": offset,
                "resultRecordCount": page_size,
                "f": "json",
            },
        )
        resp.raise_for_status()
        data = resp.json()
        feats = data.get("features") or []
        if not feats:
            break
        all_feats.extend(feats)
        if len(feats) < page_size and not data.get("exceededTransferLimit"):
            break
        offset += len(feats)
    return all_feats


def _geom_centroid_latlon(geom: dict[str, Any] | None) -> tuple[float | None, float | None]:
    if not isinstance(geom, dict):
        return None, None
    if geom.get("x") is not None and geom.get("y") is not None:
        return float(geom["y"]), float(geom["x"])
    rings = geom.get("rings")
    if rings and isinstance(rings, list) and rings[0]:
        pts = np.asarray(rings[0], dtype=float)
        if pts.ndim == 2 and pts.shape[1] >= 2 and len(pts) > 0:
            return float(np.mean(pts[:, 1])), float(np.mean(pts[:, 0]))
    return None, None


def fetch_nbro_lrip_inventories(force_refresh: bool = False) -> dict[str, pd.DataFrame]:
    """Download & cache official NBRO LRIP dated Incidents, 7,645 SPI investigations, and 1,436 Ditwah points."""
    settings.analytics_dir.mkdir(parents=True, exist_ok=True)
    p_inc = settings.analytics_dir / "nbro_lrip_incidents.parquet"
    p_spi = settings.analytics_dir / "nbro_lrip_spi_investigations.parquet"
    p_dit = settings.analytics_dir / "nbro_lrip_ditwah_points.parquet"

    if not force_refresh and p_inc.exists() and p_spi.exists() and p_dit.exists():
        return {
            "incidents": pd.read_parquet(p_inc),
            "spi": pd.read_parquet(p_spi),
            "ditwah": pd.read_parquet(p_dit),
        }

    with httpx.Client(timeout=30.0, verify=False, follow_redirects=True) as client:
        # 1. Dated Multi-Year NBRO Incidents (2021-2025)
        raw_inc = _paginate_arcgis_features(
            client,
            NBRO_INCIDENTS_URL,
            out_fields="objectid,province_1,district_1,dsd_1,gnd_1,incidentdate,inspectiondate,hazard_type,risk_level,death_number,fully_damage,partial_damage,landuse_exist",
            page_size=500,
        )
        inc_rows: list[dict[str, Any]] = []
        for f in raw_inc:
            a = f.get("attributes") or {}
            lat, lon = _geom_centroid_latlon(f.get("geometry"))
            if lat is None or lon is None or not (5.8 <= lat <= 9.95 and 79.4 <= lon <= 82.0):
                continue
            ts = a.get("incidentdate") or a.get("inspectiondate")
            inc_date = None
            if ts is not None:
                try:
                    inc_date = datetime.fromtimestamp(float(ts) / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")
                except Exception:
                    inc_date = None
            inc_rows.append(
                {
                    "objectid": a.get("objectid"),
                    "lat": round(lat, 6),
                    "lon": round(lon, 6),
                    "province": str(a.get("province_1") or "").title().strip(),
                    "district": str(a.get("district_1") or "").title().strip(),
                    "ds_division": str(a.get("dsd_1") or "").title().strip(),
                    "gn_division": str(a.get("gnd_1") or "").strip(),
                    "incident_date": inc_date,
                    "hazard_type": str(a.get("hazard_type") or "Landslide").strip(),
                    "nbro_risk_level": str(a.get("risk_level") or "").strip(),
                    "deaths": int(a.get("death_number") or 0),
                    "fully_damaged": int(a.get("fully_damage") or 0),
                    "partial_damaged": int(a.get("partial_damage") or 0),
                    "landuse": str(a.get("landuse_exist") or "").strip(),
                }
            )
        df_inc = pd.DataFrame(inc_rows)
        df_inc.to_parquet(p_inc, index=False)

        # 2. 7,645 Official NBRO Site-Specific Landslide Investigations (SPI)
        raw_spi = _paginate_arcgis_features(
            client,
            NBRO_SPI_URL,
            out_fields="OBJECTID_12,No_,District,DSD_1,GND,X,Y,Risk_Level,SPI_Report,Report_num,Building_o",
            page_size=1000,
        )
        spi_rows: list[dict[str, Any]] = []
        for f in raw_spi:
            a = f.get("attributes") or {}
            lat, lon = _geom_centroid_latlon(f.get("geometry"))
            if lat is None or lon is None:
                # Note: SPI table stores lat in X and lon in Y in Sri Lanka WGS84
                try:
                    lat = float(a.get("X"))
                    lon = float(a.get("Y"))
                except Exception:
                    continue
            if not (5.8 <= lat <= 9.95 and 79.4 <= lon <= 82.0):
                continue
            ts = a.get("SPI_Report")
            rep_date = None
            if ts is not None:
                try:
                    rep_date = datetime.fromtimestamp(float(ts) / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")
                except Exception:
                    rep_date = None
            spi_rows.append(
                {
                    "objectid": a.get("OBJECTID_12"),
                    "ref_no": str(a.get("No_") or "").strip(),
                    "lat": round(lat, 6),
                    "lon": round(lon, 6),
                    "district": str(a.get("District") or "").strip(),
                    "ds_division": str(a.get("DSD_1") or "").strip(),
                    "gn_division": str(a.get("GND") or "").strip(),
                    "risk_level": str(a.get("Risk_Level") or "").strip(),
                    "report_date": rep_date,
                    "report_num": str(a.get("Report_num") or "").strip(),
                    "building_type": str(a.get("Building_o") or "").strip(),
                }
            )
        df_spi = pd.DataFrame(spi_rows)
        df_spi.to_parquet(p_spi, index=False)

        # 3. 1,436 Official NBRO Post-Ditwah Landslide Points
        raw_dit = _paginate_arcgis_features(
            client,
            NBRO_DITWAH_PTS_URL,
            out_fields="fid,adm1_name,adm2_name,adm3_name",
            page_size=1000,
        )
        dit_rows: list[dict[str, Any]] = []
        for f in raw_dit:
            a = f.get("attributes") or {}
            lat, lon = _geom_centroid_latlon(f.get("geometry"))
            if lat is None or lon is None or not (5.8 <= lat <= 9.95 and 79.4 <= lon <= 82.0):
                continue
            dit_rows.append(
                {
                    "fid": a.get("fid"),
                    "lat": round(lat, 6),
                    "lon": round(lon, 6),
                    "province": str(a.get("adm1_name") or "").strip(),
                    "district": str(a.get("adm2_name") or "").strip(),
                    "ds_division": str(a.get("adm3_name") or "").strip(),
                }
            )
        df_dit = pd.DataFrame(dit_rows)
        df_dit.to_parquet(p_dit, index=False)

    logger.info(
        "Fetched NBRO LRIP inventories: incidents=%d, spi=%d, ditwah_pts=%d",
        len(df_inc),
        len(df_spi),
        len(df_dit),
    )
    return {"incidents": df_inc, "spi": df_spi, "ditwah": df_dit}


def sample_nbro_hazard_zonation_tiles(
    lats: np.ndarray,
    lons: np.ndarray,
    zoom: int = 11,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Sample official NBRO 1:10,000 (preferred) & 1:50,000 (fallback) Hazard Zonation at every (lat, lon).

    Returns:
      - point_score: float32 array in [0.05, 1.00] (0.05 = unmapped flat lowland)
      - max_300m_score: float32 array (5x5 pixel ~380m neighborhood maximum to capture slope crests/scarps)
      - scale_source: object array ('10k', '50k', or 'unmapped')
    """
    n_pts = len(lats)
    point_score = np.full(n_pts, 0.05, dtype=np.float32)
    max_300m_score = np.full(n_pts, 0.05, dtype=np.float32)
    scale_src = np.full(n_pts, "unmapped", dtype=object)
    if n_pts == 0:
        return point_score, max_300m_score, scale_src

    # Group points by z=11 tile
    pts_by_tile: dict[tuple[int, int], list[tuple[int, int, int]]] = {}
    for idx in range(n_pts):
        la, lo = float(lats[idx]), float(lons[idx])
        if not (5.8 <= la <= 9.95 and 79.4 <= lo <= 82.0):
            continue
        tx, ty, px, py = _latlon_to_tile_px(la, lo, zoom=zoom)
        pts_by_tile.setdefault((tx, ty), []).append((idx, px, py))

    tiles = sorted(pts_by_tile.keys())
    logger.info("Sampling NBRO 1:10k & 1:50k Hazard Zonation across %d z=%d tiles for %d points...", len(tiles), zoom, n_pts)

    tiles_10k: dict[tuple[int, int], np.ndarray] = {}
    tiles_50k: dict[tuple[int, int], np.ndarray] = {}

    with httpx.Client(
        timeout=15.0,
        verify=False,
        follow_redirects=True,
        limits=httpx.Limits(max_connections=16, max_keepalive_connections=16),
    ) as client:
        def _dl_pair(tkey: tuple[int, int]) -> tuple[tuple[int, int], np.ndarray | None, np.ndarray | None]:
            tx_k, ty_k = tkey
            s10 = None
            s50 = None
            for is10, tmpl in ((True, NBRO_HAZARD_10K_TILE), (False, NBRO_HAZARD_50K_TILE)):
                try:
                    r = client.get(tmpl.format(z=zoom, y=ty_k, x=tx_k))
                    if r.status_code == 200 and r.content and len(r.content) > 400:
                        arr = np.asarray(Image.open(io.BytesIO(r.content)).convert("RGBA"))
                        dec = _decode_nbro_tile_to_score(arr)
                        if np.any(np.isfinite(dec)):
                            if is10:
                                s10 = dec
                            else:
                                s50 = dec
                except Exception:
                    continue
            return tkey, s10, s50

        with ThreadPoolExecutor(max_workers=10) as pool:
            for tkey, s10, s50 in pool.map(_dl_pair, tiles):
                if s10 is not None:
                    tiles_10k[tkey] = s10
                if s50 is not None:
                    tiles_50k[tkey] = s50

    for tkey, pt_list in pts_by_tile.items():
        g10 = tiles_10k.get(tkey)
        g50 = tiles_50k.get(tkey)
        for idx, px, py in pt_list:
            y0, y1 = max(0, py - 2), min(256, py + 3)
            x0, x1 = max(0, px - 2), min(256, px + 3)
            chosen_pt = np.nan
            chosen_max = np.nan
            src = "unmapped"

            if g10 is not None:
                v10 = g10[py, px]
                patch10 = g10[y0:y1, x0:x1]
                if np.isfinite(v10):
                    chosen_pt = float(v10)
                    chosen_max = float(np.nanmax(patch10)) if np.any(np.isfinite(patch10)) else chosen_pt
                    src = "10k"
                elif np.any(np.isfinite(patch10)):
                    chosen_pt = float(np.nanmedian(patch10))
                    chosen_max = float(np.nanmax(patch10))
                    src = "10k"

            if not np.isfinite(chosen_pt) and g50 is not None:
                v50 = g50[py, px]
                patch50 = g50[y0:y1, x0:x1]
                if np.isfinite(v50):
                    chosen_pt = float(v50)
                    chosen_max = float(np.nanmax(patch50)) if np.any(np.isfinite(patch50)) else chosen_pt
                    src = "50k"
                elif np.any(np.isfinite(patch50)):
                    chosen_pt = float(np.nanmedian(patch50))
                    chosen_max = float(np.nanmax(patch50))
                    src = "50k"

            if np.isfinite(chosen_pt):
                point_score[idx] = float(chosen_pt)
                max_300m_score[idx] = float(chosen_max if np.isfinite(chosen_max) else chosen_pt)
                scale_src[idx] = src

    return point_score, max_300m_score, scale_src


def enrich_gn_master_with_nbro_lrip(force_refresh: bool = False) -> dict[str, Any]:
    """Attach official NBRO 1:10k/1:50k Hazard Zonation & historical SPI/Incident counts to all 14,043 GN divisions."""
    gn_path = settings.analytics_dir / "sri_lanka_gn_master.parquet"
    if not gn_path.exists():
        raise FileNotFoundError(f"Missing {gn_path}")

    inv = fetch_nbro_lrip_inventories(force_refresh=force_refresh)
    df_gn = pd.read_parquet(gn_path)
    lats = df_gn["lat"].to_numpy(dtype=float)
    lons = df_gn["lon"].to_numpy(dtype=float)

    pt_score, max_score, scale_src = sample_nbro_hazard_zonation_tiles(lats, lons, zoom=11)
    df_gn["nbro_zonation_score"] = np.round(pt_score, 3)
    df_gn["nbro_zonation_max_300m"] = np.round(max_score, 3)
    df_gn["nbro_zonation_scale"] = scale_src.astype(str)
    df_gn["nbro_zonation_class"] = [_score_to_nbro_label(float(v)) for v in pt_score]

    # Count NBRO historical SPI High/Medium sites within ~1.2 km (informational context on map/cards)
    df_spi = inv["spi"]
    if not df_spi.empty:
        spi_xy = df_spi[["lat", "lon"]].to_numpy(dtype=float)
        gn_xy = np.column_stack([lats, lons])
        spi_tree = cKDTree(spi_xy)
        hits = spi_tree.query_ball_point(gn_xy, r=0.011)
        df_gn["nbro_spi_nearby_1km"] = np.array([len(h) for h in hits], dtype=np.int32)
    else:
        df_gn["nbro_spi_nearby_1km"] = 0

    df_gn.to_parquet(gn_path, index=False)
    try:
        with get_duckdb(read_only=False) as conn:
            conn.execute(f"CREATE OR REPLACE TABLE sri_lanka_gn_master AS SELECT * FROM read_parquet('{gn_path.as_posix()}')")
    except Exception as exc:
        logger.warning("DuckDB sri_lanka_gn_master reload note: %s", exc)

    summary = {
        "gn_total": int(len(df_gn)),
        "mapped_10k_gns": int((df_gn["nbro_zonation_scale"] == "10k").sum()),
        "mapped_50k_gns": int((df_gn["nbro_zonation_scale"] == "50k").sum()),
        "high_zonation_gns": int((df_gn["nbro_zonation_score"] >= 0.65).sum()),
        "nbro_incidents_count": int(len(inv["incidents"])),
        "nbro_spi_count": int(len(inv["spi"])),
        "nbro_ditwah_points_count": int(len(inv["ditwah"])),
    }
    logger.info("Enriched 14,043 GN master with NBRO LRIP: %s", summary)
    return summary


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    print(enrich_gn_master_with_nbro_lrip(force_refresh=True))
