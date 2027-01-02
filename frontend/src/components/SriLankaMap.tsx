"use client";

import React, { useEffect, useRef, useState } from "react";
import maplibregl from "maplibre-gl";
import { Crosshair } from "lucide-react";
import { API_BASE } from "@/lib/api";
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

export type MapMetric =
  | "rain_24h_mm"
  | "temperature_c"
  | "sm_rootzone_m3m3"
  | "static_susceptibility_score"
  | "dynamic_risk_score"
  | "terrain_flood_susceptibility";

interface Props {
  initialMetric?: MapMetric;
  heightClass?: string;
  onSelectDistrict?: (district: string) => void;
}

const METRIC_META: Record<
  MapMetric,
  { label: string; unit: string; stops: [number, string][]; note: string }
> = {
  rain_24h_mm: {
    label: "24h Rainfall Accumulation",
    unit: "mm",
    stops: [
      [0, "#1e3a5f"],
      [10, "#0284c7"],
      [35, "#22d3ee"],
      [75, "#f59e0b"],
      [150, "#ef4444"],
    ],
    note: "Trailing 24h precipitation (Open-Meteo / GFS ~11 km)",
  },
  temperature_c: {
    label: "Surface Temperature (2m)",
    unit: "°C",
    stops: [
      [14, "#38bdf8"],
      [22, "#34d399"],
      [27, "#facc15"],
      [31, "#fb923c"],
      [35, "#ef4444"],
    ],
    note: "Current 2m air temperature (°C)",
  },
  sm_rootzone_m3m3: {
    label: "Root-Zone Soil Moisture",
    unit: "m³/m³",
    stops: [
      [0.15, "#a16207"],
      [0.25, "#ca8a04"],
      [0.33, "#10b981"],
      [0.40, "#0ea5e9"],
      [0.48, "#1d4ed8"],
    ],
    note: "SMAP / IFS volumetric moisture (native ~9 km scale)",
  },
  static_susceptibility_score: {
    label: "Static Landslide Susceptibility",
    unit: "index",
    stops: [
      [0.1, "#15803d"],
      [0.35, "#eab308"],
      [0.6, "#f97316"],
      [0.85, "#dc2626"],
    ],
    note: "Long-term terrain predisposition (NOT an official NBRO warning)",
  },
  dynamic_risk_score: {
    label: "Dynamic Landslide Risk Indicator",
    unit: "index",
    stops: [
      [0.1, "#16a34a"],
      [0.35, "#facc15"],
      [0.55, "#f97316"],
      [0.75, "#dc2626"],
    ],
    note: "Modelled rainfall + moisture + terrain indicator (NOT official NBRO warning)",
  },
  terrain_flood_susceptibility: {
    label: "Terrain Flood Susceptibility",
    unit: "index",
    stops: [
      [0.2, "#1e293b"],
      [0.45, "#0284c7"],
      [0.68, "#2563eb"],
      [0.85, "#7c3aed"],
    ],
    note: "Basin & terrain susceptibility only (NOT a hydrological flood forecast)",
  },
};

function buildColorExpression(metric: MapMetric): any {
  const stops = METRIC_META[metric].stops;
  const expr: any[] = ["interpolate", ["linear"], ["coalesce", ["get", metric], 0]];
  for (const [val, color] of stops) {
    expr.push(val, color);
  }
  return expr;
}

export default function SriLankaMap({
  initialMetric = "rain_24h_mm",
  heightClass = "h-[520px]",
  onSelectDistrict,
}: Props) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const mapRef = useRef<maplibregl.Map | null>(null);
  const userMarkerRef = useRef<maplibregl.Marker | null>(null);
  const activePopupRef = useRef<maplibregl.Popup | null>(null);
  const [metric, setMetric] = useState<MapMetric>(initialMetric);
  const [basemap, setBasemap] = useState<"osm" | "satellite" | "topo" | "viirs_night" | "offline">("osm");
  const [opacity, setOpacity] = useState<number>(0.68);
  const [showLandslides, setShowLandslides] = useState<boolean>(true);
  const [showGnRisks, setShowGnRisks] = useState<boolean>(true);
  const [showFires, setShowFires] = useState<boolean>(true);
  const [showRivers, setShowRivers] = useState<boolean>(true);
  const [showWatersheds, setShowWatersheds] = useState<boolean>(false);
  const [showPowerAreas, setShowPowerAreas] = useState<boolean>(true);
  const [mapReady, setMapReady] = useState<boolean>(false);
  const [userCoords, setUserCoords] = useState<UserGpsCoords | null>(null);
  const [userRisk, setUserRisk] = useState<UserLocationRiskProfile | null>(null);
  const [showUserBadge, setShowUserBadge] = useState<boolean>(true);
  const [locating, setLocating] = useState<boolean>(false);
  const [locError, setLocError] = useState<string | null>(null);

  const renderUserMarker = (
    map: maplibregl.Map,
    coords: UserGpsCoords,
    risk: UserLocationRiskProfile,
    flyAndOpen: boolean
  ) => {
    if (userMarkerRef.current) {
      userMarkerRef.current.remove();
      userMarkerRef.current = null;
    }
    const el = createUserMarkerElement(risk.overall_risk_level);
    el.addEventListener("click", () => {
      if (activePopupRef.current) {
        activePopupRef.current.remove();
        activePopupRef.current = null;
      }
    });
    const popup = new maplibregl.Popup({ className: "sos-dark-popup", maxWidth: "320px", offset: 14 }).setHTML(
      buildUserLocationPopupHtml(risk)
    );
    const marker = new maplibregl.Marker({ element: el })
      .setLngLat([coords.lon, coords.lat])
      .setPopup(popup)
      .addTo(map);
    userMarkerRef.current = marker;
    if (flyAndOpen) {
      if (activePopupRef.current) {
        activePopupRef.current.remove();
        activePopupRef.current = null;
      }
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
        renderUserMarker(mapRef.current, coords, risk, true);
      }
    } catch (err: any) {
      setLocError(err?.message || "Unable to get location.");
    } finally {
      setLocating(false);
    }
  };

  useEffect(() => {
    setMetric(initialMetric);
  }, [initialMetric]);

  useEffect(() => {
    if (!containerRef.current || mapRef.current) return;

    const yesterdayUtc = new Date(Date.now() - 24 * 3600 * 1000).toISOString().slice(0, 10);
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
            attribution: "© Esri, Maxar, Earthstar Geographics",
          },
          "basemap-topo": {
            type: "raster",
            tiles: ["https://a.tile.opentopomap.org/{z}/{x}/{y}.png"],
            tileSize: 256,
            attribution: "© OpenTopoMap (CC-BY-SA)",
          },
          "basemap-viirs-night": {
            type: "raster",
            tiles: [
              `https://gibs.earthdata.nasa.gov/wmts/epsg3857/best/VIIRS_NOAA20_GapFilled_BRDF_Corrected_DayNightBand_Radiance/default/${yesterdayUtc}/GoogleMapsCompatible_Level8/{z}/{y}/{x}.png`,
            ],
            tileSize: 256,
            maxzoom: 8,
            attribution: "NASA GIBS NOAA-20 VIIRS BRDF-Corrected Black Marble",
          },
        },
        layers: [
          { id: "bg-canvas", type: "background", paint: { "background-color": "#071120" } },
          { id: "layer-osm", type: "raster", source: "basemap-osm", layout: { visibility: "visible" } },
          { id: "layer-satellite", type: "raster", source: "basemap-satellite", layout: { visibility: "none" } },
          { id: "layer-topo", type: "raster", source: "basemap-topo", layout: { visibility: "none" } },
          { id: "layer-viirs-night", type: "raster", source: "basemap-viirs-night", layout: { visibility: "none" } },
        ],
      },
      center: [80.72, 7.85],
      zoom: 6.7,
      minZoom: 5.5,
      maxZoom: 14,
    });

    map.addControl(new maplibregl.NavigationControl(), "top-right");
    map.addControl(new maplibregl.ScaleControl({ maxWidth: 120, unit: "metric" }), "bottom-right");

    map.on("load", () => {
      map.addSource("districts", {
        type: "geojson",
        data: `${API_BASE}/api/v1/map/geojson/districts`,
      });
      map.addSource("rivers", {
        type: "geojson",
        data: `${API_BASE}/api/v1/map/geojson/rivers`,
      });
      map.addSource("watersheds", {
        type: "geojson",
        data: `${API_BASE}/api/v1/map/geojson/watersheds`,
      });
      map.addSource("ditwah", {
        type: "geojson",
        data: `${API_BASE}/api/v1/landslide/inventory?only_landslides=true&limit=1500`,
      });
      map.addSource("fires", {
        type: "geojson",
        data: `${API_BASE}/api/v1/hazards/fires?geojson=true`,
      });
      map.addSource("gn-divisions", {
        type: "geojson",
        data: `${API_BASE}/api/v1/map/geojson/gn_divisions`,
      });
      map.addSource("river-gauges", {
        type: "geojson",
        data: `${API_BASE}/api/v1/hydrology/rivers?geojson=true`,
      });
      map.addSource("power-outage-areas", {
        type: "geojson",
        data: `${API_BASE}/api/v1/hazards/power-outages/areas?include_cloud_mask=false`,
      });

      map.addLayer({
        id: "watersheds-fill",
        type: "fill",
        source: "watersheds",
        layout: { visibility: "none" },
        paint: { "fill-color": "#38bdf8", "fill-opacity": 0.16, "fill-outline-color": "#38bdf8" },
      });

      map.addLayer({
        id: "districts-fill",
        type: "fill",
        source: "districts",
        paint: {
          "fill-color": buildColorExpression(initialMetric),
          "fill-opacity": opacity,
        },
      });

      map.addLayer({
        id: "power-outage-areas-fill",
        type: "fill",
        source: "power-outage-areas",
        paint: {
          "fill-color": [
            "match",
            ["get", "status"],
            "possible_outage_drop", "#ef4444",
            "dimmed_watch", "#f59e0b",
            "#ef4444",
          ],
          "fill-opacity": [
            "match",
            ["get", "status"],
            "possible_outage_drop", 0.52,
            0.36,
          ],
        },
      });

      map.addLayer({
        id: "power-outage-areas-outline",
        type: "line",
        source: "power-outage-areas",
        paint: {
          "line-color": [
            "match",
            ["get", "status"],
            "possible_outage_drop", "#fca5a5",
            "#fcd34d",
          ],
          "line-width": 1.8,
          "line-opacity": 0.92,
        },
      });

      const openSinglePopup = (lngLat: maplibregl.LngLatLike, html: string, maxWidth = "310px") => {
        if (activePopupRef.current) {
          activePopupRef.current.remove();
          activePopupRef.current = null;
        }
        try {
          const uPop = userMarkerRef.current?.getPopup();
          if (uPop && uPop.isOpen()) userMarkerRef.current?.togglePopup();
        } catch {
          // ignore
        }
        activePopupRef.current = new maplibregl.Popup({ className: "sos-dark-popup", maxWidth })
          .setLngLat(lngLat)
          .setHTML(html)
          .addTo(map);
      };

      map.on("click", "power-outage-areas-fill", (e) => {
        const topLayers = ["gn-risk-points", "river-gauges-points", "fires-points"].filter((l) => Boolean(map.getLayer(l)));
        if (topLayers.length > 0 && map.queryRenderedFeatures(e.point, { layers: topLayers }).length > 0) return;
        const f = e.features?.[0];
        if (!f?.properties) return;
        const p = f.properties as Record<string, any>;
        const isBlackout = p.status === "possible_outage_drop";
        const dualTag =
          p.dual_satellite_confirmed === true || p.dual_satellite_confirmed === "true"
            ? `<span style="background:rgba(16,185,129,0.2);color:#a7f3d0;border:1px solid rgba(52,211,153,0.45);padding:1px 6px;border-radius:4px;font-size:10px;font-weight:700">Dual-Sat N20+N21</span>`
            : "";
        const detTime = p.detected_at_slst || (p.viirs_image_date ? `${p.viirs_image_date} (~01:30 AM SLST)` : "—");
        openSinglePopup(
          e.lngLat,
          `<div style="background:#0b1628;color:#f8fafc;padding:10px 12px;border-radius:8px" class="text-xs space-y-1.5">
            <div class="font-semibold text-sm ${isBlackout ? "text-rose-300" : "text-amber-300"} pr-5">${isBlackout ? "Satellite Blackout Area" : "Dimmed Grid Area"} — ${p.gn_division ?? p.district}</div>
            <div class="flex items-center justify-between gap-2 text-slate-300"><span>${p.ds_division ?? "—"} DS • ${p.district ?? "—"}</span>${dualTag}</div>
            <div style="background:rgba(12,74,110,0.45);border:1px solid rgba(56,189,248,0.35);padding:4px 8px;border-radius:6px;display:flex;justify-content:space-between;gap:8px;font-size:11px">
              <span style="color:#bae6fd;font-weight:600">Detected:</span><span style="font-family:monospace;font-weight:700;color:#fff">${detTime}</span>
            </div>
            <div class="grid grid-cols-2 gap-x-3 gap-y-0.5 pt-0.5">
              <span class="text-slate-300">Extracted Area:</span><span class="font-mono text-right text-white">${Number(p.area_km2 ?? 0).toFixed(2)} km²</span>
              <span class="text-slate-300">Light Drop:</span><span class="font-mono text-right ${isBlackout ? "text-rose-300" : "text-amber-300"}">-${p.mean_radiance_drop_pct ?? "—"}% (Peak -${p.peak_radiance_drop_pct ?? "—"}%)</span>
              <span class="text-slate-300">Confidence:</span><span class="font-mono text-right text-emerald-300">${p.outage_confidence_pct ?? "—"}% (Clear ${p.clear_sky_confidence_pct ?? "—"}%)</span>
            </div>
            ${p.affected_gns ? `<div class="text-[11px] text-rose-100 pt-1 border-t border-slate-700"><strong class="text-rose-300">GN Divisions (${p.gn_count ?? "—"}):</strong> ${p.affected_gns}</div>` : ""}
          </div>`,
          "330px"
        );
      });
      map.on("mouseenter", "power-outage-areas-fill", () => {
        map.getCanvas().style.cursor = "pointer";
      });
      map.on("mouseleave", "power-outage-areas-fill", () => {
        map.getCanvas().style.cursor = "";
      });

      map.addLayer({
        id: "districts-line",
        type: "line",
        source: "districts",
        paint: { "line-color": "#94a3b8", "line-width": 1.1, "line-opacity": 0.65 },
      });

      map.addLayer({
        id: "rivers-line",
        type: "line",
        source: "rivers",
        paint: { "line-color": "#38bdf8", "line-width": 2.2, "line-opacity": 0.85 },
      });

      map.addLayer({
        id: "ditwah-points",
        type: "circle",
        source: "ditwah",
        paint: {
          "circle-radius": ["interpolate", ["linear"], ["zoom"], 6, 2.2, 10, 5],
          "circle-color": "#f43f5e",
          "circle-stroke-color": "#fff1f2",
          "circle-stroke-width": 0.6,
          "circle-opacity": 0.82,
        },
      });

      map.addLayer({
        id: "fires-points",
        type: "circle",
        source: "fires",
        paint: {
          "circle-radius": 6,
          "circle-color": "#f97316",
          "circle-stroke-color": "#fef08a",
          "circle-stroke-width": 1.6,
          "circle-opacity": 0.95,
        },
      });

      map.addLayer({
        id: "river-gauges-points",
        type: "circle",
        source: "river-gauges",
        paint: {
          "circle-radius": 5.5,
          "circle-color": [
            "match",
            ["get", "current_stage"],
            "Major Flood", "#dc2626",
            "Minor Flood", "#f97316",
            "Alert", "#facc15",
            "#06b6d4",
          ],
          "circle-stroke-color": "#e0f2fe",
          "circle-stroke-width": 1.4,
          "circle-opacity": 0.92,
        },
      });

      map.on("click", "river-gauges-points", (e) => {
        const topLayers = ["gn-risk-points"].filter((l) => Boolean(map.getLayer(l)));
        if (topLayers.length > 0 && map.queryRenderedFeatures(e.point, { layers: topLayers }).length > 0) return;
        const f = e.features?.[0];
        if (!f?.properties) return;
        const p = f.properties as Record<string, any>;
        openSinglePopup(
          e.lngLat,
          `<div style="background:#0b1628;color:#f8fafc;padding:10px 12px;border-radius:8px" class="text-xs space-y-1">
            <div class="font-semibold text-sm text-cyan-300 pr-5">${p.gauge} Gauge</div>
            <div class="text-slate-300">${p.basin} • ${p.district}</div>
            <div class="grid grid-cols-2 gap-x-3 gap-y-0.5 pt-1">
              <span class="text-slate-300">Water Level:</span><span class="font-mono text-right text-white">${p.water_level_m ?? "—"} m</span>
              <span class="text-slate-300">Current Stage:</span><span class="font-mono text-right text-cyan-300">${p.current_stage}</span>
              <span class="text-slate-300">24h Projected:</span><span class="font-mono text-right text-amber-300">${p.projected_level_24h_m ?? "—"} m (${p.projected_stage_24h})</span>
              <span class="text-slate-300">Alert / Minor / Major:</span><span class="font-mono text-right text-white">${p.alert_level_m ?? "—"} / ${p.minor_flood_m ?? "—"} / ${p.major_flood_m ?? "—"} m</span>
              <span class="text-slate-300">Station Rain:</span><span class="font-mono text-right text-white">${p.station_rain_mm ?? "—"} mm</span>
            </div>
          </div>`,
          "290px"
        );
      });

      map.addLayer({
        id: "gn-risk-points",
        type: "circle",
        source: "gn-divisions",
        paint: {
          "circle-radius": ["interpolate", ["linear"], ["zoom"], 6, 4.5, 10, 8],
          "circle-color": [
            "interpolate",
            ["linear"],
            ["coalesce", ["get", "dynamic_risk_score"], ["get", "static_susceptibility_score"], 0],
            0.1, "#22c55e",
            0.35, "#facc15",
            0.55, "#f97316",
            0.75, "#dc2626",
          ],
          "circle-stroke-color": "#ffffff",
          "circle-stroke-width": 1.4,
          "circle-opacity": 0.92,
        },
      });

      map.on("click", "gn-risk-points", (e) => {
        const f = e.features?.[0];
        if (!f?.properties) return;
        const p = f.properties as Record<string, any>;
        onSelectDistrict?.(p.district);
        openSinglePopup(
          e.lngLat,
          `<div style="background:#0b1628;color:#f8fafc;padding:10px 12px;border-radius:8px" class="text-xs space-y-1">
            <div class="font-semibold text-sm text-amber-300 pr-5">${p.name} GN Division</div>
            <div class="text-slate-300">${p.ds_division} DS • ${p.district} District (${p.area_km2} km²)</div>
            <div class="grid grid-cols-2 gap-x-3 gap-y-0.5 pt-1">
              <span class="text-slate-300">Ensemble Risk:</span><span class="font-mono text-right text-rose-300">${p.dynamic_risk_score != null ? (Number(p.dynamic_risk_score) * 100).toFixed(1) + "%" : "—"} (${p.dynamic_risk_level ?? "N/A"})</span>
              <span class="text-slate-300">Static Susc.:</span><span class="font-mono text-right text-amber-300">${(Number(p.static_susceptibility_score) * 100).toFixed(1)}% (${p.static_susceptibility_level})</span>
              <span class="text-slate-300">Elev / Slope:</span><span class="font-mono text-right text-white">${p.elevation_m} m / ${p.slope_deg}°</span>
              <span class="text-slate-300">48h / 7d Rain:</span><span class="font-mono text-right text-white">${p.rain_48h_mm ?? "—"} / ${p.rain_7d_mm ?? "—"} mm</span>
              <span class="text-slate-300">Soil Moisture:</span><span class="font-mono text-right text-white">${p.sm_rootzone_m3m3 ?? "—"} m³/m³</span>
            </div>
            <div class="text-[10px] text-amber-200 pt-1 border-t border-slate-700">
              Combined ML ensemble estimate (coarse ~11 km rain/moisture). Not an official NBRO warning.
            </div>
          </div>`,
          "310px"
        );
      });
      map.on("mouseenter", "gn-risk-points", () => {
        map.getCanvas().style.cursor = "pointer";
      });
      map.on("mouseleave", "gn-risk-points", () => {
        map.getCanvas().style.cursor = "";
      });

      map.on("click", "districts-fill", (e) => {
        const topLayers = ["gn-risk-points", "river-gauges-points", "fires-points", "power-outage-areas-fill"].filter((l) =>
          Boolean(map.getLayer(l))
        );
        if (topLayers.length > 0 && map.queryRenderedFeatures(e.point, { layers: topLayers }).length > 0) return;
        const f = e.features?.[0];
        if (!f?.properties) return;
        const p = f.properties as Record<string, any>;
        onSelectDistrict?.(p.name);
        openSinglePopup(
          e.lngLat,
          `<div style="background:#0b1628;color:#f8fafc;padding:10px 12px;border-radius:8px" class="text-xs space-y-1">
            <div class="font-semibold text-sm text-sky-300 pr-5">${p.name} District</div>
            <div class="text-slate-300">${p.province} Province • ${p.flood_basin}</div>
            <div class="grid grid-cols-2 gap-x-3 gap-y-0.5 pt-1">
              <span class="text-slate-300">Temp:</span><span class="font-mono text-right text-white">${p.temperature_c ?? "—"} °C</span>
              <span class="text-slate-300">24h Rain:</span><span class="font-mono text-right text-white">${p.rain_24h_mm ?? "—"} mm</span>
              <span class="text-slate-300">7d Rain:</span><span class="font-mono text-right text-white">${p.rain_7d_mm ?? "—"} mm</span>
              <span class="text-slate-300">Soil Moist.:</span><span class="font-mono text-right text-white">${p.sm_rootzone_m3m3 ?? "—"} m³/m³</span>
              <span class="text-slate-300">Static LS:</span><span class="font-mono text-right text-white">${p.static_susceptibility_level ?? "—"}</span>
              <span class="text-slate-300">Dynamic LS:</span><span class="font-mono text-right text-white">${p.dynamic_risk_level ?? "—"}</span>
              <span class="text-slate-300">Flood Susc.:</span><span class="font-mono text-right text-white">${p.terrain_susceptibility_level ?? "—"}</span>
              <span class="text-slate-300">Ditwah Events:</span><span class="font-mono text-right text-white">${p.historical_ditwah_landslides ?? 0}</span>
            </div>
          </div>`,
          "290px"
        );
      });

      map.on("mouseenter", "districts-fill", () => {
        map.getCanvas().style.cursor = "pointer";
      });
      map.on("mouseleave", "districts-fill", () => {
        map.getCanvas().style.cursor = "";
      });

      setMapReady(true);

      const cached = loadCachedUserLocation();
      if (cached) {
        setUserCoords(cached);
        fetchUserLocationRisk(cached.lat, cached.lon)
          .then((risk) => {
            if (!mapRef.current) return;
            setUserRisk(risk);
            renderUserMarker(mapRef.current, cached, risk, false);
          })
          .catch(() => {});
      }
    });

    mapRef.current = map;
    return () => {
      if (userMarkerRef.current) {
        userMarkerRef.current.remove();
        userMarkerRef.current = null;
      }
      map.remove();
      mapRef.current = null;
    };
  }, []);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !mapReady) return;
    if (map.getLayer("districts-fill")) {
      map.setPaintProperty("districts-fill", "fill-color", buildColorExpression(metric));
      map.setPaintProperty("districts-fill", "fill-opacity", opacity);
    }
  }, [metric, opacity, mapReady]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !mapReady) return;
    if (map.getLayer("ditwah-points")) {
      map.setLayoutProperty("ditwah-points", "visibility", showLandslides ? "visible" : "none");
    }
    if (map.getLayer("gn-risk-points")) {
      map.setLayoutProperty("gn-risk-points", "visibility", showGnRisks ? "visible" : "none");
    }
    if (map.getLayer("fires-points")) {
      map.setLayoutProperty("fires-points", "visibility", showFires ? "visible" : "none");
    }
    if (map.getLayer("rivers-line")) {
      map.setLayoutProperty("rivers-line", "visibility", showRivers ? "visible" : "none");
    }
    if (map.getLayer("watersheds-fill")) {
      map.setLayoutProperty("watersheds-fill", "visibility", showWatersheds ? "visible" : "none");
    }
    if (map.getLayer("power-outage-areas-fill")) {
      map.setLayoutProperty("power-outage-areas-fill", "visibility", showPowerAreas ? "visible" : "none");
    }
    if (map.getLayer("power-outage-areas-outline")) {
      map.setLayoutProperty("power-outage-areas-outline", "visibility", showPowerAreas ? "visible" : "none");
    }
    if (map.getLayer("layer-osm")) {
      map.setLayoutProperty("layer-osm", "visibility", basemap === "osm" ? "visible" : "none");
    }
    if (map.getLayer("layer-satellite")) {
      map.setLayoutProperty("layer-satellite", "visibility", basemap === "satellite" ? "visible" : "none");
    }
    if (map.getLayer("layer-topo")) {
      map.setLayoutProperty("layer-topo", "visibility", basemap === "topo" ? "visible" : "none");
    }
    if (map.getLayer("layer-viirs-night")) {
      map.setLayoutProperty("layer-viirs-night", "visibility", basemap === "viirs_night" ? "visible" : "none");
    }
  }, [showLandslides, showGnRisks, showFires, showRivers, showWatersheds, showPowerAreas, basemap, mapReady]);

  const activeMeta = METRIC_META[metric];

  return (
    <div className="relative rounded-xl overflow-hidden border border-slate-800 bg-slate-950">
      <div ref={containerRef} className={`w-full ${heightClass}`} />

      {/* Layer & Opacity Control Panel */}
      <div className="absolute top-3 left-3 z-10 w-72 rounded-xl bg-slate-950/90 backdrop-blur-md border border-slate-800 p-3 text-xs shadow-xl space-y-2.5">
        <div className="font-semibold text-slate-100 flex items-center justify-between gap-2">
          <span>National Map Layers</span>
          <button
            type="button"
            onClick={handleLocateMe}
            disabled={locating}
            className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-sky-500/20 hover:bg-sky-500/30 disabled:opacity-50 text-sky-200 border border-sky-400/45 text-[10px] font-semibold transition"
            title="Pin your GPS location and inspect your risk"
          >
            <Crosshair className="w-3 h-3" />
            {locating ? "Locating..." : "My Location"}
          </button>
        </div>
        {locError && <div className="text-[10px] text-rose-300">{locError}</div>}

        <div>
          <label className="text-slate-400 block mb-1">Basemap (No API Key Required)</label>
          <select
            value={basemap}
            onChange={(e) => setBasemap(e.target.value as any)}
            className="w-full rounded-lg bg-slate-900 border border-slate-700 px-2 py-1.5 text-slate-100 text-xs focus:outline-none focus:border-sky-500"
          >
            <option value="osm">OpenStreetMap (Standard)</option>
            <option value="satellite">Satellite Imagery (Esri)</option>
            <option value="topo">Terrain / Topo (OpenTopoMap)</option>
            <option value="viirs_night">NASA VIIRS Nighttime Lights (Live)</option>
            <option value="offline">Dark Vector Canvas (Offline)</option>
          </select>
        </div>

        <div>
          <label className="text-slate-400 block mb-1">District Choropleth Metric</label>
          <select
            value={metric}
            onChange={(e) => setMetric(e.target.value as MapMetric)}
            className="w-full rounded-lg bg-slate-900 border border-slate-700 px-2 py-1.5 text-slate-100 text-xs focus:outline-none focus:border-sky-500"
          >
            {Object.entries(METRIC_META).map(([k, v]) => (
              <option key={k} value={k}>
                {v.label}
              </option>
            ))}
          </select>
        </div>

        <div>
          <div className="flex justify-between text-slate-400 mb-1">
            <span>Layer Opacity</span>
            <span className="font-mono text-slate-200">{Math.round(opacity * 100)}%</span>
          </div>
          <input
            type="range"
            min={0.15}
            max={0.95}
            step={0.05}
            value={opacity}
            onChange={(e) => setOpacity(parseFloat(e.target.value))}
            className="w-full accent-sky-500"
          />
        </div>

        <div className="space-y-1 pt-1 border-t border-slate-800">
          <label className="flex items-center gap-2 cursor-pointer text-slate-200">
            <input
              type="checkbox"
              checked={showGnRisks}
              onChange={(e) => setShowGnRisks(e.target.checked)}
              className="accent-amber-400"
            />
            <span className="inline-block w-2.5 h-2.5 rounded-full bg-amber-400 border border-white" />
            Grama Niladhari ML Risk (RF+XGB)
          </label>
          <label className="flex items-center gap-2 cursor-pointer text-slate-200">
            <input
              type="checkbox"
              checked={showLandslides}
              onChange={(e) => setShowLandslides(e.target.checked)}
              className="accent-rose-500"
            />
            <span className="inline-block w-2 h-2 rounded-full bg-rose-500" />
            Cyclone Ditwah Landslides (QC)
          </label>
          <label className="flex items-center gap-2 cursor-pointer text-slate-200">
            <input
              type="checkbox"
              checked={showFires}
              onChange={(e) => setShowFires(e.target.checked)}
              className="accent-orange-500"
            />
            <span className="inline-block w-2.5 h-2.5 rounded-full bg-orange-500 border border-yellow-200" />
            NASA FIRMS Active Fires (24h)
          </label>
          <label className="flex items-center gap-2 cursor-pointer text-slate-200">
            <input
              type="checkbox"
              checked={showRivers}
              onChange={(e) => setShowRivers(e.target.checked)}
              className="accent-sky-400"
            />
            <span className="inline-block w-3 h-0.5 bg-sky-400" />
            Major River Networks
          </label>
          <label className="flex items-center gap-2 cursor-pointer text-slate-200">
            <input
              type="checkbox"
              checked={showWatersheds}
              onChange={(e) => setShowWatersheds(e.target.checked)}
              className="accent-cyan-400"
            />
            <span className="inline-block w-2.5 h-2.5 border border-cyan-400 bg-cyan-400/20" />
            Major Watersheds
          </label>
          <label className="flex items-center gap-2 cursor-pointer text-slate-200">
            <input
              type="checkbox"
              checked={showPowerAreas}
              onChange={(e) => setShowPowerAreas(e.target.checked)}
              className="accent-red-500"
            />
            <span className="inline-block w-2.5 h-2.5 border border-red-300 bg-red-500/55" />
            Satellite Blackout Areas (VIIRS 610m)
          </label>
        </div>
      </div>

      {/* Dynamic Legend */}
      <div className="absolute bottom-3 left-3 z-10 max-w-xs rounded-xl bg-slate-950/90 backdrop-blur-md border border-slate-800 p-3 text-xs shadow-xl">
        <div className="font-semibold text-slate-100 mb-1.5">
          {activeMeta.label} ({activeMeta.unit})
        </div>
        <div className="flex items-center gap-1">
          {activeMeta.stops.map(([val, color]) => (
            <div key={val} className="flex-1 text-center">
              <div className="h-2.5 rounded-sm" style={{ backgroundColor: color }} />
              <div className="text-[10px] font-mono text-slate-400 mt-0.5">{val}</div>
            </div>
          ))}
        </div>
        <div className="text-[10px] text-slate-400 mt-1.5 leading-snug">{activeMeta.note}</div>
      </div>

      {showUserBadge && userRisk && (
        <UserLocationRiskBadge
          risk={userRisk}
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
    </div>
  );
}
