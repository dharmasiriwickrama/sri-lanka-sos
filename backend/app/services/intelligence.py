"""Environmental, Landslide (Static & Dynamic ML at District & GN levels), and Flood Susceptibility Intelligence Services."""
from __future__ import annotations

import json
import math
from functools import lru_cache
from typing import Any

import joblib
import numpy as np
import pandas as pd

from app.config import settings
from app.db_duckdb import query_dicts
from app.geodata import SAMPLE_GN_DIVISIONS, SRI_LANKA_DISTRICTS


@lru_cache(maxsize=1)
def load_ml_bundle() -> dict[str, Any] | None:
    bundle_path = settings.models_dir / "landslide_models.joblib"
    if not bundle_path.exists():
        return None
    return joblib.load(bundle_path)


def load_ml_metrics() -> dict[str, Any] | None:
    metrics_path = settings.models_dir / "model_metrics.json"
    if not metrics_path.exists():
        return None
    return json.loads(metrics_path.read_text(encoding="utf-8"))


def classify_level(score: float) -> str:
    if score >= 0.75:
        return "Very High"
    if score >= 0.55:
        return "High"
    if score >= 0.30:
        return "Moderate"
    return "Low"


def _wind_exposure_factor(wind_dir_deg: float | None, aspect_deg: float | None) -> float:
    if wind_dir_deg is None or aspect_deg is None:
        return 0.0
    return round(float(math.cos(math.radians(float(wind_dir_deg) - float(aspect_deg)))), 4)


def _enrich_dynamic_dict(row: dict[str, float], medians: dict[str, float]) -> dict[str, float]:
    """Attach physically-grounded hydro-geomorphic & NBRO geological zonation interaction features."""
    out = dict(row)
    slope = max(0.0, float(out.get("Raw_Slope_Value", medians.get("Raw_Slope_Value", 10.0))))
    r48 = max(0.0, float(out.get("Raw_IMERG_48hr", medians.get("Raw_IMERG_48hr", 0.0))))
    r7d = max(0.0, float(out.get("Raw_IMERG_7day", medians.get("Raw_IMERG_7day", 0.0))))
    sm = max(0.05, float(out.get("Raw_SMAP_Moisture", medians.get("Raw_SMAP_Moisture", 0.25))))
    z_pt = max(0.05, min(1.0, float(out.get("nbro_zonation_score", medians.get("nbro_zonation_score", 0.10)))))
    z_max = max(0.05, min(1.0, float(out.get("nbro_zonation_max_300m", medians.get("nbro_zonation_max_300m", z_pt)))))
    out["nbro_zonation_score"] = round(z_pt, 3)
    out["nbro_zonation_max_300m"] = round(z_max, 3)
    out.setdefault("rain_intensity_ratio", round(r48 / (r7d + 1.0), 4))
    out.setdefault("slope_x_rain48", round(slope * math.log1p(r48), 4))
    out.setdefault("slope_x_moisture", round(slope * sm, 4))
    out.setdefault("antecedent_saturation_index", round(math.log1p(r7d) * sm, 4))
    out.setdefault("zonation_x_rain48", round(z_max * math.log1p(r48), 4))
    return out


def _coupled_dynamic_risk(
    static_ens: float | np.ndarray,
    dyn_ens: float | np.ndarray,
    slope_deg: float | np.ndarray,
    rain_48h: float | np.ndarray,
    rain_7d: float | np.ndarray,
    sm_root: float | np.ndarray,
) -> float | np.ndarray:
    """2-stage susceptibility-gated coupling (matched-highland static x multi-storm dynamic ML).

    Keeps flat coastal plains & dry days near 0% while letting the multi-storm NBRO-LRIP + FABDEM
    RF/XGBoost ensemble surgically target steep, high-zonation slopes during 100-250 mm/48h monsoons
    without saturating stable highland ridges.
    """
    s_arr = np.asarray(static_ens, dtype=float)
    d_arr = np.asarray(dyn_ens, dtype=float)
    slp = np.asarray(slope_deg, dtype=float)
    r48 = np.asarray(rain_48h, dtype=float)
    r7d = np.asarray(rain_7d, dtype=float)
    sm = np.asarray(sm_root, dtype=float)

    slope_gate = 1.0 / (1.0 + np.exp(-(slp - 4.5) / 1.8))
    rain_gate = np.clip(
        (r48 / 65.0) * (0.65 + 0.35 * np.clip(r7d / 180.0, 0.0, 1.0))
        + 0.12 * np.clip((r7d - 140.0) / 250.0, 0.0, 1.0),
        0.0,
        1.0,
    )
    hydro = 1.0 / (
        1.0 + np.exp(-((r48 - 150.0) / 36.0 + (r7d - 290.0) / 110.0 + (sm - 0.37) * 5.0))
    )
    coupled = np.clip(
        slope_gate
        * rain_gate
        * np.maximum(
            d_arr * np.power(np.clip(s_arr, 0.05, 1.0), 0.35),
            0.78 * np.power(np.clip(s_arr, 0.0, 1.0), 1.6) * hydro,
        ),
        0.0,
        1.0,
    )
    return float(coupled) if np.ndim(coupled) == 0 else coupled


def predict_landslide_point(payload: dict[str, float]) -> dict[str, Any]:
    """Run both static and dynamic RF & XGBoost models on a point feature vector."""
    bundle = load_ml_bundle()
    if bundle is None:
        raise RuntimeError("Landslide ML models are not trained yet.")

    medians: dict[str, float] = bundle["feature_medians"]
    static_feats: list[str] = bundle["static_features"]
    dynamic_feats: list[str] = bundle["dynamic_features"]
    enriched = _enrich_dynamic_dict(payload, medians)

    static_row = pd.DataFrame([{f: float(enriched.get(f, medians[f])) for f in static_feats}])
    dynamic_row = pd.DataFrame([{f: float(enriched.get(f, medians[f])) for f in dynamic_feats}])

    static_rf_p = float(bundle["static_rf"].predict_proba(static_row)[0, 1])
    static_xgb_p = float(bundle["static_xgb"].predict_proba(static_row)[0, 1])
    static_ens = 0.5 * (static_rf_p + static_xgb_p)

    dyn_rf_p = float(bundle["dynamic_rf"].predict_proba(dynamic_row)[0, 1])
    dyn_xgb_p = float(bundle["dynamic_xgb"].predict_proba(dynamic_row)[0, 1])
    dyn_raw = 0.5 * (dyn_rf_p + dyn_xgb_p)
    dyn_ens = float(
        _coupled_dynamic_risk(
            static_ens,
            dyn_raw,
            float(enriched.get("Raw_Slope_Value", medians["Raw_Slope_Value"])),
            float(enriched.get("Raw_IMERG_48hr", medians["Raw_IMERG_48hr"])),
            float(enriched.get("Raw_IMERG_7day", medians["Raw_IMERG_7day"])),
            float(enriched.get("Raw_SMAP_Moisture", medians["Raw_SMAP_Moisture"])),
        )
    )

    return {
        "static_susceptibility": {
            "score": round(static_ens, 4),
            "level": classify_level(static_ens),
            "random_forest_prob": round(static_rf_p, 4),
            "xgboost_prob": round(static_xgb_p, 4),
        },
        "dynamic_risk_indicator": {
            "score": round(dyn_ens, 4),
            "level": classify_level(dyn_ens),
            "random_forest_prob": round(dyn_rf_p, 4),
            "xgboost_prob": round(dyn_xgb_p, 4),
        },
        "classification_type": "modelled_risk_estimate",
        "is_official_warning": False,
        "disclaimer": (
            "Modelled susceptibility and dynamic risk estimates trained on 30m FABDEM v1.2, "
            "NBRO LRIP 1:10k/1:50k hazard zonation, and multi-storm 2021-2025 Sri Lanka monsoon/cyclone inventories. "
            "Not an official NBRO landslide warning. Always follow NBRO and DMC advisories."
        ),
    }


def _score_batch_ml(feature_rows: list[dict[str, float]]) -> list[dict[str, float]]:
    """Batch-score static & dynamic RF and XGBoost probabilities for high-speed GN/District inference."""
    bundle = load_ml_bundle()
    if bundle is None or not feature_rows:
        return []
    medians: dict[str, float] = bundle["feature_medians"]
    static_feats: list[str] = bundle["static_features"]
    dynamic_feats: list[str] = bundle["dynamic_features"]

    enriched_rows = [_enrich_dynamic_dict(r, medians) for r in feature_rows]
    X_static = pd.DataFrame([{f: float(r.get(f, medians[f])) for f in static_feats} for r in enriched_rows])
    X_dynamic = pd.DataFrame([{f: float(r.get(f, medians[f])) for f in dynamic_feats} for r in enriched_rows])

    s_rf = bundle["static_rf"].predict_proba(X_static)[:, 1]
    s_xgb = bundle["static_xgb"].predict_proba(X_static)[:, 1]
    d_rf = bundle["dynamic_rf"].predict_proba(X_dynamic)[:, 1]
    d_xgb = bundle["dynamic_xgb"].predict_proba(X_dynamic)[:, 1]

    out = []
    for i in range(len(feature_rows)):
        s_ens = 0.5 * (float(s_rf[i]) + float(s_xgb[i]))
        d_raw = 0.5 * (float(d_rf[i]) + float(d_xgb[i]))
        er = enriched_rows[i]
        d_ens = float(
            _coupled_dynamic_risk(
                s_ens,
                d_raw,
                float(er.get("Raw_Slope_Value", medians["Raw_Slope_Value"])),
                float(er.get("Raw_IMERG_48hr", medians["Raw_IMERG_48hr"])),
                float(er.get("Raw_IMERG_7day", medians["Raw_IMERG_7day"])),
                float(er.get("Raw_SMAP_Moisture", medians["Raw_SMAP_Moisture"])),
            )
        )
        out.append(
            {
                "ml_static_rf_prob": round(float(s_rf[i]), 4),
                "ml_static_xgb_prob": round(float(s_xgb[i]), 4),
                "ml_static_score": round(s_ens, 4),
                "ml_dynamic_rf_prob": round(float(d_rf[i]), 4),
                "ml_dynamic_xgb_prob": round(float(d_xgb[i]), 4),
                "ml_dynamic_score": round(d_ens, 4),
            }
        )
    return out


_GN_RISK_CACHE: dict[str, Any] = {"observed_at": None, "ground_updated_at": None, "items": []}


def _load_active_ground_rain_gauges() -> tuple[list[dict[str, Any]], str]:
    """Load QC-filtered active Sri Lanka ground rain gauges (NBRO + Met Dept ARG/3h + Irrigation/Navy)."""
    try:
        rows = query_dicts(
            """
            SELECT station_name, source, district, basin, lat, lon,
                   rain_15m_mm, rain_1h_mm, rain_3h_mm, rain_24h_mm, rain_72h_mm,
                   is_raining_now, updated_at
            FROM ground_rain_gauges_live
            WHERE is_active = TRUE AND lat IS NOT NULL AND lon IS NOT NULL
            """
        )
        upd = str(rows[0].get("updated_at") or "") if rows else ""
        return rows, upd
    except Exception:
        return [], ""


def _compute_all_gn_ml_risks_cached() -> list[dict[str, Any]]:
    """Vectorized RF + XGBoost scoring across ALL ~14,043 official Sri Lanka GN divisions (cached per weather + ground rain cycle)."""
    weather_rows = query_dicts("SELECT * FROM weather_current")
    obs_key = weather_rows[0]["observed_at"] if weather_rows else "none"
    ground_gauges, ground_upd = _load_active_ground_rain_gauges()
    if (
        _GN_RISK_CACHE["observed_at"] == obs_key
        and _GN_RISK_CACHE["ground_updated_at"] == ground_upd
        and _GN_RISK_CACHE["items"]
    ):
        return _GN_RISK_CACHE["items"]

    gn_parquet = settings.analytics_dir / "sri_lanka_gn_master.parquet"
    if gn_parquet.exists():
        df_gn = pd.read_parquet(gn_parquet)
    else:
        df_gn = pd.DataFrame(SAMPLE_GN_DIVISIONS)

    bundle = load_ml_bundle()
    if bundle is None or df_gn.empty:
        return []

    weather = {r["district"]: r for r in weather_rows}
    accums = {r["district"]: r for r in query_dicts("SELECT * FROM rainfall_accumulations")}
    soils = {r["district"]: r for r in query_dicts("SELECT * FROM soil_moisture")}
    fc_rows = query_dicts("SELECT district, date, rainfall_mm FROM weather_forecasts ORDER BY district, date ASC")
    fc_24h_map: dict[str, float] = {}
    for fr in fc_rows:
        dname = str(fr["district"])
        if dname not in fc_24h_map:
            fc_24h_map[dname] = float(fr.get("rainfall_mm") or 0.0)
    medians: dict[str, float] = bundle["feature_medians"]

    # Map live district weather/rainfall/soil moisture + 24h forecast rain onto all 14,043 GN rows using 4-nearest IDW
    # (eliminates sharp artificial jumps across district borders) + windward orographic rainfall enhancement!
    df_gn = df_gn.copy()
    dist_pts = []
    dist_r24, dist_r48, dist_r7d, dist_fc24, dist_sm, dist_wdir = [], [], [], [], [], []
    for d in SRI_LANKA_DISTRICTS:
        dn = d["name"]
        ac = accums.get(dn, {})
        so = soils.get(dn, {})
        we = weather.get(dn, {})
        if ac.get("rain_48h_mm") is not None:
            dist_pts.append([float(d["lat"]), float(d["lon"])])
            dist_r24.append(float(ac.get("rain_24h_mm") or 0.0))
            dist_r48.append(float(ac.get("rain_48h_mm") or 0.0))
            dist_r7d.append(float(ac.get("rain_7d_mm") or 0.0))
            dist_fc24.append(float(fc_24h_map.get(dn, 0.0)))
            dist_sm.append(float(so.get("sm_rootzone_m3m3") or medians["Raw_SMAP_Moisture"]))
            dist_wdir.append(float(we.get("wind_direction_deg") or 180.0))

    n = len(df_gn)
    aspect = pd.to_numeric(df_gn.get("aspect_deg", 180.0), errors="coerce").fillna(180.0).to_numpy(dtype=float)

    if len(dist_pts) >= 4:
        from scipy.spatial import cKDTree

        tree = cKDTree(np.asarray(dist_pts, dtype=float))
        gn_xy = df_gn[["lat", "lon"]].to_numpy(dtype=float)
        dists, idxs = tree.query(gn_xy, k=4)
        w = 1.0 / (dists + 0.02) ** 1.5
        w = w / w.sum(axis=1, keepdims=True)

        r24_idw = (np.asarray(dist_r24)[idxs] * w).sum(axis=1)
        r48_idw = (np.asarray(dist_r48)[idxs] * w).sum(axis=1)
        r7d_idw = (np.asarray(dist_r7d)[idxs] * w).sum(axis=1)
        fc24_idw = (np.asarray(dist_fc24)[idxs] * w).sum(axis=1)
        sm_idw = (np.asarray(dist_sm)[idxs] * w).sum(axis=1)
        wdir = (np.asarray(dist_wdir)[idxs] * w).sum(axis=1)
        wind_exp = np.cos(np.radians(wdir - aspect))

        # Orographic rainfall enhancement on windward slopes > 300 m (up to +25% on steep highlands)
        elev_raw = pd.to_numeric(df_gn.get("elev_m", 80.0), errors="coerce").fillna(80.0).to_numpy(dtype=float)
        oro_factor = 1.0 + 0.25 * np.clip((elev_raw - 300.0) / 1200.0, 0.0, 1.0) * np.clip(wind_exp, 0.0, 1.0)
        df_gn["rain_24h_mm"] = np.round(r24_idw * oro_factor, 2)
        df_gn["rain_48h_mm"] = np.round(r48_idw * oro_factor, 2)
        df_gn["rain_7d_mm"] = np.round(r7d_idw * oro_factor, 2)
        df_gn["forecast_rain_24h_mm"] = np.round(fc24_idw * oro_factor, 2)
        df_gn["sm_rootzone_m3m3"] = np.round(sm_idw, 4)
        df_gn["wind_dir_deg"] = np.round(wdir, 1)
    else:
        df_gn["rain_24h_mm"] = df_gn["district"].map(lambda d: accums.get(d, {}).get("rain_24h_mm"))
        df_gn["rain_48h_mm"] = df_gn["district"].map(lambda d: accums.get(d, {}).get("rain_48h_mm"))
        df_gn["rain_7d_mm"] = df_gn["district"].map(lambda d: accums.get(d, {}).get("rain_7d_mm"))
        df_gn["forecast_rain_24h_mm"] = df_gn["district"].map(lambda d: fc_24h_map.get(d, 0.0))
        df_gn["sm_rootzone_m3m3"] = df_gn["district"].map(lambda d: soils.get(d, {}).get("sm_rootzone_m3m3"))
        df_gn["wind_dir_deg"] = df_gn["district"].map(lambda d: weather.get(d, {}).get("wind_direction_deg"))
        wdir = pd.to_numeric(df_gn["wind_dir_deg"], errors="coerce").fillna(180.0).to_numpy(dtype=float)
        wind_exp = np.cos(np.radians(wdir - aspect))

    df_gn["observed_at"] = df_gn["district"].map(lambda d: accums.get(d, {}).get("observed_at"))

    # Assimilate ~380-400 real Sri Lanka ground rain gauges (NBRO 251 + Met Dept 114 ARG + 24 Synoptic + Navy/Irrig)
    # directly at every GN coordinate via 4-nearest IDW (pure measured rainfall fed into our RF + XGBoost ML model)
    ground_r24_arr = np.full(n, np.nan, dtype=float)
    nearest_gauge_name = [""] * n
    nearest_gauge_km = np.full(n, np.nan, dtype=float)

    if ground_gauges:
        from scipy.spatial import cKDTree

        g_pts = np.asarray([[float(g["lat"]), float(g["lon"])] for g in ground_gauges], dtype=float)
        g_r24 = np.asarray([float(g["rain_24h_mm"]) if g.get("rain_24h_mm") is not None else np.nan for g in ground_gauges], dtype=float)
        g_names = [str(g.get("station_name") or "") for g in ground_gauges]
        valid_r24 = np.isfinite(g_r24)
        gn_xy_all = df_gn[["lat", "lon"]].to_numpy(dtype=float)

        if valid_r24.sum() >= 4:
            vp = g_pts[valid_r24]
            vr = g_r24[valid_r24]
            vn = [nm for nm, ok in zip(g_names, valid_r24) if ok]
            gtree = cKDTree(vp)
            gdists, gidxs = gtree.query(gn_xy_all, k=4)
            gw = 1.0 / (gdists + 0.015) ** 1.6
            gw = gw / gw.sum(axis=1, keepdims=True)
            g_idw_24 = (vr[gidxs] * gw).sum(axis=1)
            near_deg = gdists[:, 0]
            # Within ~24 km (0.22 deg) blend ground truth heavily (up to 85%); near <=15 km never undercut live gauge rain
            alpha = np.clip(1.0 - (near_deg / 0.22), 0.0, 0.85)
            has_near = near_deg <= 0.22
            ground_r24_arr = np.where(has_near, np.round(g_idw_24, 1), np.nan)
            nearest_gauge_km = np.round(near_deg * 111.0, 1)
            nearest_gauge_name = [vn[int(gidxs[i, 0])] if has_near[i] else "" for i in range(n)]

            r24_model = pd.to_numeric(df_gn["rain_24h_mm"], errors="coerce").fillna(0.0).to_numpy(dtype=float)
            r48_model = pd.to_numeric(df_gn["rain_48h_mm"], errors="coerce").fillna(0.0).to_numpy(dtype=float)
            r7d_model = pd.to_numeric(df_gn["rain_7d_mm"], errors="coerce").fillna(0.0).to_numpy(dtype=float)
            blended_24 = np.where(has_near, (1.0 - alpha) * r24_model + alpha * g_idw_24, r24_model)
            # Never dilute a localized hill-country storm recorded within 15 km of an active gauge
            blended_24 = np.where(near_deg <= 0.135, np.maximum(blended_24, g_idw_24), blended_24)
            excess_24 = np.maximum(0.0, blended_24 - r24_model)
            df_gn["rain_24h_mm"] = np.round(blended_24, 2)
            df_gn["rain_48h_mm"] = np.round(r48_model + excess_24, 2)
            df_gn["rain_7d_mm"] = np.round(r7d_model + excess_24, 2)

    def col_or_med(df_col: str, med_key: str) -> np.ndarray:
        if df_col in df_gn.columns:
            return pd.to_numeric(df_gn[df_col], errors="coerce").fillna(medians[med_key]).to_numpy(dtype=float)
        return np.full(n, medians[med_key], dtype=float)

    slope_arr = np.clip(col_or_med("slope_deg", "Raw_Slope_Value"), 0.0, 80.0)
    r48_arr = np.clip(pd.to_numeric(df_gn["rain_48h_mm"], errors="coerce").fillna(medians["Raw_IMERG_48hr"]).to_numpy(dtype=float), 0.0, 2000.0)
    r7d_arr = np.clip(pd.to_numeric(df_gn["rain_7d_mm"], errors="coerce").fillna(medians["Raw_IMERG_7day"]).to_numpy(dtype=float), 0.0, 4000.0)
    sm_arr = np.clip(pd.to_numeric(df_gn["sm_rootzone_m3m3"], errors="coerce").fillna(medians["Raw_SMAP_Moisture"]).to_numpy(dtype=float), 0.05, 0.70)
    z_pt_arr = np.clip(
        pd.to_numeric(df_gn["nbro_zonation_score"], errors="coerce").fillna(medians.get("nbro_zonation_score", 0.10)).to_numpy(dtype=float)
        if "nbro_zonation_score" in df_gn.columns
        else np.full(n, medians.get("nbro_zonation_score", 0.10), dtype=float),
        0.05,
        1.0,
    )
    if "nbro_zonation_max_300m" in df_gn.columns:
        raw_zmax = pd.to_numeric(df_gn["nbro_zonation_max_300m"], errors="coerce").to_numpy(dtype=float)
        z_max_arr = np.clip(np.where(np.isfinite(raw_zmax), raw_zmax, z_pt_arr), 0.05, 1.0)
    else:
        z_max_arr = z_pt_arr

    feat_map = {
        "Raw_Slope_Value": slope_arr,
        "Raw_SRTM_Elevation": col_or_med("elev_m", "Raw_SRTM_Elevation"),
        "Raw_Aspect": aspect,
        "Raw_Plan_Curvature": col_or_med("plan_curvature", "Raw_Plan_Curvature"),
        "Raw_Profile_Curvature": col_or_med("profile_curvature", "Raw_Profile_Curvature"),
        "Raw_NDVI": col_or_med("ndvi", "Raw_NDVI"),
        "Raw_Sand": col_or_med("sand_pct", "Raw_Sand"),
        "Raw_Clay": col_or_med("clay_pct", "Raw_Clay"),
        "Raw_Silt": col_or_med("silt_pct", "Raw_Silt"),
        "Raw_BD": col_or_med("bulk_density", "Raw_BD"),
        "Raw_Soil_Depth": col_or_med("soil_depth_cm", "Raw_Soil_Depth"),
        "Raw_Road_Distance": col_or_med("road_distance", "Raw_Road_Distance"),
        "nbro_zonation_score": np.round(z_pt_arr, 3),
        "nbro_zonation_max_300m": np.round(z_max_arr, 3),
        "Raw_IMERG_48hr": r48_arr,
        "Raw_IMERG_7day": r7d_arr,
        "Raw_SMAP_Moisture": sm_arr,
        "Calculated_E_Wind_Factor": wind_exp,
        "rain_intensity_ratio": np.round(r48_arr / (r7d_arr + 1.0), 4),
        "slope_x_rain48": np.round(slope_arr * np.log1p(r48_arr), 4),
        "slope_x_moisture": np.round(slope_arr * sm_arr, 4),
        "antecedent_saturation_index": np.round(np.log1p(r7d_arr) * sm_arr, 4),
        "zonation_x_rain48": np.round(z_max_arr * np.log1p(r48_arr), 4),
    }

    X_static = pd.DataFrame({f: feat_map[f] for f in bundle["static_features"]})
    X_dynamic = pd.DataFrame({f: feat_map[f] for f in bundle["dynamic_features"]})

    s_rf = bundle["static_rf"].predict_proba(X_static)[:, 1]
    s_xgb = bundle["static_xgb"].predict_proba(X_static)[:, 1]
    s_ens = 0.5 * (s_rf + s_xgb)

    d_rf = bundle["dynamic_rf"].predict_proba(X_dynamic)[:, 1]
    d_xgb = bundle["dynamic_xgb"].predict_proba(X_dynamic)[:, 1]
    d_raw = 0.5 * (d_rf + d_xgb)
    d_ens = np.asarray(_coupled_dynamic_risk(s_ens, d_raw, slope_arr, r48_arr, r7d_arr, sm_arr), dtype=float)

    # 24h Forecast Dynamic Landslide Risk + API (alerts strictly driven by our RF + XGBoost ML Ensemble)
    r24_arr = np.clip(pd.to_numeric(df_gn["rain_24h_mm"], errors="coerce").fillna(0.0).to_numpy(dtype=float), 0.0, 1500.0)
    fc24_arr = np.clip(pd.to_numeric(df_gn["forecast_rain_24h_mm"], errors="coerce").fillna(0.0).to_numpy(dtype=float), 0.0, 1500.0)
    r48_fc = np.clip(r24_arr + fc24_arr, 0.0, 2000.0)
    r7d_fc = np.clip(r7d_arr + fc24_arr, 0.0, 4000.0)
    d_ens_24h = np.asarray(_coupled_dynamic_risk(s_ens, d_raw, slope_arr, r48_fc, r7d_fc, np.clip(sm_arr + fc24_arr * 0.0008, 0.05, 0.65)), dtype=float)
    api_arr = np.round(r24_arr + 0.65 * np.maximum(0.0, r48_arr - r24_arr) + 0.25 * np.maximum(0.0, r7d_arr - r48_arr), 1)
    peak_24h_arr = np.maximum(r24_arr, fc24_arr)

    def _ml_rain_tier(ml_score: float, slp: float) -> str:
        if slp < 8.0:
            return "Flat Terrain (Low Slide Potential)"
        lvl = classify_level(ml_score)
        return f"ML Model {lvl} Risk ({ml_score * 100:.1f}%)"

    has_live = df_gn["rain_48h_mm"].notna() & df_gn["rain_7d_mm"].notna()

    df_gn["ml_static_rf_prob"] = np.round(s_rf, 4)
    df_gn["ml_static_xgb_prob"] = np.round(s_xgb, 4)
    df_gn["static_susceptibility_score"] = np.round(s_ens, 4)
    df_gn["static_susceptibility_level"] = [classify_level(float(v)) for v in s_ens]

    df_gn["ml_dynamic_rf_prob"] = np.where(has_live, np.round(d_rf, 4), np.nan)
    df_gn["ml_dynamic_xgb_prob"] = np.where(has_live, np.round(d_xgb, 4), np.nan)
    df_gn["dynamic_risk_score"] = np.where(has_live, np.round(d_ens, 4), np.nan)
    df_gn["dynamic_risk_level"] = [
        classify_level(float(v)) if hl else None for v, hl in zip(d_ens, has_live)
    ]
    df_gn["dynamic_risk_24h_forecast"] = np.where(has_live, np.round(d_ens_24h, 4), np.nan)
    df_gn["dynamic_risk_24h_level"] = [
        classify_level(float(v)) if hl else None for v, hl in zip(d_ens_24h, has_live)
    ]
    df_gn["api_index_mm"] = api_arr
    df_gn["ground_rain_24h_mm"] = ground_r24_arr
    df_gn["nearest_gauge_name"] = nearest_gauge_name
    df_gn["nearest_gauge_km"] = nearest_gauge_km
    df_gn["nbro_threshold_tier"] = [_ml_rain_tier(float(sc_v), float(s)) for sc_v, s in zip(d_ens, slope_arr)]

    df_gn = df_gn.sort_values(
        by=["dynamic_risk_score", "static_susceptibility_score"], ascending=[False, False], na_position="last"
    )

    items: list[dict[str, Any]] = []
    for row in df_gn.itertuples(index=False):
        dyn_val = None if pd.isna(row.dynamic_risk_score) else float(row.dynamic_risk_score)
        items.append(
            {
                "gn_code": row.gn_code,
                "name": row.name,
                "ds_division": row.ds_division,
                "district": row.district,
                "province": row.province,
                "lat": float(row.lat),
                "lon": float(row.lon),
                "area_km2": None if pd.isna(row.area_km2) else float(row.area_km2),
                "elevation_m": float(row.elev_m),
                "slope_deg": float(row.slope_deg),
                "ndvi": float(row.ndvi),
                "rain_24h_mm": None if pd.isna(row.rain_24h_mm) else float(row.rain_24h_mm),
                "rain_48h_mm": None if pd.isna(row.rain_48h_mm) else float(row.rain_48h_mm),
                "rain_7d_mm": None if pd.isna(row.rain_7d_mm) else float(row.rain_7d_mm),
                "forecast_rain_24h_mm": None if pd.isna(row.forecast_rain_24h_mm) else float(row.forecast_rain_24h_mm),
                "ground_rain_24h_mm": None if pd.isna(row.ground_rain_24h_mm) else float(row.ground_rain_24h_mm),
                "nearest_gauge_name": row.nearest_gauge_name or None,
                "nearest_gauge_km": None if pd.isna(row.nearest_gauge_km) else float(row.nearest_gauge_km),
                "api_index_mm": None if pd.isna(row.api_index_mm) else float(row.api_index_mm),
                "nbro_zonation_score": None if not hasattr(row, "nbro_zonation_score") or pd.isna(row.nbro_zonation_score) else float(row.nbro_zonation_score),
                "nbro_zonation_class": str(getattr(row, "nbro_zonation_class", "Unmapped / Lowland")),
                "nbro_zonation_scale": str(getattr(row, "nbro_zonation_scale", "unmapped")),
                "nbro_spi_nearby_1km": int(getattr(row, "nbro_spi_nearby_1km", 0) or 0),
                "nbro_threshold_tier": row.nbro_threshold_tier,
                "sm_rootzone_m3m3": None if pd.isna(row.sm_rootzone_m3m3) else float(row.sm_rootzone_m3m3),
                "ml_static_rf_prob": float(row.ml_static_rf_prob),
                "ml_static_xgb_prob": float(row.ml_static_xgb_prob),
                "static_susceptibility_score": float(row.static_susceptibility_score),
                "static_susceptibility_level": row.static_susceptibility_level,
                "ml_dynamic_rf_prob": None if pd.isna(row.ml_dynamic_rf_prob) else float(row.ml_dynamic_rf_prob),
                "ml_dynamic_xgb_prob": None if pd.isna(row.ml_dynamic_xgb_prob) else float(row.ml_dynamic_xgb_prob),
                "dynamic_risk_score": dyn_val,
                "dynamic_risk_level": row.dynamic_risk_level,
                "dynamic_risk_24h_forecast": None if pd.isna(row.dynamic_risk_24h_forecast) else float(row.dynamic_risk_24h_forecast),
                "dynamic_risk_24h_level": row.dynamic_risk_24h_level,
                "observed_at": row.observed_at,
                "source_resolution_m": 5000 if not pd.isna(row.ground_rain_24h_mm) else 11000,
                "coarse_source_downscaled": pd.isna(row.ground_rain_24h_mm),
                "is_official_warning": False,
                "resolution_warning": (
                    f"GN '{row.name}' fuses live NBRO/Met Dept ground rain gauges with local terrain & ~9 km NWP rainfall. "
                    "Modelled RF+XGBoost risk estimate; always follow official NBRO & DMC advisories."
                ),
            }
        )

    _GN_RISK_CACHE["observed_at"] = obs_key
    _GN_RISK_CACHE["ground_updated_at"] = ground_upd
    _GN_RISK_CACHE["items"] = items
    return items


def get_gn_division_ml_risks(
    district: str | None = None,
    ds_division: str | None = None,
    query: str | None = None,
    limit: int | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """Filter cached national 14,043-GN ML risk scores and return (filtered_items, total_matching)."""
    items = _compute_all_gn_ml_risks_cached()
    if district:
        t = district.strip().lower()
        items = [g for g in items if g["district"].lower() == t]
    if ds_division:
        t = ds_division.strip().lower()
        items = [g for g in items if g["ds_division"].lower() == t]
    if query:
        t = query.strip().lower()
        items = [g for g in items if t in g["name"].lower() or t in g["ds_division"].lower() or t in g["gn_code"].lower()]
    total = len(items)
    if limit is not None:
        items = items[:limit]
    return items, total


def get_district_landslide_monitoring() -> list[dict[str, Any]]:
    """Compute district-level static susceptibility & dynamic landslide risk fused with live NBRO/Met Dept ground gauges."""
    weather = {r["district"]: r for r in query_dicts("SELECT * FROM weather_current")}
    accums = {r["district"]: r for r in query_dicts("SELECT * FROM rainfall_accumulations")}
    soils = {r["district"]: r for r in query_dicts("SELECT * FROM soil_moisture")}
    ground_gauges, _ = _load_active_ground_rain_gauges()
    g_by_dist: dict[str, list[dict[str, Any]]] = {}
    for gg in ground_gauges:
        g_by_dist.setdefault(str(gg.get("district") or ""), []).append(gg)
    ditwah_counts = {
        r["district"]: r
        for r in query_dicts(
            """
            SELECT district,
                   COUNT(*) AS total_samples,
                   SUM(CASE WHEN y = 1 THEN 1 ELSE 0 END) AS historical_landslides,
                   ROUND(AVG(Raw_Slope_Value), 2) AS avg_slope_deg,
                   ROUND(AVG(Raw_NDVI), 3) AS avg_ndvi,
                   ROUND(AVG(Raw_SRTM_Elevation), 1) AS avg_elev_m
            FROM ditwah_landslides_clean
            GROUP BY district
            """
        )
    }

    # District-level NBRO 1:10k/1:50k zonation p90 from 14,043 GN master so hill districts get true geological priors
    dist_nbro_z: dict[str, tuple[float, float]] = {}
    try:
        z_rows = query_dicts(
            """
            SELECT district,
                   QUANTILE_CONT(nbro_zonation_score, 0.90) AS z_p90,
                   QUANTILE_CONT(nbro_zonation_max_300m, 0.90) AS zmax_p90
            FROM sri_lanka_gn_master
            GROUP BY district
            """
        )
        for zr in z_rows:
            if zr.get("district") and zr.get("z_p90") is not None:
                dist_nbro_z[str(zr["district"])] = (float(zr["z_p90"]), float(zr.get("zmax_p90") or zr["z_p90"]))
    except Exception:
        pass

    bundle = load_ml_bundle()
    medians = bundle["feature_medians"] if bundle else {}

    feature_rows: list[dict[str, float]] = []
    meta_rows: list[dict[str, Any]] = []
    for d in SRI_LANKA_DISTRICTS:
        name = d["name"]
        w = weather.get(name, {})
        acc = accums.get(name, {})
        sm = soils.get(name, {})
        dw = ditwah_counts.get(name, {})

        r24_model = acc.get("rain_24h_mm")
        r48 = acc.get("rain_48h_mm")
        r7d = acc.get("rain_7d_mm")
        sm_root = sm.get("sm_rootzone_m3m3")
        has_live = r48 is not None and r7d is not None

        dg = g_by_dist.get(name, [])
        dg_r24 = [float(x["rain_24h_mm"]) for x in dg if x.get("rain_24h_mm") is not None]
        g_p90 = round(float(np.percentile(dg_r24, 90)), 1) if dg_r24 else None
        g_max = round(float(max(dg_r24)), 1) if dg_r24 else None

        eff_r24 = max(float(r24_model or 0.0), float(g_p90 or 0.0)) if (r24_model is not None or g_p90 is not None) else None
        excess_24 = max(0.0, float(g_p90 or 0.0) - float(r24_model or 0.0))
        eff_r48 = (float(r48) + excess_24) if r48 is not None else eff_r24
        eff_r7d = (float(r7d) + excess_24) if r7d is not None else eff_r24

        feat = dict(medians)
        feat["Raw_Slope_Value"] = float(dw.get("avg_slope_deg") or d["mean_slope_deg"])
        feat["Raw_SRTM_Elevation"] = float(dw.get("avg_elev_m") or d["mean_elev_m"])
        feat["Raw_NDVI"] = float(dw.get("avg_ndvi") or 0.72)
        if name in dist_nbro_z:
            feat["nbro_zonation_score"] = dist_nbro_z[name][0]
            feat["nbro_zonation_max_300m"] = dist_nbro_z[name][1]
        feat["Raw_IMERG_48hr"] = float(eff_r48) if eff_r48 is not None else float(medians.get("Raw_IMERG_48hr", 0.0))
        feat["Raw_IMERG_7day"] = float(eff_r7d) if eff_r7d is not None else float(medians.get("Raw_IMERG_7day", 0.0))
        feat["Raw_SMAP_Moisture"] = float(sm_root) if sm_root is not None else float(medians.get("Raw_SMAP_Moisture", 0.35))
        feat["Calculated_E_Wind_Factor"] = _wind_exposure_factor(w.get("wind_direction_deg"), 180.0)

        feature_rows.append(feat)
        meta_rows.append(
            {
                "d": d,
                "acc": acc,
                "sm": sm,
                "dw": dw,
                "has_live": has_live or (g_p90 is not None),
                "eff_r24": round(eff_r24, 1) if eff_r24 is not None else None,
                "eff_r48": round(eff_r48, 1) if eff_r48 is not None else None,
                "eff_r7d": round(eff_r7d, 1) if eff_r7d is not None else None,
                "g_count": len(dg),
                "g_p90": g_p90,
                "g_max": g_max,
            }
        )

    ml_scores = _score_batch_ml(feature_rows)
    rows: list[dict[str, Any]] = []

    for meta, sc in zip(meta_rows, ml_scores):
        d = meta["d"]
        acc = meta["acc"]
        sm = meta["sm"]
        dw = meta["dw"]
        has_live = meta["has_live"]

        static_susc = sc["ml_static_score"]
        dynamic_score = sc["ml_dynamic_score"] if has_live else None

        rows.append(
            {
                "district_code": d["code"],
                "district": d["name"],
                "province": d["province"],
                "lat": d["lat"],
                "lon": d["lon"],
                "ml_static_rf_prob": sc["ml_static_rf_prob"],
                "ml_static_xgb_prob": sc["ml_static_xgb_prob"],
                "static_susceptibility_score": static_susc,
                "static_susceptibility_level": classify_level(static_susc),
                "ml_dynamic_rf_prob": sc["ml_dynamic_rf_prob"] if has_live else None,
                "ml_dynamic_xgb_prob": sc["ml_dynamic_xgb_prob"] if has_live else None,
                "dynamic_risk_score": dynamic_score,
                "dynamic_risk_level": classify_level(dynamic_score) if dynamic_score is not None else None,
                "model_engine": "RandomForest + XGBoost Ensemble (Ground-Gauge Calibrated)",
                "rain_24h_mm": meta["eff_r24"],
                "rain_48h_mm": meta["eff_r48"],
                "rain_7d_mm": meta["eff_r7d"],
                "ground_rain_24h_p90_mm": meta["g_p90"],
                "ground_rain_24h_max_mm": meta["g_max"],
                "active_ground_gauges": meta["g_count"],
                "sm_rootzone_m3m3": sm.get("sm_rootzone_m3m3"),
                "historical_ditwah_landslides": int(dw.get("historical_landslides", 0) or 0),
                "mean_slope_deg": dw.get("avg_slope_deg") or d["mean_slope_deg"],
                "observed_at": acc.get("observed_at"),
                "data_status": "fresh" if has_live else "rainfall_unavailable",
                "is_official_warning": False,
            }
        )
    return rows


def get_district_flood_susceptibility() -> list[dict[str, Any]]:
    """Compute terrain-based flood susceptibility & rainfall accumulation context (explicitly NOT flood forecasting)."""
    accums = {r["district"]: r for r in query_dicts("SELECT * FROM rainfall_accumulations")}
    rows: list[dict[str, Any]] = []
    for d in SRI_LANKA_DISTRICTS:
        acc = accums.get(d["name"], {})
        r24 = acc.get("rain_24h_mm")
        r72 = acc.get("rain_72h_mm")
        terrain_susc = float(d["terrain_flood_susc"])

        if r24 is not None and r72 is not None:
            rain_context = min(1.0, (float(r24) / 100.0) * 0.6 + (float(r72) / 200.0) * 0.4)
            combined_indicator = round(min(1.0, terrain_susc * 0.65 + rain_context * 0.35), 3)
            elevated_context = classify_level(combined_indicator)
        else:
            combined_indicator = None
            elevated_context = None

        rows.append(
            {
                "district_code": d["code"],
                "district": d["name"],
                "province": d["province"],
                "lat": d["lat"],
                "lon": d["lon"],
                "major_basin": d["flood_basin"],
                "mean_elevation_m": d["mean_elev_m"],
                "mean_slope_deg": d["mean_slope_deg"],
                "terrain_flood_susceptibility": round(terrain_susc, 3),
                "terrain_susceptibility_level": classify_level(terrain_susc),
                "rainfall_context_indicator": combined_indicator,
                "rainfall_context_level": elevated_context,
                "rain_24h_mm": r24,
                "rain_72h_mm": r72,
                "rain_7d_mm": acc.get("rain_7d_mm"),
                "observed_at": acc.get("observed_at"),
                "is_flood_forecast": False,
            }
        )
    return rows
