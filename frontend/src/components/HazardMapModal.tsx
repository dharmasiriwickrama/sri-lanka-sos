"use client";

import React, { useEffect, useRef, useState } from "react";
import maplibregl from "maplibre-gl";
import { Crosshair, X } from "lucide-react";
import { apiGet } from "@/lib/api";
import { formatSriLankaDateTime } from "@/lib/time";
import UserLocationRiskBadge from "@/components/UserLocationRiskBadge";
import {
  buildUserLocationPopupHtml,
  createUserMarkerElement,
  fetchUserLocationRisk,
  loadCachedUserLocation,
  requestUserGpsLocation,
  type UserGpsCoords,
  type UserLocationRiskProfile,
} from "@/lib/userLocation";

export type HazardMapKey =
  | "landslides"
  | "rivers"
  | "cyclone"
  | "fires"
  | "power"
  | "air_quality"
  | "earthquakes"
  | "tsunami"
  | "lightning"
  | "reservoir_spillway"
  | "urban_flash_flood"
  | "coastal_waves"
  | "coastal_erosion"
  | "dengue"
  | "space_weather"
  | "aviation";

interface HazardMapModalProps {
  hazard: HazardMapKey | null;
  onClose: () => void;
  data: {
    gnStats: any;
    liveRivers: any;
    cyclone: any;
    weather: any;
    fires: any;
    powerOutages: any;
    airQuality: any;
    earthquakes: any;
    tsunami: any;
    extendedHazards?: any;
  };
}

interface SelectedFeatureInfo {
  title: string;
  subtitle: string;
  severity?: string;
  trend?: string;
  detectedAtSlst?: string;
  dualSatelliteConfirmed?: boolean;
  confidenceTier?: string;
  gnDivisions?: { gn: string; ds: string; district: string }[];
  gnCount?: number;
  waterLevel?: number | null;
  alertLevel?: number | null;
  minorLevel?: number | null;
  majorLevel?: number | null;
  glofasSeries?: { date: string; q: number }[];
  metrics: { label: string; value: string }[];
}

const HAZARD_META: Record<
  HazardMapKey,
  {
    title: string;
    subtitle: string;
    center: [number, number];
    zoom: number;
    defaultBasemap: "osm" | "viirs_night" | "satellite";
  }
> = {
  landslides: {
    title: "Landslide Risk Map — Sri Lanka GN Divisions",
    subtitle: "Top high-risk Grama Niladhari divisions colored by combined ML Ensemble Risk (%)",
    center: [80.72, 7.65],
    zoom: 7.4,
    defaultBasemap: "osm",
  },
  rivers: {
    title: "Live Flood Risk Map — Sri Lanka River Corridors & Gauges",
    subtitle: "Google Flood Hub-style 2-tier DEM/HAND inundation zones + live Irrigation Dept gauges + 7-day GloFAS discharge",
    center: [80.65, 7.65],
    zoom: 7.4,
    defaultBasemap: "osm",
  },
  cyclone: {
    title: "Cyclone & Severe Wind Risk — Bay of Bengal & Sri Lanka",
    subtitle: "Live 25-district surface pressure (hPa), wind speed (km/h) & active GDACS tropical cyclones",
    center: [81.5, 8.2],
    zoom: 5.5,
    defaultBasemap: "osm",
  },
  fires: {
    title: "Active Fires / Thermal Anomalies (24h) — Sri Lanka",
    subtitle: "Live 4-satellite NASA LANCE FIRMS (VIIRS 375m & MODIS 1km) thermal detections",
    center: [80.72, 7.85],
    zoom: 7.0,
    defaultBasemap: "satellite",
  },
  power: {
    title: "Power Blackout Areas — Dual-Sat NASA VIIRS (610m)",
    subtitle: "Satellite blackout & dimmed areas only (NOAA-20 + NOAA-21 BRDF, 4-wk stability & 01:30 AM clear-sky QC)",
    center: [80.72, 7.85],
    zoom: 7.1,
    defaultBasemap: "viirs_night",
  },
  air_quality: {
    title: "Air Quality (US AQI & PM2.5) — Sri Lanka 25 Districts",
    subtitle: "Live hourly Copernicus CAMS AQI linked with official CEA (aq.cea.lk) monitoring stations",
    center: [80.72, 7.85],
    zoom: 7.0,
    defaultBasemap: "osm",
  },
  earthquakes: {
    title: "Earthquakes — Sri Lanka & Indian Ocean Basin",
    subtitle: "Live EMSC / USGS seismic epicenters sized by Magnitude (M)",
    center: [84.0, 6.0],
    zoom: 4.1,
    defaultBasemap: "osm",
  },
  tsunami: {
    title: "Tsunami Threat Screening — Indian Ocean Subduction Zones",
    subtitle: "Sumatra-Andaman, Java & Makran trenches with estimated wave ETA to Sri Lanka",
    center: [86.0, 5.5],
    zoom: 3.8,
    defaultBasemap: "osm",
  },
  lightning: {
    title: "Lightning & Severe Thunderstorms — Sri Lanka 25 Districts",
    subtitle: "Live CAPE (J/kg), Lifted Index & active thunderstorm cells",
    center: [80.72, 7.85],
    zoom: 7.0,
    defaultBasemap: "osm",
  },
  reservoir_spillway: {
    title: "Reservoir Spillway & Dam Release Risk — Mahaweli & Irrigation Dept",
    subtitle: "Live reservoir storage (%), 72h projected fill & active spillway discharge (m³/s)",
    center: [80.72, 7.85],
    zoom: 7.1,
    defaultBasemap: "osm",
  },
  urban_flash_flood: {
    title: "Urban Flash Flood & Drainage Overflow — Urban GNs Only",
    subtitle: "Urban & town GN divisions only (villages excluded; built-up >=15% or >=1,500/km²) + live ground gauges",
    center: [80.72, 7.85],
    zoom: 7.0,
    defaultBasemap: "osm",
  },
  coastal_waves: {
    title: "Coastal High Waves, Rip Currents & Storm Surge — 12 Marine Sectors",
    subtitle: "Live Open-Meteo Marine (ECMWF WAM) wave height, swell period, rip risk & surge estimate",
    center: [80.72, 7.85],
    zoom: 6.8,
    defaultBasemap: "osm",
  },
  coastal_erosion: {
    title: "Coastal Erosion, Oil-Spill Corridor & Algal Bloom Watch",
    subtitle: "Wave energy flux (kW/m), sea-surface temperature (°C) & Indian Ocean shipping corridor watch",
    center: [80.72, 7.85],
    zoom: 6.8,
    defaultBasemap: "satellite",
  },
  dengue: {
    title: "Dengue / Vector-Borne Climate Suitability — Sri Lanka 25 Districts",
    subtitle: "Climatic Aedes aegypti suitability (14d rain × 25–32°C window × RH × urban density)",
    center: [80.72, 7.85],
    zoom: 7.0,
    defaultBasemap: "osm",
  },
  space_weather: {
    title: "Geomagnetic & Space Weather Resilience — Sri Lanka",
    subtitle: "Live NOAA SWPC Kp-index (G-Scale), solar wind IMF Bz & GOES X-ray radio blackout (R-Scale)",
    center: [80.72, 7.85],
    zoom: 6.8,
    defaultBasemap: "osm",
  },
  aviation: {
    title: "Colombo FIR (VCCF) — Sri Lanka Airspace & Aircraft Emergencies",
    subtitle: "Live ADS-B tracked aircraft, emergencies, missed signals, severe weather & radio disturbances",
    center: [80.72, 7.5],
    zoom: 5.8,
    defaultBasemap: "osm",
  },
};

function popupHtml(title: string, subtitle: string, rows: [string, string][]): string {
  const body = rows
    .map(
      ([k, v]) =>
        `<div style="display:flex;justify-content:space-between;gap:12px;margin-top:3px"><span style="color:#cbd5e1">${k}</span><span style="color:#ffffff;font-weight:600;font-family:monospace;text-align:right">${v}</span></div>`
    )
    .join("");
  return `<div style="font-family:system-ui,-apple-system,sans-serif;background:#0b1628;color:#f8fafc;font-size:12px;line-height:1.45;min-width:215px;padding:10px 12px;border-radius:8px">
    <div style="font-weight:800;font-size:13px;color:#7dd3fc;padding-right:20px">${title}</div>
    <div style="font-size:11px;color:#e2e8f0;margin-bottom:6px">${subtitle}</div>
    ${body}
  </div>`;
}

function buildGeoJsonForHazard(hazard: HazardMapKey, data: HazardMapModalProps["data"]): GeoJSON.FeatureCollection {
  const features: GeoJSON.Feature[] = [];

  if (hazard === "landslides") {
    for (const g of (data.gnStats?.items || []).slice(0, 250)) {
      if (g.lat == null || g.lon == null) continue;
      const score = Number(g.dynamic_risk_score ?? g.static_susceptibility_score ?? 0);
      const color = score >= 0.75 ? "#ef4444" : score >= 0.55 ? "#f97316" : score >= 0.3 ? "#eab308" : "#22c55e";
      const rows: [string, string][] = [
        ["ML Ensemble Risk", `${(score * 100).toFixed(1)}% (${g.dynamic_risk_level ?? g.static_susceptibility_level})`],
        ["Static Susc.", `${(Number(g.static_susceptibility_score ?? 0) * 100).toFixed(1)}%`],
        ...(g.nbro_zonation_class && g.nbro_zonation_class !== "Unmapped / Lowland"
          ? ([["NBRO Geology Zone", `${g.nbro_zonation_class} (${g.nbro_zonation_scale === "10k" ? "1:10k" : "1:50k"})`]] as [string, string][])
          : []),
        ["Slope / Elev", `${g.slope_deg ?? "—"}° / ${g.elevation_m ?? "—"} m`],
        ["48h / 7d Rain", `${g.rain_48h_mm ?? "—"} / ${g.rain_7d_mm ?? "—"} mm`],
      ];
      features.push({
        type: "Feature",
        geometry: { type: "Point", coordinates: [Number(g.lon), Number(g.lat)] },
        properties: {
          color,
          radius: score >= 0.55 ? 8 : 6,
          title: `${g.name} GN Division`,
          subtitle: `${g.ds_division ?? ""} DS • ${g.district} District`,
          metrics_json: JSON.stringify(rows.map(([label, value]) => ({ label, value }))),
          html: popupHtml(`${g.name} GN Division`, `${g.ds_division ?? ""} DS • ${g.district} District`, rows),
        },
      });
    }
  } else if (hazard === "rivers") {
    for (const rv of data.liveRivers?.items || []) {
      if (rv.lat == null || rv.lon == null) continue;
      const st = String(rv.current_stage || "Normal");
      const pct = Number(rv.pct_of_minor_flood ?? 0);
      const color =
        st === "Major Flood"
          ? "#dc2626"
          : st === "Minor Flood"
          ? "#f97316"
          : st === "Alert" || pct >= 70
          ? "#eab308"
          : "#38bdf8";
      const haloRadius = Math.max(14, Math.min(34, Math.round(pct * 0.32)));
      const rows: [string, string][] = [
        ["Water Level", `${rv.water_level_m ?? "—"} m`],
        ["Alert / Minor / Major", `${rv.alert_level_m ?? "—"} / ${rv.minor_flood_m ?? "—"} / ${rv.major_flood_m ?? "—"} m`],
        ["% of Minor Flood", rv.pct_of_minor_flood != null ? `${rv.pct_of_minor_flood}%` : "—"],
        ["Current Stage", st],
        ["24h Projection", `${rv.projected_stage_24h ?? "—"} (${rv.projected_level_24h_m ?? "—"} m)`],
        ["24h Forecast Rain", `${rv.forecast_rain_24h_mm ?? "—"} mm`],
      ];
      features.push({
        type: "Feature",
        geometry: { type: "Point", coordinates: [Number(rv.lon), Number(rv.lat)] },
        properties: {
          color,
          radius: st === "Normal" ? 7 : 10,
          halo_radius: haloRadius,
          title: `${rv.gauge} River Gauge`,
          subtitle: `${rv.basin ?? "—"} Basin • ${rv.district ?? "—"} District`,
          metrics_json: JSON.stringify(rows.map(([label, value]) => ({ label, value }))),
          html: popupHtml(`${rv.gauge} River Gauge`, `${rv.basin ?? "—"} Basin • ${rv.district ?? "—"} District`, rows),
        },
      });
    }
  } else if (hazard === "cyclone") {
    for (const c of data.cyclone?.active_cyclones || []) {
      if (c.lat == null || c.lon == null) continue;
      const rows: [string, string][] = [
        ["Alert Level", String(c.alert_level ?? "—")],
        ["Distance to SL", `${Math.round(c.distance_to_sl_km)} km`],
        ["Severity", String(c.severity_text ?? "—")],
      ];
      features.push({
        type: "Feature",
        geometry: { type: "Point", coordinates: [Number(c.lon), Number(c.lat)] },
        properties: {
          color: "#ef4444",
          radius: 13,
          title: c.name,
          subtitle: "Active GDACS Tropical Cyclone",
          metrics_json: JSON.stringify(rows.map(([label, value]) => ({ label, value }))),
          html: popupHtml(c.name, "Active GDACS Tropical Cyclone", rows),
        },
      });
    }
    for (const w of data.weather?.items || []) {
      if (w.lat == null || w.lon == null) continue;
      const wind = Number(w.wind_speed_kmh ?? 0);
      const color = wind >= 50 ? "#ef4444" : wind >= 35 ? "#f97316" : wind >= 20 ? "#eab308" : "#6366f1";
      const rows: [string, string][] = [
        ["Surface Pressure", `${w.pressure_hpa ?? "—"} hPa`],
        ["Wind Speed", `${w.wind_speed_kmh ?? "—"} km/h`],
        ["Temperature", `${w.temperature_c ?? "—"} °C`],
        ["Cloud Cover", `${w.cloud_cover_pct ?? "—"}%`],
      ];
      features.push({
        type: "Feature",
        geometry: { type: "Point", coordinates: [Number(w.lon), Number(w.lat)] },
        properties: {
          color,
          radius: 8,
          title: `${w.district} Atmosphere`,
          subtitle: `${w.province ?? ""} Province`,
          metrics_json: JSON.stringify(rows.map(([label, value]) => ({ label, value }))),
          html: popupHtml(`${w.district} Atmosphere`, `${w.province ?? ""} Province`, rows),
        },
      });
    }
  } else if (hazard === "fires") {
    for (const f of data.fires?.items || []) {
      if (f.lat == null || f.lon == null) continue;
      const rows: [string, string][] = [
        ["GN Division", String(f.gn_division ?? "—")],
        ["DS Division", String(f.ds_division ?? "—")],
        ["District", String(f.district ?? "—")],
        ["Coordinates", `${Number(f.lat).toFixed(5)}, ${Number(f.lon).toFixed(5)}`],
        ["Sensor", String(f.sensor ?? "—")],
        ["Fire Radiative Power", `${f.frp_mw ?? "—"} MW`],
        ["Intensity", String(f.intensity_class ?? "—")],
        ["Brightness", `${f.brightness_k ?? "—"} K`],
      ];
      features.push({
        type: "Feature",
        geometry: { type: "Point", coordinates: [Number(f.lon), Number(f.lat)] },
        properties: {
          color: "#f97316",
          radius: 9,
          title: `Active Fire — ${f.gn_division ?? f.district}`,
          subtitle: `${f.ds_division ?? "—"} DS • ${f.district} District`,
          metrics_json: JSON.stringify(rows.map(([label, value]) => ({ label, value }))),
          html: popupHtml(`Active Fire — ${f.gn_division ?? f.district}`, `${f.ds_division ?? "—"} DS • ${f.district}`, rows),
        },
      });
    }
  } else if (hazard === "power") {
    // Power Blackout map strictly renders satellite-extracted blackout & dimmed AREA polygons ONLY (zero dot indicators).
  } else if (hazard === "air_quality") {
    for (const a of data.airQuality?.items || []) {
      if (a.lat == null || a.lon == null) continue;
      const aqi = Number(a.us_aqi ?? 0);
      const color = aqi > 150 ? "#ef4444" : aqi > 100 ? "#f97316" : aqi > 50 ? "#eab308" : "#22c55e";
      const rows: [string, string][] = [
        ["US AQI", `${Math.round(aqi)} (${a.aqi_category ?? "—"})`],
        ["PM2.5", `${a.pm2_5_ugm3 ?? "—"} µg/m³`],
        ["PM10", `${a.pm10_ugm3 ?? "—"} µg/m³`],
        ["NO2 / O3", `${a.no2_ugm3 ?? "—"} / ${a.o3_ugm3 ?? "—"} µg/m³`],
      ];
      features.push({
        type: "Feature",
        geometry: { type: "Point", coordinates: [Number(a.lon), Number(a.lat)] },
        properties: {
          color,
          radius: 9,
          title: `${a.district} Air Quality`,
          subtitle: a.cea_station_linked ? `CEA Linked: ${a.cea_station_linked}` : "Copernicus CAMS Live",
          metrics_json: JSON.stringify(rows.map(([label, value]) => ({ label, value }))),
          html: popupHtml(`${a.district} Air Quality`, a.cea_station_linked ? `CEA Linked: ${a.cea_station_linked}` : "Copernicus CAMS Live", rows),
        },
      });
    }
  } else if (hazard === "earthquakes" || hazard === "tsunami") {
    const list = hazard === "tsunami" ? data.tsunami?.recent_ocean_events || [] : data.earthquakes?.items || [];
    for (const eq of list) {
      if (eq.lat == null || eq.lon == null) continue;
      const mag = Number(eq.magnitude ?? 3.0);
      const color =
        eq.tsunami_threat_level && eq.tsunami_threat_level !== "No Threat"
          ? "#ef4444"
          : mag >= 5.5
          ? "#f97316"
          : eq.in_sri_lanka
          ? "#a855f7"
          : "#06b6d4";
      const rows: [string, string][] = [
        ["Magnitude", `M ${mag}`],
        ["Depth", `${eq.depth_km ?? "—"} km`],
        ["Distance to SL", `${Math.round(eq.distance_to_sl_km)} km`],
        ["Est. Tsunami ETA", `~${eq.est_tsunami_eta_hours ?? "—"} hrs`],
        ["Threat Status", String(eq.tsunami_threat_level ?? "No Threat")],
      ];
      features.push({
        type: "Feature",
        geometry: { type: "Point", coordinates: [Number(eq.lon), Number(eq.lat)] },
        properties: {
          color,
          radius: Math.max(6, Math.min(16, mag * 2.2)),
          title: `M ${mag} Earthquake`,
          subtitle: String(eq.place ?? "Indian Ocean"),
          metrics_json: JSON.stringify(rows.map(([label, value]) => ({ label, value }))),
          html: popupHtml(`M ${mag} Earthquake`, String(eq.place ?? "Indian Ocean"), rows),
        },
      });
    }
  } else if (hazard === "lightning") {
    const ltList = data.extendedHazards?.lightning?.ds_items || data.extendedHazards?.lightning?.items || [];
    for (const it of ltList.slice(0, 350)) {
      const sc = Number(it.lightning_risk_score ?? 0);
      const color = it.sigmet_active ? "#dc2626" : sc >= 68 ? "#ef4444" : sc >= 40 ? "#f59e0b" : "#38bdf8";
      const labelTitle = it.ds_division ? `${it.ds_division} DS (${it.district})` : `${it.district} — Lightning`;
      const rows: [string, string][] = [
        ["DS / District", `${it.ds_division ?? "—"} • ${it.district}`],
        ["Peak Window (SLST)", String(it.peak_window_slst ?? "Clear (Next 24h)")],
        ["Next-3h / Today Risk", `${it.now_3h_risk_level ?? "Low"} (<3h) • ${it.risk_level} (${sc}/100 Today)`],
        ["Rain / Squall Gusts", `${it.convective_rain_peak_mm ?? 0} mm/h • ${Math.round(Number(it.wind_gusts_kmh ?? 0))} km/h`],
        ["Safety Advice", String(it.practical_advice ?? it.trigger_summary ?? "—")],
        ...(it.sigmet_active ? ([["Official VCCF SIGMET", String(it.sigmet_summary || "Active")]] as [string, string][]) : []),
        ["Technical (CAPE/CIN/LI)", `${it.cape_24h_peak_jkg ?? "—"} / ${it.cin_jkg ?? 0} J/kg • LI ${it.min_lifted_index ?? "—"}`],
        ["Last Detected", formatSriLankaDateTime(it.last_detected_at)],
      ];
      features.push({
        type: "Feature",
        geometry: { type: "Point", coordinates: [Number(it.lon), Number(it.lat)] },
        properties: {
          color,
          radius: it.sigmet_active ? 9.5 : sc >= 68 ? 8 : sc >= 40 ? 6.5 : 5.5,
          title: labelTitle,
          subtitle: `${it.province} Province`,
          metrics_json: JSON.stringify(rows.map(([label, value]) => ({ label, value }))),
          html: popupHtml(labelTitle, `${it.province} Province`, rows),
        },
      });
    }
  } else if (hazard === "reservoir_spillway") {
    for (const it of (data.extendedHazards?.reservoir_spillway?.items || []).slice(0, 80)) {
      const sc = Number(it.spill_risk_score ?? 0);
      const color = sc >= 85 ? "#ef4444" : sc >= 65 ? "#f97316" : sc >= 45 ? "#eab308" : "#22c55e";
      const rows: [string, string][] = [
        ["Spill Status", String(it.spill_status ?? "Normal")],
        ["District / River Basin", `${it.district} • ${it.receiving_river_basin ?? "—"}`],
        ["Storage / 72h Proj.", `${it.storage_pct ?? "—"}% → ${it.projected_72h_pct ?? "—"}%`],
        ["Active Spill", `${it.spill_m3s ?? 0} m³/s`],
        ["Downstream Gauge", `${it.downstream_gauge ?? "—"} (${it.downstream_gauge_stage ?? "—"})`],
        ["Downstream Flood Impact", String(it.downstream_flood_contribution ?? "None")],
        ["Last Detected", formatSriLankaDateTime(it.last_detected_at)],
      ];
      features.push({
        type: "Feature",
        geometry: { type: "Point", coordinates: [Number(it.lon), Number(it.lat)] },
        properties: {
          color,
          radius: sc >= 80 ? 11 : sc >= 65 ? 9 : 7,
          title: String(it.reservoir),
          subtitle: `${it.district} • ${it.receiving_river_basin ?? it.authority}`,
          metrics_json: JSON.stringify(rows.map(([label, value]) => ({ label, value }))),
          html: popupHtml(String(it.reservoir), `${it.district} • ${it.receiving_river_basin ?? ""}`, rows),
        },
      });
    }
  } else if (hazard === "urban_flash_flood") {
    const gnList = data.extendedHazards?.urban_flash_flood?.gn_items || [];
    for (const it of gnList.slice(0, 150)) {
      const sc = Number(it.drainage_risk_score ?? 0);
      const color = sc >= 65 ? "#ef4444" : sc >= 35 ? "#f59e0b" : "#38bdf8";
      const rows: [string, string][] = [
        ["GN / DS / District", `${it.gn_division} • ${it.ds_division} DS • ${it.district}`],
        ["Drainage Risk", `${it.risk_level} (${sc}/100)${it.confirmed_on_ground ? " — CONFIRMED FLOODING" : ""}`],
        ["Flood Mechanism", String(it.flash_flood_mechanism ?? "Short-Duration Runoff")],
        ["Peak Window (SLST)", String(it.peak_window_slst ?? "Next 24h")],
        ["Peak 1h / 3h / 72h Rain", `${it.rain_1h_peak_mm ?? 0} / ${it.rain_3h_peak_mm ?? 0} / ${it.rain_72h_mm ?? 0} mm`],
        ["Observed Ground Rain (24h / 1h)", `${it.ground_rain_24h_mm ?? 0} / ${it.ground_rain_1h_mm ?? 0} mm (NBRO + Met Dept)`],
        ["SCS Runoff / HAND", `${it.urban_runoff_3h_mm ?? 0} mm • HAND ${it.hand_m ?? "—"} m • Slope ${it.slope_deg ?? "—"}°`],
        [
          "Backwater / Tide / Valley",
          `${it.backwater_factor ?? 1.0}× • ${it.coastal_tide_factor ?? 1.0}× • ${it.valley_funnel_factor ?? 1.0}×${it.recurring_hotspot ? " (Hotspot)" : ""}`,
        ],
        ["Last Detected", formatSriLankaDateTime(it.last_detected_at)],
      ];
      features.push({
        type: "Feature",
        geometry: { type: "Point", coordinates: [Number(it.lon), Number(it.lat)] },
        properties: {
          color,
          radius: sc >= 65 ? 9 : sc >= 35 ? 7 : 6,
          title: `${it.gn_division} GN — Flash Flood`,
          subtitle: `${it.ds_division} DS • ${it.district}`,
          metrics_json: JSON.stringify(rows.map(([label, value]) => ({ label, value }))),
          html: popupHtml(`${it.gn_division} GN`, `${it.ds_division} DS • ${it.district}`, rows),
        },
      });
    }
  } else if (hazard === "coastal_waves") {
    for (const it of data.extendedHazards?.coastal_waves?.items || []) {
      const color = it.risk_level === "High" ? "#ef4444" : it.risk_level === "Moderate" ? "#f59e0b" : "#06b6d4";
      const rows: [string, string][] = [
        ["Wave Now / 24h Peak", `${it.wave_height_m ?? "—"} m / ${it.wave_24h_peak_m ?? "—"} m`],
        ["Nearshore Breaker Height", `${it.breaker_height_m ?? "—"} m`],
        ["Swell / Period", `${it.swell_height_m ?? "—"} m • ${it.wave_period_s ?? "—"} s`],
        ["Rip Current Risk", String(it.rip_current_risk ?? "Low")],
        ["Est. Storm Surge", `${it.storm_surge_est_cm ?? 0} cm`],
        ["Last Detected", formatSriLankaDateTime(it.last_detected_at)],
      ];
      features.push({
        type: "Feature",
        geometry: { type: "Point", coordinates: [Number(it.lon), Number(it.lat)] },
        properties: {
          color,
          radius: it.risk_level === "High" ? 11 : 8,
          title: String(it.sector),
          subtitle: `${it.coast} Coast • ${it.district}`,
          metrics_json: JSON.stringify(rows.map(([label, value]) => ({ label, value }))),
          html: popupHtml(String(it.sector), `${it.coast} Coast • ${it.district}`, rows),
        },
      });
    }
  } else if (hazard === "coastal_erosion") {
    for (const it of data.extendedHazards?.coastal_erosion?.items || []) {
      const color = it.erosion_risk_level === "High" ? "#ef4444" : it.erosion_risk_level === "Moderate" ? "#f59e0b" : "#10b981";
      const rows: [string, string][] = [
        ["Wave Energy / Steepness", `${it.wave_energy_kw_m ?? "—"} kW/m • H/L ${it.wave_steepness ?? "—"} (${it.erosion_risk_level})`],
        ["Sea Surface Temp", `${it.sea_surface_temp_c ?? "—"} °C`],
        ["Algal Bloom Risk", String(it.algal_bloom_risk ?? "Low")],
        ["Oil-Slick 24h Drift", `${it.oil_drift_km_24h ?? "—"} km/24h`],
        ["Shipping Exposure", String(it.shipping_lane_exposure ?? "—")],
        ["Oil-Spill Watch", String(it.oil_spill_watch_status ?? "—")],
        ["Last Detected", formatSriLankaDateTime(it.last_detected_at)],
      ];
      features.push({
        type: "Feature",
        geometry: { type: "Point", coordinates: [Number(it.lon), Number(it.lat)] },
        properties: {
          color,
          radius: 9,
          title: String(it.sector),
          subtitle: `${it.coast} Coast • ${it.district}`,
          metrics_json: JSON.stringify(rows.map(([label, value]) => ({ label, value }))),
          html: popupHtml(String(it.sector), `${it.coast} Coast • ${it.district}`, rows),
        },
      });
    }
  } else if (hazard === "dengue") {
    for (const it of (data.extendedHazards?.dengue?.items || []).slice(0, 350)) {
      const sc = Number(it.dengue_suitability_score ?? 0);
      const color = sc >= 75 ? "#ef4444" : sc >= 55 ? "#f59e0b" : "#22c55e";
      const labelTitle = it.ds_division ? `${it.ds_division} DS (${it.district})` : `${it.district} — Dengue Risk`;
      const rows: [string, string][] = [
        ["DS / District", `${it.ds_division ?? "—"} • ${it.district}`],
        ["Suitability Score", `${sc}/100 (${it.risk_level})`],
        ["14d Breeding Rain", `${it.breeding_rain_14d_mm ?? 0} mm`],
        ["Lapse-Adj Temp / RH", `${it.temperature_c ?? "—"} °C • ${it.humidity_pct ?? "—"}%`],
        ["Pop. Density", `${it.pop_density_km2 ?? "—"} /km² (Elev ${it.mean_elev_m ?? "—"}m)`],
        ["Last Detected", formatSriLankaDateTime(it.last_detected_at)],
      ];
      features.push({
        type: "Feature",
        geometry: { type: "Point", coordinates: [Number(it.lon), Number(it.lat)] },
        properties: {
          color,
          radius: sc >= 75 ? 8 : 6,
          title: labelTitle,
          subtitle: `${it.province} Province`,
          metrics_json: JSON.stringify(rows.map(([label, value]) => ({ label, value }))),
          html: popupHtml(labelTitle, `${it.province} Province`, rows),
        },
      });
    }
  } else if (hazard === "space_weather") {
    const sw = data.extendedHazards?.space_weather?.current;
    if (sw) {
      const color = sw.risk_level === "Extreme" || sw.risk_level === "High" ? "#ef4444" : sw.risk_level === "Moderate" ? "#f59e0b" : "#38bdf8";
      const rows: [string, string][] = [
        ["NOAA G-Scale / Kp", `${sw.g_scale} (Kp ${sw.kp_index})`],
        ["Radio Blackout", String(sw.r_scale)],
        ["X-Ray / IMF Bz", `${sw.xray_class} • Bz ${sw.imf_bz_nt ?? "—"} nT`],
        ["Sri Lanka Impact", String(sw.sri_lanka_impact)],
        ["Last Detected", formatSriLankaDateTime(sw.last_detected_at)],
      ];
      features.push({
        type: "Feature",
        geometry: { type: "Point", coordinates: [80.77, 7.87] },
        properties: {
          color,
          radius: 13,
          title: "Sri Lanka — Geomagnetic & Space Weather",
          subtitle: "NOAA SWPC Live Feed",
          metrics_json: JSON.stringify(rows.map(([label, value]) => ({ label, value }))),
          html: popupHtml("Sri Lanka — Space Weather", "NOAA SWPC Live Feed", rows),
        },
      });
    }
  } else if (hazard === "aviation") {
    const av = data.extendedHazards?.aviation;
    if (av) {
      const groups: { list: any[]; tag: string; color: string; radius: number }[] = [
        { list: av.emergencies_and_alerts?.aircraft || [], tag: "EMERGENCY / ALERT", color: "#ef4444", radius: 11 },
        { list: av.missed_signals?.aircraft || [], tag: "MISSED SIGNAL", color: "#f43f5e", radius: 10 },
        { list: av.radio_disturbances?.aircraft || [], tag: "RADIO DISTURBANCE", color: "#f97316", radius: 9.5 },
        { list: av.severe_weather_warning?.aircraft || [], tag: "SEVERE WEATHER", color: "#f59e0b", radius: 9.5 },
        { list: av.airborne?.aircraft || [], tag: "AIRBORNE", color: "#38bdf8", radius: 7 },
        { list: av.on_ground?.aircraft || [], tag: "ON GROUND", color: "#22c55e", radius: 6.5 },
      ];
      const seenIcao = new Set<string>();
      for (const grp of groups) {
        for (const ac of grp.list) {
          if (ac.lat == null || ac.lon == null) continue;
          const uid = String(ac.icao24 || ac.flight_number || `${ac.lat}_${ac.lon}`);
          if (seenIcao.has(uid)) continue;
          seenIcao.add(uid);
          const flt = String(ac.flight_number || ac.callsign || uid);
          const route = ac.origin || ac.destination ? `${ac.origin || "—"} → ${ac.destination || "—"}` : "—";
          const rows: [string, string][] = [
            ["Flight / ICAO24", `${flt} (${ac.icao24 || "—"})`],
            ["Status / Alert", String(ac.weather_hazard || ac.status || grp.tag)],
            ["Route / Aircraft", `${route} • ${ac.type || "—"}`],
            ["Altitude / Speed", `${ac.alt_ft != null ? Number(ac.alt_ft).toLocaleString() + " ft" : "—"} • ${ac.speed_kts ?? "—"} kts`],
            ["Heading / Squawk", `${ac.heading_deg ?? "—"}° • Squawk ${ac.squawk || "—"}`],
            ["Last Detected", formatSriLankaDateTime(av.last_detected_at)],
          ];
          features.push({
            type: "Feature",
            geometry: { type: "Point", coordinates: [Number(ac.lon), Number(ac.lat)] },
            properties: {
              color: grp.color,
              radius: grp.radius,
              title: `${flt} — ${grp.tag}`,
              subtitle: `${route} • Colombo FIR (VCCF)`,
              metrics_json: JSON.stringify(rows.map(([label, value]) => ({ label, value }))),
              html: popupHtml(`${flt} (${grp.tag})`, `${route} • ${ac.type || "Aircraft"}`, rows),
            },
          });
        }
      }
    }
  }

  return { type: "FeatureCollection", features };
}

function enrichFloodFootprints(fpGeo: any): GeoJSON.FeatureCollection {
  const features = (fpGeo?.features || []).map((feat: any) => {
    const p = feat.properties || {};
    const obsFmt = formatSriLankaDateTime(p.observed_at);
    const rows: [string, string][] = [
      ["Observed & Trend", `${obsFmt} • ${p.hydrograph_trend ?? "Steady"}`],
      ["Depth & Severity", `${p.est_depth_m != null ? p.est_depth_m + " m" : "0.0 m"} — ${p.severity_label ?? "Within Banks"}`],
      ["Flood Source", String(p.flood_source ?? "Riverine Corridor")],
      ["Water Level / Minor", `${p.water_level_m ?? "—"} m / ${p.minor_flood_m ?? "—"} m (${p.pct_of_minor_flood ?? "—"}%)`],
      ["24h Projection", `${p.projected_stage_24h ?? "Normal"} (${p.projected_level_24h_m ?? "—"} m)`],
      [
        "Upstream Spillway",
        Number(p.spillway_stage_rise_m || 0) > 0
          ? `+${p.spillway_stage_rise_m} m (${p.upstream_spilling_reservoirs || "Spilling Reservoir"})`
          : "None active",
      ],
      ["GloFAS 7d Flow", p.glofas_now_m3s != null ? `${p.glofas_now_m3s} → peak ${p.glofas_7d_peak_m3s ?? "—"} m³/s` : "—"],
      ["Basin & District", `${p.basin ?? "—"} • ${p.district ?? "—"} (${p.province ?? ""})`],
      ["DS Divisions", String(p.ds_divisions || "—")],
      ["Affected GNs / Area", `${p.affected_gn_count ?? 0} GNs • ${p.affected_area_km2 ?? "—"} km²`],
      ["Exposed Pop. (Est.)", p.exposed_population ? Number(p.exposed_population).toLocaleString() : "—"],
      ["Sample Lowland GNs", String(p.affected_gn_sample || "—")],
    ];
    return {
      ...feat,
      properties: {
        ...p,
        title: `${p.gauge ?? "River"} (${p.basin ?? ""})`,
        subtitle: `${p.district ?? ""} District • ${p.flood_source ?? ""}`,
        glofas_series_json: JSON.stringify(p.glofas_series || []),
        metrics_json: JSON.stringify(rows.map(([label, value]) => ({ label, value }))),
        html: popupHtml(`${p.gauge ?? "River"} (${p.basin ?? ""})`, `${p.google_severity ?? "NORMAL"} • ${p.hydrograph_trend ?? "Steady"}`, rows.slice(0, 6)),
      },
    };
  });
  return { type: "FeatureCollection", features };
}

function enrichPowerOutageAreas(rawGeo: any): GeoJSON.FeatureCollection {
  const sum = rawGeo?.summary || {};
  const feats = (rawGeo?.features || []).map((f: any) => {
    const p = f.properties || {};
    const st = String(p.status || "possible_outage_drop");
    const isOutage = st === "possible_outage_drop";
    const isDimmed = st === "dimmed_watch";
    const detectedSlst = String(
      p.detected_at_slst || sum.detected_at_slst || (p.viirs_image_date ? `${p.viirs_image_date} (~01:30 AM SLST)` : "—")
    );
    const gnDetails: { gn: string; ds: string; district: string }[] = Array.isArray(p.gn_divisions_detail)
      ? p.gn_divisions_detail
      : typeof p.affected_gns === "string" && p.affected_gns.trim()
      ? p.affected_gns
          .split(",")
          .map((nm: string) => nm.trim())
          .filter((nm: string) => nm && !nm.startsWith("(+"))
          .map((nm: string) => ({ gn: nm, ds: String(p.ds_division ?? "—"), district: String(p.district ?? "—") }))
      : p.gn_division
      ? [{ gn: String(p.gn_division), ds: String(p.ds_division ?? "—"), district: String(p.district ?? "—") }]
      : [];
    const gnCount = Number(p.gn_count || gnDetails.length || 0);
    const dualConfirmed = Boolean(p.dual_satellite_confirmed);
    const n20Drop = p.noaa20_drop_pct ?? p.mean_radiance_drop_pct;
    const n21Drop = p.noaa21_drop_pct;
    const rows: [string, string][] = [
      ["Extracted Area", `${Number(p.area_km2 ?? 0).toFixed(2)} km² (${p.pixel_count ?? 0} VIIRS px)`],
      ["DS / District", `${p.ds_division ?? "—"} DS • ${p.district ?? "—"}`],
      [
        "NOAA-20 / NOAA-21 Drop",
        n21Drop != null
          ? `-${n20Drop ?? "—"}% / -${n21Drop}% (Peak -${p.peak_radiance_drop_pct ?? "—"}%)`
          : `-${n20Drop ?? "—"}% (Peak -${p.peak_radiance_drop_pct ?? "—"}%)`,
      ],
      ["BRDF NTL (Now / Base)", `${p.latest_ntl_dn ?? "—"} / ${p.baseline_ntl_dn ?? "—"} DN`],
      ["01:30 AM Clear-Sky QC", `${p.clear_sky_confidence_pct ?? "—"}%`],
      ...(p.baseline_stability_pct != null
        ? ([["4-Wk Baseline Stability", `${p.baseline_stability_pct}% (Z=${p.z_score_drop ?? "—"})`]] as [string, string][])
        : []),
      ["Detection Confidence", `${p.outage_confidence_pct ?? "—"}% (${p.confidence_tier || (dualConfirmed ? "Dual-Sat" : "Single-Sat")})`],
      ["Likely Cause", String(p.likely_cause ?? "—")],
    ];
    const title = isOutage
      ? `Blackout Area — ${p.gn_division ?? p.district}`
      : isDimmed
      ? `Dimmed Grid Area — ${p.gn_division ?? p.district}`
      : `Cloud-Obscured Satellite View — ${p.district ?? "Sri Lanka"}`;
    const subtitle = `${p.ds_division ?? "—"} DS • ${p.district ?? "—"} • ${Number(p.area_km2 ?? 0).toFixed(2)} km²`;
    return {
      ...f,
      properties: {
        ...p,
        title,
        subtitle,
        detected_at_slst: detectedSlst,
        dual_satellite_confirmed: dualConfirmed,
        confidence_tier: String(p.confidence_tier || (dualConfirmed ? "Dual-Satellite Confirmed" : "Single-Satellite")),
        gn_count: gnCount,
        gn_divisions_detail_json: JSON.stringify(gnDetails),
        google_severity: isOutage ? "DANGER" : isDimmed ? "WARNING" : "NORMAL",
        metrics_json: JSON.stringify(rows.map(([label, value]) => ({ label, value }))),
      },
    };
  });
  return { type: "FeatureCollection", features: feats };
}

export default function HazardMapModal({ hazard, onClose, data }: HazardMapModalProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const mapRef = useRef<maplibregl.Map | null>(null);
  const userMarkerRef = useRef<maplibregl.Marker | null>(null);
  const dataRef = useRef(data);
  dataRef.current = data;
  const [basemap, setBasemap] = useState<"osm" | "viirs_night" | "satellite" | "optical_water">("osm");
  const [selected, setSelected] = useState<SelectedFeatureInfo | null>(null);
  const [powerAreaSummary, setPowerAreaSummary] = useState<any>(null);
  const [powerAreasLoaded, setPowerAreasLoaded] = useState<boolean>(false);
  const [powerAreasCount, setPowerAreasCount] = useState<number>(0);
  const [showPowerCloudMask, setShowPowerCloudMask] = useState<boolean>(true);
  const [userCoords, setUserCoords] = useState<UserGpsCoords | null>(null);
  const [userRisk, setUserRisk] = useState<UserLocationRiskProfile | null>(null);
  const [showUserBadge, setShowUserBadge] = useState<boolean>(true);
  const [locating, setLocating] = useState<boolean>(false);
  const [locError, setLocError] = useState<string | null>(null);

  const renderUserMarkerOnMap = (
    map: maplibregl.Map,
    coords: UserGpsCoords,
    risk: UserLocationRiskProfile,
    focusHazard: HazardMapKey | null,
    flyAndOpen: boolean
  ) => {
    if (userMarkerRef.current) {
      userMarkerRef.current.remove();
      userMarkerRef.current = null;
    }
    const el = createUserMarkerElement(risk.overall_risk_level);
    el.addEventListener("click", () => {
      setSelected(null);
    });
    const popup = new maplibregl.Popup({ className: "sos-dark-popup", maxWidth: "320px", offset: 14 }).setHTML(
      buildUserLocationPopupHtml(risk, focusHazard || undefined)
    );
    const marker = new maplibregl.Marker({ element: el })
      .setLngLat([coords.lon, coords.lat])
      .setPopup(popup)
      .addTo(map);
    userMarkerRef.current = marker;
    if (flyAndOpen) {
      setSelected(null);
      map.flyTo({ center: [coords.lon, coords.lat], zoom: risk.in_sri_lanka ? 11.5 : 5, duration: 700 });
      marker.togglePopup();
    }
  };

  const handleLocateMe = async () => {
    setLocating(true);
    setLocError(null);
    try {
      const coords = await requestUserGpsLocation();
      setUserCoords(coords);
      const risk = await fetchUserLocationRisk(coords.lat, coords.lon);
      setUserRisk(risk);
      setShowUserBadge(true);
      if (mapRef.current) {
        renderUserMarkerOnMap(mapRef.current, coords, risk, hazard, true);
      }
    } catch (err: any) {
      setLocError(err?.message || "Unable to get location.");
    } finally {
      setLocating(false);
    }
  };

  useEffect(() => {
    if (!hazard) return;
    setBasemap(HAZARD_META[hazard].defaultBasemap);
    setSelected(null);
    setPowerAreaSummary(null);
    setPowerAreasLoaded(false);
    setPowerAreasCount(0);
    setLocError(null);
  }, [hazard]);

  useEffect(() => {
    if (!hazard || !containerRef.current) return;

    let cancelled = false;
    const currentData = dataRef.current;
    const meta = HAZARD_META[hazard];
    const viirsDate =
      currentData.powerOutages?.viirs_image_date ||
      new Date(Date.now() - 24 * 3600 * 1000).toISOString().slice(0, 10);

    const map = new maplibregl.Map({
      container: containerRef.current,
      style: {
        version: 8,
        sources: {
          "basemap-osm": {
            type: "raster",
            tiles: ["https://tile.openstreetmap.org/{z}/{x}/{y}.png"],
            tileSize: 256,
            attribution: "© OpenStreetMap contributors",
          },
          "basemap-satellite": {
            type: "raster",
            tiles: [
              "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
            ],
            tileSize: 256,
            attribution: "© Esri World Imagery",
          },
          "basemap-viirs-night": {
            type: "raster",
            tiles: [
              `https://gibs.earthdata.nasa.gov/wmts/epsg3857/best/VIIRS_NOAA20_GapFilled_BRDF_Corrected_DayNightBand_Radiance/default/${viirsDate}/GoogleMapsCompatible_Level8/{z}/{y}/{x}.png`,
            ],
            tileSize: 256,
            maxzoom: 8,
            attribution: "NASA GIBS NOAA-20 VIIRS BRDF-Corrected Black Marble",
          },
          "basemap-optical-water": {
            type: "raster",
            tiles: [
              `https://gibs.earthdata.nasa.gov/wmts/epsg3857/best/MODIS_Terra_CorrectedReflectance_Bands721/default/${viirsDate}/GoogleMapsCompatible_Level9/{z}/{y}/{x}.jpg`,
            ],
            tileSize: 256,
            maxzoom: 9,
            attribution: "NASA GIBS MODIS 7-2-1 SWIR Flood/Water Mask",
          },
        },
        layers: [
          { id: "bg", type: "background", paint: { "background-color": "#071120" } },
          {
            id: "layer-osm",
            type: "raster",
            source: "basemap-osm",
            layout: { visibility: meta.defaultBasemap === "osm" ? "visible" : "none" },
          },
          {
            id: "layer-satellite",
            type: "raster",
            source: "basemap-satellite",
            layout: { visibility: meta.defaultBasemap === "satellite" ? "visible" : "none" },
          },
          {
            id: "layer-viirs-night",
            type: "raster",
            source: "basemap-viirs-night",
            layout: { visibility: meta.defaultBasemap === "viirs_night" ? "visible" : "none" },
          },
          {
            id: "layer-optical-water",
            type: "raster",
            source: "basemap-optical-water",
            layout: { visibility: "none" },
          },
        ],
      },
      center: meta.center,
      zoom: meta.zoom,
      minZoom: 3,
      maxZoom: 14,
    });

    map.addControl(new maplibregl.NavigationControl(), "top-right");
    map.addControl(new maplibregl.ScaleControl({ maxWidth: 120, unit: "metric" }), "bottom-right");

    // Display strictly ONE inspection panel per click (close any open user-GPS popup; no duplicate MapLibre popup)
    const openPopupForFeature = (f: any, _lngLat?: maplibregl.LngLatLike) => {
      if (!f?.properties) return;
      try {
        const uPop = userMarkerRef.current?.getPopup();
        if (uPop && uPop.isOpen()) {
          userMarkerRef.current?.togglePopup();
        }
      } catch {
        // ignore
      }
      try {
        const p = f.properties;
        const parsedGns = p.gn_divisions_detail_json ? JSON.parse(p.gn_divisions_detail_json) : undefined;
        setSelected({
          title: String(p.title || "Selected Location"),
          subtitle: String(p.subtitle || ""),
          severity: p.google_severity ? String(p.google_severity) : undefined,
          trend: p.hydrograph_trend ? String(p.hydrograph_trend) : undefined,
          detectedAtSlst: p.detected_at_slst ? String(p.detected_at_slst) : undefined,
          dualSatelliteConfirmed: p.dual_satellite_confirmed === true || p.dual_satellite_confirmed === "true",
          confidenceTier: p.confidence_tier ? String(p.confidence_tier) : undefined,
          gnDivisions: Array.isArray(parsedGns) ? parsedGns : undefined,
          gnCount: p.gn_count != null ? Number(p.gn_count) : undefined,
          waterLevel: p.water_level_m != null ? Number(p.water_level_m) : null,
          alertLevel: p.alert_level_m != null ? Number(p.alert_level_m) : null,
          minorLevel: p.minor_flood_m != null ? Number(p.minor_flood_m) : null,
          majorLevel: p.major_flood_m != null ? Number(p.major_flood_m) : null,
          glofasSeries: p.glofas_series_json ? JSON.parse(p.glofas_series_json) : [],
          metrics: p.metrics_json ? JSON.parse(p.metrics_json) : [],
        });
      } catch {
        // ignore JSON parse errors
      }
    };

    map.on("load", async () => {
      map.resize();
      window.setTimeout(() => {
        if (!cancelled) map.resize();
      }, 150);
      let fpByGauge: Record<string, any> = {};

      // For River Water Levels & Flood Risk, render organic DEM/HAND terrain-following floodplain footprints + River Lines
      if (hazard === "rivers") {
        try {
          const [fpGeo, rvGeo] = await Promise.all([
            apiGet("/api/v1/hydrology/flood-footprints").catch(() => null),
            apiGet("/api/v1/map/geojson/rivers").catch(() => null),
          ]);
          if (cancelled) return;
          if (fpGeo && map.getStyle()) {
            const enrichedFp = enrichFloodFootprints(fpGeo);
            for (const feat of enrichedFp.features) {
              const gName = String(feat.properties?.gauge || "");
              if (gName && !fpByGauge[gName]) fpByGauge[gName] = feat.properties;
            }
            map.addSource("flood-basins", { type: "geojson", data: enrichedFp });
            map.addLayer({
              id: "flood-basins-fill",
              type: "fill",
              source: "flood-basins",
              paint: {
                "fill-color": ["coalesce", ["get", "fill_color"], "#0ea5e9"],
                "fill-opacity": ["coalesce", ["get", "fill_opacity"], 0.36],
              },
            });
            map.addLayer({
              id: "flood-basins-outline",
              type: "line",
              source: "flood-basins",
              paint: {
                "line-color": ["coalesce", ["get", "fill_color"], "#38bdf8"],
                "line-width": 1.8,
                "line-opacity": 0.9,
              },
            });
            map.on("click", "flood-basins-fill", (e) => {
              const dotHits = map.queryRenderedFeatures(e.point, { layers: ["hazard-circles"] });
              if (dotHits.length > 0) return;
              openPopupForFeature(e.features?.[0], e.lngLat);
            });
            map.on("mouseenter", "flood-basins-fill", () => {
              map.getCanvas().style.cursor = "pointer";
            });
            map.on("mouseleave", "flood-basins-fill", () => {
              map.getCanvas().style.cursor = "";
            });
          }
          if (rvGeo && map.getStyle()) {
            map.addSource("river-lines", { type: "geojson", data: rvGeo });
            map.addLayer({
              id: "river-lines-stroke",
              type: "line",
              source: "river-lines",
              paint: {
                "line-color": "#38bdf8",
                "line-width": 2.4,
                "line-opacity": 0.85,
              },
            });
          }
        } catch {
          // ignore if footprint layer fails
        }
      }

      // For Power Outages: render real 610m satellite-extracted blackout, dimmed, and 01:30 AM cloud-obscured polygons
      if (hazard === "power") {
        try {
          const poGeo = await apiGet("/api/v1/hazards/power-outages/areas?include_cloud_mask=true").catch(() => null);
          if (cancelled) return;
          if (poGeo && map.getStyle()) {
            setPowerAreaSummary(poGeo.summary || null);
            const enrichedPo = enrichPowerOutageAreas(poGeo);
            setPowerAreasCount(enrichedPo.features.length);
            setPowerAreasLoaded(true);
            map.addSource("power-outage-areas", { type: "geojson", data: enrichedPo });

            // 1. 01:30 AM Cloud-obscured electrified zones (subtle slate polygons, toggleable)
            map.addLayer({
              id: "power-cloud-fill",
              type: "fill",
              source: "power-outage-areas",
              filter: ["==", ["get", "status"], "cloud_obscured"],
              layout: { visibility: showPowerCloudMask ? "visible" : "none" },
              paint: {
                "fill-color": "#64748b",
                "fill-opacity": 0.22,
              },
            });
            map.addLayer({
              id: "power-cloud-outline",
              type: "line",
              source: "power-outage-areas",
              filter: ["==", ["get", "status"], "cloud_obscured"],
              layout: { visibility: showPowerCloudMask ? "visible" : "none" },
              paint: {
                "line-color": "#94a3b8",
                "line-width": 1.2,
                "line-dasharray": [3, 2],
                "line-opacity": 0.75,
              },
            });

            // 2. Real clear-sky satellite Blackout (Red) & Dimmed (Amber) area polygons
            map.addLayer({
              id: "power-outage-fill",
              type: "fill",
              source: "power-outage-areas",
              filter: ["in", ["get", "status"], ["literal", ["possible_outage_drop", "dimmed_watch"]]],
              paint: {
                "fill-color": [
                  "match",
                  ["get", "status"],
                  "possible_outage_drop",
                  "#ef4444",
                  "dimmed_watch",
                  "#f59e0b",
                  "#ef4444",
                ],
                "fill-opacity": [
                  "match",
                  ["get", "status"],
                  "possible_outage_drop",
                  0.52,
                  "dimmed_watch",
                  0.38,
                  0.4,
                ],
              },
            });
            map.addLayer({
              id: "power-outage-outline",
              type: "line",
              source: "power-outage-areas",
              filter: ["in", ["get", "status"], ["literal", ["possible_outage_drop", "dimmed_watch"]]],
              paint: {
                "line-color": [
                  "match",
                  ["get", "status"],
                  "possible_outage_drop",
                  "#fca5a5",
                  "dimmed_watch",
                  "#fcd34d",
                  "#fca5a5",
                ],
                "line-width": [
                  "match",
                  ["get", "status"],
                  "possible_outage_drop",
                  2.2,
                  1.6,
                ],
                "line-opacity": 0.95,
              },
            });

            for (const lyr of ["power-outage-fill", "power-cloud-fill"]) {
              map.on("click", lyr, (e) => {
                const hitOutage =
                  lyr === "power-cloud-fill"
                    ? map.queryRenderedFeatures(e.point, { layers: ["power-outage-fill"] })
                    : [];
                if (hitOutage.length > 0) return;
                openPopupForFeature(e.features?.[0], e.lngLat);
              });
              map.on("mouseenter", lyr, () => {
                map.getCanvas().style.cursor = "pointer";
              });
              map.on("mouseleave", lyr, () => {
                map.getCanvas().style.cursor = "";
              });
            }
          } else if (!cancelled) {
            setPowerAreasLoaded(true);
          }
        } catch {
          if (!cancelled) setPowerAreasLoaded(true);
        }
      }

      if (cancelled) return;
      const geojson = buildGeoJsonForHazard(hazard, currentData);
      // Merge full Flood Hub footprint & GloFAS 7d properties onto each river gauge dot
      if (hazard === "rivers" && Object.keys(fpByGauge).length > 0) {
        geojson.features = geojson.features.map((feat) => {
          const titleStr = String(feat.properties?.title || "").replace(" River Gauge", "");
          const fpProps = fpByGauge[titleStr];
          if (!fpProps) return feat;
          return {
            ...feat,
            properties: {
              ...fpProps,
              color: feat.properties?.color,
              radius: feat.properties?.radius,
            },
          };
        });
      }
      map.addSource("hazard-points", { type: "geojson", data: geojson });

      // For Cyclone map: if an active cyclone exists in North Indian Ocean, draw storm wind halo + dashed distance vector to Sri Lanka & fit bounds
      if (hazard === "cyclone" && (currentData.cyclone?.active_cyclones || []).length > 0) {
        const cycs = currentData.cyclone.active_cyclones.filter((c: any) => c.lat != null && c.lon != null);
        if (cycs.length > 0) {
          const lineFeats = cycs.map((c: any) => ({
            type: "Feature" as const,
            geometry: {
              type: "LineString" as const,
              coordinates: [
                [Number(c.lon), Number(c.lat)],
                [80.7718, 7.8731],
              ],
            },
            properties: { name: c.name, dist_km: Math.round(c.distance_to_sl_km) },
          }));
          const eyeFeats = cycs.map((c: any) => ({
            type: "Feature" as const,
            geometry: { type: "Point" as const, coordinates: [Number(c.lon), Number(c.lat)] },
            properties: { name: c.name },
          }));
          map.addSource("cyclone-vectors", { type: "geojson", data: { type: "FeatureCollection", features: lineFeats } });
          map.addLayer({
            id: "cyclone-vector-line",
            type: "line",
            source: "cyclone-vectors",
            paint: { "line-color": "#ef4444", "line-width": 2.5, "line-dasharray": [3, 2] },
          });
          map.addSource("cyclone-eyes", { type: "geojson", data: { type: "FeatureCollection", features: eyeFeats } });
          map.addLayer({
            id: "cyclone-wind-halo",
            type: "circle",
            source: "cyclone-eyes",
            paint: {
              "circle-radius": 34,
              "circle-color": "#ef4444",
              "circle-opacity": 0.22,
              "circle-stroke-width": 2,
              "circle-stroke-color": "#f97316",
            },
          });
          const bounds = new maplibregl.LngLatBounds([79.4, 5.8], [82.0, 10.0]);
          cycs.forEach((c: any) => bounds.extend([Number(c.lon), Number(c.lat)]));
          map.fitBounds(bounds, { padding: 70, maxZoom: 7 });
        }
      }

      // Render Official Colombo FIR (VCCF) SIGMET Storm Polygons directly on the Lightning map
      if (hazard === "lightning") {
        const activeSigs: any[] = currentData.extendedHazards?.lightning?.aviation_weather?.active_sigmets || [];
        const sigFeatures: any[] = [];
        for (const sig of activeSigs) {
          const affectsLand = Boolean(sig.affects_sri_lanka_land);
          for (const ring of sig.rings || []) {
            if (!Array.isArray(ring) || ring.length < 4) continue;
            const sRows: [string, string][] = [
              ["Official Alert", `${sig.fir_id || "VCCF"} SIGMET ${sig.series_id || ""}`],
              ["Ground Impact", String(sig.impact_scope || (affectsLand ? "Sri Lanka Land / Coastal" : "Offshore Aviation Only (No Land Impact)"))],
              ["Hazard", String(sig.summary || sig.hazard || "TS")],
              ["Valid Until", String(sig.valid_to_slst || sig.valid_to_utc || "—")],
              ["Raw SIGMET", String(sig.raw_sigmet || "").slice(0, 220)],
            ];
            const sigTitle = affectsLand
              ? `Official ${sig.fir_id || "VCCF"} SIGMET (Over Sri Lanka)`
              : `Offshore Aviation ${sig.fir_id || "VCCF"} SIGMET (No Land Impact)`;
            sigFeatures.push({
              type: "Feature",
              geometry: { type: "Polygon", coordinates: [ring] },
              properties: {
                affects_land: affectsLand,
                title: sigTitle,
                subtitle: String(sig.summary || ""),
                metrics_json: JSON.stringify(sRows.map(([label, value]) => ({ label, value }))),
                html: popupHtml(sigTitle, String(sig.summary || ""), sRows),
              },
            });
          }
        }
        if (sigFeatures.length > 0) {
          map.addSource("vccf-sigmets", {
            type: "geojson",
            data: { type: "FeatureCollection", features: sigFeatures },
          });
          map.addLayer({
            id: "vccf-sigmet-fill",
            type: "fill",
            source: "vccf-sigmets",
            paint: {
              "fill-color": ["case", ["==", ["get", "affects_land"], true], "#ef4444", "#38bdf8"],
              "fill-opacity": ["case", ["==", ["get", "affects_land"], true], 0.24, 0.14],
            },
          });
          map.addLayer({
            id: "vccf-sigmet-outline",
            type: "line",
            source: "vccf-sigmets",
            paint: {
              "line-color": ["case", ["==", ["get", "affects_land"], true], "#facc15", "#7dd3fc"],
              "line-width": 2.2,
              "line-dasharray": [3, 2],
            },
          });
          map.on("click", "vccf-sigmet-fill", (e) => {
            const topLayers = ["hazard-circles", "meteo-live-strikes-layer"].filter((l) => Boolean(map.getLayer(l)));
            if (topLayers.length > 0 && map.queryRenderedFeatures(e.point, { layers: topLayers }).length > 0) return;
            openPopupForFeature(e.features?.[0], e.lngLat);
          });
        }

        // Render Real-Time Sri Lanka Met Dept Lightning Strike Detections (past 60 min)
        const liveStrikes: any[] = currentData.extendedHazards?.lightning?.live_strikes?.strikes || [];
        const strikeFeatures = liveStrikes
          .filter((s: any) => s.lat != null && s.lon != null)
          .slice(0, 200)
          .map((s: any) => {
            const isCg = String(s.strike_type || "").toUpperCase() === "CG";
            const sRows: [string, string][] = [
              ["Detector Source", "Sri Lanka Dept. of Meteorology (Live)"],
              ["Strike Type", isCg ? "Cloud-to-Ground (CG — High Danger)" : "Intra-Cloud (IC)"],
              ["Peak Current", `${s.intensity_ka ?? "—"} kA`],
              ["Time (SLST)", `${s.timestamp_slst || "—"} (${s.age_min ?? "—"}m ago)`],
              ["Location", `${s.place || s.district || "Offshore"}${s.over_sri_lanka ? " (Sri Lanka Land)" : " (Offshore)"}`],
            ];
            return {
              type: "Feature" as const,
              geometry: { type: "Point" as const, coordinates: [Number(s.lon), Number(s.lat)] },
              properties: {
                color: isCg ? "#facc15" : "#38bdf8",
                radius: isCg ? 6.5 : 4.5,
                title: `⚡ Live ${isCg ? "CG" : "IC"} Lightning Strike`,
                subtitle: `${s.place || s.district || "Offshore"} • ${s.timestamp_slst || ""}`,
                metrics_json: JSON.stringify(sRows.map(([label, value]) => ({ label, value }))),
                html: popupHtml(`⚡ Live ${isCg ? "CG" : "IC"} Strike`, `${s.place || s.district || "Offshore"}`, sRows),
              },
            };
          });
        if (strikeFeatures.length > 0) {
          map.addSource("meteo-live-strikes", {
            type: "geojson",
            data: { type: "FeatureCollection", features: strikeFeatures },
          });
          map.addLayer({
            id: "meteo-live-strikes-layer",
            type: "circle",
            source: "meteo-live-strikes",
            paint: {
              "circle-radius": ["get", "radius"],
              "circle-color": ["get", "color"],
              "circle-opacity": 0.95,
              "circle-stroke-width": 1.5,
              "circle-stroke-color": "#111827",
            },
          });
          map.on("click", "meteo-live-strikes-layer", (e) => {
            openPopupForFeature(e.features?.[0], e.lngLat);
          });
        }
      }

      map.addLayer({
        id: "hazard-circles",
        type: "circle",
        source: "hazard-points",
        paint: {
          "circle-radius": ["coalesce", ["get", "radius"], 7],
          "circle-color": ["coalesce", ["get", "color"], "#38bdf8"],
          "circle-opacity": 0.92,
          "circle-stroke-width": 2,
          "circle-stroke-color": "#ffffff",
        },
      });

      map.on("click", "hazard-circles", (e) => {
        openPopupForFeature(e.features?.[0], e.lngLat);
      });
      map.on("mouseenter", "hazard-circles", () => {
        map.getCanvas().style.cursor = "pointer";
      });
      map.on("mouseleave", "hazard-circles", () => {
        map.getCanvas().style.cursor = "";
      });

      // Automatically re-attach user's location pin & risk if GPS was previously shared
      const cached = loadCachedUserLocation();
      if (cached) {
        setUserCoords(cached);
        fetchUserLocationRisk(cached.lat, cached.lon)
          .then((risk) => {
            if (cancelled || !mapRef.current) return;
            setUserRisk(risk);
            renderUserMarkerOnMap(mapRef.current, cached, risk, hazard, false);
          })
          .catch(() => {});
      }
    });

    mapRef.current = map;
    const ro =
      typeof ResizeObserver !== "undefined" && containerRef.current
        ? new ResizeObserver(() => {
            if (!cancelled) map.resize();
          })
        : null;
    if (ro && containerRef.current) ro.observe(containerRef.current);

    return () => {
      cancelled = true;
      if (ro) ro.disconnect();
      if (userMarkerRef.current) {
        userMarkerRef.current.remove();
        userMarkerRef.current = null;
      }
      map.remove();
      mapRef.current = null;
    };
  }, [hazard]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !map.isStyleLoaded()) return;
    if (map.getLayer("layer-osm")) {
      map.setLayoutProperty("layer-osm", "visibility", basemap === "osm" ? "visible" : "none");
    }
    if (map.getLayer("layer-satellite")) {
      map.setLayoutProperty("layer-satellite", "visibility", basemap === "satellite" ? "visible" : "none");
    }
    if (map.getLayer("layer-viirs-night")) {
      map.setLayoutProperty("layer-viirs-night", "visibility", basemap === "viirs_night" ? "visible" : "none");
    }
    if (map.getLayer("layer-optical-water")) {
      map.setLayoutProperty("layer-optical-water", "visibility", basemap === "optical_water" ? "visible" : "none");
    }
  }, [basemap]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !map.isStyleLoaded()) return;
    const vis = showPowerCloudMask ? "visible" : "none";
    if (map.getLayer("power-cloud-fill")) map.setLayoutProperty("power-cloud-fill", "visibility", vis);
    if (map.getLayer("power-cloud-outline")) map.setLayoutProperty("power-cloud-outline", "visibility", vis);
  }, [showPowerCloudMask]);

  if (!hazard) return null;
  const meta = HAZARD_META[hazard];
  const pointCount = buildGeoJsonForHazard(hazard, data).features.length;

  return (
    <div
      className="fixed inset-0 z-50 bg-slate-950/80 backdrop-blur-sm flex items-center justify-center p-2 sm:p-4"
      onClick={onClose}
    >
      <div
        className="w-full max-w-5xl rounded-2xl border border-slate-700 bg-slate-900 shadow-2xl overflow-hidden flex flex-col max-h-[92dvh]"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="px-4 sm:px-5 py-3 border-b border-slate-800 flex flex-wrap items-center justify-between gap-2.5 shrink-0">
          <div>
            <h3 className="text-base font-bold text-white">{meta.title}</h3>
            <p className="text-xs text-slate-400">
              {hazard === "power" ? (
                <>
                  {meta.subtitle} •{" "}
                  <strong className="text-rose-300">
                    {powerAreaSummary?.outage_zones_count ?? data.powerOutages?.outage_zones_count ?? 0}
                  </strong>{" "}
                  blackout &amp;{" "}
                  <strong className="text-amber-300">
                    {powerAreaSummary?.dimmed_zones_count ?? data.powerOutages?.dimmed_zones_count ?? 0}
                  </strong>{" "}
                  dimmed areas (click any shaded area for GN divisions &amp; detection time)
                </>
              ) : (
                <>
                  {meta.subtitle} • <strong className="text-sky-300">{pointCount}</strong> plotted locations (click any dot
                  {hazard === "rivers" ? " or shaded river basin" : ""})
                </>
              )}
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={handleLocateMe}
              disabled={locating}
              className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-sky-500/20 hover:bg-sky-500/30 disabled:opacity-50 text-sky-200 border border-sky-400/45 text-xs font-semibold transition"
              title="Pin your GPS location on this map and inspect your exact multi-hazard risk"
            >
              <Crosshair className="w-3.5 h-3.5" />
              {locating ? "Locating..." : "My Location & Risk"}
            </button>
            <select
              value={basemap}
              onChange={(e) => setBasemap(e.target.value as any)}
              className="rounded-lg bg-slate-950 border border-slate-700 px-2.5 py-1 text-xs text-slate-200 focus:outline-none focus:border-sky-500"
            >
              <option value="osm">OpenStreetMap</option>
              <option value="satellite">Esri Satellite</option>
              <option value="optical_water">NASA MODIS 7-2-1 Water Mask (Optical)</option>
              <option value="viirs_night">NASA VIIRS Nighttime Lights</option>
            </select>
            <button
              onClick={onClose}
              className="p-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200"
              aria-label="Close hazard map"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>

        {locError && (
          <div className="px-5 py-1.5 bg-rose-950/70 border-b border-rose-500/40 text-[11px] text-rose-200">
            Location error: {locError}
          </div>
        )}

        <div className="relative w-full h-[62dvh] min-h-[340px] max-h-[540px] shrink-0 bg-slate-950">
          <div ref={containerRef} className="absolute inset-0 w-full h-full" />

          {showUserBadge && userRisk && (
            <UserLocationRiskBadge
              risk={userRisk}
              focusHazard={hazard}
              onRecenter={() => {
                if (mapRef.current && userCoords) {
                  mapRef.current.flyTo({
                    center: [userCoords.lon, userCoords.lat],
                    zoom: userRisk.in_sri_lanka ? 11.5 : 5,
                    duration: 600,
                  });
                }
              }}
              onClose={() => setShowUserBadge(false)}
            />
          )}

          {/* NASA VIIRS 610m Satellite Blackout Area Legend & Cloud Mask Toggle */}
          {hazard === "power" && (
            <div className="absolute top-3 left-3 z-10 rounded-xl bg-slate-950/92 backdrop-blur-md border border-slate-700/90 px-3 py-2.5 text-[11px] text-slate-200 space-y-1.5 shadow-xl max-w-[260px]">
              <div className="font-bold text-white flex items-center justify-between gap-2">
                <span>Satellite Blackout Areas (610m)</span>
                <span className="text-[9px] font-mono text-sky-300">
                  {powerAreaSummary?.viirs_image_date ?? data.powerOutages?.viirs_image_date ?? "Live"}
                </span>
              </div>
              <div className="flex items-center justify-between gap-2">
                <span className="flex items-center gap-1.5">
                  <span className="w-3 h-3 rounded-sm bg-red-500/75 border border-red-300 inline-block" />
                  Blackout (&ge;45% drop)
                </span>
                <span className="font-mono text-rose-300 font-semibold">
                  {powerAreaSummary?.outage_zones_count ?? data.powerOutages?.outage_zones_count ?? 0} •{" "}
                  {Number(powerAreaSummary?.total_blackout_area_km2 ?? data.powerOutages?.total_blackout_area_km2 ?? 0).toFixed(1)} km²
                </span>
              </div>
              <div className="flex items-center justify-between gap-2">
                <span className="flex items-center gap-1.5">
                  <span className="w-3 h-3 rounded-sm bg-amber-500/65 border border-amber-300 inline-block" />
                  Dimmed (30–45% drop)
                </span>
                <span className="font-mono text-amber-300 font-semibold">
                  {powerAreaSummary?.dimmed_zones_count ?? data.powerOutages?.dimmed_zones_count ?? 0} •{" "}
                  {Number(powerAreaSummary?.total_dimmed_area_km2 ?? data.powerOutages?.total_dimmed_area_km2 ?? 0).toFixed(1)} km²
                </span>
              </div>
              <label className="flex items-center justify-between gap-2 pt-1 border-t border-slate-800 cursor-pointer text-slate-300">
                <span className="flex items-center gap-1.5">
                  <input
                    type="checkbox"
                    checked={showPowerCloudMask}
                    onChange={(e) => setShowPowerCloudMask(e.target.checked)}
                    className="accent-slate-400"
                  />
                  <span className="w-3 h-3 rounded-sm bg-slate-500/40 border border-dashed border-slate-300 inline-block" />
                  01:30 AM Cloud Mask
                </span>
                <span className="font-mono text-[10px] text-slate-400">
                  {Number(powerAreaSummary?.cloud_obscured_elec_area_km2 ?? data.powerOutages?.cloud_obscured_elec_area_km2 ?? 0).toFixed(0)} km²
                </span>
              </label>
              <div className="text-[9px] text-slate-400 leading-snug pt-0.5">
                Dual-Sat NOAA-20 + NOAA-21 BRDF vs 4-wk stable baseline (areas only, zero dots). Click any shaded area for affected GN divisions &amp; detection time.
              </div>
            </div>
          )}

          {/* Google Flood Hub-style Depth & Severity Legend */}
          {hazard === "rivers" && (
            <div className="absolute top-3 left-3 z-10 rounded-xl bg-white/95 border border-slate-300 px-3 py-2 text-[11px] text-slate-800 space-y-1 shadow-xl">
              <div className="font-bold text-slate-900">Flood Severity & Depth (Live)</div>
              <div className="flex items-center gap-2"><span className="w-3 h-3 rounded-full bg-blue-500 inline-block" /> NORMAL — Within Banks (&lt;0.1 m)</div>
              <div className="flex items-center gap-2"><span className="w-3 h-3 rounded-full bg-sky-400 inline-block" /> WATCH — Ankle-deep (0.1–0.3 m)</div>
              <div className="flex items-center gap-2"><span className="w-3 h-3 rounded-full bg-yellow-400 inline-block" /> WARNING — Knee-deep (0.3–0.6 m)</div>
              <div className="flex items-center gap-2"><span className="w-3 h-3 rounded-full bg-orange-500 inline-block" /> DANGER — Waist-deep (0.6–1.2 m)</div>
              <div className="flex items-center gap-2"><span className="w-3 h-3 rounded-full bg-red-600 inline-block" /> EXTREME — Chest/Roof (&gt;1.2 m)</div>
            </div>
          )}

          {/* Single Inspection Panel on Click (Strictly ONE panel across all maps) */}
          {selected && (
            <div className="absolute bottom-3 left-3 z-10 w-[355px] max-w-[92vw] max-h-[420px] overflow-y-auto rounded-xl bg-slate-950/95 border border-sky-500/60 p-3.5 text-xs text-slate-100 shadow-2xl space-y-2.5">
              <div className="flex items-start justify-between gap-2">
                <div>
                  <div className="flex items-center gap-1.5 flex-wrap">
                    <span className="font-bold text-sky-300 text-sm">{selected.title}</span>
                    {selected.severity && (
                      <span
                        className={`text-[10px] font-mono font-bold px-1.5 py-0.5 rounded ${
                          selected.severity === "EXTREME"
                            ? "bg-red-600 text-white"
                            : selected.severity === "DANGER"
                            ? "bg-orange-500 text-slate-950"
                            : selected.severity === "WARNING"
                            ? "bg-yellow-400 text-slate-950"
                            : "bg-emerald-600/80 text-white"
                        }`}
                      >
                        {selected.severity}
                      </span>
                    )}
                    {selected.dualSatelliteConfirmed && (
                      <span className="text-[10px] font-mono font-bold px-1.5 py-0.5 rounded bg-emerald-500/20 text-emerald-200 border border-emerald-400/45">
                        Dual-Sat Confirmed (N20+N21)
                      </span>
                    )}
                    {selected.trend && (
                      <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-slate-800 text-sky-200 border border-slate-700">
                        {selected.trend}
                      </span>
                    )}
                  </div>
                  <div className="text-[11px] text-slate-400 mt-0.5">{selected.subtitle}</div>
                </div>
                <button onClick={() => setSelected(null)} className="text-slate-400 hover:text-white shrink-0" aria-label="Close panel">
                  <X className="w-3.5 h-3.5" />
                </button>
              </div>

              {/* Highlighted Time of Detection Banner (Power Blackout Areas) */}
              {selected.detectedAtSlst && (
                <div className="rounded-lg bg-sky-950/60 border border-sky-500/40 px-2.5 py-1.5 flex items-center justify-between gap-2 text-[11px]">
                  <span className="text-sky-200 font-semibold">Time of Detection</span>
                  <span className="font-mono font-bold text-white">{selected.detectedAtSlst}</span>
                </div>
              )}

              {/* Affected GN Divisions Inside Clicked Blackout Area */}
              {selected.gnDivisions && selected.gnDivisions.length > 0 && (
                <div className="rounded-lg bg-slate-900/95 border border-rose-500/35 p-2.5 space-y-1.5">
                  <div className="flex items-center justify-between text-[10px]">
                    <span className="font-bold uppercase tracking-wide text-rose-300">
                      Affected GN Divisions in Blackout Area
                    </span>
                    <span className="font-mono text-slate-300">
                      {selected.gnCount || selected.gnDivisions.length} GNs
                    </span>
                  </div>
                  <div className="max-h-32 overflow-y-auto flex flex-wrap gap-1.5 pr-1">
                    {selected.gnDivisions.map((g, idx) => (
                      <span
                        key={`${g.gn}-${idx}`}
                        className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-slate-800/95 border border-slate-700 text-[10px] text-slate-100"
                        title={`${g.gn} GN • ${g.ds} DS • ${g.district}`}
                      >
                        <span className="font-semibold text-white">{g.gn}</span>
                        {g.ds && g.ds !== "—" && <span className="text-slate-400">({g.ds})</span>}
                      </span>
                    ))}
                  </div>
                </div>
              )}

              {/* Visual Water Level Threshold Bar (Google Flood Hub style) */}
              {selected.waterLevel != null && selected.minorLevel != null && selected.minorLevel > 0 && (
                <div className="rounded-lg bg-slate-900 border border-slate-800 p-2 space-y-1">
                  <div className="flex justify-between text-[10px] text-slate-400">
                    <span>Water Level: <strong className="text-sky-300">{selected.waterLevel} m</strong></span>
                    <span>Minor Flood: <strong className="text-amber-300">{selected.minorLevel} m</strong></span>
                  </div>
                  <div className="h-2.5 w-full rounded-full bg-slate-800 overflow-hidden">
                    <div
                      className={`h-full rounded-full ${
                        selected.waterLevel >= selected.minorLevel
                          ? "bg-red-500"
                          : selected.alertLevel && selected.waterLevel >= selected.alertLevel
                          ? "bg-amber-400"
                          : "bg-sky-400"
                      }`}
                      style={{
                        width: `${Math.min(100, Math.max(6, (selected.waterLevel / (selected.majorLevel || selected.minorLevel * 1.25)) * 100))}%`,
                      }}
                    />
                  </div>
                </div>
              )}

              {/* 7-Day ECMWF GloFAS River Discharge Mini-Chart (m³/s) */}
              {selected.glofasSeries && selected.glofasSeries.length > 0 && (
                <div className="rounded-lg bg-slate-900 border border-slate-800 p-2 space-y-1">
                  <div className="text-[10px] text-slate-400 flex justify-between">
                    <span>7-Day River Discharge (GloFAS v4)</span>
                    <span className="font-mono text-sky-300">m³/s</span>
                  </div>
                  <div className="flex items-end gap-1 h-12 pt-1">
                    {(() => {
                      const maxQ = Math.max(1, ...selected.glofasSeries!.map((pt) => pt.q));
                      return selected.glofasSeries!.map((pt, idx) => (
                        <div key={idx} className="flex-1 flex flex-col items-center gap-0.5">
                          <div
                            className="w-full rounded-t bg-sky-500/80"
                            style={{ height: `${Math.max(12, Math.round((pt.q / maxQ) * 34))}px` }}
                            title={`${pt.date}: ${pt.q} m³/s`}
                          />
                          <span className="text-[8px] font-mono text-slate-500">{pt.date.slice(3)}</span>
                        </div>
                      ));
                    })()}
                  </div>
                </div>
              )}

              <div className="space-y-1 border-t border-slate-800 pt-2">
                {selected.metrics.map((m, i) => (
                  <div key={i} className="flex justify-between gap-3">
                    <span className="text-slate-400">{m.label}</span>
                    <span className="font-mono font-semibold text-white text-right">{m.value}</span>
                  </div>
                ))}
              </div>
            </div>
          )}

          {hazard === "power"
            ? powerAreasLoaded && powerAreasCount === 0 && (
                <div className="absolute inset-0 pointer-events-none flex items-center justify-center">
                  <div className="rounded-xl bg-slate-900/90 border border-slate-700 px-4 py-2.5 text-xs text-slate-200 shadow-xl">
                    No clear-sky satellite power blackout areas detected in the latest NASA VIIRS pass.
                  </div>
                </div>
              )
            : pointCount === 0 && (
                <div className="absolute inset-0 pointer-events-none flex items-center justify-center">
                  <div className="rounded-xl bg-slate-900/90 border border-slate-700 px-4 py-2.5 text-xs text-slate-200 shadow-xl">
                    No active hazard detections to plot over Sri Lanka right now.
                  </div>
                </div>
              )}
        </div>
      </div>
    </div>
  );
}
