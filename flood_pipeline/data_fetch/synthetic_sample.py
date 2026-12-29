"""Generate hydrologically coherent 30m synthetic benchmark rasters & vectors for Horana / Kalu Ganga.

Allows running, testing, and verifying every module of the pipeline end-to-end without GEE credentials.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import rasterio
from pyproj import Transformer
from rasterio.transform import from_origin
from shapely.geometry import LineString, Point, Polygon


def _write_raster(path: Path, arr: np.ndarray, transform, crs: str, nodata: float = -9999.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    dtype = arr.dtype
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=arr.shape[0],
        width=arr.shape[1],
        count=1,
        dtype=dtype,
        crs=crs,
        transform=transform,
        nodata=nodata,
        compress="lzw",
    ) as dst:
        dst.write(arr, 1)
    return path


def generate_synthetic_basin(cfg: dict[str, Any], grid_size: int = 160) -> dict[str, Path]:
    """Build a realistic 30m EPSG:32644 Horana / Kalu Ganga valley synthetic test dataset."""
    rng = np.random.default_rng(int(cfg["modeling"]["random_seed"]))
    west, south, east, north = cfg["area"]["bbox_wgs84"]
    crs = cfg["area"]["target_crs"]
    res = float(cfg["area"]["grid_resolution_m"])

    tf = Transformer.from_crs("EPSG:4326", crs, always_xy=True)
    x_min, y_min = tf.transform(west, south)
    x_max, y_max = tf.transform(east, north)
    # Center a 160x160 (4.8 km x 4.8 km) 30m grid inside the Horana / Kalu Ganga bounding box
    cx, cy = 0.5 * (x_min + x_max), 0.5 * (y_min + y_max)
    half = 0.5 * grid_size * res
    origin_x, origin_y = cx - half, cy + half
    transform = from_origin(origin_x, origin_y, res, res)

    rows, cols = np.mgrid[0:grid_size, 0:grid_size]
    xs = origin_x + (cols + 0.5) * res
    ys = origin_y - (rows + 0.5) * res

    # Meandering Kalu Ganga main channel flowing East -> West across the lower-middle basin
    river_y_center = cy - 400.0 + 380.0 * np.sin((xs - origin_x) / 900.0)
    dist_main = np.abs(ys - river_y_center)

    # Tributary canal flowing from Horana urban center (north) into the main river
    trib_x_center = cx + 220.0 * np.cos((ys - origin_y) / 700.0)
    dist_trib = np.where(ys >= river_y_center, np.abs(xs - trib_x_center), 9999.0)
    dist_channel = np.minimum(dist_main, dist_trib)

    # Realistic Sri Lanka river valley DEM (baseflow ~5m -> flat floodplain 6-11m -> foothill slopes 15-85m)
    longitudinal_grad = 0.0014 * (xs - origin_x)
    valley_elev = (
        5.0
        + longitudinal_grad
        + 0.0045 * np.minimum(dist_channel, 650.0)
        + 0.022 * np.maximum(0.0, dist_channel - 550.0)
        + 18.0 * np.exp(-(((xs - (cx - 1200.0)) ** 2 + (ys - (cy + 1300.0)) ** 2) / (900.0 ** 2)))
        + rng.normal(0.0, 0.25, size=(grid_size, grid_size))
    ).astype(np.float32)

    # ESA WorldCover classes: 50=Built-up (Horana town), 40=Cropland/Paddy, 10=Tree cover, 80=Water
    urban_dist = np.sqrt((xs - (cx + 150.0)) ** 2 + (ys - (cy + 350.0)) ** 2)
    lulc = np.full((grid_size, grid_size), 10, dtype=np.uint8)
    lulc[dist_channel < 420.0] = 40  # Lowland paddy/wetland
    lulc[urban_dist < 1150.0] = 50   # Horana urban core & suburbs
    lulc[dist_main < 45.0] = 80      # River water

    # Sentinel-2 NDVI & NDWI aligned to LULC
    ndvi = np.where(lulc == 80, -0.25, np.where(lulc == 50, 0.18, np.where(lulc == 40, 0.52, 0.78)))
    ndvi = np.clip(ndvi + rng.normal(0.0, 0.05, size=ndvi.shape), -1.0, 1.0).astype(np.float32)
    ndwi = np.where(lulc == 80, 0.45, np.where(dist_channel < 250.0, 0.05, -0.35))
    ndwi = np.clip(ndwi + rng.normal(0.0, 0.04, size=ndwi.shape), -1.0, 1.0).astype(np.float32)

    # NASA GPM IMERG extreme storm rainfall (mm/24h): heavier in upper eastern catchment + Horana storm cell
    rain_extreme = (
        165.0
        + 45.0 * ((xs - origin_x) / (grid_size * res))
        + 55.0 * np.exp(-(((xs - (cx + 250.0)) ** 2 + (ys - (cy + 200.0)) ** 2) / (1300.0 ** 2)))
        + rng.normal(0.0, 3.0, size=(grid_size, grid_size))
    ).astype(np.float32)

    # ISRIC SoilGrids fractions (%): alluvial clay-rich lowland floodplain -> sandy-loam foothills
    clay = np.clip(np.where(dist_channel < 500.0, 42.0, 22.0) + rng.normal(0.0, 3.0, size=(grid_size, grid_size)), 5.0, 75.0).astype(np.float32)
    sand = np.clip(np.where(dist_channel < 500.0, 26.0, 56.0) + rng.normal(0.0, 3.0, size=(grid_size, grid_size)), 5.0, 85.0).astype(np.float32)
    silt = np.clip(100.0 - clay - sand, 5.0, 60.0).astype(np.float32)

    # WorldPop population per 30m pixel (scaled from 100m density: ~12-28 people/pixel in urban core)
    pop = np.where(
        lulc == 80,
        0.0,
        np.where(
            lulc == 50,
            np.clip(14.0 * np.exp(-(urban_dist / 1200.0)) + rng.uniform(1.0, 4.0, size=(grid_size, grid_size)), 0.5, 22.0),
            np.where(lulc == 40, rng.uniform(0.2, 1.8, size=(grid_size, grid_size)), rng.uniform(0.05, 0.6, size=(grid_size, grid_size))),
        ),
    ).astype(np.float32)

    # Historical Sentinel-1 SAR flood extent mask (May 2024 / Dec 2026 flood footprints in low-lying river + urban drainage pockets)
    s1_prob = (
        0.85 * np.exp(-dist_main / 340.0)
        + 0.65 * np.exp(-dist_trib / 180.0) * (lulc == 50)
        + 0.20 * (valley_elev < 10.5)
    )
    s1_flood = ((s1_prob + rng.normal(0.0, 0.08, size=s1_prob.shape)) >= 0.52).astype(np.uint8)

    raw_dir: Path = cfg["raw_dir"]
    paths = {
        "dem": _write_raster(raw_dir / "dem_glo30.tif", valley_elev, transform, crs),
        "worldcover": _write_raster(raw_dir / "worldcover_lulc.tif", lulc, transform, crs, nodata=0),
        "ndvi": _write_raster(raw_dir / "s2_ndvi.tif", ndvi, transform, crs),
        "ndwi": _write_raster(raw_dir / "s2_ndwi.tif", ndwi, transform, crs),
        "rainfall": _write_raster(raw_dir / "gpm_imerg_extreme_mm.tif", rain_extreme, transform, crs),
        "clay": _write_raster(raw_dir / "soil_clay_pct.tif", clay, transform, crs),
        "sand": _write_raster(raw_dir / "soil_sand_pct.tif", sand, transform, crs),
        "silt": _write_raster(raw_dir / "soil_silt_pct.tif", silt, transform, crs),
        "worldpop": _write_raster(raw_dir / "worldpop_100m.tif", pop, transform, crs, nodata=-1.0),
        "s1_flood": _write_raster(raw_dir / "s1_historical_flood_mask.tif", s1_flood, transform, crs, nodata=255),
    }

    # Vector waterways
    x_line = np.linspace(origin_x + 60, origin_x + grid_size * res - 60, 80)
    y_line = cy - 400.0 + 380.0 * np.sin((x_line - origin_x) / 900.0)
    main_river_geom = LineString(zip(x_line, y_line))
    y_trib = np.linspace(origin_y - 60, cy - 350.0, 40)
    x_trib = cx + 220.0 * np.cos((y_trib - origin_y) / 700.0)
    trib_geom = LineString(zip(x_trib, y_trib))
    ww_gdf = gpd.GeoDataFrame(
        {"waterway": ["river", "canal"], "name": ["Kalu Ganga", "Horana Urban Canal"]},
        geometry=[main_river_geom, trib_geom],
        crs=crs,
    )
    paths["waterways"] = raw_dir / "osm_waterways.gpkg"
    ww_gdf.to_file(paths["waterways"], driver="GPKG")

    # Vector OSM roads (Horana–Panadura A8 corridor + town grid)
    road_geoms = []
    road_names = []
    for dy in (-600, -150, 250, 700):
        road_geoms.append(LineString([(origin_x + 150, cy + dy), (origin_x + grid_size * res - 150, cy + dy)]))
        road_names.append(f"Horana Corridor {dy}")
    for dx in (-700, -100, 450, 950):
        road_geoms.append(LineString([(cx + dx, origin_y - 150), (cx + dx, origin_y - grid_size * res + 150)]))
        road_names.append(f"Urban Feeder Rd {dx}")
    roads_gdf = gpd.GeoDataFrame(
        {"highway": ["primary"] * 4 + ["secondary"] * 4, "name": road_names},
        geometry=road_geoms,
        crs=crs,
    )
    paths["roads"] = raw_dir / "osm_roads.gpkg"
    roads_gdf.to_file(paths["roads"], driver="GPKG")

    # Vector Google Open Buildings footprints (350 synthetic urban/suburban footprints)
    b_geoms, b_classes = [], []
    for _ in range(350):
        bx = cx + rng.normal(120.0, 950.0)
        by = cy + rng.normal(150.0, 850.0)
        if not (origin_x + 60 <= bx <= origin_x + grid_size * res - 60 and origin_y - grid_size * res + 60 <= by <= origin_y - 60):
            continue
        w = float(rng.uniform(8.0, 22.0))
        h = float(rng.uniform(8.0, 18.0))
        b_geoms.append(Polygon([(bx, by), (bx + w, by), (bx + w, by + h), (bx, by + h)]))
        b_classes.append("commercial" if rng.random() < 0.22 else "residential")
    bldg_gdf = gpd.GeoDataFrame({"building_class": b_classes}, geometry=b_geoms, crs=crs)
    paths["buildings"] = raw_dir / "buildings.gpkg"
    bldg_gdf.to_file(paths["buildings"], driver="GPKG")

    # Vector Critical Facilities
    crit_gdf = gpd.GeoDataFrame(
        {
            "amenity": ["hospital", "school", "school", "fire_station", "substation", "clinic"],
            "name": [
                "Horana Base Hospital",
                "Taxila Central College",
                "Horana Town Primary",
                "Horana Fire & Rescue",
                "CEB Horana Grid Substation",
                "Kalu Ganga Valley Clinic",
            ],
        },
        geometry=[
            Point(cx + 220, cy + 320),
            Point(cx - 180, cy + 480),
            Point(cx + 420, cy - 120),
            Point(cx + 80, cy + 120),
            Point(cx - 480, cy - 260),
            Point(cx + 680, cy - 320),
        ],
        crs=crs,
    )
    paths["critical_facilities"] = raw_dir / "osm_critical_facilities.gpkg"
    crit_gdf.to_file(paths["critical_facilities"], driver="GPKG")

    return paths
