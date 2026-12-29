"""Fetch true, high-resolution meandering Sri Lanka river geometries from OpenStreetMap Overpass API
and replace the simplified `rivers` layer in `data/static/sri_lanka_vectors.gpkg`.
"""
from __future__ import annotations

import json
from typing import Any

import geopandas as gpd
import httpx
from shapely.geometry import LineString
from shapely.ops import linemerge

from app.config import settings

OVERPASS_URL = "https://overpass-api.de/api/interpreter"
HEADERS = {"User-Agent": "LankaWeather/1.0 (hydrology)", "Accept": "application/json"}

# Fetch both river relations and named river ways across Sri Lanka (true OSM meandering geometries)
OVERPASS_QUERY = """
[out:json][timeout:45];
(
  relation["waterway"="river"](5.85,79.50,9.90,81.95);
  way["waterway"="river"]["name"](5.85,79.50,9.90,81.95);
);
out geom;
"""

# Normalize Sinhala/variant OSM names to standard English basin names
NAME_ALIASES = {
    "මල්වතු ඔය": "Malwathu Oya",
    "Mahaweli": "Mahaweli Ganga",
    "Bentota": "Bentota Ganga",
    "Mee Oya": "Mi Oya",
}


def ingest_real_osm_rivers() -> dict[str, Any]:
    """Download true meandering Sri Lanka river polylines from OSM Overpass and update sri_lanka_vectors.gpkg."""
    r = httpx.post(OVERPASS_URL, data={"data": OVERPASS_QUERY}, headers=HEADERS, timeout=60.0)
    r.raise_for_status()
    elements = r.json().get("elements", [])
    if not elements:
        raise RuntimeError("OSM Overpass returned 0 river elements.")

    by_name: dict[str, list[LineString]] = {}
    for el in elements:
        tags = el.get("tags") or {}
        raw_name = str(tags.get("name:en") or tags.get("name") or "").strip()
        name = NAME_ALIASES.get(raw_name, raw_name)
        if not name:
            continue

        if el.get("type") == "way":
            geom = el.get("geometry") or []
            if len(geom) >= 2:
                coords = [(round(float(pt["lon"]), 5), round(float(pt["lat"]), 5)) for pt in geom]
                by_name.setdefault(name, []).append(LineString(coords))
        elif el.get("type") == "relation":
            for m in el.get("members") or []:
                if m.get("type") == "way" and m.get("geometry") and len(m["geometry"]) >= 2:
                    coords = [(round(float(pt["lon"]), 5), round(float(pt["lat"]), 5)) for pt in m["geometry"]]
                    by_name.setdefault(name, []).append(LineString(coords))

    records = []
    for name, segs in by_name.items():
        merged = linemerge(segs)
        # ~33m tolerance preserves every true river bend and meander while keeping GeoJSON crisp
        geom_clean = merged.simplify(0.0003, preserve_topology=True)
        length_km = round(float(geom_clean.length) * 111.0, 1)
        if length_km < 8.0:
            continue
        records.append({"name": name, "length_km": length_km, "basin_km2": None, "geometry": geom_clean})

    records.sort(key=lambda x: -x["length_km"])
    # Keep top 85 real Sri Lanka rivers (covers every major & secondary river basin cleanly)
    records = records[:85]
    gdf_rivers = gpd.GeoDataFrame(records, crs="EPSG:4326")

    # Preserve all other layers (provinces, districts, watersheds) while cleanly replacing `rivers`
    gpkg_path = settings.gpkg_path
    existing_layers: dict[str, gpd.GeoDataFrame] = {}
    if gpkg_path.exists():
        for lyr in gpd.list_layers(gpkg_path)["name"].tolist():
            if lyr != "rivers":
                existing_layers[lyr] = gpd.read_file(gpkg_path, layer=lyr)

    tmp_gpkg = gpkg_path.with_suffix(".gpkg.tmp")
    if tmp_gpkg.exists():
        tmp_gpkg.unlink()
    first = True
    for lyr, gdf in existing_layers.items():
        gdf.to_file(tmp_gpkg, layer=lyr, driver="GPKG", mode="w" if first else "a")
        first = False
    gdf_rivers.to_file(tmp_gpkg, layer="rivers", driver="GPKG", mode="w" if first else "a")
    tmp_gpkg.replace(gpkg_path)

    return {
        "status": "success",
        "rivers_saved": len(gdf_rivers),
        "total_length_km": round(float(gdf_rivers["length_km"].sum()), 1),
        "top_15_rivers": [{"name": r["name"], "length_km": r["length_km"]} for r in records[:15]],
    }


if __name__ == "__main__":
    print(json.dumps(ingest_real_osm_rivers(), indent=2))
