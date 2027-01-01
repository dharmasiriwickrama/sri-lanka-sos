"""Spatial False-Positive Reduction & Event-by-Event Ground-Truth Calibration Engine.

Implements 3 hydrologist-grade accuracy upgrades on top of the 30m Bare-Earth FABDEM HAND model:
  1. Built-Up & Residential Exposure Scoring/Filtering (ESA WorldCover built-up % + census population density)
     so ahead-flooding GN warnings prioritize inhabited urban/village communities over uninhabited paddy fields/marshes.
  2. Engineered Flood-Bund / Protected Polder Masking (Colombo/Kelani South & North Bunds, Matara Nilwala Scheme,
     Galle Gin Ganga Scheme) — suppresses protected inner polders during Minor Flood and explicitly flags
     'Bund Overtop Risk' at Major/Critical Flood stages.
  3. Event-by-Event Ground-Truth Calibration from verified 'Is It Flooding Here?' citizen reports (FloodFieldReport),
     computing real-world Hit Rate / FAR / CSI per flood event and per basin, and auto-tuning a bounded
     Empirical-Bayes HAND offset ([-0.8m, +0.8m]) once >=3 verified calibration signals accumulate in a reach.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import time
from typing import Any

from app.config import settings
from app.db_sqlite import SessionLocal
from app.models import FloodFieldReport

# ---------------------------------------------------------------------------
# 0. Per-Gauge DMC Stage-to-HAND Rating Curves (Tier 3 Structural Calibration)
#    Replaces one-size-fits-all 4.0/6.5/9.5m caps with gauge-specific stage-area
#    envelopes benchmarked against official DMC flood differentials & 2016/2017/2025 floods.
# ---------------------------------------------------------------------------
PER_GAUGE_STAGE_RATING_CURVES: dict[str, dict[str, Any]] = {
    "colombo_kelani": {"gauge": "Nagalagam Street", "minor_flood_2m": 2.2, "major_flood_4m": 3.6, "critical_flood_6m": 5.2, "benchmark": "May 2016 Roanu & Nov 2025 Ditwah"},
    "hanwella_avissawella_kelani": {"gauge": "Hanwella", "minor_flood_2m": 3.2, "major_flood_4m": 5.2, "critical_flood_6m": 7.2, "benchmark": "May 2016 Roanu"},
    "ratnapura_kaluganga": {"gauge": "Rathnapura", "minor_flood_2m": 4.2, "major_flood_4m": 6.8, "critical_flood_6m": 9.2, "benchmark": "May 2017 SW Monsoon"},
    "ellagawa_kiriella_kaluganga": {"gauge": "Ellagawa", "minor_flood_2m": 2.8, "major_flood_4m": 5.0, "critical_flood_6m": 7.0, "benchmark": "May 2017 SW Monsoon"},
    "horana_kaluganga": {"gauge": "Ellagawa / Millakanda", "minor_flood_2m": 2.8, "major_flood_4m": 5.0, "critical_flood_6m": 7.0, "benchmark": "May 2017 & Nov 2025"},
    "kalutara_lower_kalu": {"gauge": "Putupaula", "minor_flood_2m": 2.4, "major_flood_4m": 4.0, "critical_flood_6m": 5.6, "benchmark": "May 2017 & Nov 2025"},
    "kandy_mahaweli": {"gauge": "Peradeniya", "minor_flood_2m": 3.6, "major_flood_4m": 5.8, "critical_flood_6m": 8.0, "benchmark": "Nov 2025 Ditwah"},
    "polonnaruwa_mahaweli": {"gauge": "Manampitiya", "minor_flood_2m": 2.8, "major_flood_4m": 4.8, "critical_flood_6m": 6.8, "benchmark": "Nov 2025 Ditwah"},
    "galle_gin": {"gauge": "Baddegama", "minor_flood_2m": 2.6, "major_flood_4m": 4.4, "critical_flood_6m": 6.2, "benchmark": "May 2017 SW Monsoon"},
    "matara_nilwala": {"gauge": "Panadugama", "minor_flood_2m": 2.6, "major_flood_4m": 4.5, "critical_flood_6m": 6.5, "benchmark": "May 2017 SW Monsoon"},
    "gampaha_attanagalu": {"gauge": "Dunamale", "minor_flood_2m": 2.5, "major_flood_4m": 4.2, "critical_flood_6m": 5.8, "benchmark": "May 2016 & Nov 2025"},
    "negombo_maha_oya": {"gauge": "Badalgama", "minor_flood_2m": 2.4, "major_flood_4m": 4.0, "critical_flood_6m": 5.6, "benchmark": "May 2016 Roanu"},
    "kurunegala_deduru_oya": {"gauge": "Moragaswewa", "minor_flood_2m": 2.8, "major_flood_4m": 4.8, "critical_flood_6m": 6.8, "benchmark": "Nov 2025 Ditwah"},
}


def get_calibrated_stage_hand_cap(
    reach_key: str,
    stage_key: str,
    matched_gauge: dict[str, Any] | None = None,
    hand_offset_m: float = 0.0,
) -> tuple[float, str]:
    """Compute gauge-specific physical HAND cap combining per-gauge DMC rating curves + citizen ground-truth offset."""
    cal_off = max(-0.8, min(0.8, float(hand_offset_m or 0.0)))
    rc = PER_GAUGE_STAGE_RATING_CURVES.get(reach_key)
    if rc and stage_key in rc:
        base_cap = float(rc[stage_key])
        source = f"Per-Gauge DMC Rating ({rc['gauge']} • {rc['benchmark']})"
    else:
        # Dynamic DMC stage differential scaling for any other gauged reach
        alert_m = float(matched_gauge["alert_level_m"]) if (matched_gauge and matched_gauge.get("alert_level_m")) else None
        minor_m = float(matched_gauge["minor_flood_m"]) if (matched_gauge and matched_gauge.get("minor_flood_m")) else None
        major_m = float(matched_gauge["major_flood_m"]) if (matched_gauge and matched_gauge.get("major_flood_m")) else None
        if alert_m is not None and minor_m is not None and minor_m > alert_m:
            d_min = max(0.5, min(3.5, minor_m - alert_m))
            d_maj = max(d_min + 0.6, min(6.0, (major_m - alert_m) if (major_m and major_m > minor_m) else d_min * 1.9))
            if stage_key == "minor_flood_2m":
                base_cap = round(min(4.2, max(2.0, d_min * 1.6 + 1.0)), 2)
            elif stage_key == "major_flood_4m":
                base_cap = round(min(6.8, max(3.6, d_maj * 1.5 + 1.4)), 2)
            else:
                base_cap = round(min(9.2, max(5.2, d_maj * 2.0 + 2.0)), 2)
            source = "Dynamic DMC Gauge Differential"
        else:
            base_cap = 3.2 if stage_key == "minor_flood_2m" else 5.5 if stage_key == "major_flood_4m" else 8.0
            source = "National 30m FABDEM Baseline"

    eff_cap = round(max(1.4, min(10.5, base_cap + cal_off)), 2)
    return eff_cap, source

# ---------------------------------------------------------------------------
# 1. Engineered Sri Lanka Flood-Bund Protected Polders (Irrigation Dept / SLLDC)
#    Suppresses protected urban polders behind levees during Minor Flood;
#    releases them with explicit overtopping warnings during Major / Critical Flood.
# ---------------------------------------------------------------------------
SRI_LANKA_PROTECTED_POLDERS: list[dict[str, Any]] = [
    {
        "polder_id": "colombo_kelani_south_bund",
        "name": "Colombo North / Kelani South Flood Bund Polder",
        "river": "Kelani Ganga",
        "authority": "Sri Lanka Irrigation Dept / SLLDC",
        "bund_crest_m": 3.2,
        "protected_stages": ["minor_flood_2m"],
        "overtop_stages": ["major_flood_4m", "critical_flood_6m"],
        "basin_keys": ["colombo_kelani"],
        "protected_areas_summary": "Grandpass, Bloemendhal, Kotahena, Khettarama, Maligawatta, Nawagampura, Dematagoda, inner Kolonnawa bund polder",
        "historical_note": "Blocks Minor Flood river rises (<5–7 ft Nagalagam St); overtops/backflows at Major & Critical Flood (e.g. May 2016 Roanu, Nov 2025 Ditwah).",
        # Closed WGS84 polygon cleanly south of the Kelani South Bund crest (leaves immediate river channel & Kaduwela/Hanwella unmasked)
        "polygon_wgs84": [
            [79.8450, 6.9150],
            [79.8450, 6.9540],
            [79.8660, 6.9585],
            [79.8745, 6.9555],
            [79.8835, 6.9520],
            [79.8940, 6.9475],
            [79.9080, 6.9445],
            [79.9145, 6.9395],
            [79.9060, 6.9210],
            [79.8860, 6.9150],
            [79.8450, 6.9150],
        ],
    },
    {
        "polder_id": "kelani_north_peliyagoda_bund",
        "name": "Kelani North Flood Protection Bund Polder (Peliyagoda–Wattala)",
        "river": "Kelani Ganga",
        "authority": "Sri Lanka Irrigation Dept",
        "bund_crest_m": 3.2,
        "protected_stages": ["minor_flood_2m"],
        "overtop_stages": ["major_flood_4m", "critical_flood_6m"],
        "basin_keys": ["colombo_kelani"],
        "protected_areas_summary": "Peliyagodawatta, Meegahawatta, Pattiya North/East, Wanawasala, Hunupitiya South, southern Wattala protected polder",
        "historical_note": "Protects north-bank urban polders behind the Peliyagoda–Kelaniya levee during Minor Flood; overtops at Major/Critical Flood.",
        # Closed WGS84 polygon strictly north of Kelani North Bund crest (keeps river-edge Peliyagoda Gangabada & Biyagama unmasked)
        "polygon_wgs84": [
            [79.8720, 6.9645],
            [79.8840, 6.9625],
            [79.8960, 6.9595],
            [79.9120, 6.9555],
            [79.9260, 6.9535],
            [79.9260, 6.9880],
            [79.8960, 6.9920],
            [79.8720, 6.9920],
            [79.8720, 6.9645],
        ],
    },
    {
        "polder_id": "matara_nilwala_town_polder",
        "name": "Matara Nilwala Ganga Flood Bund & Pumping Polder",
        "river": "Nilwala Ganga",
        "authority": "Sri Lanka Irrigation Dept (Nilwala Scheme)",
        "bund_crest_m": 3.0,
        "protected_stages": ["minor_flood_2m"],
        "overtop_stages": ["major_flood_4m", "critical_flood_6m"],
        "basin_keys": ["matara_nilwala"],
        "protected_areas_summary": "Matara Four Gravets urban polder (Uyanwatta, Noope, Welegoda, Fort, Weragampita town side behind pumped bunds)",
        "historical_note": "Nilwala Flood Protection Scheme & pump houses defend Matara town during Minor Flood; upstream Thihagoda/Malimbada/Akuressa remain unprotected.",
        "polygon_wgs84": [
            [80.5200, 5.9410],
            [80.5620, 5.9410],
            [80.5620, 5.9640],
            [80.5480, 5.9665],
            [80.5240, 5.9630],
            [80.5200, 5.9410],
        ],
    },
    {
        "polder_id": "galle_gin_wakwella_polder",
        "name": "Galle Gin Ganga Flood Protection Scheme Polder",
        "river": "Gin Ganga",
        "authority": "Sri Lanka Irrigation Dept (Gin Ganga Scheme)",
        "bund_crest_m": 3.0,
        "protected_stages": ["minor_flood_2m"],
        "overtop_stages": ["major_flood_4m", "critical_flood_6m"],
        "basin_keys": ["galle_gin"],
        "protected_areas_summary": "Galle Four Gravets & Bope-Poddala pumped urban polder east of the Wakwella–Gintota levee",
        "historical_note": "Engineered Gin Ganga bunds & pump stations shield urban Galle polders at Minor Flood; upstream Baddegama/Thawalama/Nagoda remain unprotected.",
        "polygon_wgs84": [
            [80.1840, 6.0360],
            [80.2280, 6.0360],
            [80.2280, 6.0820],
            [80.1940, 6.0840],
            [80.1840, 6.0540],
            [80.1840, 6.0360],
        ],
    },
]

# Precompute lightweight bounding boxes for ultra-fast O(1) rejection
for _p in SRI_LANKA_PROTECTED_POLDERS:
    _lons = [pt[0] for pt in _p["polygon_wgs84"]]
    _lats = [pt[1] for pt in _p["polygon_wgs84"]]
    _p["bbox"] = [min(_lons), min(_lats), max(_lons), max(_lats)]

_GEOJSON_MASK_CACHE: dict[tuple[str, str, float], dict[str, Any]] = {}
_CALIBRATION_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}
_CALIBRATION_TTL_SEC = 30.0
_EXPRESSWAYS_GEOJSON_PATH = Path(__file__).resolve().parents[2] / "data" / "static" / "sri_lanka_expressways_mainline.geojson"
_EXPRESSWAY_CACHE: dict[str, Any] = {"mtime": None, "geojson": None, "buffer": None, "bbox": None}


def load_expressways_geojson() -> dict[str, Any]:
    """Load cached lightweight Sri Lanka elevated expressway mainline GeoJSON (E01–E04/E06; excludes interchange ramps)."""
    if not _EXPRESSWAYS_GEOJSON_PATH.exists():
        return {"type": "FeatureCollection", "features": []}
    mt = _EXPRESSWAYS_GEOJSON_PATH.stat().st_mtime
    if _EXPRESSWAY_CACHE["mtime"] == mt and _EXPRESSWAY_CACHE["geojson"] is not None:
        return _EXPRESSWAY_CACHE["geojson"]
    try:
        data = json.loads(_EXPRESSWAYS_GEOJSON_PATH.read_text(encoding="utf-8"))
        _EXPRESSWAY_CACHE["mtime"] = mt
        _EXPRESSWAY_CACHE["geojson"] = data
        _EXPRESSWAY_CACHE["buffer"] = None
        _EXPRESSWAY_CACHE["bbox"] = None
        return data
    except Exception:
        return {"type": "FeatureCollection", "features": []}


def _get_elevated_expressway_buffer() -> tuple[Any | None, tuple[float, float, float, float] | None]:
    """Cached Shapely ~40m-wide elevated mainline carriageway strip (0.00018 deg half-width).

    Explicitly excludes highway=motorway_link interchange ramps and connecting town access roads so
    low-lying approaches (e.g. Welipenna, Baddegama, Imaduwa, Kokmaduwa, Kaduwela) remain unmasked.
    """
    data = load_expressways_geojson()
    if _EXPRESSWAY_CACHE["buffer"] is not None:
        return _EXPRESSWAY_CACHE["buffer"], _EXPRESSWAY_CACHE["bbox"]
    feats = data.get("features") or []
    if not feats:
        return None, None
    try:
        from shapely.geometry import shape
        from shapely.ops import unary_union

        lines = []
        for feat in feats:
            g = feat.get("geometry")
            if g:
                sg = shape(g)
                if not sg.is_empty:
                    lines.append(sg)
        if not lines:
            return None, None
        # ~20m each side of centerline (~40m total elevated carriageway deck width)
        buf = unary_union(lines).buffer(0.00018, cap_style=2, join_style=2)
        bbox = buf.bounds  # (minx, miny, maxx, maxy)
        _EXPRESSWAY_CACHE["buffer"] = buf
        _EXPRESSWAY_CACHE["bbox"] = bbox
        return buf, bbox
    except Exception:
        return None, None


def invalidate_calibration_cache() -> None:
    """Force immediate recalculation of per-basin HAND calibration after a new citizen report or vote."""
    _CALIBRATION_CACHE["ts"] = 0.0
    _CALIBRATION_CACHE["data"] = None


def _point_in_ring(lon: float, lat: float, ring: list[list[float]]) -> bool:
    """Fast pure-Python ray-casting point-in-polygon check (zero Shapely overhead per GN)."""
    inside = False
    n = len(ring)
    if n < 3:
        return False
    j = n - 1
    for i in range(n):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]
        intersects = ((yi > lat) != (yj > lat)) and (
            lon < (xj - xi) * (lat - yi) / ((yj - yi) if (yj - yi) != 0.0 else 1e-12) + xi
        )
        if intersects:
            inside = not inside
        j = i
    return inside


def check_polder_protection(lon: float, lat: float, stage_key: str) -> dict[str, Any]:
    """Determine if a WGS84 point falls inside an engineered Sri Lanka flood-bund polder at the given stage."""
    for p in SRI_LANKA_PROTECTED_POLDERS:
        w, s, e, n = p["bbox"]
        if lon < w or lon > e or lat < s or lat > n:
            continue
        if _point_in_ring(lon, lat, p["polygon_wgs84"]):
            protected = stage_key in p["protected_stages"]
            overtop = stage_key in p["overtop_stages"]
            return {
                "in_polder": True,
                "is_protected_at_stage": protected,
                "is_bund_overtop_risk": overtop,
                "polder_id": p["polder_id"],
                "polder_name": p["name"],
                "bund_crest_m": p["bund_crest_m"],
            }
    return {
        "in_polder": False,
        "is_protected_at_stage": False,
        "is_bund_overtop_risk": False,
        "polder_id": None,
        "polder_name": None,
        "bund_crest_m": None,
    }


def apply_polder_mask_to_geojson(
    basin_key: str,
    stage_key: str,
    geojson_payload: dict[str, Any],
    source_mtime: float = 0.0,
) -> dict[str, Any]:
    """Clip engineered flood-bund polders (Minor Flood) AND elevated expressway mainlines (E01–E04/E06) on-the-fly.

    - Flood-bund polders (Colombo/Kelani, Matara/Nilwala, Galle/Gin): clipped at Minor Flood; preserved with
      bund-overtopping metadata at Major / Critical Flood.
    - Elevated expressway mainlines (OSM highway=motorway only, ~40m carriageway width): carved out across stages
      while keeping floodwater on both sides and keeping ALL low-lying interchange ramps (motorway_link) and
      town access roads 100% unmasked.
    """
    cache_key = (basin_key, stage_key, source_mtime)
    cached = _GEOJSON_MASK_CACHE.get(cache_key)
    if cached is not None:
        return cached

    matching_polders = [p for p in SRI_LANKA_PROTECTED_POLDERS if basin_key in p["basin_keys"]]
    protected_here = [p for p in matching_polders if stage_key in p["protected_stages"]]
    exp_buf, exp_bbox = _get_elevated_expressway_buffer()

    feats_in = geojson_payload.get("features") or []
    if not feats_in and not matching_polders:
        return geojson_payload

    try:
        from shapely.geometry import Polygon, box, mapping, shape
        from shapely.ops import unary_union

        polder_union = unary_union([Polygon(p["polygon_wgs84"]) for p in protected_here]) if protected_here else None
        new_features: list[dict[str, Any]] = []
        polder_clipped_any = False
        exp_carved_any = False

        for feat in feats_in:
            geom_raw = feat.get("geometry")
            if not geom_raw:
                continue
            geom = shape(geom_raw)
            if not geom.is_valid:
                geom = geom.buffer(0)
            orig_area = float(geom.area)
            clipped = geom

            if polder_union is not None and clipped.intersects(polder_union):
                clipped = clipped.difference(polder_union)
                polder_clipped_any = True

            # Fast bbox check before carving elevated expressway mainline carriageway
            if exp_buf is not None and exp_bbox is not None and not clipped.is_empty:
                fx0, fy0, fx1, fy1 = clipped.bounds
                ex0, ey0, ex1, ey1 = exp_bbox
                if not (fx1 < ex0 or fx0 > ex1 or fy1 < ey0 or fy0 > ey1):
                    # Clip expressway buffer to this feature's bbox first for <5ms difference speed
                    local_exp = exp_buf.intersection(box(fx0 - 0.001, fy0 - 0.001, fx1 + 0.001, fy1 + 0.001))
                    if not local_exp.is_empty and clipped.intersects(local_exp):
                        clipped = clipped.difference(local_exp)
                        exp_carved_any = True

            if clipped.is_empty:
                continue

            props = dict(feat.get("properties") or {})
            if polder_clipped_any:
                props["flood_bund_masked"] = True
                props["protected_polders"] = ", ".join(p["name"] for p in protected_here)
            if exp_carved_any:
                props["elevated_expressways_carved"] = True
            if (polder_clipped_any or exp_carved_any) and orig_area > 0 and props.get("area_km2") is not None:
                ratio = max(0.0, min(1.0, float(clipped.area / orig_area)))
                props["area_km2"] = round(float(props["area_km2"]) * ratio, 4)

            new_features.append(
                {
                    "type": "Feature",
                    "properties": props,
                    "geometry": mapping(clipped),
                }
            )

        out: dict[str, Any] = {
            "type": "FeatureCollection",
            "features": new_features,
        }
        if matching_polders:
            out["flood_bund_status"] = "protected_polders_masked" if protected_here else "overtop_possible"
            out["engineered_bunds"] = [p["name"] for p in (protected_here or matching_polders)]
        if exp_carved_any:
            out["elevated_expressways_carved"] = True
            out["expressway_note"] = (
                "Elevated expressway mainlines (E01–E04/E06) carved out; low-lying interchange ramps & access roads remain unmasked."
            )
    except Exception:
        out = geojson_payload

    if len(_GEOJSON_MASK_CACHE) >= 48:
        _GEOJSON_MASK_CACHE.clear()
    _GEOJSON_MASK_CACHE[cache_key] = out
    return out


_HAND_FOOTPRINT_PREP_CACHE: dict[tuple[str, str, float], Any] = {}


class _FastHandFootprintMatcher:
    """STRtree-indexed 30m HAND flood footprint matcher using GEOS C-vectorized `dwithin`.

    Avoids slow O(N^2) `unary_union().buffer()` on 50,000-vertex MultiPolygons (was 18-26s / 502 on Render Free Tier)
    and runs in ~10-20 milliseconds with minimal memory.
    """

    def __init__(self, polygons: list[Any], buffer_deg: float) -> None:
        from shapely import STRtree

        self._tree = STRtree(polygons)
        self._buffer_deg = float(buffer_deg)

    def contains(self, pt: Any) -> bool:
        hits = self._tree.query(pt, predicate="dwithin", distance=self._buffer_deg)
        return len(hits) > 0

    def filter_coords(self, lons: Any, lats: Any) -> list[bool]:
        import numpy as np
        import shapely

        n = len(lons)
        if n == 0:
            return []
        pts = shapely.points(np.asarray(lons, dtype=np.float64), np.asarray(lats, dtype=np.float64))
        pairs = self._tree.query(pts, predicate="dwithin", distance=self._buffer_deg)
        mask = np.zeros(n, dtype=bool)
        if pairs.size > 0:
            mask[pairs[0]] = True
        return mask.tolist()


def get_prepared_hand_flood_footprint(
    basins_dir: Any,
    reach_key: str,
    stage_key: str,
    buffer_deg: float = 0.0032,
) -> Any | None:
    """Load & cache an STRtree spatial index of the 30m HAND flood polygons (+~350m GN centroid `dwithin` tolerance).

    Prevents distant coastal/urban GNs (e.g. Bambalapitiya or Galle Fort) outside the actual connected river
    floodplain from ever appearing in a river reach's ahead-flooding GN list—in ~15ms instead of 18+ seconds.
    """
    from pathlib import Path

    gj_path = Path(basins_dir) / reach_key / f"fluvial_extent_{stage_key}.geojson"
    if not gj_path.exists():
        return None
    mt = gj_path.stat().st_mtime
    ck = (reach_key, stage_key, mt)
    if ck in _HAND_FOOTPRINT_PREP_CACHE:
        return _HAND_FOOTPRINT_PREP_CACHE[ck]

    try:
        import json as _json
        from shapely.geometry import shape

        raw = _json.loads(gj_path.read_text(encoding="utf-8"))
        polys: list[Any] = []
        for feat in raw.get("features") or []:
            g = feat.get("geometry")
            if not g:
                continue
            sg = shape(g)
            if sg.is_empty:
                continue
            gtype = sg.geom_type
            if gtype == "Polygon":
                polys.append(sg)
            elif gtype in ("MultiPolygon", "GeometryCollection"):
                for part in sg.geoms:
                    if not part.is_empty:
                        polys.append(part)
        prepared = _FastHandFootprintMatcher(polys, buffer_deg=buffer_deg) if polys else None
    except Exception:
        prepared = None

    if len(_HAND_FOOTPRINT_PREP_CACHE) >= 48:
        _HAND_FOOTPRINT_PREP_CACHE.clear()
    _HAND_FOOTPRINT_PREP_CACHE[ck] = prepared
    return prepared


# ---------------------------------------------------------------------------
# 2. Built-Up & Residential Exposure Classification (ESA WorldCover + Census)
# ---------------------------------------------------------------------------
def classify_gn_builtup_exposure(
    esa_builtup_val: float | None,
    population: float | None,
    area_km2: float | None,
) -> dict[str, Any]:
    """Classify a GN division by real residential/built-up exposure so uninhabited paddy/wetlands don't dominate alerts."""
    raw_b = float(esa_builtup_val) if (esa_builtup_val is not None and math.isfinite(float(esa_builtup_val))) else 0.0
    # sri_lanka_gn_master stores ESA built-up fraction in [0, 1]; guard against already-percent values
    builtup_pct = round(max(0.0, min(100.0, raw_b * 100.0 if raw_b <= 1.0 else raw_b)), 1)
    pop = max(0.0, float(population)) if (population is not None and math.isfinite(float(population))) else 0.0
    area = max(0.05, float(area_km2)) if (area_km2 is not None and math.isfinite(float(area_km2)) and float(area_km2) > 0) else 1.0
    pop_density = round(pop / area, 0)

    if builtup_pct >= 15.0 or pop_density >= 1500.0:
        exposure_class = "Urban / Built-Up"
        tier_rank = 0
    elif builtup_pct >= 1.5 or pop_density >= 1200.0:
        exposure_class = "Semi-Urban / Village"
        tier_rank = 1
    else:
        exposure_class = "Paddy / Wetland / Low Density"
        tier_rank = 2

    # Filter criterion for predominantly paddy/agricultural/wetland GNs (<1.5% ESA 10m built-up & <1,200/km2 density)
    is_paddy_or_low_exposure = (builtup_pct < 1.5) and (pop_density < 1200.0)

    # Composite residential exposure score (0–100) for ranking within the same ETA arrival band
    score = min(
        100.0,
        builtup_pct * 0.55
        + min(30.0, math.log1p(pop_density) * 3.6)
        + min(15.0, pop / 400.0),
    )
    return {
        "builtup_pct": builtup_pct,
        "population": int(round(pop)),
        "pop_density_km2": int(pop_density),
        "exposure_class": exposure_class,
        "exposure_tier_rank": tier_rank,
        "is_paddy_or_low_exposure": is_paddy_or_low_exposure,
        "residential_exposure_score": round(score, 1),
    }


# ---------------------------------------------------------------------------
# 3. Event-by-Event Ground-Truth Calibration (FloodFieldReport -> Per-Basin HAND Offset)
# ---------------------------------------------------------------------------
def _to_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def compute_ground_truth_calibration(window_days: int = 180) -> dict[str, Any]:
    """Compute event-by-event ground-truth accuracy and Empirical-Bayes per-basin HAND offsets from verified reports."""
    now_mono = time.monotonic()
    if (
        window_days == 180
        and _CALIBRATION_CACHE["data"] is not None
        and (now_mono - float(_CALIBRATION_CACHE["ts"])) < _CALIBRATION_TTL_SEC
    ):
        return _CALIBRATION_CACHE["data"]

    cutoff = datetime.now(timezone.utc) - timedelta(days=window_days)
    db = SessionLocal()
    try:
        rows = (
            db.query(FloodFieldReport)
            .filter(FloodFieldReport.created_at >= cutoff)
            .order_by(FloodFieldReport.created_at.asc())
            .all()
        )
    except Exception:
        rows = []
    finally:
        db.close()

    # Exclude disputed spam where community disputes outnumber confirmations
    verified = [r for r in rows if int(r.confirm_count or 0) >= int(r.dispute_count or 0)]

    # --- Per-Reach Calibration & Bounded Empirical-Bayes HAND Offset ---
    by_reach_raw: dict[str, list[FloodFieldReport]] = {}
    for r in verified:
        rk = str(r.matched_reach_key or "").strip()
        if not rk:
            continue
        by_reach_raw.setdefault(rk, []).append(r)

    by_reach: dict[str, dict[str, Any]] = {}
    calibrated_reaches_count = 0
    for rk, rlist in by_reach_raw.items():
        hits = sum(1 for r in rlist if r.model_agreement == "confirmed_hit")
        true_neg = sum(1 for r in rlist if r.model_agreement == "true_negative")
        false_alarms = sum(1 for r in rlist if r.model_agreement == "false_alarm_dry")
        under_pred = sum(1 for r in rlist if r.model_agreement == "under_predicted")

        n_signal = hits + false_alarms + under_pred
        obs_flood = hits + under_pred
        pred_flood = hits + false_alarms
        csi_den = hits + false_alarms + under_pred

        pod_pct = round((hits / obs_flood) * 100.0, 1) if obs_flood > 0 else None
        far_pct = round((false_alarms / pred_flood) * 100.0, 1) if pred_flood > 0 else None
        csi_pct = round((hits / csi_den) * 100.0, 1) if csi_den > 0 else None

        fa_hands = [
            float(r.hand_30m_m)
            for r in rlist
            if r.model_agreement == "false_alarm_dry" and r.hand_30m_m is not None
        ]
        flood_hands = [
            float(r.hand_30m_m)
            for r in rlist
            if r.depth_class != "dry" and r.hand_30m_m is not None
        ]

        # Empirical-Bayes bounded HAND offset: activates only after >=3 verified flood/false-alarm signals
        if n_signal >= 3:
            shrinkage = n_signal / (n_signal + 4.0)
            fa_rate = false_alarms / n_signal
            miss_rate = under_pred / n_signal
            raw_offset = 1.15 * (miss_rate - fa_rate) * shrinkage
            hand_offset_m = round(max(-0.8, min(0.8, raw_offset)), 2)
            cal_status = "calibrated"
            calibrated_reaches_count += 1
            if hand_offset_m <= -0.1:
                note = f"Tightened HAND cap by {hand_offset_m:+.2f}m due to {false_alarms} verified dry false-alarm report(s)."
            elif hand_offset_m >= 0.1:
                note = f"Widened HAND cap by {hand_offset_m:+.2f}m due to {under_pred} verified local flood report(s)."
            else:
                note = f"Well-calibrated ({hits} hits, {false_alarms} dry false alarms, {under_pred} under-predicted)."
        else:
            hand_offset_m = 0.0
            cal_status = "collecting_data"
            need = max(0, 3 - n_signal)
            note = f"Collecting field verification ({n_signal}/3 verified flood or false-alarm signals; {need} more needed to auto-tune HAND)."

        latest_ts = max((_to_utc(r.created_at) for r in rlist if r.created_at), default=None)
        by_reach[rk] = {
            "reach_key": rk,
            "calibration_status": cal_status,
            "verified_reports": len(rlist),
            "calibration_signals": n_signal,
            "confirmed_hits": hits,
            "true_negatives_dry": true_neg,
            "false_alarm_dry": false_alarms,
            "under_predicted": under_pred,
            "live_hit_rate_pct": pod_pct,
            "live_far_pct": far_pct,
            "live_csi_pct": csi_pct,
            "mean_dry_false_alarm_hand_m": round(sum(fa_hands) / len(fa_hands), 1) if fa_hands else None,
            "mean_flooded_hand_m": round(sum(flood_hands) / len(flood_hands), 1) if flood_hands else None,
            "hand_offset_m": hand_offset_m,
            "effective_minor_hand_cap_m": round(max(1.5, 4.0 + hand_offset_m), 2),
            "effective_major_hand_cap_m": round(max(3.0, 6.5 + hand_offset_m), 2),
            "latest_report_at": latest_ts.isoformat() if latest_ts else None,
            "calibration_note": note,
        }

    # --- Event-by-Event Ground-Truth Clustering (72-hour rolling windows) ---
    events: list[dict[str, Any]] = []
    if verified:
        clusters: list[list[FloodFieldReport]] = []
        current: list[FloodFieldReport] = []
        last_dt: datetime | None = None
        for r in verified:
            rdt = _to_utc(r.created_at)
            if last_dt is not None and rdt is not None and (rdt - last_dt).total_seconds() > 72 * 3600:
                clusters.append(current)
                current = [r]
            else:
                current.append(r)
            last_dt = rdt
        if current:
            clusters.append(current)

        for idx, cl in enumerate(reversed(clusters), start=1):
            dts = [_to_utc(r.created_at) for r in cl if r.created_at]
            start_dt = min(dts) if dts else None
            end_dt = max(dts) if dts else None
            e_hits = sum(1 for r in cl if r.model_agreement == "confirmed_hit")
            e_tn = sum(1 for r in cl if r.model_agreement == "true_negative")
            e_fa = sum(1 for r in cl if r.model_agreement == "false_alarm_dry")
            e_up = sum(1 for r in cl if r.model_agreement == "under_predicted")
            e_obs = e_hits + e_up
            e_pred = e_hits + e_fa
            e_csi_den = e_hits + e_fa + e_up
            districts = sorted({str(r.district) for r in cl if r.district})
            reaches = sorted({str(r.matched_reach_key) for r in cl if r.matched_reach_key})
            max_depth = max((float(r.estimated_depth_m or 0.0) for r in cl), default=0.0)
            ev_label = (
                f"{start_dt.strftime('%Y-%m-%d')} to {end_dt.strftime('%Y-%m-%d')}"
                if (start_dt and end_dt and start_dt.date() != end_dt.date())
                else (start_dt.strftime("%Y-%m-%d") if start_dt else f"Event #{idx}")
            )
            events.append(
                {
                    "event_index": idx,
                    "date_window": ev_label,
                    "started_at": start_dt.isoformat() if start_dt else None,
                    "ended_at": end_dt.isoformat() if end_dt else None,
                    "verified_reports": len(cl),
                    "districts": districts,
                    "reaches": reaches,
                    "max_reported_depth_m": round(max_depth, 2),
                    "confirmed_hits": e_hits,
                    "true_negatives_dry": e_tn,
                    "false_alarm_dry": e_fa,
                    "under_predicted": e_up,
                    "hit_rate_pct": round((e_hits / e_obs) * 100.0, 1) if e_obs > 0 else None,
                    "far_pct": round((e_fa / e_pred) * 100.0, 1) if e_pred > 0 else None,
                    "csi_pct": round((e_hits / e_csi_den) * 100.0, 1) if e_csi_den > 0 else None,
                }
            )

    # National rollup
    tot_hits = sum(1 for r in verified if r.model_agreement == "confirmed_hit")
    tot_tn = sum(1 for r in verified if r.model_agreement == "true_negative")
    tot_fa = sum(1 for r in verified if r.model_agreement == "false_alarm_dry")
    tot_up = sum(1 for r in verified if r.model_agreement == "under_predicted")
    tot_obs = tot_hits + tot_up
    tot_pred = tot_hits + tot_fa
    tot_csi_den = tot_hits + tot_fa + tot_up

    per_reach_list = sorted(
        by_reach.values(),
        key=lambda x: (-int(x["calibration_signals"]), -int(x["verified_reports"]), x["reach_key"]),
    )

    # Read live Tier 1 operational false-alarm guard metrics
    river_qc: dict[str, Any] = {}
    rain_qc: dict[str, Any] = {}
    try:
        p_rqc = settings.analytics_dir / "flood_qc_summary_live.json"
        if p_rqc.exists():
            river_qc = json.loads(p_rqc.read_text(encoding="utf-8"))
    except Exception:
        pass
    try:
        p_gqc = settings.analytics_dir / "ground_rain_summary_live.json"
        if p_gqc.exists():
            rain_qc = json.loads(p_gqc.read_text(encoding="utf-8"))
    except Exception:
        pass

    result = {
        "window_days": window_days,
        "min_signals_for_autotune": 3,
        "hand_offset_bounds_m": [-0.8, 0.8],
        "total_reports_in_window": len(rows),
        "verified_reports_used": len(verified),
        "disputed_excluded": len(rows) - len(verified),
        "calibrated_reaches_count": calibrated_reaches_count,
        "false_alarm_guards_live": {
            "river_sensor_spikes_quarantined": int(river_qc.get("sensor_spikes_quarantined") or 0),
            "corroborated_river_alerts": int(river_qc.get("corroborated_flood_alerts") or 0),
            "single_source_river_watches": int(river_qc.get("single_source_watches") or 0),
            "rain_buddy_outliers_dampened": int(rain_qc.get("qc_outliers_dampened") or 0),
            "per_gauge_rating_curves_count": len(PER_GAUGE_STAGE_RATING_CURVES),
            "engineered_polders_masked": len(SRI_LANKA_PROTECTED_POLDERS),
            "elevated_expressways_carved": True,
            "urban_flash_flood_builtup_gated": True,
            "ml_pipeline_calibration": "OOF Smooth Platt/Sigmoid + F0.85 Precision-Weighted + 4-Conn HAND + Mangrove/Tidal Mask",
            "corroboration_rule": river_qc.get(
                "corroboration_rule",
                "2-of-5 independent signals OR >=2 consecutive gauge readings",
            ),
        },
        "national_live_metrics": {
            "confirmed_hits": tot_hits,
            "true_negatives_dry": tot_tn,
            "false_alarm_dry": tot_fa,
            "under_predicted": tot_up,
            "hit_rate_pct": round((tot_hits / tot_obs) * 100.0, 1) if tot_obs > 0 else None,
            "far_pct": round((tot_fa / tot_pred) * 100.0, 1) if tot_pred > 0 else None,
            "csi_pct": round((tot_hits / tot_csi_den) * 100.0, 1) if tot_csi_den > 0 else None,
        },
        "events_count": len(events),
        "events": events[:20],
        "by_reach": by_reach,
        "per_reach_list": per_reach_list,
        "engineered_polders_count": len(SRI_LANKA_PROTECTED_POLDERS),
        "engineered_polders": [
            {
                "polder_id": p["polder_id"],
                "name": p["name"],
                "river": p["river"],
                "authority": p["authority"],
                "bund_crest_m": p["bund_crest_m"],
                "protected_stages": p["protected_stages"],
                "overtop_stages": p["overtop_stages"],
                "basin_keys": p["basin_keys"],
                "protected_areas_summary": p["protected_areas_summary"],
                "historical_note": p["historical_note"],
            }
            for p in SRI_LANKA_PROTECTED_POLDERS
        ],
    }

    if window_days == 180:
        _CALIBRATION_CACHE["ts"] = now_mono
        _CALIBRATION_CACHE["data"] = result
    return result


def get_reach_hand_offset(reach_key: str) -> dict[str, Any]:
    """Fast lookup of the live Empirical-Bayes HAND calibration offset for a single basin reach."""
    cal = compute_ground_truth_calibration(180)
    entry = (cal.get("by_reach") or {}).get(reach_key)
    if entry:
        return entry
    return {
        "reach_key": reach_key,
        "calibration_status": "collecting_data",
        "verified_reports": 0,
        "calibration_signals": 0,
        "hand_offset_m": 0.0,
        "effective_minor_hand_cap_m": 4.0,
        "effective_major_hand_cap_m": 6.5,
        "calibration_note": "No verified field reports yet; using 30m FABDEM SAR/JRC baseline.",
    }
