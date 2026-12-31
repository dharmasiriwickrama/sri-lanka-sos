"use client";

import { apiGet } from "@/lib/api";

export interface UserGpsCoords {
  lat: number;
  lon: number;
}

export interface UserLocationRiskProfile {
  lat: number;
  lon: number;
  in_sri_lanka: boolean;
  snap_distance_km: number;
  location: {
    gn_code: string;
    gn_division: string;
    ds_division: string;
    district: string;
    elev_m: number | null;
    slope_deg: number | null;
    hand_30m_m: number | null;
  };
  overall_risk_level: "EXTREME" | "HIGH" | "MODERATE" | "LOW" | string;
  active_hazards_here: string[];
  safety_advice: string;
  hazards: {
    river_flood?: any;
    urban_flash_flood?: any;
    landslide?: any;
    lightning?: any;
    reservoir_spillway?: any;
    air_quality?: any;
    dengue?: any;
    nearby_fire?: any;
    nearest_rain_gauge?: any;
  };
}

const STORAGE_KEY = "sri_lanka_sos_user_gps_v1";
const CACHE_TTL_MS = 30 * 60 * 1000;
let _riskMemCache: { key: string; ts: number; data: UserLocationRiskProfile } | null = null;

function esc(v: unknown): string {
  return String(v ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function loadCachedUserLocation(): UserGpsCoords | null {
  if (typeof window === "undefined") return null;
  try {
    const raw = window.sessionStorage.getItem(STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    if (
      parsed &&
      typeof parsed.lat === "number" &&
      typeof parsed.lon === "number" &&
      typeof parsed.ts === "number" &&
      Date.now() - parsed.ts < CACHE_TTL_MS
    ) {
      return { lat: parsed.lat, lon: parsed.lon };
    }
  } catch {
    // ignore storage errors
  }
  return null;
}

export function saveCachedUserLocation(coords: UserGpsCoords): void {
  if (typeof window === "undefined") return;
  try {
    window.sessionStorage.setItem(STORAGE_KEY, JSON.stringify({ ...coords, ts: Date.now() }));
  } catch {
    // ignore
  }
}

export function requestUserGpsLocation(): Promise<UserGpsCoords> {
  return new Promise((resolve, reject) => {
    if (typeof window === "undefined" || !navigator.geolocation) {
      reject(new Error("GPS location is not supported in this browser."));
      return;
    }
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        const coords: UserGpsCoords = {
          lat: Number(pos.coords.latitude.toFixed(5)),
          lon: Number(pos.coords.longitude.toFixed(5)),
        };
        saveCachedUserLocation(coords);
        resolve(coords);
      },
      (err) => {
        reject(new Error(err.message || "Location permission denied."));
      },
      { enableHighAccuracy: true, timeout: 12000, maximumAge: 60000 }
    );
  });
}

export async function fetchUserLocationRisk(lat: number, lon: number): Promise<UserLocationRiskProfile> {
  const key = `${lat.toFixed(4)},${lon.toFixed(4)}`;
  if (_riskMemCache && _riskMemCache.key === key && Date.now() - _riskMemCache.ts < 60_000) {
    return _riskMemCache.data;
  }
  const data = await apiGet<UserLocationRiskProfile>(
    `/api/v1/validation/location-risk?lat=${encodeURIComponent(lat)}&lon=${encodeURIComponent(lon)}`
  );
  _riskMemCache = { key, ts: Date.now(), data };
  return data;
}

export function createUserMarkerElement(overallRisk?: string): HTMLDivElement {
  const wrap = document.createElement("div");
  wrap.style.position = "relative";
  wrap.style.width = "28px";
  wrap.style.height = "28px";
  wrap.style.display = "flex";
  wrap.style.alignItems = "center";
  wrap.style.justifyContent = "center";
  wrap.style.cursor = "pointer";
  wrap.title = "Your Location — Click for risk summary";

  const risk = String(overallRisk || "LOW").toUpperCase();
  const coreColor =
    risk === "EXTREME" ? "#e11d48" : risk === "HIGH" ? "#f59e0b" : risk === "MODERATE" ? "#0ea5e9" : "#2563eb";
  const ringColor =
    risk === "EXTREME"
      ? "rgba(225,29,72,0.38)"
      : risk === "HIGH"
      ? "rgba(245,158,11,0.38)"
      : "rgba(37,99,235,0.35)";

  const pulse = document.createElement("span");
  pulse.style.position = "absolute";
  pulse.style.inset = "0";
  pulse.style.borderRadius = "9999px";
  pulse.style.background = ringColor;
  pulse.style.border = `2px solid ${coreColor}`;
  pulse.className = "animate-ping";

  const dot = document.createElement("span");
  dot.style.position = "relative";
  dot.style.width = "14px";
  dot.style.height = "14px";
  dot.style.borderRadius = "9999px";
  dot.style.background = coreColor;
  dot.style.border = "2.5px solid #ffffff";
  dot.style.boxShadow = "0 0 10px rgba(15,23,42,0.85)";

  wrap.appendChild(pulse);
  wrap.appendChild(dot);
  return wrap;
}

export function buildUserLocationPopupHtml(risk: UserLocationRiskProfile, focusHazard?: string): string {
  const loc = risk.location;
  const lvl = String(risk.overall_risk_level || "LOW").toUpperCase();
  const badgeBg =
    lvl === "EXTREME" ? "#be123c" : lvl === "HIGH" ? "#d97706" : lvl === "MODERATE" ? "#0284c7" : "#059669";

  const h = risk.hazards || {};
  const rv = h.river_flood || {};
  const uf = h.urban_flash_flood || {};
  const ls = h.landslide || {};
  const lt = h.lightning || {};
  const sp = h.reservoir_spillway || {};
  const aq = h.air_quality || {};
  const rg = h.nearest_rain_gauge;

  const focusRow = (() => {
    if (focusHazard === "landslides") {
      return `<div><b>Landslide ML (Here):</b> ${esc(ls.level || "Low")} (${esc(ls.score_pct ?? 0)}% • Slope ${esc(loc.slope_deg ?? "—")}°)</div>`;
    }
    if (focusHazard === "rivers" || focusHazard === "hand_30m") {
      const g = rv.nearest_gauge;
      return `<div><b>River &amp; 30m HAND:</b> ${esc(rv.level || "Normal")} • ${esc(rv.hand_floodplain_zone || "")} (${esc(loc.hand_30m_m ?? "—")}m)${g ? ` • ${esc(g.gauge)} (${esc(g.distance_km)} km)` : ""}</div>`;
    }
    if (focusHazard === "urban_flash_flood") {
      return `<div><b>Urban Flash Flood:</b> ${esc(uf.level || "Low")} (${esc(uf.score ?? 0)}/100 • 1h ${esc(uf.rain_1h_peak_mm ?? 0)}mm)</div>`;
    }
    if (focusHazard === "lightning") {
      return `<div><b>Lightning (DS):</b> ${esc(lt.level || "Low")} • ${esc(lt.peak_window_slst || "Clear")} • ${esc(lt.strikes_within_20km_60m ?? 0)} strikes/20km</div>`;
    }
    if (focusHazard === "reservoir_spillway") {
      return `<div><b>Spillway Risk:</b> ${esc(sp.level || "Normal")} (${esc(sp.spilling_in_district ?? 0)} recent spilling in ${esc(loc.district)})</div>`;
    }
    if (focusHazard === "air_quality") {
      return `<div><b>Air Quality:</b> ${esc(aq.level || "Good")} (US AQI ${esc(aq.us_aqi ?? "—")})</div>`;
    }
    return "";
  })();

  return `<div style="font-family:system-ui,-apple-system,sans-serif;font-size:12px;background:#0b1628;color:#f8fafc;line-height:1.45;min-width:230px;padding:10px 12px;border-radius:8px">
    <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:4px;padding-right:22px">
      <span style="font-weight:800;font-size:13px;color:#ffffff">📍 Your Location</span>
      <span style="background:${badgeBg};color:#ffffff;font-weight:700;font-size:10px;padding:2px 7px;border-radius:4px">${esc(lvl)} RISK</span>
    </div>
    <div style="font-weight:700;color:#7dd3fc;font-size:13px">${esc(loc.gn_division)}</div>
    <div style="font-size:11px;color:#cbd5e1;margin-bottom:6px">${esc(loc.ds_division)} DS • ${esc(loc.district)} • Elev ${esc(loc.elev_m ?? "—")}m • HAND ${esc(loc.hand_30m_m ?? "—")}m</div>
    ${focusRow ? `<div style="background:rgba(30,41,59,0.92);border-left:3px solid ${badgeBg};padding:5px 7px;border-radius:4px;margin-bottom:6px;font-size:11px;color:#f1f5f9">${focusRow}</div>` : ""}
    <div style="font-size:11px;color:#e2e8f0">
      <div>• <b style="color:#ffffff">River:</b> ${esc(rv.level || "Normal")} • <b style="color:#ffffff">Flash:</b> ${esc(uf.level || "Low")} (${esc(uf.score ?? 0)})</div>
      <div>• <b style="color:#ffffff">Landslide:</b> ${esc(ls.level || "Low")} (${esc(ls.score_pct ?? 0)}%) • <b style="color:#ffffff">Storm:</b> ${esc(lt.level || "Low")}</div>
      ${rg ? `<div>• <b style="color:#ffffff">Rain Gauge (${esc(rg.distance_km)} km):</b> ${esc(rg.station_name)} (${esc(rg.rain_24h_mm ?? 0)}mm/24h)</div>` : ""}
    </div>
    <div style="font-size:10px;color:#cbd5e1;margin-top:6px;border-top:1px solid #334155;padding-top:5px">${esc(risk.safety_advice)}</div>
  </div>`;
}
