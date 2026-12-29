"""Comprehensive integration tests for LankaWeather FastAPI backend & embedded storage."""
from __future__ import annotations

import uuid
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_health_and_embedded_storage():
    r = client.get("/api/v1/health")
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == "ok"
    assert data["storage"]["sqlite_exists"] is True
    assert data["storage"]["duckdb_exists"] is True
    assert data["storage"]["geopackage_exists"] is True
    assert data["storage"]["ml_models_exists"] is True


def test_weather_and_rainfall_endpoints():
    r = client.get("/api/v1/weather/current")
    assert r.status_code == 200
    assert r.json()["count"] == 25

    r_kandy = client.get("/api/v1/weather/current?district=Kandy")
    assert r_kandy.status_code == 200
    assert r_kandy.json()["items"][0]["district"] == "Kandy"

    r_fc = client.get("/api/v1/weather/forecast?district=Colombo&days=7")
    assert r_fc.status_code == 200
    assert r_fc.json()["days"] >= 5

    r_acc = client.get("/api/v1/rainfall/accumulation")
    assert r_acc.status_code == 200
    assert set(r_acc.json()["windows_supported"]) == {"1h", "3h", "6h", "12h", "24h", "48h", "72h", "7d", "14d", "30d"}
    assert r_acc.json()["count"] == 25


def test_environmental_endpoints():
    r_sm = client.get("/api/v1/soil-moisture/latest")
    assert r_sm.status_code == 200
    assert r_sm.json()["native_resolution_m"] == 9000

    r_s1 = client.get("/api/v1/satellite/sentinel1")
    assert r_s1.status_code == 200
    assert "MUST NOT be treated as a confirmed landslide" in r_s1.json()["important_scientific_note"]

    r_s2 = client.get("/api/v1/satellite/sentinel2")
    assert r_s2.status_code == 200
    assert "NDVI" in r_s2.json()["formulas"]
    assert "BSI" in r_s2.json()["formulas"]

    r_ter = client.get("/api/v1/terrain")
    assert r_ter.status_code == 200
    assert "DSM" in r_ter.json()["elevation_model_type"]


def test_landslide_and_flood_scientific_separation():
    r_susc = client.get("/api/v1/landslide/susceptibility")
    assert r_susc.status_code == 200
    assert r_susc.json()["is_official_warning"] is False
    assert r_susc.json()["model_validation"] is not None

    r_mon = client.get("/api/v1/landslide/monitoring")
    assert r_mon.status_code == 200
    assert r_mon.json()["is_official_warning"] is False
    assert r_mon.json()["count"] == 25

    r_pred = client.post(
        "/api/v1/landslide/predict",
        json={"Raw_Slope_Value": 32.0, "Raw_IMERG_48hr": 380.0, "Raw_IMERG_7day": 610.0, "Raw_SMAP_Moisture": 0.44},
    )
    assert r_pred.status_code == 200
    body = r_pred.json()
    assert 0.0 <= body["static_susceptibility"]["score"] <= 1.0
    assert 0.0 <= body["dynamic_risk_indicator"]["score"] <= 1.0
    assert body["is_official_warning"] is False

    r_inv = client.get("/api/v1/landslide/inventory?limit=50")
    assert r_inv.status_code == 200
    assert r_inv.json()["type"] == "FeatureCollection"
    assert len(r_inv.json()["features"]) == 50

    r_fl = client.get("/api/v1/flood/susceptibility")
    assert r_fl.status_code == 200
    assert r_fl.json()["is_flood_forecast"] is False


def test_geospatial_and_resolution_honest_analytics():
    r_geo = client.get("/api/v1/map/geojson/districts")
    assert r_geo.status_code == 200
    assert len(r_geo.json()["features"]) == 25

    r_search = client.get("/api/v1/location/search?q=Ratnapura")
    assert r_search.status_code == 200
    assert r_search.json()["count"] >= 1

    r_gn = client.get("/api/v1/analytics/gn-division?limit=25")
    assert r_gn.status_code == 200
    assert r_gn.json()["coarse_source_downscaled"] is True
    assert r_gn.json()["total_gn_national"] >= 14000
    assert r_gn.json()["count"] == 25
    first_gn = r_gn.json()["items"][0]
    assert "resolution_warning" in first_gn
    assert "ml_static_rf_prob" in first_gn
    assert "ml_dynamic_xgb_prob" in first_gn

    r_gn_mon = client.get("/api/v1/landslide/monitoring/gn?q=Aranayake&limit=10")
    assert r_gn_mon.status_code == 200
    assert r_gn_mon.json()["is_official_warning"] is False
    assert r_gn_mon.json()["total_gn_matching"] >= 1

    r_gn_geo = client.get("/api/v1/map/geojson/gn_divisions")
    assert r_gn_geo.status_code == 200
    assert r_gn_geo.json()["type"] == "FeatureCollection"
    assert r_gn_geo.json()["total_gn_national"] >= 14000
    assert r_gn_geo.json()["count"] >= 500


def test_auth_and_hashed_api_key_lifecycle():
    email = f"tester_{uuid.uuid4().hex[:8]}@lankaweather.lk"
    r_reg = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "StrongPassword123!", "full_name": "QA Tester", "organization": "LankaWeather"},
    )
    assert r_reg.status_code == 201
    token = r_reg.json()["access_token"]

    r_key = client.post(
        "/api/v1/auth/api-keys",
        headers={"Authorization": f"Bearer {token}"},
        json={"name": "CI Test Key"},
    )
    assert r_key.status_code == 201
    api_key = r_key.json()["api_key"]
    assert api_key.startswith("lw_live_")

    # Verify authenticated request with API key succeeds
    r_authed = client.get("/api/v1/weather/current?district=Colombo", headers={"X-API-Key": api_key})
    assert r_authed.status_code == 200

    # Verify invalid API key is rejected
    r_bad = client.get("/api/v1/weather/current?district=Colombo", headers={"X-API-Key": "lw_live_invalid"})
    assert r_bad.status_code == 401


def test_satellite_power_outages_and_fires():
    r_fires = client.get("/api/v1/hazards/fires")
    assert r_fires.status_code == 200
    assert "NBR_formula" in r_fires.json()["burn_scar_verification"]

    r_fires_geo = client.get("/api/v1/hazards/fires?geojson=true")
    assert r_fires_geo.status_code == 200
    assert r_fires_geo.json()["type"] == "FeatureCollection"

    r_power = client.get("/api/v1/hazards/power-outages")
    assert r_power.status_code == 200
    assert r_power.json()["native_resolution_m"] == 500
    assert r_power.json()["count"] == 25
    assert r_power.json()["items"][0]["outage_proxy_status"] in {
        "normal_illumination",
        "dimmed_watch",
        "possible_outage_drop",
        "cloud_obscured",
        "awaiting_viirs_granule",
    }


def test_live_hydrology_rivers_and_reservoirs():
    r_riv = client.get("/api/v1/hydrology/rivers")
    assert r_riv.status_code == 200
    assert r_riv.json()["count"] >= 20

    r_res = client.get("/api/v1/hydrology/reservoirs")
    assert r_res.status_code == 200
    assert r_res.json()["mahaweli_count"] >= 40
    assert r_res.json()["irrigation_count"] >= 50


def test_earthquakes_tsunami_and_air_quality():
    r_eq = client.get("/api/v1/earthquakes")
    assert r_eq.status_code == 200
    assert "sri_lanka_count_30d" in r_eq.json()

    r_tsu = client.get("/api/v1/tsunami")
    assert r_tsu.status_code == 200
    assert r_tsu.json()["is_official_warning"] is False

    r_aq = client.get("/api/v1/air-quality")
    assert r_aq.status_code == 200
    assert r_aq.json()["count"] == 25
    assert r_aq.json()["cea_portal_url"] == "https://aq.cea.lk/"

    r_cyc = client.get("/api/v1/cyclone")
    assert r_cyc.status_code == 200
    assert r_cyc.json()["is_official_warning"] is False
    assert "risk_level" in r_cyc.json()
