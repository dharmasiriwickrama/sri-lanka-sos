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
        import time

        out_path = raw_dir / filename
        if out_path.exists() and out_path.stat().st_size > 1000:
            logger.info("Reusing cached %s (%d bytes).", filename, out_path.stat().st_size)
            outputs[filename] = out_path
            return out_path
        logger.info("Exporting %s (%dm, %s)...", filename, export_scale, crs)
        last_exc: Exception | None = None
        for attempt in range(3):
            try:
                geemap.ee_export_image(
                    image.clip(roi),
                    filename=str(out_path),
                    scale=export_scale,
                    region=roi,
                    crs=crs,
                    file_per_band=False,
                )
                if out_path.exists() and out_path.stat().st_size > 0:
                    outputs[filename] = out_path
                    return out_path
                raise RuntimeError(f"GEE export produced missing/empty file: {out_path}")
            except Exception as exc:
                last_exc = exc
                logger.warning("GEE export %s failed (attempt %d/3): %s", filename, attempt + 1, exc)
                time.sleep(5 * (attempt + 1))
        raise RuntimeError(f"GEE export failed after 3 attempts for {filename}: {last_exc}")

    # 1. FABDEM v1.2 (30m Bare-Earth DTM: forest & buildings removed) gap-filled with Copernicus GLO-30
    dem_fallback_src = cfg["datasets"].get("dem_fallback_source", "COPERNICUS/DEM/GLO30_2024_1")
    try:
        dem_glo30 = ee.ImageCollection(dem_fallback_src).select("DEM").mosaic()
    except Exception:
        dem_glo30 = ee.ImageCollection("COPERNICUS/DEM/GLO30").select("DEM").mosaic()

    try:
        dem_fabdem = ee.ImageCollection(cfg["datasets"]["dem_source"]).mosaic().rename("DEM")
        # Unmask coastal/edge pixels with GLO-30 so there are zero NoData holes
        dem = dem_fabdem.unmask(dem_glo30).toFloat()
        logger.info("Using FABDEM v1.2 bare-earth 30m DTM (gap-filled with %s).", dem_fallback_src)
    except Exception as exc:
        logger.warning("FABDEM unavailable (%s); falling back to Copernicus GLO-30.", exc)
        dem = dem_glo30.toFloat()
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

    # 4. Extreme Daily Rainfall (CHIRPS Daily 5.5km 2018-2026 99th-percentile storm mm/day; GPM IMERG fallback)
    # Note: CHIRPS Daily (~3,000 scenes, 5.5km) avoids GEE 5-min timeouts from reducing 87,000 half-hourly IMERG scenes
    # while doubling spatial resolution over 11km GPM IMERG. `terrain_hydro.py` bilinearly aligns to the 30m DEM grid.
    try:
        chirps = (
            ee.ImageCollection("UCSB-CHG/CHIRPS/DAILY")
            .filterBounds(roi)
            .filterDate("2018-01-01", "2026-12-28")
            .select("precipitation")
        )
        rain_p99 = chirps.reduce(ee.Reducer.percentile([99])).rename("rain_extreme_mm").toFloat()
        _export(rain_p99, "gpm_imerg_extreme_mm.tif", export_scale=2500)
    except Exception as exc:
        logger.warning("CHIRPS Daily P99 export failed (%s); falling back to GPM IMERG 2025-2026 at 5km.", exc)
        imerg = (
            ee.ImageCollection(cfg["datasets"]["rainfall_source"])
            .filterBounds(roi)
            .filterDate("2025-01-01", "2026-12-28")
            .select("precipitation")
        )
        rain_p99 = imerg.reduce(ee.Reducer.percentile([99])).multiply(24.0).rename("rain_extreme_mm").toFloat()
        _export(rain_p99, "gpm_imerg_extreme_mm.tif", export_scale=5000)

    # 5. ISRIC SoilGrids 250m (0-5 cm clay, sand, silt in g/kg -> %; export at native 250m & align in preprocessing)
    clay = ee.Image("projects/soilgrids-isric/clay_mean").select("clay_0-5cm_mean").divide(10.0).toFloat()
    sand = ee.Image("projects/soilgrids-isric/sand_mean").select("sand_0-5cm_mean").divide(10.0).toFloat()
    silt = ee.Image("projects/soilgrids-isric/silt_mean").select("silt_0-5cm_mean").divide(10.0).toFloat()
    _export(clay, "soil_clay_pct.tif", export_scale=250)
    _export(sand, "soil_sand_pct.tif", export_scale=250)
    _export(silt, "soil_silt_pct.tif", export_scale=250)

    # 6. WorldPop 100m Population Count (Sri Lanka) — scale by pixel-area ratio so 30m sums conserve population
    area_scale_factor = (float(scale) / 100.0) ** 2
    try:
        wp_col = (
            ee.ImageCollection(cfg["datasets"]["worldpop_source"])
            .filterBounds(roi)
            .filter(ee.Filter.eq("country", "LKA"))
            .sort("year", False)
        )
        if wp_col.size().getInfo() == 0:
            raise RuntimeError("Empty R2025A WorldPop collection")
        worldpop = wp_col.first().select("population").multiply(area_scale_factor)
    except Exception:
        fb_wp = cfg["datasets"].get("worldpop_fallback_source", "WorldPop/GP/100m/pop")
        worldpop = (
            ee.ImageCollection(fb_wp)
            .filterBounds(roi)
            .filter(ee.Filter.eq("country", "LKA"))
            .sort("year", False)
            .first()
            .select("population")
            .multiply(area_scale_factor)
        )
    _export(worldpop, "worldpop_100m.tif")

    # 6b. JRC Global Surface Water v1.4 (1984-2021 max historical water extent for HAND auto-calibration)
    try:
        jrc_src = cfg["datasets"].get("jrc_water_source", "JRC/GSW1_4/GlobalSurfaceWater")
        jrc = ee.Image(jrc_src)
        jrc_max = jrc.select("max_extent").eq(1).Or(jrc.select("occurrence").gte(15)).unmask(0).uint8().rename("jrc_water")
        _export(jrc_max, "jrc_max_water_extent.tif")
    except Exception as exc:
        logger.warning("JRC Global Surface Water export skipped: %s", exc)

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
