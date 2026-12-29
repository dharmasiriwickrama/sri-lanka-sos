"""Google Earth Engine Extractor for Sri Lanka Power Breakups (VIIRS Black Marble) & Sudden Fires (FIRMS + Sentinel-2 dNBR).

Extends the user's earth_slip.ipynb GEE workflow to national Sri Lanka scale.
Run with:
    python backend/pipeline/satellite_power_fire_gee.py --project YOUR_GEE_PROJECT_ID
"""
from __future__ import annotations

import argparse
from datetime import date, timedelta


def run_gee_power_and_fire_extraction(
    project_id: str,
    event_date: str | None = None,
    baseline_days: int = 30,
) -> dict:
    """Extract VIIRS nighttime-light power-outage anomalies and FIRMS/Sentinel-2 fire indicators via GEE."""
    import ee

    ee.Initialize(project=project_id)

    target_date = event_date or (date.today() - timedelta(days=1)).isoformat()
    end_dt = ee.Date(target_date).advance(1, "day")
    start_dt = ee.Date(target_date)
    base_start = start_dt.advance(-baseline_days, "day")

    # Sri Lanka national bounding box
    sri_lanka = ee.Geometry.Rectangle([79.50, 5.85, 81.95, 9.90])

    # ------------------------------------------------------------------
    # 1. POWER BREAKUPS (OUTAGES) — NASA VIIRS Black Marble VNP46A1 / VNP46A2
    #    - 500 m daily nighttime radiance (~01:30 local time)
    #    - Cloud-masked using QF_Cloud_Mask bitmask (bits 6-7 == 0 -> confidently clear)
    #    - Outage proxy: >= 35% drop from 30-day cloud-free median baseline
    # ------------------------------------------------------------------
    def mask_viirs_clouds(img):
        qf = img.select("QF_Cloud_Mask")
        cloud_bits = qf.rightShift(6).bitwiseAnd(3)  # 0 = confidently clear
        clear = cloud_bits.eq(0)
        return img.select("DNB_At_Sensor_Radiance_500m").updateMask(clear)

    viirs_col = ee.ImageCollection("NASA/VIIRS/002/VNP46A1").filterBounds(sri_lanka)
    baseline_ntl = viirs_col.filterDate(base_start, start_dt).map(mask_viirs_clouds).median()
    event_ntl = viirs_col.filterDate(start_dt, end_dt).map(mask_viirs_clouds).mosaic()

    # Only evaluate electrified urban/peri-urban pixels (baseline radiance > 3 nW/cm2/sr)
    electrified_mask = baseline_ntl.gt(3.0)
    radiance_drop_pct = (
        baseline_ntl.subtract(event_ntl)
        .divide(baseline_ntl)
        .multiply(100.0)
        .updateMask(electrified_mask)
        .rename("radiance_drop_pct")
    )
    outage_proxy_mask = radiance_drop_pct.gte(35.0).rename("outage_proxy")

    # ------------------------------------------------------------------
    # 2. SUDDEN FIRES — NASA FIRMS Active Thermal Anomalies (T21 Brightness Temp)
    # ------------------------------------------------------------------
    firms = (
        ee.ImageCollection("FIRMS")
        .filterBounds(sri_lanka)
        .filterDate(start_dt.advance(-2, "day"), end_dt)
        .select(["T21", "confidence"])
    )
    firms_max = firms.max().clip(sri_lanka)

    # ------------------------------------------------------------------
    # 3. BURN SCAR VERIFICATION — Sentinel-2 L2A NBR & dNBR
    #    NBR  = (B8 - B12) / (B8 + B12)
    #    dNBR = NBR_pre - NBR_post  (> 0.27 moderate-low burn, > 0.44 moderate-high)
    # ------------------------------------------------------------------
    def add_nbr(img):
        scl = img.select("SCL")
        clear = scl.neq(3).And(scl.neq(8)).And(scl.neq(9)).And(scl.neq(10))
        return img.updateMask(clear).normalizedDifference(["B8", "B12"]).rename("NBR")

    s2 = ee.ImageCollection("COPERNICUS/S2_SR_HARMONIZED").filterBounds(sri_lanka).filter(ee.Filter.lt("CLOUDY_PIXEL_PERCENTAGE", 30))
    nbr_pre = s2.filterDate(start_dt.advance(-30, "day"), start_dt.advance(-5, "day")).map(add_nbr).median()
    nbr_post = s2.filterDate(start_dt.advance(-5, "day"), end_dt).map(add_nbr).median()
    dnbr = nbr_pre.subtract(nbr_post).rename("dNBR")

    # Summary stats over Sri Lanka
    outage_stats = outage_proxy_mask.reduceRegion(
        reducer=ee.Reducer.sum(), geometry=sri_lanka, scale=500, maxPixels=1e8
    ).getInfo()
    firms_stats = firms_max.select("T21").reduceRegion(
        reducer=ee.Reducer.count(), geometry=sri_lanka, scale=1000, maxPixels=1e8
    ).getInfo()
    burn_stats = dnbr.gt(0.27).reduceRegion(
        reducer=ee.Reducer.sum(), geometry=sri_lanka, scale=100, maxPixels=1e8
    ).getInfo()

    return {
        "event_date": target_date,
        "viirs_outage_proxy_pixels_500m": outage_stats,
        "firms_thermal_anomaly_pixels_48h": firms_stats,
        "sentinel2_moderate_burn_pixels_100m": burn_stats,
        "scientific_notes": {
            "power_outage": "VIIRS VNP46A1 captures ~01:30 LT only and is cloud-sensitive; proxy indicator, not official CEB/LECO telemetry.",
            "sudden_fire": "FIRMS thermal anomalies include agricultural/industrial heat sources; verify with Sentinel-2 dNBR.",
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Extract Sri Lanka power outages & sudden fires from GEE.")
    parser.add_argument("--project", required=True, help="Google Earth Engine Cloud Project ID")
    parser.add_argument("--date", default=None, help="Target date YYYY-MM-DD (default: yesterday)")
    args = parser.parse_args()
    import json
    print(json.dumps(run_gee_power_and_fire_extraction(args.project, args.date), indent=2))
