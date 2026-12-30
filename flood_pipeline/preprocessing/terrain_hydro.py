"""Hydrological & Terrain Feature Engineering (30m projected grid).

Supports WhiteboxTools / PySheds when installed, with a mathematically rigorous
Barnes (2014) Priority-Flood + D8 Flow Accumulation + true drainage-path HAND
fallback implemented in NumPy/SciPy so the pipeline runs reproducibly anywhere.
"""
from __future__ import annotations

import heapq
import logging
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import rasterio
from rasterio.features import rasterize
from rasterio.warp import Resampling, reproject
from scipy.ndimage import convolve, distance_transform_edt
from shapely.geometry import LineString

logger = logging.getLogger("flood_pipeline.preprocessing.terrain_hydro")

# Curated major Sri Lanka Irrigation Dept engineered flood protection bunds (WGS84 lon, lat)
# Narrow 5-10m concrete/earth floodwalls invisible in 30m DEMs — burned as hydraulic barriers
_SRI_LANKA_ENGINEERED_BUNDS: list[tuple[str, list[tuple[float, float]]]] = [
    (
        "Kelani South Flood Protection Bund (Colombo)",
        [(79.8745, 6.9565), (79.8835, 6.9540), (79.8935, 6.9490), (79.9055, 6.9465), (79.9210, 6.9435), (79.9410, 6.9395), (79.9565, 6.9365)],
    ),
    (
        "Kelani North Flood Protection Bund (Peliyagoda-Kelaniya)",
        [(79.8760, 6.9635), (79.8890, 6.9605), (79.9035, 6.9555), (79.9180, 6.9525), (79.9365, 6.9490), (79.9540, 6.9455)],
    ),
    (
        "Nilwala Ganga Flood Protection Bund (Matara)",
        [(80.5415, 5.9510), (80.5465, 5.9635), (80.5515, 5.9780), (80.5565, 5.9945), (80.5595, 6.0120)],
    ),
    (
        "Gin Ganga Flood Protection Bund (Wakwella-Baddegama)",
        [(80.1755, 6.0460), (80.1815, 6.0680), (80.1865, 6.0950), (80.1910, 6.1280), (80.1945, 6.1560)],
    ),
]

# 8-direction D8 neighbor offsets (dr, dc) and step distances (in cell units)
_D8_OFFSETS = [
    (-1, 0, 1.0),
    (-1, 1, 1.41421356),
    (0, 1, 1.0),
    (1, 1, 1.41421356),
    (1, 0, 1.0),
    (1, -1, 1.41421356),
    (0, -1, 1.0),
    (-1, -1, 1.41421356),
]


def write_geotiff(
    path: Path,
    arr: np.ndarray,
    profile: dict[str, Any],
    nodata: float = -9999.0,
    dtype: str | None = None,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    out_profile = profile.copy()
    for k in ("blockxsize", "blockysize", "tiled"):
        out_profile.pop(k, None)
    out_dtype = dtype or str(arr.dtype)
    out_profile.update(
        driver="GTiff",
        count=1,
        dtype=out_dtype,
        nodata=nodata,
        compress="lzw",
    )
    with rasterio.open(path, "w", **out_profile) as dst:
        dst.write(arr.astype(out_dtype), 1)
    return path


def align_raster_to_reference(
    src_path: Path,
    ref_profile: dict[str, Any],
    dst_path: Path,
    categorical: bool = False,
) -> Path:
    """Reproject and resample a raw raster to match the 30m DEM reference grid."""
    resampling = Resampling.nearest if categorical else Resampling.bilinear
    with rasterio.open(src_path) as src:
        dst_arr = np.full(
            (ref_profile["height"], ref_profile["width"]),
            src.nodata if src.nodata is not None else -9999.0,
            dtype=src.dtypes[0],
        )
        reproject(
            source=rasterio.band(src, 1),
            destination=dst_arr,
            src_transform=src.transform,
            src_crs=src.crs,
            dst_transform=ref_profile["transform"],
            dst_crs=ref_profile["crs"],
            resampling=resampling,
        )
        nodata = src.nodata if src.nodata is not None else -9999.0
        write_geotiff(dst_path, dst_arr, ref_profile, nodata=nodata, dtype=src.dtypes[0])
    return dst_path


def _priority_flood_fill(dem: np.ndarray, eps: float = 1e-4) -> np.ndarray:
    """Barnes (2014) Priority-Flood depression filling with micro-gradient on flats."""
    rows, cols = dem.shape
    filled = dem.astype(np.float64).copy()
    visited = np.zeros((rows, cols), dtype=bool)
    heap: list[tuple[float, int, int]] = []

    # Seed priority queue with border cells
    for r in range(rows):
        for c in (0, cols - 1):
            visited[r, c] = True
            heapq.heappush(heap, (float(filled[r, c]), r, c))
    for c in range(1, cols - 1):
        for r in (0, rows - 1):
            visited[r, c] = True
            heapq.heappush(heap, (float(filled[r, c]), r, c))

    while heap:
        elev, r, c = heapq.heappop(heap)
        for dr, dc, _ in _D8_OFFSETS:
            nr, nc = r + dr, c + dc
            if 0 <= nr < rows and 0 <= nc < cols and not visited[nr, nc]:
                visited[nr, nc] = True
                if filled[nr, nc] <= elev:
                    filled[nr, nc] = elev + eps
                heapq.heappush(heap, (float(filled[nr, nc]), nr, nc))
    return filled.astype(np.float32)


def condition_dem(dem_path: Path, out_dem_path: Path) -> np.ndarray:
    """Hydrologically condition DEM (fill/breach depressions)."""
    with rasterio.open(dem_path) as src:
        raw_shape = (src.height, src.width)
        dem = src.read(1).astype(np.float32)
        profile = src.profile.copy()
        nodata = src.nodata

    if out_dem_path.exists():
        out_dem_path.unlink()

    try:
        import whitebox  # type: ignore

        wbt = whitebox.WhiteboxTools()
        wbt.set_verbose_mode(False)
        wbt.breach_depressions_least_cost(str(dem_path), str(out_dem_path), dist=10)
        if out_dem_path.exists():
            with rasterio.open(out_dem_path) as src:
                if (src.height, src.width) == raw_shape:
                    logger.info("DEM conditioned via WhiteboxTools breach_depressions_least_cost.")
                    return src.read(1).astype(np.float32)
            out_dem_path.unlink()
    except Exception:
        pass

    valid = np.isfinite(dem) if nodata is None else (dem != nodata) & np.isfinite(dem)
    if not np.all(valid):
        dem = np.where(valid, dem, float(np.nanmedian(dem[valid])))

    filled = _priority_flood_fill(dem)
    write_geotiff(out_dem_path, filled, profile, nodata=-9999.0, dtype="float32")
    logger.info("DEM conditioned via Priority-Flood depression filling.")
    return filled


def compute_d8_flow(dem: np.ndarray, cell_size_m: float) -> tuple[np.ndarray, np.ndarray]:
    """Compute D8 flow direction indices (0..7, or -1 for outlet) and flow accumulation (cells)."""
    rows, cols = dem.shape
    flow_dir = np.full((rows, cols), -1, dtype=np.int8)

    # Vectorized steepest descent across 8 neighbors
    best_slope = np.zeros((rows, cols), dtype=np.float32)
    for idx, (dr, dc, dist_cells) in enumerate(_D8_OFFSETS):
        dist_m = dist_cells * cell_size_m
        r0_src, r1_src = max(0, dr), rows + min(0, dr)
        c0_src, c1_src = max(0, dc), cols + min(0, dc)
        r0_dst, r1_dst = max(0, -dr), rows + min(0, -dr)
        c0_dst, c1_dst = max(0, -dc), cols + min(0, -dc)

        diff = (dem[r0_dst:r1_dst, c0_dst:c1_dst] - dem[r0_src:r1_src, c0_src:c1_src]) / dist_m
        mask = diff > best_slope[r0_dst:r1_dst, c0_dst:c1_dst]
        best_slope[r0_dst:r1_dst, c0_dst:c1_dst] = np.where(mask, diff, best_slope[r0_dst:r1_dst, c0_dst:c1_dst])
        flow_dir[r0_dst:r1_dst, c0_dst:c1_dst] = np.where(mask, idx, flow_dir[r0_dst:r1_dst, c0_dst:c1_dst])

    # Topological flow accumulation sorted from highest to lowest elevation
    acc = np.ones((rows, cols), dtype=np.float32)
    flat_order = np.argsort(dem.ravel())[::-1]
    for flat_idx in flat_order:
        r = int(flat_idx // cols)
        c = int(flat_idx % cols)
        d = int(flow_dir[r, c])
        if d >= 0:
            dr, dc, _ = _D8_OFFSETS[d]
            nr, nc = r + dr, c + dc
            if 0 <= nr < rows and 0 <= nc < cols:
                acc[nr, nc] += acc[r, c]

    return flow_dir, acc


def compute_hand(
    dem: np.ndarray,
    flow_dir: np.ndarray,
    stream_mask: np.ndarray,
) -> np.ndarray:
    """Compute Height Above Nearest Drainage (HAND) along D8 flow paths (Nobre et al., 2011)."""
    rows, cols = dem.shape
    drain_elev = np.full((rows, cols), np.nan, dtype=np.float32)
    drain_elev[stream_mask] = dem[stream_mask]

    # Process from lowest to highest elevation so downslope drainage elevation is already resolved
    flat_order = np.argsort(dem.ravel())
    for flat_idx in flat_order:
        r = int(flat_idx // cols)
        c = int(flat_idx % cols)
        if not np.isnan(drain_elev[r, c]):
            continue
        d = int(flow_dir[r, c])
        if d >= 0:
            dr, dc, _ = _D8_OFFSETS[d]
            nr, nc = r + dr, c + dc
            if 0 <= nr < rows and 0 <= nc < cols and not np.isnan(drain_elev[nr, nc]):
                drain_elev[r, c] = drain_elev[nr, nc]

    # Fill any unresolved boundary cells (draining off-grid without hitting a stream) via nearest stream elevation
    unresolved = np.isnan(drain_elev)
    if np.any(unresolved) and np.any(stream_mask):
        _, indices = distance_transform_edt(~stream_mask, return_indices=True)
        nearest_r = indices[0][unresolved]
        nearest_c = indices[1][unresolved]
        drain_elev[unresolved] = dem[nearest_r, nearest_c]

    hand = np.maximum(0.0, dem - drain_elev).astype(np.float32)
    return hand


def compute_slope_deg(dem: np.ndarray, cell_size_m: float) -> np.ndarray:
    """Compute terrain slope in degrees using central finite differences."""
    gy, gx = np.gradient(dem.astype(np.float64), cell_size_m)
    slope_rad = np.arctan(np.hypot(gx, gy))
    return np.degrees(slope_rad).astype(np.float32)


def run_terrain_hydrology(cfg: dict[str, Any]) -> dict[str, Path]:
    """Execute full terrain & hydrological preprocessing and align all raw inputs to the 30m grid."""
    raw_dir: Path = cfg["raw_dir"]
    proc_dir: Path = cfg["processed_dir"]
    dem_raw_path = raw_dir / "dem_glo30.tif"
    if not dem_raw_path.exists():
        raise FileNotFoundError(f"Missing DEM raster: {dem_raw_path}. Run data_fetch first.")

    with rasterio.open(dem_raw_path) as src:
        ref_profile = src.profile.copy()
        cell_size_m = float(abs(src.transform.a))

    # 1. Condition DEM
    dem_cond_path = proc_dir / "dem_conditioned.tif"
    dem = condition_dem(dem_raw_path, dem_cond_path)

    # 2. Align all other raw rasters onto the exact 30m DEM grid
    raster_specs = [
        ("worldcover_lulc.tif", True),
        ("s2_ndvi.tif", False),
        ("s2_ndwi.tif", False),
        ("gpm_imerg_extreme_mm.tif", False),
        ("soil_clay_pct.tif", False),
        ("soil_sand_pct.tif", False),
        ("soil_silt_pct.tif", False),
        ("worldpop_100m.tif", False),
        ("s1_historical_flood_mask.tif", True),
        ("jrc_max_water_extent.tif", True),
    ]
    outputs: dict[str, Path] = {"dem_conditioned": dem_cond_path}
    for fname, is_cat in raster_specs:
        src_p = raw_dir / fname
        if src_p.exists():
            dst_p = proc_dir / fname
            align_raster_to_reference(src_p, ref_profile, dst_p, categorical=is_cat)
            outputs[fname.replace(".tif", "")] = dst_p

    # 3. Slope, D8 flow direction, and flow accumulation
    slope_deg = compute_slope_deg(dem, cell_size_m)
    flow_dir, flow_acc = compute_d8_flow(dem, cell_size_m)

    # 4a. Fine drainage network (for urban flash flood drainage density & distance to canals/streams)
    stream_thresh = int(cfg["hydrology"]["stream_initiation_cells"])
    stream_mask = flow_acc >= stream_thresh

    # 4b. Major river channel network (ONLY main rivers for Fluvial HAND, excluding tiny hillside gullies/drains)
    # On full 30m basins (~200 km2), >= 4000 cells (~3.6 km2 upstream) isolates true trunk rivers;
    # on small synthetic test grids (<50,000 cells), scale down proportionally.
    major_thresh = int(cfg["hydrology"].get("major_river_cells", 4000))
    if dem.size < 50_000:
        major_thresh = max(stream_thresh, int(np.percentile(flow_acc, 98.5)))
    major_river_mask = flow_acc >= major_thresh

    osm_ww_path = raw_dir / "osm_waterways.gpkg"
    if osm_ww_path.exists():
        ww_gdf = gpd.read_file(osm_ww_path).to_crs(ref_profile["crs"])
        if not ww_gdf.empty:
            ww_burned = rasterize(
                [(geom, 1) for geom in ww_gdf.geometry if geom is not None and not geom.is_empty],
                out_shape=dem.shape,
                transform=ref_profile["transform"],
                fill=0,
                all_touched=True,
                dtype=np.uint8,
            )
            stream_mask = stream_mask | (ww_burned == 1)

            # Burn ONLY major rivers ("river") into the fluvial HAND trunk channel mask
            if "waterway" in ww_gdf.columns:
                main_rivers = ww_gdf[ww_gdf["waterway"].astype(str).str.lower() == "river"]
            else:
                main_rivers = ww_gdf
            if not main_rivers.empty:
                river_burned = rasterize(
                    [(geom, 1) for geom in main_rivers.geometry if geom is not None and not geom.is_empty],
                    out_shape=dem.shape,
                    transform=ref_profile["transform"],
                    fill=0,
                    all_touched=True,
                    dtype=np.uint8,
                )
                major_river_mask = major_river_mask | (river_burned == 1)

    # Safety fallback if basin has no tagged OSM rivers and flat terrain
    if not np.any(major_river_mask):
        major_river_mask = stream_mask

    # 5. Topographic Wetness Index (TWI) & Stream Power Index (SPI)
    slope_rad = np.radians(slope_deg)
    tan_beta = np.maximum(np.tan(slope_rad), 0.005)
    specific_catchment_area = flow_acc * cell_size_m
    twi = np.log(np.maximum(specific_catchment_area / tan_beta, 1.0)).astype(np.float32)
    spi = np.log1p(specific_catchment_area * tan_beta).astype(np.float32)

    # 6. Distance to Rivers/Canals (meters) & Drainage Density (km / km^2)
    dist_to_river_m = (distance_transform_edt(~stream_mask) * cell_size_m).astype(np.float32)

    radius_m = float(cfg["hydrology"]["drainage_density_radius_m"])
    radius_cells = max(1, int(round(radius_m / cell_size_m)))
    yy, xx = np.ogrid[-radius_cells : radius_cells + 1, -radius_cells : radius_cells + 1]
    disk = (xx * xx + yy * yy <= radius_cells * radius_cells).astype(np.float32)
    area_km2 = float(disk.sum()) * (cell_size_m * cell_size_m) / 1e6
    stream_len_km_per_cell = cell_size_m / 1000.0
    drainage_density = (
        convolve(stream_mask.astype(np.float32) * stream_len_km_per_cell, disk, mode="nearest") / max(area_km2, 1e-6)
    ).astype(np.float32)

    # 7. Height Above Nearest Drainage (HAND) relative to MAIN RIVER CHANNELS
    hand_m = compute_hand(dem, flow_dir, major_river_mask)

    # 8. Flood Protection Bund / Levee Mask (OSM dykes/embankments + curated Sri Lanka floodwalls)
    levee_geoms = []
    osm_levee_path = raw_dir / "osm_levees.gpkg"
    if osm_levee_path.exists():
        try:
            lev_gdf = gpd.read_file(osm_levee_path).to_crs(ref_profile["crs"])
            levee_geoms.extend([g for g in lev_gdf.geometry if g is not None and not g.is_empty])
        except Exception:
            pass
    curated_gdf = gpd.GeoDataFrame(
        {"name": [n for n, _ in _SRI_LANKA_ENGINEERED_BUNDS]},
        geometry=[LineString(coords) for _, coords in _SRI_LANKA_ENGINEERED_BUNDS],
        crs="EPSG:4326",
    ).to_crs(ref_profile["crs"])
    levee_geoms.extend([g for g in curated_gdf.geometry if g is not None and not g.is_empty])

    if levee_geoms:
        levee_mask = rasterize(
            [(g, 1) for g in levee_geoms],
            out_shape=dem.shape,
            transform=ref_profile["transform"],
            fill=0,
            all_touched=True,
            dtype=np.uint8,
        )
        # Never block the river channel cells themselves
        levee_mask[major_river_mask] = 0
    else:
        levee_mask = np.zeros(dem.shape, dtype=np.uint8)

    # 9. Leopold-Maddock Tributary Hydraulic Geometry Scaling Factor (0.45..1.00)
    # Scales overbank depth by (A_local_river / A_main_trunk)^0.35 so minor side streams never rise as high as main river
    river_scale_factor = np.ones(dem.shape, dtype=np.float32)
    if np.any(major_river_mask):
        max_river_acc = float(np.percentile(flow_acc[major_river_mask], 95))
        if max_river_acc > 10.0:
            _, nearest_idx = distance_transform_edt(~major_river_mask, return_indices=True)
            nearest_acc = flow_acc[nearest_idx[0], nearest_idx[1]]
            ratio = np.clip(nearest_acc / max_river_acc, 0.05, 1.0)
            river_scale_factor = np.clip(np.power(ratio, 0.35), 0.45, 1.0).astype(np.float32)

    # Save all derived hydrological rasters
    derived = {
        "slope_deg": slope_deg,
        "flow_accum": flow_acc,
        "twi": twi,
        "spi": spi,
        "drainage_density": drainage_density,
        "dist_to_river_m": dist_to_river_m,
        "hand_m": hand_m,
        "stream_mask": stream_mask.astype(np.uint8),
        "major_river_mask": major_river_mask.astype(np.uint8),
        "levee_mask": levee_mask.astype(np.uint8),
        "river_scale_factor": river_scale_factor,
    }
    for name, arr in derived.items():
        nodata = 255 if arr.dtype == np.uint8 else -9999.0
        outputs[name] = write_geotiff(proc_dir / f"{name}.tif", arr, ref_profile, nodata=nodata)

    logger.info(
        "Terrain & hydrology complete: %d rasters saved to %s (HAND range %.2f-%.2f m).",
        len(derived),
        proc_dir,
        float(np.nanmin(hand_m)),
        float(np.nanmax(hand_m)),
    )
    return outputs
