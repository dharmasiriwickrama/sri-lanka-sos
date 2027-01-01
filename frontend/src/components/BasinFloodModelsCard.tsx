"use client";

import React, { useEffect, useRef, useState } from "react";
import { AlertTriangle, Building2, Clock, Crosshair, GitBranch, Layers, MapPin, Radio, ShieldCheck, Waves, X } from "lucide-react";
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

function escapeHtml(value: unknown): string {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

type StageKey = "minor_flood_2m" | "major_flood_4m" | "critical_flood_6m";
type ViewMode = "live" | StageKey;
type ModalStageMode = "live_per_reach" | StageKey;
type TabMode = "corridors" | "basins";

const STAGE_LABELS: Record<StageKey, { short: string; badge: string; fill: string; stroke: string }> = {
  minor_flood_2m: { short: "Minor Flood", badge: "bg-sky-500/20 text-sky-300 border-sky-500/40", fill: "#38bdf8", stroke: "#0284c7" },
  major_flood_4m: { short: "Major Flood", badge: "bg-blue-500/20 text-blue-300 border-blue-500/40", fill: "#2563eb", stroke: "#1d4ed8" },
  critical_flood_6m: { short: "Critical Flood", badge: "bg-indigo-500/25 text-indigo-200 border-indigo-400/50", fill: "#4f46e5", stroke: "#312e81" },
};

let cachedExpresswaysGeoJson: any | null = null;
async function loadExpresswaysGeoJsonOnce(): Promise<any> {
  if (cachedExpresswaysGeoJson) return cachedExpresswaysGeoJson;
  try {
    const gj = await apiGet("/api/v1/hydrology/expressways");
    if (gj && Array.isArray(gj.features)) {
      cachedExpresswaysGeoJson = gj;
      return gj;
    }
  } catch {
    // non-fatal
  }
  return { type: "FeatureCollection", features: [] };
}

interface Props {
  basinModels: any;
}

export default function BasinFloodModelsCard({ basinModels }: Props) {
  const [activeTab, setActiveTab] = useState<TabMode>("corridors");
  const [viewMode, setViewMode] = useState<ViewMode>("live");
  const [basinSearch, setBasinSearch] = useState<string>("");
  const [mapStage, setMapStage] = useState<ModalStageMode>("major_flood_4m");
  const [selectedBasin, setSelectedBasin] = useState<any | null>(null);
  const [selectedCorridor, setSelectedCorridor] = useState<any | null>(null);
  const [geojsonLoading, setGeojsonLoading] = useState(false);
  const [geojsonError, setGeojsonError] = useState<string | null>(null);
  const [liveCorridorNormalNotice, setLiveCorridorNormalNotice] = useState<string | null>(null);
  const [modalAheadGns, setModalAheadGns] = useState<any[]>([]);
  const [modalAheadIsLive, setModalAheadIsLive] = useState<boolean>(false);
  const [modalAheadLoading, setModalAheadLoading] = useState<boolean>(false);
  const [modalAheadFilter, setModalAheadFilter] = useState<any | null>(null);
  const [includeNonResidential, setIncludeNonResidential] = useState<boolean>(false);
  const [highConfidenceOnly, setHighConfidenceOnly] = useState<boolean>(false);
  const [userCoords, setUserCoords] = useState<UserGpsCoords | null>(null);
  const [userRisk, setUserRisk] = useState<UserLocationRiskProfile | null>(null);
  const [showUserBadge, setShowUserBadge] = useState<boolean>(true);
  const [locating, setLocating] = useState<boolean>(false);
  const [locError, setLocError] = useState<string | null>(null);
  const mapContainerRef = useRef<HTMLDivElement | null>(null);
  const mapRef = useRef<any>(null);
  const maplibreRef = useRef<any>(null);
  const activePopupRef = useRef<any>(null);
  const userMarkerRef = useRef<any>(null);

  const renderUserMarkerOnHandMap = (
    maplibregl: any,
    map: any,
    coords: UserGpsCoords,
    risk: UserLocationRiskProfile,
    flyAndOpen: boolean
  ) => {
    if (userMarkerRef.current) {
      userMarkerRef.current.remove();
      userMarkerRef.current = null;
    }
    const el = createUserMarkerElement(risk.overall_risk_level);
    const popup = new maplibregl.Popup({ className: "sos-dark-popup", maxWidth: "320px", offset: 14 }).setHTML(
      buildUserLocationPopupHtml(risk, "hand_30m")
    );
    const marker = new maplibregl.Marker({ element: el })
      .setLngLat([coords.lon, coords.lat])
      .setPopup(popup)
      .addTo(map);
    userMarkerRef.current = marker;
    if (flyAndOpen) {
      map.flyTo({ center: [coords.lon, coords.lat], zoom: risk.in_sri_lanka ? 13 : 6, duration: 700 });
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
      if (mapRef.current && maplibreRef.current) {
        renderUserMarkerOnHandMap(maplibreRef.current, mapRef.current, coords, risk, true);
      }
    } catch (err: any) {
      setLocError(err?.message || "Unable to get location.");
    } finally {
      setLocating(false);
    }
  };

  const basins: any[] = basinModels?.basins || [];
  const corridors: any[] = basinModels?.river_corridors || [];

  const isModalOpen = Boolean(selectedBasin || selectedCorridor);

  const buildGnPopupHtml = (gn: any, isLive: boolean) => {
    const badgeBg = Number(gn.eta_hours_min ?? 99) <= 1 ? "#e11d48" : Number(gn.eta_hours_min ?? 99) <= 6 ? "#d97706" : "#0284c7";
    const builtTxt = gn.builtup_pct != null ? `${Number(gn.builtup_pct).toFixed(0)}% built-up` : "";
    const expTxt = gn.exposure_class ? `${escapeHtml(gn.exposure_class)}${builtTxt ? ` (${builtTxt})` : ""}` : "";
    const bundWarn =
      gn.bund_status === "Bund Overtop Risk"
        ? `<div style="margin-top:5px;padding:3px 7px;border-radius:4px;background:rgba(245,158,11,0.22);border:1px solid rgba(245,158,11,0.55);color:#fde68a;font-size:10px;font-weight:700">⚠ Bund Overtop Risk (${escapeHtml(gn.polder_name || "Flood Bund")})</div>`
        : "";
    const originText =
      gn.eta_origin_label ||
      (gn.eta_origin_location
        ? `From ${gn.eta_origin_location} (${gn.distance_from_gauge_km} km away)`
        : gn.gauge
        ? `From ${gn.gauge} Gauge (${gn.distance_from_gauge_km} km away)`
        : `From Reach Reference (${gn.distance_from_gauge_km} km away)`);
    return `<div style="font-family:system-ui,-apple-system,sans-serif;font-size:12px;background:#0b1628;color:#f8fafc;line-height:1.5;min-width:235px;padding:10px 12px;border-radius:8px">
      <div style="font-weight:800;font-size:13px;color:#ffffff;margin-bottom:2px;padding-right:22px">${escapeHtml(gn.gn_division)}</div>
      <div style="font-size:11px;color:#7dd3fc;font-weight:600;margin-bottom:6px">${escapeHtml(gn.ds_division)} DS • ${escapeHtml(gn.district)}</div>
      <div style="display:inline-block;padding:3px 8px;border-radius:5px;background:${badgeBg};color:#ffffff;font-weight:700;font-size:11px;margin-bottom:6px">
        ${isLive ? "ETA:" : "Est. ETA:"} ${escapeHtml(gn.eta_label)} (${escapeHtml(gn.eta_clock_slst)})
      </div>
      <div style="font-size:11px;color:#fde68a;margin-bottom:2px"><b style="color:#ffffff">Counted From:</b> ${escapeHtml(originText)}</div>
      <div style="font-size:11px;color:#f1f5f9"><b style="color:#ffffff">Basis:</b> ${escapeHtml(gn.arrival_basis)}</div>
      ${expTxt ? `<div style="font-size:11px;color:#a7f3d0;margin-top:2px"><b style="color:#ffffff">Exposure:</b> ${expTxt}${gn.population ? ` • Pop ~${Number(gn.population).toLocaleString()}` : ""}</div>` : ""}
      <div style="font-size:11px;color:#e2e8f0;margin-top:3px">
        30m HAND: <b style="color:#7dd3fc">${escapeHtml(gn.hand_30m_m)}m</b> • Gauge dist: <b style="color:#ffffff">${escapeHtml(gn.distance_from_gauge_km)} km</b>
      </div>
      ${bundWarn}
      ${gn.reach_name ? `<div style="font-size:10px;color:#cbd5e1;margin-top:5px;border-top:1px solid #334155;padding-top:4px">${escapeHtml(gn.reach_name)}${gn.gauge ? ` (${escapeHtml(gn.gauge)})` : ""}</div>` : ""}
    </div>`;
  };

  const focusGnOnMap = (gn: any) => {
    const map = mapRef.current;
    const maplibregl = maplibreRef.current;
    if (!map || !maplibregl || gn?.lon == null || gn?.lat == null) return;
    if (activePopupRef.current) {
      activePopupRef.current.remove();
      activePopupRef.current = null;
    }
    map.flyTo({ center: [Number(gn.lon), Number(gn.lat)], zoom: Math.max(map.getZoom(), 13), duration: 500 });
    mapContainerRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
    activePopupRef.current = new maplibregl.Popup({ className: "sos-dark-popup", maxWidth: "320px" })
      .setLngLat([Number(gn.lon), Number(gn.lat)])
      .setHTML(buildGnPopupHtml(gn, modalAheadIsLive))
      .addTo(map);
  };

  useEffect(() => {
    if (!isModalOpen || !mapContainerRef.current) return;
    let cancelled = false;
    let aheadIsLiveNow = false;
    setGeojsonLoading(true);
    setModalAheadLoading(true);
    setGeojsonError(null);
    setLiveCorridorNormalNotice(null);
    setModalAheadGns([]);
    setModalAheadIsLive(false);
    setModalAheadFilter(null);

    const buildGnCollection = (gns: any[]) => ({
      type: "FeatureCollection" as const,
      features: gns
        .filter((gn) => gn.lat != null && gn.lon != null)
        .map((gn) => ({
          type: "Feature" as const,
          geometry: {
            type: "Point" as const,
            coordinates: [Number(gn.lon), Number(gn.lat)],
          },
          properties: {
            gn_code: gn.gn_code,
            gn_division: gn.gn_division,
            ds_division: gn.ds_division,
            district: gn.district,
            hand_30m_m: gn.hand_30m_m,
            distance_from_gauge_km: gn.distance_from_gauge_km,
            eta_hours_min: Number(gn.eta_hours_min ?? 0),
            eta_hours_max: Number(gn.eta_hours_max ?? 0),
            eta_label: gn.eta_label,
            eta_clock_slst: gn.eta_clock_slst,
            eta_origin_location: gn.eta_origin_location || "",
            eta_origin_label: gn.eta_origin_label || "",
            arrival_basis: gn.arrival_basis,
            reach_name: gn.reach_name || "",
            gauge: gn.gauge || "",
            builtup_pct: gn.builtup_pct,
            population: gn.population,
            exposure_class: gn.exposure_class || "",
            bund_status: gn.bund_status || "",
            polder_name: gn.polder_name || "",
          },
        })),
    });

    (async () => {
      try {
        const maplibregl = (await import("maplibre-gl")).default;
        if (cancelled || !mapContainerRef.current) return;
        maplibreRef.current = maplibregl;

        const emptyFc: any = { type: "FeatureCollection", features: [] };
        const bbox: [number, number, number, number] =
          selectedCorridor?.bbox_wgs84 || selectedBasin?.bbox_wgs84 || [79.8, 6.0, 81.8, 9.8];
        const [west, south, east, north] = bbox;
        const nonResParam = includeNonResidential ? "true" : "false";

        // 1. Mount MapLibre map IMMEDIATELY so OSM basemap renders in <100ms without waiting on backend GeoJSON/GN calls
        if (mapRef.current) {
          mapRef.current.remove();
          mapRef.current = null;
        }
        const map = new maplibregl.Map({
          container: mapContainerRef.current,
          style: {
            version: 8,
            sources: {
              osm: {
                type: "raster",
                tiles: ["https://tile.openstreetmap.org/{z}/{x}/{y}.png"],
                tileSize: 256,
                attribution: "© OpenStreetMap contributors",
              },
            },
            layers: [{ id: "osm-tiles", type: "raster", source: "osm" }],
          },
          center: [(west + east) / 2, (south + north) / 2],
          zoom: selectedCorridor ? 10 : 11,
        });
        mapRef.current = map;
        map.addControl(new maplibregl.NavigationControl(), "top-right");

        const mapReady = new Promise<void>((resolve) => {
          map.on("load", () => {
            if (cancelled) {
              resolve();
              return;
            }
            map.resize();
            const fallbackStyle = STAGE_LABELS[mapStage === "live_per_reach" ? "major_flood_4m" : mapStage];
            map.addSource("hand-flood", { type: "geojson", data: emptyFc });
            map.addLayer({
              id: "hand-flood-fill",
              type: "fill",
              source: "hand-flood",
              paint: {
                "fill-color": [
                  "match",
                  ["get", "depth_band"],
                  "ankle_knee",
                  "#38bdf8",
                  "waist_chest",
                  "#2563eb",
                  "severe",
                  "#9333ea",
                  fallbackStyle.fill,
                ],
                "fill-opacity": [
                  "case",
                  ["==", ["get", "confidence_tier"], "Secondary (Terrain Envelope)"],
                  0.24,
                  [
                    "match",
                    ["get", "depth_band"],
                    "ankle_knee",
                    0.46,
                    "waist_chest",
                    0.60,
                    "severe",
                    0.72,
                    0.52,
                  ],
                ],
              },
            });
            map.addLayer({
              id: "hand-flood-line",
              type: "line",
              source: "hand-flood",
              paint: {
                "line-color": [
                  "match",
                  ["get", "depth_band"],
                  "severe",
                  "#dc2626",
                  "waist_chest",
                  "#1d4ed8",
                  fallbackStyle.stroke,
                ],
                "line-width": [
                  "case",
                  ["==", ["get", "confidence_tier"], "Secondary (Terrain Envelope)"],
                  0.7,
                  1.3,
                ],
                "line-opacity": [
                  "case",
                  ["==", ["get", "confidence_tier"], "Secondary (Terrain Envelope)"],
                  0.45,
                  0.92,
                ],
              },
            });
            if (highConfidenceOnly) {
              const hcFilter: any = ["==", ["get", "confidence_tier"], "High (SAR/JRC Confirmed)"];
              map.setFilter("hand-flood-fill", hcFilter);
              map.setFilter("hand-flood-line", hcFilter);
            }

            // Elevated Sri Lanka Expressway Mainlines (E01-E04/E06 highway=motorway only; interchange ramps stay unmasked)
            map.addSource("elevated-expressways", { type: "geojson", data: emptyFc });
            map.addLayer({
              id: "elevated-expressways-casing",
              type: "line",
              source: "elevated-expressways",
              layout: { "line-join": "round", "line-cap": "round" },
              paint: {
                "line-color": "#0f172a",
                "line-width": ["interpolate", ["linear"], ["zoom"], 8, 3.0, 12, 5.5, 15, 8.0],
                "line-opacity": 0.92,
              },
            });
            map.addLayer({
              id: "elevated-expressways-deck",
              type: "line",
              source: "elevated-expressways",
              layout: { "line-join": "round", "line-cap": "round" },
              paint: {
                "line-color": "#fbbf24",
                "line-width": ["interpolate", ["linear"], ["zoom"], 8, 1.6, 12, 3.0, 15, 4.8],
                "line-opacity": 0.95,
              },
            });
            map.on("click", "elevated-expressways-deck", (e: any) => {
              const gnHit = map.queryRenderedFeatures(e.point, { layers: ["ahead-gn-circles"] });
              if (gnHit && gnHit.length > 0) return;
              const props = e.features?.[0]?.properties || {};
              if (activePopupRef.current) activePopupRef.current.remove();
              activePopupRef.current = new maplibregl.Popup({ className: "sos-dark-popup", maxWidth: "310px" })
                .setLngLat(e.lngLat)
                .setHTML(
                  `<div style="font-family:system-ui,-apple-system,sans-serif;font-size:12px;background:#0b1628;color:#f8fafc;line-height:1.45;padding:10px 12px;border-radius:8px">
                    <div style="font-weight:800;color:#fbbf24;margin-bottom:3px;padding-right:22px">${escapeHtml(props.name || "Elevated Expressway")}</div>
                    <div style="font-size:11px;color:#e2e8f0;margin-bottom:5px">${escapeHtml(props.design_clearance_note || "Raised embankment/viaduct mainline (~3–8m above floodplain). Low-lying interchange ramps & town access roads remain UNMASKED and may flood.")}</div>
                    <div style="font-size:10px;color:#93c5fd;border-top:1px solid #334155;padding-top:4px">Verify interchange open/closed status with RDA (1969) / DMC (117).</div>
                  </div>`
                )
                .addTo(map);
            });
            map.on("mouseenter", "elevated-expressways-deck", () => {
              map.getCanvas().style.cursor = "pointer";
            });
            map.on("mouseleave", "elevated-expressways-deck", () => {
              map.getCanvas().style.cursor = "";
            });

            // Ahead Flooding GN Divisions with ETA markers (populated independently as soon as /affected-gns returns)
            map.addSource("ahead-gns", { type: "geojson", data: emptyFc });
            map.addLayer({
              id: "ahead-gn-circles",
              type: "circle",
              source: "ahead-gns",
              paint: {
                "circle-radius": 6.0,
                "circle-color": [
                  "case",
                  ["<=", ["get", "eta_hours_min"], 1.0],
                  "#f43f5e",
                  ["<=", ["get", "eta_hours_min"], 6.0],
                  "#f59e0b",
                  "#06b6d4",
                ],
                "circle-stroke-color": "#ffffff",
                "circle-stroke-width": 1.6,
                "circle-opacity": 0.95,
              },
            });

            map.on("click", "ahead-gn-circles", (e: any) => {
              const feat = e.features?.[0];
              if (!feat) return;
              const props = feat.properties || {};
              const coords = feat.geometry?.coordinates || [e.lngLat.lng, e.lngLat.lat];
              if (activePopupRef.current) activePopupRef.current.remove();
              activePopupRef.current = new maplibregl.Popup({ className: "sos-dark-popup", maxWidth: "320px" })
                .setLngLat(coords)
                .setHTML(buildGnPopupHtml(props, aheadIsLiveNow))
                .addTo(map);
            });
            map.on("mouseenter", "ahead-gn-circles", () => {
              map.getCanvas().style.cursor = "pointer";
            });
            map.on("mouseleave", "ahead-gn-circles", () => {
              map.getCanvas().style.cursor = "";
            });

            map.on("click", "hand-flood-fill", (e: any) => {
              const topHit = map.queryRenderedFeatures(e.point, { layers: ["ahead-gn-circles", "elevated-expressways-deck"] });
              if (topHit && topHit.length > 0) return;
              const props = e.features?.[0]?.properties || {};
              const rangeTxt = props.depth_range_m || fallbackStyle.short;
              const guidance =
                props.safety_guidance || "Potential flood inundation zone. Follow official DMC (117) guidance.";
              const conf = props.confidence_tier || "30m Bare-Earth FABDEM HAND";
              const areaTxt = props.area_km2 != null ? `${Number(props.area_km2).toFixed(2)} km²` : "";
              const reachHeader = props.reach_name
                ? `<div style="font-size:11px;color:#7dd3fc;font-weight:700;margin-bottom:3px;padding-right:22px">${escapeHtml(props.reach_name)} (${escapeHtml(props.live_gauge || "Local Gauge")}: ${escapeHtml(props.live_status || "Normal")})</div>`
                : "";
              if (activePopupRef.current) activePopupRef.current.remove();
              activePopupRef.current = new maplibregl.Popup({ className: "sos-dark-popup", maxWidth: "310px" })
                .setLngLat(e.lngLat)
                .setHTML(
                  `<div style="font-family:system-ui,-apple-system,sans-serif;font-size:12px;background:#0b1628;color:#f8fafc;line-height:1.45;padding:10px 12px;border-radius:8px">
                    ${reachHeader}
                    <div style="font-weight:800;color:#ffffff;margin-bottom:3px;padding-right:20px">Flood Depth: ${escapeHtml(rangeTxt)}</div>
                    <div style="color:#f1f5f9;margin-bottom:5px">${escapeHtml(guidance)}</div>
                    <div style="font-size:11px;color:#cbd5e1;border-top:1px solid #334155;padding-top:4px">Confidence: <b style="color:#7dd3fc">${escapeHtml(conf)}</b>${areaTxt ? ` • Band area: ${areaTxt}` : ""}</div>
                  </div>`
                )
                .addTo(map);
            });
            map.on("mouseenter", "hand-flood-fill", () => {
              map.getCanvas().style.cursor = "pointer";
            });
            map.on("mouseleave", "hand-flood-fill", () => {
              map.getCanvas().style.cursor = "";
            });

            map.fitBounds(
              [
                [west, south],
                [east, north],
              ],
              { padding: 28, duration: 350 }
            );

            const cached = loadCachedUserLocation();
            if (cached) {
              setUserCoords(cached);
              fetchUserLocationRisk(cached.lat, cached.lon)
                .then((risk) => {
                  if (cancelled || !mapRef.current) return;
                  setUserRisk(risk);
                  renderUserMarkerOnHandMap(maplibregl, mapRef.current, cached, risk, false);
                })
                .catch(() => {});
            }
            resolve();
          });
        });

        // 2. Load Expressways overlay independently
        loadExpresswaysGeoJsonOnce()
          .then(async (expGj) => {
            await mapReady;
            if (cancelled || !mapRef.current) return;
            const src: any = mapRef.current.getSource("elevated-expressways");
            if (src && expGj) src.setData(expGj);
          })
          .catch(() => {});

        // 3. Stream 30m HAND flood polygons AND Ahead Flooding GNs independently in parallel (never block one on the other!)
        if (selectedCorridor) {
          const gaugesList: any[] = selectedCorridor.gauges || [];
          const fetchTasks: Promise<any>[] = [];
          for (const g of gaugesList) {
            const targetStage: StageKey | null =
              mapStage === "live_per_reach"
                ? ((g.active_stage_key || g.alert_stage_key) as StageKey) || null
                : mapStage;
            if (!targetStage) continue;
            fetchTasks.push(
              apiGet(`/api/v1/hydrology/basin-models/${encodeURIComponent(g.reach_key)}/geojson?stage=${targetStage}`)
                .then((gj) => ({ gj, g, stage: targetStage }))
                .catch(() => null)
            );
          }

          const gnsTask = apiGet(
            `/api/v1/hydrology/river-corridors/${encodeURIComponent(selectedCorridor.corridor_key)}/affected-gns?stage=${mapStage}&limit=45&include_non_residential=${nonResParam}`
          )
            .then(async (gnsRes) => {
              if (cancelled) return;
              const items = gnsRes?.items || [];
              aheadIsLiveNow = Boolean(gnsRes?.has_active_alert);
              setModalAheadGns(items);
              setModalAheadIsLive(aheadIsLiveNow);
              setModalAheadFilter(gnsRes?.filter_summary || null);
              setModalAheadLoading(false);
              await mapReady;
              if (cancelled || !mapRef.current) return;
              const src: any = mapRef.current.getSource("ahead-gns");
              if (src) src.setData(buildGnCollection(items));
              if (mapRef.current.getLayer("ahead-gn-circles")) {
                mapRef.current.setPaintProperty("ahead-gn-circles", "circle-radius", aheadIsLiveNow ? 6.5 : 5.5);
              }
            })
            .catch(() => {
              if (!cancelled) setModalAheadLoading(false);
            });

          if (fetchTasks.length === 0 && mapStage === "live_per_reach") {
            setLiveCorridorNormalNotice(
              `All ${selectedCorridor.total_reaches} reaches along ${selectedCorridor.river_name} are currently Normal (below DMC Alert). Click Minor / Major / Critical Flood above to preview the continuous full-river inundation corridor & ahead GN ETAs.`
            );
            setGeojsonLoading(false);
            await gnsTask;
          } else {
            const polyTask = Promise.all(fetchTasks)
              .then(async (results) => {
                if (cancelled) return;
                const allFeatures: any[] = [];
                for (const res of results) {
                  if (!res?.gj?.features) continue;
                  for (const feat of res.gj.features) {
                    allFeatures.push({
                      ...feat,
                      properties: {
                        ...(feat.properties || {}),
                        reach_name: res.g.reach_name,
                        live_gauge: res.g.gauge,
                        live_status: res.g.live_status,
                        reach_stage: STAGE_LABELS[res.stage as StageKey]?.short || res.stage,
                      },
                    });
                  }
                }
                await mapReady;
                if (cancelled || !mapRef.current) return;
                const src: any = mapRef.current.getSource("hand-flood");
                if (src) src.setData({ type: "FeatureCollection", features: allFeatures });
                setGeojsonLoading(false);
              })
              .catch((err: any) => {
                if (!cancelled) {
                  setGeojsonError(err?.message || "Failed to load 30m HAND flood corridor");
                  setGeojsonLoading(false);
                }
              });
            await Promise.all([polyTask, gnsTask]);
          }
        } else if (selectedBasin) {
          const stageToFetch: StageKey = mapStage === "live_per_reach" ? "minor_flood_2m" : mapStage;
          const polyTask = apiGet(
            `/api/v1/hydrology/basin-models/${encodeURIComponent(selectedBasin.basin_key)}/geojson?stage=${stageToFetch}`
          )
            .then(async (gj) => {
              await mapReady;
              if (cancelled || !mapRef.current) return;
              const src: any = mapRef.current.getSource("hand-flood");
              if (src && gj) src.setData(gj);
              setGeojsonLoading(false);
            })
            .catch((err: any) => {
              if (!cancelled) {
                setGeojsonError(err?.message || "Failed to load 30m HAND flood polygon");
                setGeojsonLoading(false);
              }
            });

          const gnsTask = apiGet(
            `/api/v1/hydrology/basin-models/${encodeURIComponent(selectedBasin.basin_key)}/affected-gns?stage=${stageToFetch}&limit=35&include_non_residential=${nonResParam}`
          )
            .then(async (gnsRes) => {
              if (cancelled) return;
              const items = gnsRes?.items || [];
              aheadIsLiveNow = Boolean(gnsRes?.is_live_alert);
              setModalAheadGns(items);
              setModalAheadIsLive(aheadIsLiveNow);
              setModalAheadFilter(gnsRes?.filter_summary || null);
              setModalAheadLoading(false);
              await mapReady;
              if (cancelled || !mapRef.current) return;
              const src: any = mapRef.current.getSource("ahead-gns");
              if (src) src.setData(buildGnCollection(items));
              if (mapRef.current.getLayer("ahead-gn-circles")) {
                mapRef.current.setPaintProperty("ahead-gn-circles", "circle-radius", aheadIsLiveNow ? 6.5 : 5.5);
              }
            })
            .catch(() => {
              if (!cancelled) setModalAheadLoading(false);
            });

          await Promise.all([polyTask, gnsTask]);
        }
      } catch (err: any) {
        if (!cancelled) {
          setGeojsonError(err?.message || "Failed to load 30m HAND flood polygon");
          setGeojsonLoading(false);
          setModalAheadLoading(false);
        }
      }
    })();

    return () => {
      cancelled = true;
      if (userMarkerRef.current) {
        userMarkerRef.current.remove();
        userMarkerRef.current = null;
      }
      if (activePopupRef.current) {
        activePopupRef.current.remove();
        activePopupRef.current = null;
      }
      if (mapRef.current) {
        mapRef.current.remove();
        mapRef.current = null;
      }
    };
  }, [isModalOpen, selectedBasin, selectedCorridor, mapStage, includeNonResidential]);

  // Instant MapLibre filter toggle for High-Confidence SAR/JRC zones without reloading the map
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !map.isStyleLoaded()) return;
    const flt: any = highConfidenceOnly ? ["==", ["get", "confidence_tier"], "High (SAR/JRC Confirmed)"] : null;
    if (map.getLayer("hand-flood-fill")) map.setFilter("hand-flood-fill", flt);
    if (map.getLayer("hand-flood-line")) map.setFilter("hand-flood-line", flt);
  }, [highConfidenceOnly]);

  if (!basins.length) {
    return null;
  }

  const getScenarioByKey = (b: any, key: StageKey) => {
    const list: any[] = b.all_scenarios || [];
    return list.find((s) => s.scenario === key) || list[0] || null;
  };

  const openBasinMap = (b: any) => {
    const activeKey = b.active_hand_scenario?.scenario as StageKey | undefined;
    const projKey = b.projected_24h_hand_scenario?.scenario as StageKey | undefined;
    const targetStage: StageKey =
      viewMode === "live" ? activeKey || projKey || "minor_flood_2m" : viewMode;
    setSelectedCorridor(null);
    setMapStage(targetStage);
    setSelectedBasin(b);
  };

  const openCorridorMap = (c: any) => {
    setSelectedBasin(null);
    if (viewMode === "live") {
      setMapStage(c.active_reaches_count > 0 || c.has_active_alert ? "live_per_reach" : "major_flood_4m");
    } else {
      setMapStage(viewMode);
    }
    setSelectedCorridor(c);
  };

  const closeModal = () => {
    setSelectedBasin(null);
    setSelectedCorridor(null);
  };

  const activeFloodCount = basins.filter((b) => Boolean(b.active_hand_scenario || b.is_flood_alert_active)).length;
  const filteredBasins = basinSearch.trim()
    ? basins.filter((b) => {
        const q = basinSearch.trim().toLowerCase();
        return (
          String(b.name || "").toLowerCase().includes(q) ||
          String(b.basin_key || "").toLowerCase().includes(q) ||
          String(b.reference_gauge || "").toLowerCase().includes(q) ||
          String(b.live_gauge_matched || "").toLowerCase().includes(q)
        );
      })
    : basins;

  const filteredCorridors = basinSearch.trim()
    ? corridors.filter((c) => {
        const q = basinSearch.trim().toLowerCase();
        return (
          String(c.name || "").toLowerCase().includes(q) ||
          String(c.route_summary || "").toLowerCase().includes(q) ||
          String(c.river_name || "").toLowerCase().includes(q)
        );
      })
    : corridors;

  const statusBadgeClass = (status: string) =>
    status.includes("Major") || status.includes("Critical")
      ? "bg-rose-500/20 text-rose-300"
      : status.includes("Minor") || status.includes("Alert")
      ? "bg-amber-500/20 text-amber-300"
      : "bg-emerald-500/15 text-emerald-300";

  return (
    <>
      <section className="lg:col-span-2 rounded-2xl border border-cyan-500/30 bg-slate-900/90 p-5 shadow-lg space-y-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <div className="p-2 rounded-lg bg-cyan-500/15 text-cyan-300">
              <Layers className="w-5 h-5" />
            </div>
            <div>
              <h2 className="text-sm font-semibold text-white flex flex-wrap items-center gap-2">
                30m Bare-Earth FABDEM HAND + Sentinel-1 ML Flood Models (Full Rivers + All 25 Districts)
                <span className="text-[10px] font-mono px-2 py-0.5 rounded-full bg-cyan-500/15 text-cyan-300 border border-cyan-500/30">
                  {corridors.length} Full Rivers • {basins.length} Reaches
                </span>
                {activeFloodCount > 0 ? (
                  <span className="text-[10px] font-mono px-2 py-0.5 rounded-full bg-rose-500/20 text-rose-200 border border-rose-500/40 animate-pulse">
                    {activeFloodCount} Active Flood Stage
                  </span>
                ) : (
                  <span className="text-[10px] font-mono px-2 py-0.5 rounded-full bg-emerald-500/15 text-emerald-300 border border-emerald-500/30">
                    All Normal Now
                  </span>
                )}
              </h2>
              <p className="text-[11px] text-slate-400">
                Bare-Earth FABDEM v1.2 • Flood Bunds • 10-Yr SAR/JRC Calibration • Ocean/Lagoon Mask • Continuous Gauge-Routed Corridors
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            <button
              type="button"
              onClick={() => setViewMode("live")}
              className={`px-2.5 py-1 rounded-lg text-[11px] font-semibold border transition inline-flex items-center gap-1 ${
                viewMode === "live"
                  ? "bg-emerald-500/20 text-emerald-200 border-emerald-400/50"
                  : "bg-slate-950/70 text-slate-400 border-slate-700 hover:text-white"
              }`}
            >
              <Radio className="w-3 h-3" /> Live Now
            </button>
            {(Object.keys(STAGE_LABELS) as StageKey[]).map((sk) => (
              <button
                key={sk}
                type="button"
                onClick={() => setViewMode(sk)}
                className={`px-2.5 py-1 rounded-lg text-[11px] font-semibold border transition ${
                  viewMode === sk
                    ? STAGE_LABELS[sk].badge
                    : "bg-slate-950/70 text-slate-400 border-slate-700 hover:text-white"
                }`}
              >
                Sim: {STAGE_LABELS[sk].short}
              </button>
            ))}
          </div>
        </div>

        {/* View Tabs: Full River Corridors vs Individual District Reaches */}
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="inline-flex rounded-lg bg-slate-950 p-1 border border-slate-800">
            <button
              type="button"
              onClick={() => setActiveTab("corridors")}
              className={`px-3 py-1 rounded-md text-xs font-semibold inline-flex items-center gap-1.5 transition ${
                activeTab === "corridors"
                  ? "bg-cyan-500/20 text-cyan-200 border border-cyan-500/40"
                  : "text-slate-400 hover:text-white"
              }`}
            >
              <GitBranch className="w-3.5 h-3.5" />
              Full River Corridors ({corridors.length})
            </button>
            <button
              type="button"
              onClick={() => setActiveTab("basins")}
              className={`px-3 py-1 rounded-md text-xs font-semibold inline-flex items-center gap-1.5 transition ${
                activeTab === "basins"
                  ? "bg-cyan-500/20 text-cyan-200 border border-cyan-500/40"
                  : "text-slate-400 hover:text-white"
              }`}
            >
              <Layers className="w-3.5 h-3.5" />
              All Districts &amp; Reaches ({basins.length})
            </button>
          </div>

          <input
            value={basinSearch}
            onChange={(e) => setBasinSearch(e.target.value)}
            placeholder={
              activeTab === "corridors"
                ? "Filter river corridors (Kalu, Kelani, Mahaweli, Nilwala, Gin, Maha Oya...)"
                : `Search all ${basins.length} reaches & 25 districts (e.g. Ellagawa, Hanwella, Nawalapitiya, Colombo)...`
            }
            className="flex-1 min-w-[220px] rounded-lg bg-slate-950 border border-slate-700 px-3 py-1.5 text-xs text-white focus:outline-none focus:border-cyan-400"
          />
        </div>

        {activeTab === "corridors" && corridors.length > 0 ? (
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3 max-h-[420px] overflow-y-auto pr-1">
            {filteredCorridors.map((c) => {
              const stageKey: StageKey = viewMode === "live" ? "major_flood_4m" : viewMode;
              const comb = c.combined_scenarios?.[stageKey];
              const uniqueGauges = (c.gauges || []).filter((g: any) => !g.duplicate_gauge);
              return (
                <div
                  key={c.corridor_key}
                  className="rounded-xl border border-slate-800 bg-slate-950/70 p-3.5 flex flex-col justify-between gap-2.5 hover:border-cyan-500/40 transition"
                >
                  <div className="space-y-1.5">
                    <div className="flex items-start justify-between gap-2">
                      <div>
                        <h3 className="text-xs font-bold text-white flex flex-wrap items-center gap-1.5">
                          <Waves className="w-3.5 h-3.5 text-cyan-400 shrink-0" />
                          <span>{c.river_name} — Full River Corridor</span>
                          <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-slate-800 text-cyan-300">
                            {c.total_reaches} reaches
                          </span>
                        </h3>
                        <p className="text-[10px] text-slate-400 mt-0.5">{c.route_summary}</p>
                      </div>
                      <span className={`text-[10px] font-mono px-2 py-0.5 rounded shrink-0 ${statusBadgeClass(c.live_worst_status || "Normal")}`}>
                        {c.active_reaches_count > 0 ? `${c.active_reaches_count} Active` : c.live_worst_status || "Normal"}
                      </span>
                    </div>

                    {/* Per-gauge live pills along this continuous river */}
                    <div className="flex flex-wrap gap-1 pt-0.5">
                      {uniqueGauges.map((g: any) => (
                        <span
                          key={g.reach_key}
                          className={`text-[10px] font-mono px-1.5 py-0.5 rounded border border-slate-800 ${statusBadgeClass(g.live_status || "Normal")}`}
                          title={g.routing_eta_summary || `${g.gauge}: ${g.live_status}`}
                        >
                          {g.gauge}: {g.water_level_m != null ? `${Number(g.water_level_m).toFixed(2)}m` : g.live_status}
                        </span>
                      ))}
                    </div>

                    {uniqueGauges.some((g: any) => g.routing_eta_summary) && (
                      <div className="text-[10px] font-mono text-amber-300">
                        ⚡ {uniqueGauges.find((g: any) => g.routing_eta_summary)?.routing_eta_summary}
                      </div>
                    )}

                    {/* ECMWF GloFAS v4 7-Day Ensemble River Discharge Lead-Time Outlook */}
                    {c.glofas_7day && (
                      <div className="rounded-lg border border-slate-800 bg-slate-900/80 px-2.5 py-1.5 space-y-1">
                        <div className="flex flex-wrap items-center justify-between gap-1.5 text-[10px] font-mono">
                          <span className="text-slate-300">
                            7d GloFAS:{" "}
                            <b className="text-cyan-300">{c.glofas_7day.discharge_today_m3s}</b>
                            {" → Peak "}
                            <b className="text-white">{c.glofas_7day.peak_7d_m3s} m³/s</b>
                            <span className="text-slate-400">
                              {" "}
                              ({String(c.glofas_7day.peak_7d_date || "").slice(5)} • {c.glofas_7day.trend_7d})
                            </span>
                          </span>
                          <span
                            className={`px-1.5 py-0.5 rounded text-[9px] font-semibold ${
                              String(c.glofas_7day.return_period_outlook || "").includes("20-Yr") ||
                              String(c.glofas_7day.return_period_outlook || "").includes("5-Yr")
                                ? "bg-rose-500/20 text-rose-200 border border-rose-400/40"
                                : String(c.glofas_7day.return_period_outlook || "").includes("2-Yr") ||
                                  String(c.glofas_7day.return_period_outlook || "").includes("Elevated")
                                ? "bg-amber-500/20 text-amber-200 border border-amber-400/40"
                                : "bg-emerald-500/15 text-emerald-300"
                            }`}
                            title={`31-yr GloFAS v4 thresholds: Q2=${c.glofas_7day.q2_m3s}, Q5=${c.glofas_7day.q5_m3s}, Q20=${c.glofas_7day.q20_m3s} m³/s (Ens p75 peak: ${c.glofas_7day.ensemble_p75_peak_m3s} m³/s)`}
                          >
                            {c.glofas_7day.return_period_outlook} ({c.glofas_7day.pct_of_q2}% Q2)
                          </span>
                        </div>
                        {(c.glofas_7day.daily_series || []).length > 0 && (
                          <div className="flex items-end gap-1 h-5 pt-0.5">
                            {(c.glofas_7day.daily_series || []).map((pt: any) => {
                              const denom = Math.max(Number(c.glofas_7day.q2_m3s || 1), Number(c.glofas_7day.peak_7d_m3s || 1));
                              const hPct = Math.max(14, Math.min(100, Math.round((Number(pt.q_m3s || 0) / denom) * 100)));
                              const overQ5 = Number(pt.q_m3s || 0) >= Number(c.glofas_7day.q5_m3s || 999999);
                              const overQ2 = Number(pt.q_m3s || 0) >= Number(c.glofas_7day.q2_m3s || 999999);
                              return (
                                <div
                                  key={pt.date}
                                  className="flex-1 flex flex-col justify-end h-full"
                                  title={`${pt.date}: ${pt.q_m3s} m³/s (p75: ${pt.q_p75_m3s}, max: ${pt.q_max_m3s} m³/s)`}
                                >
                                  <div
                                    style={{ height: `${hPct}%` }}
                                    className={`w-full rounded-t-sm ${
                                      overQ5 ? "bg-rose-500" : overQ2 ? "bg-amber-400" : "bg-cyan-500/75"
                                    }`}
                                  />
                                </div>
                              );
                            })}
                          </div>
                        )}
                      </div>
                    )}

                    {(c.has_active_alert || (c.ahead_flooding_gns || []).length > 0) && (
                      <div className="rounded-lg border border-rose-500/35 bg-rose-950/35 p-2 space-y-1.5 mt-1">
                        <div className="flex items-center justify-between gap-2 text-[10px] font-semibold text-rose-200">
                          <span className="inline-flex items-center gap-1">
                            <AlertTriangle className="w-3 h-3 text-amber-300 shrink-0" />
                            Flooding GN Divisions Ahead &amp; Time to Reach (ETA)
                          </span>
                          <span className="font-mono text-amber-200 shrink-0">
                            {c.ahead_gns_count ?? (c.ahead_flooding_gns || []).length} GNs
                          </span>
                        </div>
                        <div className="grid grid-cols-1 sm:grid-cols-2 gap-1">
                          {(c.ahead_flooding_gns || []).slice(0, 6).map((gn: any) => (
                            <div
                              key={gn.gn_code}
                              className="rounded bg-slate-950/80 border border-slate-800/90 px-2 py-1 text-[10px] flex items-center justify-between gap-1.5"
                              title={`${gn.gn_division} (${gn.ds_division} DS, ${gn.district}) • ${gn.eta_origin_label || gn.arrival_basis} • 30m HAND ${gn.hand_30m_m}m`}
                            >
                              <div className="min-w-0">
                                <div className="font-semibold text-white truncate">{gn.gn_division}</div>
                                <div className="text-[9px] text-slate-400 truncate">
                                  {gn.ds_division} • {gn.district}
                                </div>
                                <div className="text-[9px] text-amber-200/90 truncate">
                                  From {gn.eta_origin_location || (gn.gauge ? `${gn.gauge} Gauge` : gn.reach_name || "Reach Gauge")} ({gn.distance_from_gauge_km} km)
                                </div>
                              </div>
                              <div className="text-right font-mono shrink-0">
                                <div
                                  className={
                                    Number(gn.eta_hours_min ?? 99) <= 1
                                      ? "text-rose-300 font-bold"
                                      : "text-amber-300 font-semibold"
                                  }
                                >
                                  {gn.eta_label}
                                </div>
                                <div className="text-[9px] text-slate-400">{gn.eta_clock_slst}</div>
                              </div>
                            </div>
                          ))}
                        </div>
                      </div>
                    )}
                  </div>

                  <div className="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-slate-800/80">
                    <div className="flex flex-wrap gap-2.5 text-[10px] font-mono">
                      <span className="text-slate-400">
                        {viewMode === "live" ? "Major ref:" : `${STAGE_LABELS[stageKey].short}:`}
                      </span>
                      <span className="text-sky-300 font-semibold">{comb ? `${comb.inundated_area_km2} km²` : "—"}</span>
                      <span className="text-amber-300">{comb ? `${comb.roads_inundated_km} km rds` : "—"}</span>
                      <span className="text-white">{comb ? `${comb.buildings_flooded} bldgs` : "—"}</span>
                    </div>
                    <button
                      type="button"
                      onClick={() => openCorridorMap(c)}
                      className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-cyan-500/20 hover:bg-cyan-500/30 text-cyan-200 border border-cyan-500/40 text-[11px] font-semibold transition"
                    >
                      <MapPin className="w-3 h-3" /> Full River 30m Map
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        ) : (
          <div className="overflow-x-auto max-h-96 overflow-y-auto">
            <table className="w-full text-xs text-left">
              <thead className="text-slate-400 border-b border-slate-800 sticky top-0 bg-slate-900">
                <tr>
                  <th className="py-2 pr-3">Basin / Reach &amp; Live Gauge Stage</th>
                  <th className="py-2 pr-3">ML ROC-AUC</th>
                  <th className="py-2 pr-3">Inundated</th>
                  <th className="py-2 pr-3">Flooded Roads</th>
                  <th className="py-2 pr-3">Buildings &amp; Est. Damage</th>
                  <th className="py-2 pr-3">Critical Facilities</th>
                  <th className="py-2 text-right">30m Footprint</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70">
                {filteredBasins.map((b) => {
                  const activeSc = b.active_hand_scenario || null;
                  const projSc = b.projected_24h_hand_scenario || null;
                  const activeStageKey = (activeSc?.scenario || projSc?.scenario || "minor_flood_2m") as StageKey;
                  const displayStageKey: StageKey = viewMode === "live" ? activeStageKey : viewMode;
                  const sc = viewMode === "live" ? activeSc : getScenarioByKey(b, viewMode);
                  const roc = b.ml_validation_metrics?.ensemble_roc_auc;
                  const facs: any[] = sc ? b.critical_facilities_by_scenario?.[displayStageKey] || [] : [];
                  const liveLvl = b.live_water_level_m;
                  const liveStatus = b.live_status || "Normal";
                  const trend = b.hydrograph_trend || "Steady";
                  const openGates = Number(b.navy_open_gates_in_district || 0);
                  const activeIncidents = Number(b.active_navy_incidents_in_basin || 0);

                  const activeLabel = activeSc
                    ? STAGE_LABELS[activeSc.scenario as StageKey]?.short || activeSc.scenario
                    : null;
                  const projLabel = !activeSc && projSc
                    ? STAGE_LABELS[projSc.scenario as StageKey]?.short || projSc.scenario
                    : null;

                  return (
                    <tr key={b.basin_key} className="hover:bg-slate-800/40">
                      <td className="py-2 pr-3">
                        <div className="font-semibold text-white flex flex-wrap items-center gap-1.5">
                          <span>{b.name.replace(", Sri Lanka", "")}</span>
                          {activeLabel && (
                            <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-rose-500/25 text-rose-200 border border-rose-400/50 animate-pulse">
                              ACTIVE: {activeLabel}
                            </span>
                          )}
                          {projLabel && (
                            <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-amber-500/20 text-amber-200 border border-amber-400/40">
                              24h Watch: {projLabel}
                            </span>
                          )}
                        </div>
                        <div className="text-[10px] text-slate-400 flex flex-wrap items-center gap-1.5 mt-0.5">
                          <span>{b.live_gauge_matched || b.reference_gauge}</span>
                          <span className={`px-1.5 py-0.2 rounded font-mono ${statusBadgeClass(liveStatus)}`}>
                            {liveLvl != null ? `${liveLvl.toFixed(2)}m • ${liveStatus}` : liveStatus}
                          </span>
                          <span className="font-mono text-slate-300">({trend})</span>
                          {openGates > 0 && (
                            <span className="px-1.5 py-0.2 rounded bg-amber-500/20 text-amber-300 font-mono">
                              {openGates} spill gate{openGates > 1 ? "s" : ""} open
                            </span>
                          )}
                          {activeIncidents > 0 && (
                            <span className="px-1.5 py-0.2 rounded bg-rose-500/25 text-rose-200 font-mono">
                              {activeIncidents} incident{activeIncidents > 1 ? "s" : ""}
                            </span>
                          )}
                        </div>
                        {b.routing_eta_summary && (
                          <div className="text-[10px] font-mono text-amber-300 mt-0.5">
                            ⚡ {b.routing_eta_summary}
                          </div>
                        )}
                        {(b.is_flood_alert_active || (b.ahead_flooding_gns || []).length > 0) && (
                          <div className="mt-1.5 rounded-lg border border-rose-500/35 bg-rose-950/35 px-2 py-1.5 space-y-1">
                            <div className="text-[10px] font-semibold text-rose-200 flex flex-wrap items-center gap-1">
                              <Clock className="w-3 h-3 text-amber-300 shrink-0" />
                              <span>
                                Flooding GN Divisions Ahead (From{" "}
                                {b.ahead_flooding_gns?.[0]?.eta_origin_location ||
                                  (b.live_gauge_matched ? `${b.live_gauge_matched} Gauge` : b.reference_gauge || "Reach Gauge")}
                                ):
                              </span>
                            </div>
                            <div className="flex flex-wrap gap-1">
                              {(b.ahead_flooding_gns || []).slice(0, 4).map((gn: any) => (
                                <span
                                  key={gn.gn_code}
                                  className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-slate-950/85 border border-amber-500/30 text-amber-200"
                                  title={`${gn.gn_division} (${gn.ds_division} DS, ${gn.district}) • ${gn.eta_origin_label || gn.arrival_basis} • ${gn.eta_clock_slst}`}
                                >
                                  <b className="text-white">{gn.gn_division}</b>{" "}
                                  <span className={Number(gn.eta_hours_min ?? 99) <= 1 ? "text-rose-300 font-bold" : "text-amber-300"}>
                                    ({gn.eta_label})
                                  </span>
                                </span>
                              ))}
                            </div>
                          </div>
                        )}
                      </td>
                      <td className="py-2 pr-3 font-mono">
                        {roc != null ? (
                          <span className="inline-flex items-center gap-1 text-emerald-300 font-semibold">
                            <ShieldCheck className="w-3.5 h-3.5" /> {(roc * 100).toFixed(1)}%
                          </span>
                        ) : (
                          <span className="text-slate-400 text-[10px]">Physics HAND</span>
                        )}
                      </td>
                      {viewMode === "live" && !sc ? (
                        <td colSpan={4} className="py-2 pr-3 text-[11px] font-mono">
                          {b.is_flood_alert_active ? (
                            <span className="text-amber-300">
                              Incoming Flood Watch ({b.projected_stage_24h !== "Normal" ? `24h ${b.projected_stage_24h}` : "Upstream Routed Wave"}) — Open 30m Map for all ahead GNs &amp; ETAs
                            </span>
                          ) : (
                            <span className="text-emerald-300/90">
                              Normal (Below DMC Alert — No active overbank flood; switch to Sim buttons to preview stages)
                            </span>
                          )}
                        </td>
                      ) : (
                        <>
                          <td className="py-2 pr-3 font-mono text-sky-300 font-semibold">
                            {sc ? `${Number(sc.inundated_area_km2).toFixed(1)} km²` : "—"}
                          </td>
                          <td className="py-2 pr-3 font-mono text-amber-300">
                            {sc ? `${Number(sc.roads_inundated_km).toFixed(1)} km` : "—"}
                          </td>
                          <td className="py-2 pr-3">
                            {sc ? (
                              <div>
                                <span className="font-mono text-white font-semibold">{sc.buildings_flooded}</span>{" "}
                                <span className="text-slate-400">bldgs</span>
                                <div className="text-[10px] font-mono text-rose-300">
                                  ${(Number(sc.estimated_damage_usd) / 1_000_000).toFixed(2)}M USD
                                </div>
                              </div>
                            ) : (
                              "—"
                            )}
                          </td>
                          <td className="py-2 pr-3">
                            <div className="inline-flex items-center gap-1 font-mono text-slate-200">
                              <Building2 className="w-3.5 h-3.5 text-cyan-400" />
                              <span>{facs.length}</span>
                            </div>
                            {facs.length > 0 && (
                              <div
                                className="text-[10px] text-slate-400 truncate max-w-[180px]"
                                title={facs.map((f) => `${f.name} (${f.depth_m}m)`).join(", ")}
                              >
                                {facs
                                  .filter((f) => f.name && f.name !== "nan")
                                  .slice(0, 2)
                                  .map((f) => f.name)
                                  .join(", ") || `${facs.length} exposed`}
                              </div>
                            )}
                          </td>
                        </>
                      )}
                      <td className="py-2 text-right">
                        <button
                          type="button"
                          onClick={() => openBasinMap(b)}
                          className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-cyan-500/15 hover:bg-cyan-500/25 text-cyan-200 border border-cyan-500/35 text-[11px] font-medium transition"
                        >
                          <MapPin className="w-3 h-3" /> 30m Map
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}

        <p className="text-[10px] font-mono text-slate-400 border-t border-slate-800/80 pt-2 flex flex-wrap justify-between gap-2">
          <span>
            Models updated:{" "}
            <span className="text-slate-200">{formatSriLankaDateTime(basinModels?.updated_at_utc)}</span>
          </span>
          <span>Full River Corridors stitch gauge-specific reaches seamlessly • Cloudflare CDN cached (zero Render overload)</span>
        </p>
      </section>

      {isModalOpen && (
        <div
          className="fixed inset-0 z-50 bg-slate-950/80 backdrop-blur-sm flex items-center justify-center p-2 sm:p-4"
          onClick={closeModal}
        >
          <div
            className="w-full max-w-5xl rounded-2xl border border-slate-700 bg-slate-900 shadow-2xl overflow-hidden flex flex-col max-h-[92dvh]"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-3 border-b border-slate-800 bg-slate-950/85 shrink-0">
              <div>
                <h3 className="text-sm font-bold text-white flex items-center gap-2">
                  <Waves className="w-4 h-4 text-cyan-400" />
                  {selectedCorridor
                    ? `${selectedCorridor.name} — ${mapStage === "live_per_reach" ? "Live Per-Reach Stage" : STAGE_LABELS[mapStage].short}`
                    : `${selectedBasin.name} — 30m HAND (${STAGE_LABELS[mapStage === "live_per_reach" ? "minor_flood_2m" : mapStage].short})`}
                </h3>
                {selectedCorridor ? (
                  <p className="text-[11px] text-slate-400">
                    {selectedCorridor.total_reaches} continuous 30m FABDEM reaches • {selectedCorridor.route_summary}
                    {selectedCorridor.glofas_7day && (
                      <span className="text-cyan-300 font-mono">
                        {" "}
                        • 7d GloFAS Peak: {selectedCorridor.glofas_7day.peak_7d_m3s} m³/s ({selectedCorridor.glofas_7day.return_period_outlook})
                      </span>
                    )}
                  </p>
                ) : (
                  <p className="text-[11px] text-slate-400">
                    Gauge: {selectedBasin.live_gauge_matched || selectedBasin.reference_gauge} • Live Level:{" "}
                    {selectedBasin.live_water_level_m != null
                      ? `${selectedBasin.live_water_level_m.toFixed(2)} m (${selectedBasin.live_status} • ${selectedBasin.hydrograph_trend || "Steady"})`
                      : "Normal"}
                  </p>
                )}
              </div>
              <div className="flex flex-wrap items-center gap-1.5">
                <button
                  type="button"
                  onClick={handleLocateMe}
                  disabled={locating}
                  className="px-2 py-1 rounded text-[11px] font-semibold border bg-sky-500/20 hover:bg-sky-500/30 disabled:opacity-50 text-sky-200 border-sky-400/50 inline-flex items-center gap-1 transition"
                  title="Pin your GPS location on this 30m flood map and check your risk"
                >
                  <Crosshair className="w-3 h-3" />
                  {locating ? "Locating..." : "My Location"}
                </button>
                {selectedCorridor && (
                  <button
                    type="button"
                    onClick={() => setMapStage("live_per_reach")}
                    className={`px-2 py-1 rounded text-[11px] font-semibold border inline-flex items-center gap-1 ${
                      mapStage === "live_per_reach"
                        ? "bg-emerald-500/20 text-emerald-200 border-emerald-400/50"
                        : "bg-slate-900 text-slate-400 border-slate-700"
                    }`}
                  >
                    <Radio className="w-3 h-3" /> Live Per-Reach
                  </button>
                )}
                {(Object.keys(STAGE_LABELS) as StageKey[]).map((sk) => (
                  <button
                    key={sk}
                    type="button"
                    onClick={() => setMapStage(sk)}
                    className={`px-2 py-1 rounded text-[11px] font-semibold border ${
                      mapStage === sk ? STAGE_LABELS[sk].badge : "bg-slate-900 text-slate-400 border-slate-700"
                    }`}
                  >
                    {STAGE_LABELS[sk].short}
                  </button>
                ))}
                <button
                  type="button"
                  onClick={closeModal}
                  className="p-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300"
                  aria-label="Close map"
                >
                  <X className="w-4 h-4" />
                </button>
              </div>
            </div>

            <div className="flex-1 min-h-0 overflow-y-auto overscroll-contain">
              {locError && (
                <div className="px-4 py-1.5 bg-rose-950/70 border-b border-rose-500/40 text-[11px] text-rose-200">
                  Location error: {locError}
                </div>
              )}

              <div className="relative w-full h-[250px] sm:h-[320px] md:h-[360px] bg-slate-950 shrink-0">
                <div ref={mapContainerRef} className="absolute inset-0 w-full h-full" />
                {showUserBadge && userRisk && (
                  <UserLocationRiskBadge
                    risk={userRisk}
                    focusHazard="hand_30m"
                    onRecenter={() => {
                      if (mapRef.current && userCoords) {
                        mapRef.current.flyTo({
                          center: [userCoords.lon, userCoords.lat],
                          zoom: userRisk.in_sri_lanka ? 13 : 6,
                          duration: 600,
                        });
                      }
                    }}
                    onClose={() => setShowUserBadge(false)}
                  />
                )}
                {geojsonLoading && (
                  <div className="absolute inset-0 bg-slate-950/60 flex items-center justify-center text-xs text-cyan-200 font-mono">
                    {selectedCorridor
                      ? `Stitching ${selectedCorridor.total_reaches} continuous 30m reaches along ${selectedCorridor.river_name}...`
                      : "Loading 30m HAND flood polygon..."}
                  </div>
                )}
                {liveCorridorNormalNotice && !geojsonLoading && (
                  <div className="absolute top-3 left-3 right-14 rounded-lg bg-slate-900/95 border border-emerald-500/40 px-3 py-2 text-xs text-emerald-200 shadow-lg">
                    {liveCorridorNormalNotice}
                  </div>
                )}
                {geojsonError && (
                  <div className="absolute inset-0 bg-slate-950/80 flex items-center justify-center text-xs text-rose-300 p-4 text-center">
                    {geojsonError}
                  </div>
                )}
              </div>

              <div className="px-4 py-2 border-t border-slate-800 bg-slate-900/95 text-[11px] flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-3 text-slate-200">
                  <span className="inline-flex items-center gap-1.5">
                    <span className="w-3 h-3 rounded-sm bg-sky-400 inline-block" />
                    <b>0.25–0.5m</b> Ankle–Knee
                  </span>
                  <span className="inline-flex items-center gap-1.5">
                    <span className="w-3 h-3 rounded-sm bg-blue-600 inline-block" />
                    <b>0.5–1.5m</b> Waist–Chest
                  </span>
                  <span className="inline-flex items-center gap-1.5">
                    <span className="w-3 h-3 rounded-sm bg-purple-600 border border-rose-500 inline-block" />
                    <b>&gt;1.5m</b> Severe
                  </span>
                  <span className="inline-flex items-center gap-1.5 text-amber-200">
                    <span className="w-2.5 h-2.5 rounded-full bg-rose-500 border border-white inline-block" />
                    <span>GN &le;1h</span>
                    <span className="w-2.5 h-2.5 rounded-full bg-amber-500 border border-white inline-block ml-1" />
                    <span>GN 1–6h</span>
                    <span className="w-2.5 h-2.5 rounded-full bg-cyan-500 border border-white inline-block ml-1" />
                    <span>GN &gt;6h</span>
                  </span>
                  <span className="inline-flex items-center gap-1.5 text-amber-300" title="Mainline raised deck only — low-lying interchange ramps & access roads remain unmasked">
                    <span className="w-4 h-1 rounded-full bg-amber-400 border border-slate-900 inline-block" />
                    <span>E01–E04 Elevated Deck</span>
                  </span>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    onClick={() => setHighConfidenceOnly((v) => !v)}
                    className={`text-[10px] font-semibold px-2 py-0.5 rounded border transition ${
                      highConfidenceOnly
                        ? "bg-emerald-500/20 text-emerald-200 border-emerald-400/50"
                        : "bg-slate-800 text-slate-300 border-slate-700 hover:text-white"
                    }`}
                    title="Hide lower-confidence terrain-only envelopes and display only historically SAR/JRC-confirmed flood zones"
                  >
                    {highConfidenceOnly ? "SAR/JRC High-Confidence Only" : "All Zones (SAR Highlighted)"}
                  </button>
                  <span className="font-mono text-[10px] text-rose-300">
                    DMC Hotline: <b>117</b>
                  </span>
                </div>
              </div>

              {/* Ahead Flooding GN Divisions & Flood Arrival Time (ETA) Panel — fully visible & scrollable on every device */}
              <div className="px-4 py-3 border-t border-slate-800 bg-slate-950/90 space-y-2.5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="text-xs font-semibold text-white flex flex-wrap items-center gap-1.5">
                    <Clock className="w-3.5 h-3.5 text-amber-300 shrink-0" />
                    <span>Flooding GN Divisions Ahead &amp; Time to Reach (ETA)</span>
                    <span
                      className={`text-[10px] font-mono px-1.5 py-0.5 rounded border ${
                        modalAheadIsLive
                          ? "bg-rose-500/20 text-rose-200 border-rose-400/40"
                          : mapStage === "live_per_reach"
                          ? "bg-emerald-500/15 text-emerald-200 border-emerald-500/40"
                          : "bg-cyan-500/15 text-cyan-200 border-cyan-500/35"
                      }`}
                    >
                      {modalAheadIsLive
                        ? `LIVE ALERT ETA (SLST) • ${modalAheadGns.length} GNs`
                        : mapStage === "live_per_reach"
                        ? "LIVE NOW • ALL REACHES NORMAL (0 GNs)"
                        : `${STAGE_LABELS[mapStage].short.toUpperCase()} PREVIEW • ${modalAheadGns.length} GNs`}
                    </span>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <button
                      type="button"
                      onClick={() => setIncludeNonResidential((v) => !v)}
                      className={`text-[10px] font-semibold px-2 py-0.5 rounded border transition ${
                        !includeNonResidential
                          ? "bg-emerald-500/15 text-emerald-200 border-emerald-500/40 hover:bg-emerald-500/25"
                          : "bg-slate-800 text-slate-300 border-slate-700 hover:text-white"
                      }`}
                      title="Toggle between Built-Up/Populated residential GNs first vs including uninhabited paddy fields and wetlands"
                    >
                      {!includeNonResidential ? "Built-Up / Residential First" : "Showing All (+ Paddy/Wetlands)"}
                    </button>
                    {modalAheadGns.length > 0 && (
                      <span className="text-[10px] text-slate-400">Click any GN row to zoom &amp; pin</span>
                    )}
                  </div>
                </div>

                {/* Spatial False-Positive Reduction Transparency Strip */}
                {modalAheadFilter && (
                  <div className="flex flex-wrap items-center gap-1.5 text-[10px] font-mono">
                    {Number(modalAheadFilter.protected_by_bund_count || 0) > 0 && (
                      <span className="px-2 py-0.5 rounded bg-emerald-950/80 text-emerald-200 border border-emerald-500/40">
                        Shielded by Flood Bund (Minor Flood): {modalAheadFilter.protected_by_bund_count} GNs
                        {modalAheadFilter.protected_bund_names?.length
                          ? ` (${modalAheadFilter.protected_bund_names[0]})`
                          : ""}
                      </span>
                    )}
                    {Number(modalAheadFilter.filtered_paddy_wetland_count || 0) > 0 && !includeNonResidential && (
                      <span className="px-2 py-0.5 rounded bg-sky-950/70 text-sky-200 border border-sky-500/35">
                        Filtered {modalAheadFilter.filtered_paddy_wetland_count} low-density paddy/wetland GNs
                      </span>
                    )}
                    {modalAheadFilter.hand_offset_m != null && Number(modalAheadFilter.hand_offset_m) !== 0 && (
                      <span className="px-2 py-0.5 rounded bg-amber-950/70 text-amber-200 border border-amber-500/40">
                        Citizen Ground-Truth HAND Offset: {Number(modalAheadFilter.hand_offset_m) > 0 ? "+" : ""}
                        {Number(modalAheadFilter.hand_offset_m).toFixed(2)}m
                      </span>
                    )}
                  </div>
                )}

                {modalAheadLoading ? (
                  <div className="text-[11px] font-mono text-slate-400 py-2">Computing 30m FABDEM valley-floor GN divisions &amp; flood-wave arrival ETAs...</div>
                ) : modalAheadGns.length === 0 ? (
                  <div className="rounded-lg border border-emerald-500/30 bg-emerald-950/25 p-3 text-xs text-slate-200 space-y-2">
                    <div className="text-emerald-200 font-medium">
                      {mapStage === "live_per_reach"
                        ? "All river reaches along this corridor are currently Normal (within river banks — 0 active flooding GN divisions right now)."
                        : "No inhabited unprotected valley-floor GN centroids matched within this stage footprint."}
                    </div>
                    {mapStage === "live_per_reach" && (
                      <div className="flex flex-wrap items-center gap-1.5 pt-0.5">
                        <span className="text-[11px] text-slate-400 mr-1">Preview flood-prone GNs &amp; ETAs for:</span>
                        {(Object.keys(STAGE_LABELS) as StageKey[]).map((sk) => (
                          <button
                            key={sk}
                            type="button"
                            onClick={() => setMapStage(sk)}
                            className={`px-2.5 py-1 rounded text-[11px] font-semibold border transition hover:brightness-110 ${STAGE_LABELS[sk].badge}`}
                          >
                            {STAGE_LABELS[sk].short}
                          </button>
                        ))}
                      </div>
                    )}
                  </div>
                ) : (
                  <div className="overflow-x-auto max-h-[240px] overflow-y-auto rounded-lg border border-slate-800/80">
                    <table className="w-full text-[11px] text-left">
                      <thead className="text-slate-300 border-b border-slate-800 sticky top-0 bg-slate-900 z-10">
                        <tr>
                          <th className="py-1.5 px-2">GN Division (DS • District)</th>
                          <th className="py-1.5 px-2">Exposure / Bund</th>
                          <th className="py-1.5 px-2">Time to Reach (ETA)</th>
                          <th className="py-1.5 px-2">Est. Arrival (SLST)</th>
                          <th className="py-1.5 px-2">30m HAND</th>
                          <th className="py-1.5 px-2">Counted From (Origin • Dist.)</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-800/70">
                        {modalAheadGns.map((gn: any) => (
                          <tr
                            key={gn.gn_code}
                            onClick={() => focusGnOnMap(gn)}
                            className="hover:bg-slate-800/70 cursor-pointer transition"
                          >
                            <td className="py-1.5 px-2">
                              <div className="font-semibold text-white">{gn.gn_division}</div>
                              <div className="text-[10px] text-slate-400">
                                {gn.ds_division} DS • {gn.district}
                              </div>
                            </td>
                            <td className="py-1.5 px-2 whitespace-nowrap">
                              <div className="flex flex-col gap-0.5">
                                <span
                                  className={`text-[9px] font-mono px-1.5 py-0.5 rounded border w-fit ${
                                    gn.exposure_class === "Urban / Built-Up"
                                      ? "bg-rose-500/15 text-rose-200 border-rose-500/35"
                                      : gn.exposure_class === "Semi-Urban / Village"
                                      ? "bg-sky-500/15 text-sky-200 border-sky-500/35"
                                      : "bg-slate-800 text-slate-300 border-slate-700"
                                  }`}
                                >
                                  {gn.exposure_class === "Urban / Built-Up"
                                    ? `Urban • ${Math.round(Number(gn.builtup_pct || 0))}%`
                                    : gn.exposure_class === "Semi-Urban / Village"
                                    ? `Village • ${Math.round(Number(gn.builtup_pct || 0))}%`
                                    : "Paddy / Low"}
                                </span>
                                {gn.bund_status === "Bund Overtop Risk" && (
                                  <span className="text-[9px] font-mono px-1.5 py-0.5 rounded bg-amber-500/20 text-amber-200 border border-amber-500/40 w-fit">
                                    Bund Overtop
                                  </span>
                                )}
                              </div>
                            </td>
                            <td className="py-1.5 px-2 font-mono whitespace-nowrap">
                              <span
                                className={
                                  Number(gn.eta_hours_min ?? 99) <= 1
                                    ? "text-rose-300 font-bold"
                                    : Number(gn.eta_hours_min ?? 99) <= 6
                                    ? "text-amber-300 font-semibold"
                                    : "text-cyan-300"
                                }
                              >
                                {gn.eta_label}
                              </span>
                            </td>
                            <td className="py-1.5 px-2 font-mono text-slate-200 whitespace-nowrap">{gn.eta_clock_slst}</td>
                            <td className="py-1.5 px-2 font-mono text-sky-300 whitespace-nowrap">{gn.hand_30m_m} m</td>
                            <td className="py-1.5 px-2 text-[10px] text-slate-300">
                              <div className="font-semibold text-amber-200">
                                From {gn.eta_origin_location || (gn.gauge ? `${gn.gauge} Gauge` : gn.reach_name || "Reach Gauge")}
                              </div>
                              <div className="text-slate-400">
                                <span className="font-mono text-slate-200">{gn.distance_from_gauge_km} km</span> • {gn.arrival_basis}
                              </div>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>

            {selectedCorridor ? (
              (() => {
                const isLiveNormal =
                  mapStage === "live_per_reach" &&
                  Number(selectedCorridor.active_reaches_count || 0) === 0 &&
                  !selectedCorridor.has_active_alert;
                const refSk: StageKey = mapStage === "live_per_reach" ? "major_flood_4m" : mapStage;
                const comb = selectedCorridor.combined_scenarios?.[refSk];
                return (
                  <div className="px-4 py-3 pb-4 border-t border-slate-800 bg-slate-950/80 text-xs space-y-2">
                    {isLiveNormal ? (
                      <div className="flex flex-wrap items-center justify-between gap-2 font-mono">
                        <span className="text-emerald-300 font-semibold">
                          Live Active Inundation: 0.0 km² • 0 Roads • 0 Buildings (All Reaches Normal)
                        </span>
                        {comb && (
                          <span className="text-[10px] text-slate-400">
                            Major Flood Scenario Ref: {comb.inundated_area_km2} km² • {comb.roads_inundated_km} km roads •{" "}
                            {Number(comb.buildings_flooded || 0).toLocaleString()} bldgs • $
                            {(Number(comb.estimated_damage_usd) / 1_000_000).toFixed(2)}M USD
                          </span>
                        )}
                      </div>
                    ) : (
                      <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-2 font-mono">
                        <div className="rounded-lg bg-slate-900/80 border border-slate-800 px-2.5 py-1.5">
                          <div className="text-[10px] text-slate-400">Area ({STAGE_LABELS[refSk].short})</div>
                          <div className="text-sky-300 font-semibold">{comb ? `${comb.inundated_area_km2} km²` : "—"}</div>
                        </div>
                        <div className="rounded-lg bg-slate-900/80 border border-slate-800 px-2.5 py-1.5">
                          <div className="text-[10px] text-slate-400">Roads Exposed</div>
                          <div className="text-amber-300 font-semibold">{comb ? `${comb.roads_inundated_km} km` : "—"}</div>
                        </div>
                        <div className="rounded-lg bg-slate-900/80 border border-slate-800 px-2.5 py-1.5">
                          <div className="text-[10px] text-slate-400">Buildings</div>
                          <div className="text-white font-semibold">
                            {comb?.buildings_flooded != null ? Number(comb.buildings_flooded).toLocaleString() : "—"}
                          </div>
                        </div>
                        <div className="rounded-lg bg-slate-900/80 border border-slate-800 px-2.5 py-1.5">
                          <div className="text-[10px] text-slate-400">Est. Damage</div>
                          <div className="text-rose-300 font-semibold">
                            {comb ? `$${(Number(comb.estimated_damage_usd) / 1_000_000).toFixed(2)}M USD` : "—"}
                          </div>
                        </div>
                        <div className="rounded-lg bg-slate-900/80 border border-slate-800 px-2.5 py-1.5">
                          <div className="text-[10px] text-slate-400">Critical Facilities</div>
                          <div className="text-cyan-300 font-semibold">{comb?.critical_facilities_count ?? "—"}</div>
                        </div>
                      </div>
                    )}
                  </div>
                );
              })()
            ) : (
              (() => {
                const stKey: StageKey = mapStage === "live_per_reach" ? "minor_flood_2m" : mapStage;
                const sc = getScenarioByKey(selectedBasin, stKey);
                const facs: any[] = (selectedBasin.critical_facilities_by_scenario?.[stKey] || []).filter(
                  (f: any) => f.name && f.name !== "nan"
                );
                const cal = selectedBasin.fluvial_calibration || {};
                return (
                  <div className="px-4 py-3 pb-4 border-t border-slate-800 bg-slate-950/80 text-xs space-y-2">
                    <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-2 font-mono">
                      <div className="rounded-lg bg-slate-900/80 border border-slate-800 px-2.5 py-1.5">
                        <div className="text-[10px] text-slate-400">Area ({STAGE_LABELS[stKey].short})</div>
                        <div className="text-sky-300 font-semibold">{sc ? `${Number(sc.inundated_area_km2).toFixed(1)} km²` : "—"}</div>
                      </div>
                      <div className="rounded-lg bg-slate-900/80 border border-slate-800 px-2.5 py-1.5">
                        <div className="text-[10px] text-slate-400">Roads Exposed</div>
                        <div className="text-amber-300 font-semibold">{sc ? `${Number(sc.roads_inundated_km).toFixed(1)} km` : "—"}</div>
                      </div>
                      <div className="rounded-lg bg-slate-900/80 border border-slate-800 px-2.5 py-1.5">
                        <div className="text-[10px] text-slate-400">Buildings</div>
                        <div className="text-white font-semibold">
                          {sc?.buildings_flooded != null ? Number(sc.buildings_flooded).toLocaleString() : "—"}
                        </div>
                      </div>
                      <div className="rounded-lg bg-slate-900/80 border border-slate-800 px-2.5 py-1.5">
                        <div className="text-[10px] text-slate-400">Est. Damage</div>
                        <div className="text-rose-300 font-semibold">
                          {sc ? `$${(Number(sc.estimated_damage_usd) / 1_000_000).toFixed(2)}M USD` : "—"}
                        </div>
                      </div>
                      <div className="rounded-lg bg-slate-900/80 border border-slate-800 px-2.5 py-1.5">
                        <div className="text-[10px] text-slate-400">SAR/JRC CSI</div>
                        <div className="text-emerald-300 font-semibold">
                          {cal.hand_vs_sar_jrc_csi != null ? `${(Number(cal.hand_vs_sar_jrc_csi) * 100).toFixed(1)}%` : "—"}
                        </div>
                      </div>
                    </div>
                    {facs.length > 0 && (
                      <div className="text-[11px] text-slate-300">
                        At-risk facilities:{" "}
                        <span className="text-cyan-300">
                          {facs
                            .slice(0, 4)
                            .map((f: any) => `${f.name} (${f.depth_m}m)`)
                            .join(" • ")}
                        </span>
                      </div>
                    )}
                  </div>
                );
              })()
            )}
            </div>
          </div>
        </div>
      )}
    </>
  );
}
