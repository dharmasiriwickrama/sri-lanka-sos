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

# Normalize Sinhala/Tamil/variant OSM names to official Sri Lanka river names
NAME_ALIASES = {
    "මල්වතු ඔය": "Malwathu Oya",
    "ගිං ගඟ": "Gin Ganga",
    "කළු ගඟ": "Kalu Ganga",
    "කැලණි ගඟ": "Kelani Ganga",
    "නිල්වලා ගඟ": "Nilwala Ganga",
    "මහවැලි ගඟ": "Mahaweli Ganga",
    "වලවේ ගඟ": "Walawe Ganga",
    "මැණික් ගඟ": "Menik Ganga",
    "අත්තනගලු ඔය": "Attanagalu Oya",
    "දැදුරු ඔය": "Deduru Oya",
    "මහ ඔය": "Maha Oya",
    "Mahaweli": "Mahaweli Ganga",
    "Mahaweli River": "Mahaweli Ganga",
    "Kelani River": "Kelani Ganga",
    "Kaluganga": "Kalu Ganga",
    "Kalu River": "Kalu Ganga",
    "Gin River": "Gin Ganga",
    "Nilwala River": "Nilwala Ganga",
    "Walawe River": "Walawe Ganga",
    "Menik River": "Menik Ganga",
    "Bentota": "Bentota Ganga",
    "Bentota River": "Bentota Ganga",
    "Mee Oya": "Mee Oya",
    "Mee Oya மீ ஆறு": "Mee Oya",
    "Mi Oya": "Mee Oya",
    "Amban Gaga": "Amban Ganga",
    "Krindi Oya": "Kirindi Oya",
    "Kiridi Oya": "Kirindi Oya",
    "Kubukkan Oya": "Kumbukkan Oya",
    "Ulhiti Oaya": "Ulhiti Oya",
    "Hangamu Gaga": "Hangamu Ganga",
    "Kuda Gaga": "Kuda Ganga",
    "gin oya": "Gin Oya",
    "Aththanagalu Oya": "Attanagalu Oya",
    "Maa Oya": "Ma Oya",
    "මණலாறு Manalaaru": "Manalaaru",
    "மணலாறு Manalaaru": "Manalaaru",
}


def _canonical_river_name(raw_name: str) -> str:
    s = raw_name.strip()
    if not s:
        return ""
    if s in NAME_ALIASES:
        return NAME_ALIASES[s]
    low = s.lower()
    for k, v in NAME_ALIASES.items():
        if k.lower() == low:
            return v
    if "gin ganga" in low or "gin river" in low:
        return "Gin Ganga"
    if "kelani" in low:
        return "Kelani Ganga"
    if "kalu ganga" in low or "kaluganga" in low or "kalu river" in low:
        return "Kalu Ganga"
    if "mahaweli" in low:
        return "Mahaweli Ganga"
    if "nilwala" in low:
        return "Nilwala Ganga"
    if "walawe" in low:
        return "Walawe Ganga"
    if "attanagalu" in low or "aththanagalu" in low:
        return "Attanagalu Oya"
    if "mee oya" in low or "mi oya" in low:
        return "Mee Oya"
    if "deduru" in low:
        return "Deduru Oya"
    if "malwathu" in low or "malwatu" in low:
        return "Malwathu Oya"
    return s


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
        name = _canonical_river_name(raw_name)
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
        if length_km < 5.0:
            continue
        records.append({"name": name, "length_km": length_km, "basin_km2": None, "geometry": geom_clean})

    records.sort(key=lambda x: -x["length_km"])
    # Keep top 110 real Sri Lanka rivers (covers every major & gauged tributary cleanly)
    records = records[:110]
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
