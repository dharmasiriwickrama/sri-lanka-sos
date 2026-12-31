"""Vector infrastructure & building exposure ingestion (OpenStreetMap via osmnx + Google Open Buildings)."""
from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

import geopandas as gpd

logger = logging.getLogger("flood_pipeline.data_fetch.osm")

_OVERPASS_MIRRORS = [
    "https://overpass-api.de/api",
    "https://overpass.kumi.systems/api",
    "https://overpass.private.coffee/api",
    "https://maps.mail.ru/osm/tools/overpass/api",
]
_ACTIVE_MIRROR_IDX = 0


def _run_overpass_with_retries(fn, label: str, max_attempts: int = 3):
    """Run an osmnx Overpass query with custom User-Agent & sticky mirror failover (no 403/timeout stalls)."""
    global _ACTIVE_MIRROR_IDX
    import osmnx as ox

    ox.settings.requests_timeout = 25
    ox.settings.overpass_rate_limit = False
    ox.settings.use_cache = False
    ox.settings.http_user_agent = "SriLankaSOS-FloodPipeline/1.0 (+https://github.com/dharmasiriwickrama/sri-lanka-sos)"
    last_exc: Exception | None = None
    n_mirrors = len(_OVERPASS_MIRRORS)
    for attempt in range(max_attempts):
        idx = (_ACTIVE_MIRROR_IDX + attempt) % n_mirrors
        ox.settings.overpass_url = _OVERPASS_MIRRORS[idx]
        try:
            res = fn()
            _ACTIVE_MIRROR_IDX = idx  # Stick to the working mirror for subsequent queries
            time.sleep(1.0)
            return res
        except Exception as exc:
            last_exc = exc
            err_name = type(exc).__name__
            # Empty result (no OSM features matching tags in rural bbox) does not need retries
            if "InsufficientResponseError" in err_name or "EmptyOverpassResponse" in err_name:
                _ACTIVE_MIRROR_IDX = idx
                logger.info("OSM %s returned 0 matching features (%s).", label, err_name)
                return None
            wait_s = 2 * (attempt + 1)
            logger.warning(
                "OSM %s failed on %s (%s: %s) — failing over in %ds (%d/%d)...",
                label,
                ox.settings.overpass_url,
                err_name,
                exc,
                wait_s,
                attempt + 1,
                max_attempts,
            )
            time.sleep(wait_s)
    logger.warning("OSM %s unavailable after %d attempts (%s) — continuing with empty layer.", label, max_attempts, last_exc)
    return None


def _ensure_cols(gdf: gpd.GeoDataFrame, cols: list[str]) -> gpd.GeoDataFrame:
    """Safely select columns, adding empty strings for any optional OSM tag absent in this bbox."""
    for c in cols:
        if c not in gdf.columns and c != "geometry":
            gdf[c] = ""
    return gdf[[c for c in cols if c in gdf.columns]].reset_index(drop=True)


def fetch_osm_vectors(cfg: dict[str, Any]) -> dict[str, Path]:
    """Download OSM waterways, road network, critical facilities, levees, and buildings for the study area."""
    import osmnx as ox

    west, south, east, north = cfg["area"]["bbox_wgs84"]
    crs = cfg["area"]["target_crs"]
    raw_dir: Path = cfg["raw_dir"]
    bbox = (west, south, east, north)
    outputs: dict[str, Path] = {}

    # 1. Road network (driveable + residential streets)
    roads_path = raw_dir / "osm_roads.gpkg"
    if not roads_path.exists():
        logger.info("Fetching OSM roads for %s...", cfg["area"]["name"])
        G = _run_overpass_with_retries(lambda: ox.graph_from_bbox(bbox=bbox, network_type="all", simplify=True), "roads")
        if G is not None:
            _, edges = ox.graph_to_gdfs(G)
            roads = _ensure_cols(
                edges.to_crs(crs),
                ["highway", "name", "ref", "bridge", "embankment", "layer", "length", "geometry"],
            )
            roads.to_file(roads_path, driver="GPKG")
        else:
            gpd.GeoDataFrame(
                {"highway": [], "name": [], "ref": [], "bridge": [], "embankment": [], "layer": [], "length": []},
                geometry=[],
                crs=crs,
            ).to_file(roads_path, driver="GPKG")
    outputs["roads"] = roads_path

    # 2. Waterways (rivers, streams, canals, drains)
    ww_path = raw_dir / "osm_waterways.gpkg"
    if not ww_path.exists():
        logger.info("Fetching OSM waterways...")
        ww = _run_overpass_with_retries(
            lambda: ox.features_from_bbox(bbox=bbox, tags={"waterway": ["river", "stream", "canal", "drain"]}),
            "waterways",
        )
        if ww is not None and not ww.empty:
            ww = ww[ww.geometry.type.isin(["LineString", "MultiLineString"])].to_crs(crs)
            if not ww.empty:
                ww = _ensure_cols(ww, ["waterway", "name", "geometry"])
                ww.to_file(ww_path, driver="GPKG")
        if not ww_path.exists():
            gpd.GeoDataFrame({"waterway": [], "name": []}, geometry=[], crs=crs).to_file(ww_path, driver="GPKG")
    outputs["waterways"] = ww_path

    # 3. Critical facilities (hospitals, clinics, schools, fire/police, power substations)
    crit_path = raw_dir / "osm_critical_facilities.gpkg"
    if not crit_path.exists():
        logger.info("Fetching OSM critical facilities...")
        crit_tags = {
            "amenity": ["hospital", "clinic", "school", "fire_station", "police"],
            "power": ["substation"],
        }
        crit = _run_overpass_with_retries(lambda: ox.features_from_bbox(bbox=bbox, tags=crit_tags), "critical_facilities")
        if crit is not None and not crit.empty:
            crit = crit.to_crs(crs)
            crit["geometry"] = crit.geometry.centroid
            crit = _ensure_cols(crit, ["amenity", "power", "name", "geometry"])
            crit.to_file(crit_path, driver="GPKG")
        else:
            gpd.GeoDataFrame({"amenity": [], "power": [], "name": []}, geometry=[], crs=crs).to_file(crit_path, driver="GPKG")
    outputs["critical_facilities"] = crit_path

    # 4. Flood protection bunds / levees / embankments / retaining walls (burned into DEM for realistic flood barriers)
    levee_path = raw_dir / "osm_levees.gpkg"
    if not levee_path.exists():
        levee_tags = {
            "man_made": ["dyke", "embankment", "levee"],
            "barrier": ["retaining_wall"],
            "waterway": ["dam", "weir"],
        }
        lev = _run_overpass_with_retries(lambda: ox.features_from_bbox(bbox=bbox, tags=levee_tags), "levees")
        if lev is not None and not lev.empty:
            lev = lev[lev.geometry.type.isin(["LineString", "MultiLineString", "Polygon", "MultiPolygon"])].to_crs(crs)
            if not lev.empty:
                lev = _ensure_cols(lev, ["man_made", "barrier", "waterway", "name", "geometry"])
                lev.to_file(levee_path, driver="GPKG")
    if levee_path.exists():
        outputs["levees"] = levee_path

    # 5. Building footprints (OSM fallback; Google Open Buildings v3 preferred via GEE export)
    bldg_path = raw_dir / "buildings.gpkg"
    if not bldg_path.exists():
        logger.info("Fetching OSM building footprints (or place Google Open Buildings export at %s)...", bldg_path)
        bldgs = _run_overpass_with_retries(lambda: ox.features_from_bbox(bbox=bbox, tags={"building": True}), "buildings")
        if bldgs is not None and not bldgs.empty:
            bldgs = bldgs[bldgs.geometry.type.isin(["Polygon", "MultiPolygon"])].to_crs(crs)
            if not bldgs.empty:
                b_series = bldgs["building"] if "building" in bldgs.columns else "residential"
                bldgs["building_class"] = (
                    b_series.apply(
                        lambda v: "commercial"
                        if str(v).lower() in ("commercial", "retail", "industrial", "warehouse")
                        else "residential"
                    )
                    if hasattr(b_series, "apply")
                    else "residential"
                )
                bldgs[["building_class", "geometry"]].reset_index(drop=True).to_file(bldg_path, driver="GPKG")
        if not bldg_path.exists():
            gpd.GeoDataFrame({"building_class": []}, geometry=[], crs=crs).to_file(bldg_path, driver="GPKG")
    outputs["buildings"] = bldg_path

    return outputs
