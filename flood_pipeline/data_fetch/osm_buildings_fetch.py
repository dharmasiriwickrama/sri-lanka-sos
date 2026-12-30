"""Vector infrastructure & building exposure ingestion (OpenStreetMap via osmnx + Google Open Buildings)."""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import geopandas as gpd

logger = logging.getLogger("flood_pipeline.data_fetch.osm")


def fetch_osm_vectors(cfg: dict[str, Any]) -> dict[str, Path]:
    """Download OSM waterways, road network, and critical facilities for the study area."""
    import osmnx as ox

    west, south, east, north = cfg["area"]["bbox_wgs84"]
    crs = cfg["area"]["target_crs"]
    raw_dir: Path = cfg["raw_dir"]
    bbox = (west, south, east, north)
    outputs: dict[str, Path] = {}

    # 1. Road network (driveable + residential streets)
    logger.info("Fetching OSM roads for %s...", cfg["area"]["name"])
    G = ox.graph_from_bbox(bbox=bbox, network_type="all", simplify=True)
    _, edges = ox.graph_to_gdfs(G)
    roads = edges[["highway", "name", "length", "geometry"]].reset_index(drop=True).to_crs(crs)
    roads_path = raw_dir / "osm_roads.gpkg"
    roads.to_file(roads_path, driver="GPKG")
    outputs["roads"] = roads_path

    # 2. Waterways (rivers, streams, canals, drains)
    logger.info("Fetching OSM waterways...")
    ww = ox.features_from_bbox(bbox=bbox, tags={"waterway": ["river", "stream", "canal", "drain"]})
    ww = ww[ww.geometry.type.isin(["LineString", "MultiLineString"])][["waterway", "name", "geometry"]].to_crs(crs)
    ww_path = raw_dir / "osm_waterways.gpkg"
    ww.to_file(ww_path, driver="GPKG")
    outputs["waterways"] = ww_path

    # 3. Critical facilities (hospitals, clinics, schools, fire/police, power substations)
    logger.info("Fetching OSM critical facilities...")
    crit_tags = {
        "amenity": ["hospital", "clinic", "school", "fire_station", "police"],
        "power": ["substation"],
    }
    crit = ox.features_from_bbox(bbox=bbox, tags=crit_tags)
    crit = crit.to_crs(crs)
    crit["geometry"] = crit.geometry.centroid
    keep_cols = [c for c in ("amenity", "power", "name", "geometry") if c in crit.columns]
    crit = crit[keep_cols].reset_index(drop=True)
    crit_path = raw_dir / "osm_critical_facilities.gpkg"
    crit.to_file(crit_path, driver="GPKG")
    outputs["critical_facilities"] = crit_path

    # 4. Flood protection bunds / levees / embankments / retaining walls (burned into DEM for realistic flood barriers)
    levee_path = raw_dir / "osm_levees.gpkg"
    try:
        logger.info("Fetching OSM flood bunds, levees & embankments...")
        levee_tags = {
            "man_made": ["dyke", "embankment", "levee"],
            "barrier": ["retaining_wall"],
            "waterway": ["dam", "weir"],
        }
        lev = ox.features_from_bbox(bbox=bbox, tags=levee_tags)
        lev = lev[lev.geometry.type.isin(["LineString", "MultiLineString", "Polygon", "MultiPolygon"])].to_crs(crs)
        if not lev.empty:
            keep_l = [c for c in ("man_made", "barrier", "waterway", "name", "geometry") if c in lev.columns]
            lev[keep_l].reset_index(drop=True).to_file(levee_path, driver="GPKG")
            outputs["levees"] = levee_path
    except Exception as exc:
        logger.info("No OSM levees/dykes found in %s (%s).", cfg["area"]["name"], exc)

    # 5. Building footprints (OSM fallback; Google Open Buildings v3 preferred via GEE export)
    bldg_path = raw_dir / "buildings.gpkg"
    if not bldg_path.exists():
        logger.info("Fetching OSM building footprints (or place Google Open Buildings export at %s)...", bldg_path)
        bldgs = ox.features_from_bbox(bbox=bbox, tags={"building": True})
        bldgs = bldgs[bldgs.geometry.type.isin(["Polygon", "MultiPolygon"])].to_crs(crs)
        bldgs["building_class"] = bldgs.get("building", "residential").apply(
            lambda v: "commercial" if str(v).lower() in ("commercial", "retail", "industrial", "warehouse") else "residential"
        )
        bldgs[["building_class", "geometry"]].reset_index(drop=True).to_file(bldg_path, driver="GPKG")
    outputs["buildings"] = bldg_path

    return outputs
