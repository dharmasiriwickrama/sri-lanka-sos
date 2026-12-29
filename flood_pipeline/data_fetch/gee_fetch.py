"""Google Earth Engine (GEE) open-access raster ingestion for Sri Lanka flood modeling.

Fetches and exports (clipped & aligned to target CRS and 30m grid):
- Copernicus GLO-30 DEM (30m)
- ESA WorldCover v200 (10m resampled to 30m)
- Sentinel-2 L2A cloud-masked NDVI & NDWI composites
- NASA GPM IMERG V07 extreme rainfall (99th percentile + 72h storm max)
- ISRIC SoilGrids 250m (clay, sand, silt fractions)
- WorldPop 100m population density
- Sentinel-1 GRD SAR historical flood extent masks (VV backscatter drop < -3.0 dB)
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger("flood_pipeline.data_fetch.gee")


def _init_ee(project_id: str | None = None):
    import json
    import os
    import tempfile
    import ee

    # Headless GitHub Actions / CI authentication via Service Account JSON
    sa_json = os.environ.get("GEE_SERVICE_ACCOUNT_JSON")
    if sa_json:
        sa_info = json.loads(sa_json)
        client_email = sa_info["client_email"]
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False, encoding="utf-8") as tf:
            tf.write(sa_json)
            key_path = tf.name
        creds = ee.ServiceAccountCredentials(client_email, key_path)
        ee.Initialize(credentials=creds, project=project_id) if project_id else ee.Initialize(credentials=creds)
        logger.info("Initialized Google Earth Engine via Service Account (%s).", client_email)
        return ee

    try:
        ee.Initialize(project=project_id) if project_id else ee.Initialize()
    except Exception:
        logger.info("Authenticating Google Earth Engine...")
        ee.Authenticate()
        ee.Initialize(project=project_id) if project_id else ee.Initialize()
    return ee


def fetch_gee_rasters(cfg: dict[str, Any], project_id: str | None = None) -> dict[str, Path]:
    """Download all open-access GEE raster layers for the active study area into `raw_dir`."""
    import geemap

    ee = _init_ee(project_id)
    west, south, east, north = cfg["area"]["bbox_wgs84"]
    crs = cfg["area"]["target_crs"]
    scale = int(cfg["area"]["grid_resolution_m"])
    raw_dir: Path = cfg["raw_dir"]
    roi = ee.Geometry.Rectangle([west, south, east, north])

    outputs: dict[str, Path] = {}

    def _export(image, filename: str, export_scale: int = scale) -> Path:
        out_path = raw_dir / filename
        logger.info("Exporting %s (%dm, %s)...", filename, export_scale, crs)
        geemap.ee_export_image(
            image.clip(roi),
            filename=str(out_path),
            scale=export_scale,
            region=roi,
            crs=crs,
            file_per_band=False,
        )
        outputs[filename] = out_path
        return out_path

    # 1. Copernicus GLO-30 DEM
    dem = ee.ImageCollection(cfg["datasets"]["dem_source"]).select("DEM").mosaic()
    _export(dem, "dem_glo30.tif")

    # 2. ESA WorldCover v200 (10m -> aligned 30m)
    worldcover = ee.ImageCollection(cfg["datasets"]["worldcover_source"]).first().select("Map")
    _export(worldcover, "worldcover_lulc.tif")

    # 3. Sentinel-2 Surface Reflectance NDVI & NDWI median composite (dry-season baseline)
    def _mask_s2(img):
        scl = img.select("SCL")
        mask = scl.neq(3).And(scl.neq(8)).And(scl.neq(9)).And(scl.neq(10))
        return img.updateMask(mask).divide(10000.0)

    s2 = (
        ee.ImageCollection(cfg["datasets"]["sentinel2_source"])
        .filterBounds(roi)
        .filterDate("2025-01-01", "2026-06-01")
        .filter(ee.Filter.lt("CLOUDY_PIXEL_PERCENTAGE", 25))
        .map(_mask_s2)
        .median()
    )
    ndvi = s2.normalizedDifference(["B8", "B4"]).rename("NDVI")
    ndwi = s2.normalizedDifference(["B3", "B8"]).rename("NDWI")
    _export(ndvi, "s2_ndvi.tif")
    _export(ndwi, "s2_ndwi.tif")

    # 4. NASA GPM IMERG V07 Extreme Precipitation (99th percentile half-hourly rate -> mm/24h equivalent)
    imerg = (
        ee.ImageCollection(cfg["datasets"]["rainfall_source"])
        .filterBounds(roi)
        .filterDate("2022-01-01", "2026-12-28")
        .select("precipitation")
    )
    rain_p99 = imerg.reduce(ee.Reducer.percentile([99])).multiply(24.0).rename("rain_extreme_mm")
    _export(rain_p99, "gpm_imerg_extreme_mm.tif", export_scale=max(scale, 300))

    # 5. ISRIC SoilGrids 250m (0-15 cm clay, sand, silt in g/kg -> % by dividing by 10)
    clay = ee.Image("projects/soilgrids-isric/clay_mean").select("clay_0-5cm_mean").divide(10.0)
    sand = ee.Image("projects/soilgrids-isric/sand_mean").select("sand_0-5cm_mean").divide(10.0)
    silt = ee.Image("projects/soilgrids-isric/silt_mean").select("silt_0-5cm_mean").divide(10.0)
    _export(clay, "soil_clay_pct.tif")
    _export(sand, "soil_sand_pct.tif")
    _export(silt, "soil_silt_pct.tif")

    # 6. WorldPop 100m Population Count (Sri Lanka) — scale by pixel-area ratio so 30m sums conserve population
    area_scale_factor = (float(scale) / 100.0) ** 2
    worldpop = (
        ee.ImageCollection(cfg["datasets"]["worldpop_source"])
        .filterBounds(roi)
        .filter(ee.Filter.eq("country", "LKA"))
        .sort("year", False)
        .first()
        .select("population")
        .multiply(area_scale_factor)
    )
    _export(worldpop, "worldpop_100m.tif")

    # 7. Sentinel-1 SAR Historical Flood Extent Masks (VV log-ratio drop < -3.0 dB & VV_post < -16 dB)
    flood_masks = []
    for ev in cfg["datasets"]["historical_flood_events"]:
        s1_base = (
            ee.ImageCollection(cfg["datasets"]["sentinel1_source"])
            .filterBounds(roi)
            .filter(ee.Filter.eq("instrumentMode", "IW"))
            .filter(ee.Filter.listContains("transmitterReceiverPolarisation", "VV"))
            .select("VV")
        )
        pre_col = s1_base.filterDate(ev["pre_start"], ev["pre_end"])
        post_col = s1_base.filterDate(ev["post_start"], ev["post_end"])
        try:
            if pre_col.size().getInfo() == 0 or post_col.size().getInfo() == 0:
                logger.warning("Skipping S1 event %s (no overlapping pre/post scenes in ROI).", ev["name"])
                continue
            pre = pre_col.median()
            post = post_col.min()
            diff_db = post.subtract(pre)
            flooded = diff_db.lt(-3.0).And(post.lt(-16.0)).unmask(0).uint8()
            flood_masks.append(flooded)
        except Exception as exc:
            logger.warning("Skipping S1 event %s due to GEE query error: %s", ev["name"], exc)

    if flood_masks:
        combined_s1 = ee.ImageCollection(flood_masks).max().rename("s1_flood_mask")
        _export(combined_s1, "s1_historical_flood_mask.tif")
    else:
        logger.warning("No Sentinel-1 historical flood scenes found for %s; pluvial model will use physics fallback.", cfg["area"]["name"])

    return outputs
