"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import {
  Activity,
  AlertTriangle,
  Anchor,
  ArrowRight,
  Award,
  Bug,
  CheckCircle2,
  CloudLightning,
  CloudRain,
  Compass,
  Droplets,
  Flame,
  Gauge,
  MapPin,
  Mountain,
  Plane,
  Radio,
  ShieldAlert,
  Waves,
  Wind,
} from "lucide-react";
import { apiGet, apiPost } from "@/lib/api";
import { formatFirmsUtcToSLST, formatSriLankaClockNow, formatSriLankaDateTime } from "@/lib/time";
import HazardMapModal, { HazardMapKey } from "@/components/HazardMapModal";
import AffectedDivisionsModal, { AffectedDivisionRow } from "@/components/AffectedDivisionsModal";
import BasinFloodModelsCard from "@/components/BasinFloodModelsCard";
import FloodValidationAndReportsCard from "@/components/FloodValidationAndReportsCard";

export default function LankaWeatherLiveDashboard() {
  const [weather, setWeather] = useState<any>(null);
  const [gnStats, setGnStats] = useState<any>(null);
  const [gnFilter, setGnFilter] = useState<string>("");
  const [liveRivers, setLiveRivers] = useState<any>(null);
  const [basinModels, setBasinModels] = useState<any>(null);
  const [cyclone, setCyclone] = useState<any>(null);
  const [powerOutages, setPowerOutages] = useState<any>(null);
  const [fires, setFires] = useState<any>(null);
  const [earthquakes, setEarthquakes] = useState<any>(null);
  const [tsunami, setTsunami] = useState<any>(null);
  const [airQuality, setAirQuality] = useState<any>(null);
  const [extendedHazards, setExtendedHazards] = useState<any>(null);
  const [dengueFilter, setDengueFilter] = useState<string>("");
  const [flashGnFilter, setFlashGnFilter] = useState<string>("");
  const [flashGnItems, setFlashGnItems] = useState<any[] | null>(null);
  const [lightningDsFilter, setLightningDsFilter] = useState<string>("");
  const [lightningTimeMode, setLightningTimeMode] = useState<"now3h" | "today24h">("today24h");
  const [alertFilter, setAlertFilter] = useState<"ALL" | "CRITICAL" | "HIGH" | "ADVISORY">("ALL");
  const [alertsExpanded, setAlertsExpanded] = useState<boolean>(true);
  const [lastSyncedAt, setLastSyncedAt] = useState<string>("");
  const [isInitialSyncing, setIsInitialSyncing] = useState<boolean>(true);
  const gnFilterRef = useRef<string>("");
  const gnDebounceRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const flashDebounceRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const [activeMapHazard, setActiveMapHazard] = useState<HazardMapKey | null>(null);
  const [divModal, setDivModal] = useState<{
    open: boolean;
    title: string;
    subtitle: string;
    divisionType: "GN" | "DS";
    hazardKey: HazardMapKey;
    loading: boolean;
    items: AffectedDivisionRow[];
  }>({
    open: false,
    title: "",
    subtitle: "",
    divisionType: "GN",
    hazardKey: "landslides",
    loading: false,
    items: [],
  });

  const DASH_CACHE_KEY = "sri_lanka_sos_dash_v2";
  const DASH_CACHE_TTL_MS = 20 * 60 * 1000;

  // Hydrate instant stale-while-revalidate snapshot from localStorage on first paint (<30ms)
  useEffect(() => {
    try {
      const raw = window.localStorage.getItem(DASH_CACHE_KEY);
      if (!raw) return;
      const parsed = JSON.parse(raw);
      if (!parsed || typeof parsed !== "object" || !parsed.savedAt) return;
      if (Date.now() - Number(parsed.savedAt) > DASH_CACHE_TTL_MS) return;
      if (parsed.weather) setWeather(parsed.weather);
      if (parsed.gnStats) setGnStats(parsed.gnStats);
      if (parsed.liveRivers) setLiveRivers(parsed.liveRivers);
      if (parsed.basinModels) setBasinModels(parsed.basinModels);
      if (parsed.cyclone) setCyclone(parsed.cyclone);
      if (parsed.powerOutages) setPowerOutages(parsed.powerOutages);
      if (parsed.fires) setFires(parsed.fires);
      if (parsed.earthquakes) setEarthquakes(parsed.earthquakes);
      if (parsed.tsunami) setTsunami(parsed.tsunami);
      if (parsed.airQuality) setAirQuality(parsed.airQuality);
      if (parsed.extendedHazards) setExtendedHazards(parsed.extendedHazards);
      if (parsed.lastSyncedAt) setLastSyncedAt(`${parsed.lastSyncedAt} (cached)`);
    } catch {
      // ignore localStorage read/parse issues
    }
  }, []);

  // Progressive independent card hydration: every card renders the millisecond its own API returns (never blocked by the slowest endpoint)
  const loadAllCards = useCallback(async (gnQuery = "") => {
    const snap: Record<string, any> = {};
    const persistSnapshot = () => {
      try {
        if (gnQuery) return;
        const existingRaw = window.localStorage.getItem(DASH_CACHE_KEY);
        const existing = existingRaw ? JSON.parse(existingRaw) : {};
        const merged = { ...existing, ...snap, savedAt: Date.now(), lastSyncedAt: formatSriLankaClockNow() };
        window.localStorage.setItem(DASH_CACHE_KEY, JSON.stringify(merged));
      } catch {
        // ignore quota errors
      }
    };

    const jobs: Promise<void>[] = [
      apiGet("/api/v1/weather/current")
        .then((w) => {
          if (w) {
            setWeather(w);
            snap.weather = w;
          }
        })
        .catch(() => {}),
      apiGet(`/api/v1/analytics/gn-division?limit=100${gnQuery ? `&q=${encodeURIComponent(gnQuery)}` : ""}`)
        .then((gn) => {
          if (gn) {
            setGnStats(gn);
            snap.gnStats = gn;
          }
        })
        .catch(() => {}),
      apiGet("/api/v1/hydrology/rivers")
        .then((lr) => {
          if (lr) {
            setLiveRivers(lr);
            snap.liveRivers = lr;
          }
        })
        .catch(() => {}),
      apiGet("/api/v1/hydrology/basin-models")
        .then((bm) => {
          if (bm) {
            setBasinModels(bm);
            snap.basinModels = bm;
          }
        })
        .catch(() => {}),
      apiGet("/api/v1/cyclone")
        .then((cyc) => {
          if (cyc) {
            setCyclone(cyc);
            snap.cyclone = cyc;
          }
        })
        .catch(() => {}),
      apiGet("/api/v1/hazards/power-outages")
        .then((po) => {
          if (po) {
            setPowerOutages(po);
            snap.powerOutages = po;
          }
        })
        .catch(() => {}),
      apiGet("/api/v1/hazards/fires")
        .then((fr) => {
          if (fr) {
            setFires(fr);
            snap.fires = fr;
          }
        })
        .catch(() => {}),
      apiGet("/api/v1/earthquakes")
        .then((eq) => {
          if (eq) {
            setEarthquakes(eq);
            snap.earthquakes = eq;
          }
        })
        .catch(() => {}),
      apiGet("/api/v1/tsunami")
        .then((tsu) => {
          if (tsu) {
            setTsunami(tsu);
            snap.tsunami = tsu;
          }
        })
        .catch(() => {}),
      apiGet("/api/v1/air-quality")
        .then((aq) => {
          if (aq) {
            setAirQuality(aq);
            snap.airQuality = aq;
          }
        })
        .catch(() => {}),
      apiGet("/api/v1/hazards/extended/all")
        .then((ext) => {
          if (ext) {
            setExtendedHazards((prev: any) =>
              prev?.aviation?.last_detected_at && !ext?.aviation?.last_detected_at
                ? { ...ext, aviation: prev.aviation }
                : ext
            );
            snap.extendedHazards = ext;
          }
        })
        .catch(() => {}),
    ];

    await Promise.all(jobs);
    setLastSyncedAt(formatSriLankaClockNow());
    setIsInitialSyncing(false);
    persistSnapshot();
  }, []);

  // Auto-sync live feeds every 3 minutes (never re-runs on search box keystrokes).
  // In production, browsers ONLY call Cloudflare-cached GET endpoints (backend APScheduler owns ingestion).
  useEffect(() => {
    loadAllCards("");
    // Fetch fresh Colombo FIR ADS-B aircraft in parallel without blocking /extended/all
    const avWarmTimer = setTimeout(() => {
      apiGet("/api/v1/hazards/extended/aviation")
        .then((av) => {
          if (av) {
            setExtendedHazards((prev: any) => (prev ? { ...prev, aviation: av } : { aviation: av }));
          }
        })
        .catch(() => {});
    }, 400);

    const enableClientRefresh =
      process.env.NODE_ENV === "development" ||
      process.env.NEXT_PUBLIC_ENABLE_CLIENT_REFRESH === "true";

    const timer = setInterval(async () => {
      if (enableClientRefresh) {
        await Promise.all([
          apiPost("/api/v1/hazards/refresh", {}).catch(() => null),
          apiPost("/api/v1/geohazards/refresh", {}).catch(() => null),
          apiPost("/api/v1/hazards/extended/refresh", {}).catch(() => null),
        ]);
      }
      await loadAllCards(gnFilterRef.current);
    }, 180_000);
    return () => {
      clearTimeout(avWarmTimer);
      clearInterval(timer);
    };
  }, [loadAllCards]);

  // Dedicated 30-second live auto-refresh for Colombo FIR (VCCF) Aircraft Emergencies
  useEffect(() => {
    const avTimer = setInterval(async () => {
      const av = await apiGet("/api/v1/hazards/extended/aviation").catch(() => null);
      if (av) {
        setExtendedHazards((prev: any) => (prev ? { ...prev, aviation: av } : { aviation: av }));
      }
    }, 30_000);
    return () => clearInterval(avTimer);
  }, []);

  async function openAffectedDivisions(
    hazardKey: HazardMapKey,
    divisionType: "GN" | "DS",
    title: string,
    subtitle: string
  ) {
    if (divisionType === "DS") {
      let dsList: AffectedDivisionRow[] = [];
      if (hazardKey === "lightning") {
        dsList = (extendedHazards?.lightning?.ds_items || [])
          .filter((l: any) => l.risk_level === "Extreme" || l.risk_level === "High")
          .map((l: any) => ({
            name: String(l.ds_division ?? l.district),
            district: String(l.district ?? "—"),
            level: String(l.risk_level ?? "High"),
            metric: `${l.peak_window_slst || "Next 24h"} • Rain ${l.convective_rain_peak_mm ?? 0} mm/h • Gusts ${Math.round(Number(l.wind_gusts_kmh ?? 0))} km/h • ${l.practical_advice || ""}`,
          }));
      } else if (hazardKey === "dengue") {
        dsList = (extendedHazards?.dengue?.items || [])
          .filter((d: any) => d.risk_level === "High")
          .map((d: any) => ({
            name: String(d.ds_division ?? d.district),
            district: String(d.district ?? "—"),
            level: String(d.risk_level ?? "High"),
            metric: `Suitability ${d.dengue_suitability_score}/100 • 14d Rain ${d.breeding_rain_14d_mm}mm • ${d.temperature_c}°C • ${d.pop_density_km2}/km²`,
          }));
      }
      setDivModal({ open: true, title, subtitle, divisionType: "DS", hazardKey, loading: false, items: dsList });
      return;
    }

    setDivModal({ open: true, title, subtitle, divisionType: "GN", hazardKey, loading: true, items: [] });
    try {
      const res: any = await apiGet(`/api/v1/hazards/extended/affected-gns?hazard=${encodeURIComponent(hazardKey)}&limit=1000`);
      setDivModal((prev) => ({ ...prev, loading: false, items: res?.items || [] }));
    } catch {
      setDivModal((prev) => ({ ...prev, loading: false, items: [] }));
    }
  }

  const elevatedRiversCount = (liveRivers?.items || []).filter(
    (r: any) => r.current_stage && r.current_stage !== "Normal"
  ).length;
  const powerAlertCount = (powerOutages?.items || []).filter(
    (p: any) => p.outage_proxy_status === "possible_outage_drop"
  ).length;
  const peakGn = gnStats?.items?.[0];
  const worstAq = airQuality?.items?.[0];

  function formatDetectedTime(val?: string | null): string {
    return formatSriLankaDateTime(val);
  }

  const latestFireDetected = fires?.items?.[0]
    ? formatFirmsUtcToSLST(fires.items[0].acq_date, fires.items[0].acq_time_utc)
    : "None in last 24h";
  const latestPowerOutageItem = (powerOutages?.items || []).find(
    (p: any) => p.outage_proxy_status === "possible_outage_drop" || p.outage_proxy_status === "dimmed_watch"
  );

  // Aggregate live active alerts across ALL 15 hazards for the top Active Alert Box
  type ActiveAlertItem = {
    id: string;
    severity: "CRITICAL" | "HIGH" | "ADVISORY";
    hazardKey: HazardMapKey;
    title: string;
    detail: string;
    detectedAt: string;
  };
  const activeAlerts: ActiveAlertItem[] = [];

  if (tsunami?.overall_threat_level && tsunami.overall_threat_level !== "No Threat") {
    activeAlerts.push({
      id: "tsunami",
      severity: tsunami.overall_threat_level.includes("High") ? "CRITICAL" : "HIGH",
      hazardKey: "tsunami",
      title: `Tsunami ${tsunami.overall_threat_level}`,
      detail: `${tsunami.recent_ocean_events?.[0]?.place ?? "Indian Ocean"} • ETA ~${tsunami.recent_ocean_events?.[0]?.est_tsunami_eta_hours ?? "—"}h`,
      detectedAt: formatDetectedTime(tsunami.recent_ocean_events?.[0]?.event_time_utc ?? tsunami.last_updated_at),
    });
  }

  if ((cyclone?.active_cyclones_count ?? 0) > 0 || (cyclone?.risk_level && !cyclone.risk_level.startsWith("Low"))) {
    activeAlerts.push({
      id: "cyclone",
      severity: cyclone?.risk_level?.startsWith("High") ? "CRITICAL" : "HIGH",
      hazardKey: "cyclone",
      title: `Cyclone / Gale Risk: ${cyclone.risk_level}`,
      detail: cyclone?.active_cyclones?.[0]
        ? `${cyclone.active_cyclones[0].name} (${Math.round(cyclone.active_cyclones[0].distance_to_sl_km)} km from SL)`
        : `Min MSLP ${cyclone?.sri_lanka_atmosphere?.min_pressure_hpa ?? "—"} hPa • Peak Wind ${cyclone?.sri_lanka_atmosphere?.max_current_wind_kmh ?? "—"} km/h`,
      detectedAt: formatDetectedTime(cyclone?.active_cyclones?.[0]?.to_date ?? cyclone?.last_updated_at),
    });
  }

  const elevatedRivers = (liveRivers?.items || []).filter(
    (r: any) => r.current_stage && r.current_stage !== "Normal" && r.sensor_qc_flag !== "suspected_sensor_spike"
  );
  if (elevatedRivers.length > 0) {
    const isCorroborated = (r: any) =>
      r.alert_confidence === "Corroborated (High Confidence)" ||
      Number(r.corroboration_count ?? 2) >= 2 ||
      Number(r.consecutive_alert_readings ?? 0) >= 2;
    const corroboratedMajor = elevatedRivers.some((r: any) => r.current_stage === "Major Flood" && isCorroborated(r));
    const anyCorroborated = elevatedRivers.some(isCorroborated);
    activeAlerts.push({
      id: "rivers",
      severity: corroboratedMajor ? "CRITICAL" : anyCorroborated ? "HIGH" : "ADVISORY",
      hazardKey: "rivers",
      title: anyCorroborated
        ? `River Flood Alert (${elevatedRivers.length} Gauge${elevatedRivers.length > 1 ? "s" : ""})`
        : `River Level Watch — Verifying Sensor (${elevatedRivers.length} Gauge${elevatedRivers.length > 1 ? "s" : ""})`,
      detail: elevatedRivers
        .slice(0, 3)
        .map(
          (r: any) =>
            `${r.gauge} (${r.current_stage}: ${r.water_level_m}m${r.corroboration_count >= 2 ? " • Corroborated" : ""})`
        )
        .join(" • "),
      detectedAt: formatDetectedTime(elevatedRivers[0]?.observed_at),
    });
  }

  const spillingRes = (extendedHazards?.reservoir_spillway?.items || []).filter(
    (r: any) => Number(r.spill_risk_score || 0) >= 80 && r.is_recent !== false
  );
  if (spillingRes.length > 0) {
    activeAlerts.push({
      id: "spillway",
      severity: spillingRes.some((r: any) => r.spill_status === "Spilling Now") ? "HIGH" : "ADVISORY",
      hazardKey: "reservoir_spillway",
      title: `Reservoir Spillway & Downstream Rise (${spillingRes.length} Recent Reservoirs)`,
      detail: spillingRes
        .slice(0, 3)
        .map((r: any) => `${r.reservoir} (${r.district}, ${r.storage_pct}%${r.est_downstream_rise_m > 0 ? `, +${r.est_downstream_rise_m}m` : ""})`)
        .join(" • "),
      detectedAt: formatDetectedTime(spillingRes[0]?.last_detected_at ?? extendedHazards?.reservoir_spillway?.last_detected_at),
    });
  }

  const highLandslideGns = (gnStats?.items || []).filter(
    (g: any) => g.dynamic_risk_level === "Very High" || g.dynamic_risk_level === "High"
  );
  if (highLandslideGns.length > 0) {
    activeAlerts.push({
      id: "landslides",
      severity: highLandslideGns.some((g: any) => g.dynamic_risk_level === "Very High") ? "CRITICAL" : "HIGH",
      hazardKey: "landslides",
      title: `High Landslide Risk (${highLandslideGns.length}+ GN Divisions)`,
      detail: highLandslideGns.slice(0, 3).map((g: any) => `${g.name} (${g.district}: ${(g.dynamic_risk_score * 100).toFixed(0)}%)`).join(" • "),
      detectedAt: formatDetectedTime(highLandslideGns[0]?.observed_at ?? weather?.observed_at),
    });
  }

  const highFlashGns = (extendedHazards?.urban_flash_flood?.gn_items || []).filter(
    (g: any) => g.risk_level === "Extreme" || g.risk_level === "High"
  );
  if (highFlashGns.length > 0) {
    const extCount = Number(extendedHazards?.urban_flash_flood?.gn_extreme_count ?? 0);
    const highExtCount = Number(extendedHazards?.urban_flash_flood?.gn_high_extreme_count ?? highFlashGns.length);
    activeAlerts.push({
      id: "flash_flood",
      severity: extCount > 0 || highFlashGns.some((g: any) => g.risk_level === "Extreme") ? "CRITICAL" : "HIGH",
      hazardKey: "urban_flash_flood",
      title:
        extCount > 0
          ? `Urban Flash Flood Risk (${extCount} Critical • ${highExtCount} High+ GNs)`
          : `Urban Flash Flood Risk (${highExtCount} High-Risk GNs)`,
      detail: highFlashGns.slice(0, 3).map((g: any) => `${g.gn_division} (${g.district}: ${g.rain_1h_peak_mm}mm/h)`).join(" • "),
      detectedAt: formatDetectedTime(extendedHazards?.urban_flash_flood?.last_detected_at),
    });
  }

  if ((fires?.count ?? 0) > 0) {
    activeAlerts.push({
      id: "fires",
      severity: fires.items?.some((f: any) => f.intensity_class === "Extreme" || f.intensity_class === "High") ? "HIGH" : "ADVISORY",
      hazardKey: "fires",
      title: `Active Fires Detected (${fires.count} in 24h)`,
      detail: (fires.items || []).slice(0, 3).map((f: any) => `${f.gn_division ?? f.district} (${f.frp_mw ?? "—"} MW)`).join(" • "),
      detectedAt: latestFireDetected,
    });
  }

  if (powerAlertCount > 0) {
    const outList = (powerOutages?.items || []).filter((p: any) => p.outage_proxy_status === "possible_outage_drop");
    activeAlerts.push({
      id: "power",
      severity: "HIGH",
      hazardKey: "power",
      title: `Power Blackout Proxy (${powerAlertCount} District${powerAlertCount > 1 ? "s" : ""})`,
      detail: outList.slice(0, 3).map((p: any) => `${p.district} (-${p.radiance_drop_pct}%)`).join(" • "),
      detectedAt: formatDetectedTime(latestPowerOutageItem?.latest_cmr_granule_time ?? powerOutages?.last_updated_at),
    });
  }

  const sigmetAffectsSriLanka = (s: any): boolean => {
    if (typeof s?.affects_sri_lanka_land === "boolean") return s.affects_sri_lanka_land;
    // Fallback bbox check against Sri Lanka land + 30km coastal buffer (5.65-10.15N, 79.25-82.15E)
    const rings: any[] = Array.isArray(s?.rings) ? s.rings : [];
    for (const ring of rings) {
      if (!Array.isArray(ring) || ring.length < 3) continue;
      const lons = ring.map((p: any) => Number(p[0])).filter((v: number) => Number.isFinite(v));
      const lats = ring.map((p: any) => Number(p[1])).filter((v: number) => Number.isFinite(v));
      if (!lons.length || !lats.length) continue;
      const overlaps =
        !(Math.max(...lons) < 79.25 || Math.min(...lons) > 82.15 || Math.max(...lats) < 5.65 || Math.min(...lats) > 10.15);
      if (overlaps) return true;
    }
    return false;
  };

  const activeSigmets: any[] = extendedHazards?.lightning?.aviation_weather?.active_sigmets || [];
  const landSigmets = activeSigmets.filter(sigmetAffectsSriLanka);
  if (landSigmets.length > 0) {
    activeAlerts.push({
      id: "sigmet",
      severity: landSigmets.some((s: any) => s.is_thunderstorm) ? "CRITICAL" : "HIGH",
      hazardKey: "lightning",
      title: `Official Colombo FIR (VCCF) SIGMET Over Sri Lanka (${landSigmets.length} Active)`,
      detail: landSigmets
        .slice(0, 3)
        .map((s: any) => `${s.summary}${s.affected_districts?.length ? ` • ${s.affected_districts.slice(0, 3).join(", ")}` : ""}${s.valid_to_slst ? ` • Until ${s.valid_to_slst}` : ""}`)
        .join(" • "),
      detectedAt: formatDetectedTime(extendedHazards?.lightning?.aviation_weather?.fetched_at),
    });
  }

  const highLightningDistricts = (extendedHazards?.lightning?.items || []).filter(
    (l: any) => l.risk_level === "Extreme" || l.risk_level === "High"
  );
  const highLightningDs = (extendedHazards?.lightning?.ds_items || []).filter(
    (l: any) => l.risk_level === "Extreme" || l.risk_level === "High"
  );
  if (highLightningDistricts.length > 0 || highLightningDs.length > 0) {
    const imminentStorm = highLightningDistricts.some(
      (l: any) => l.thunderstorm_active_now || l.now_3h_risk_level === "Extreme" || l.now_3h_risk_level === "High"
    );
    const listSrc = highLightningDistricts.length > 0 ? highLightningDistricts : highLightningDs;
    activeAlerts.push({
      id: "lightning",
      severity: imminentStorm ? "HIGH" : highLightningDistricts.some((l: any) => l.risk_level === "Extreme") ? "HIGH" : "ADVISORY",
      hazardKey: "lightning",
      title: `Lightning & Thunderstorms (${highLightningDistricts.length || highLightningDs.length} ${highLightningDistricts.length > 0 ? "Districts" : "DS Divisions"}${imminentStorm ? " • Active/Next 3h" : ""})`,
      detail: listSrc
        .slice(0, 4)
        .map((l: any) => {
          const place = highLightningDistricts.length > 0 ? l.district : `${l.ds_division} DS`;
          const win = l.peak_window_slst || "Next 24h";
          const gust = l.wind_gusts_kmh ? ` • Gusts ${Math.round(Number(l.wind_gusts_kmh))}km/h` : "";
          return `${place} (${win}${gust})`;
        })
        .join(" • "),
      detectedAt: formatDetectedTime(extendedHazards?.lightning?.last_detected_at),
    });
  }

  const unhealthyAq = (airQuality?.items || []).filter((a: any) => Number(a.us_aqi || 0) > 100);
  if (unhealthyAq.length > 0) {
    activeAlerts.push({
      id: "air_quality",
      severity: unhealthyAq.some((a: any) => Number(a.us_aqi || 0) > 150) ? "HIGH" : "ADVISORY",
      hazardKey: "air_quality",
      title: `Unhealthy Air Quality (${unhealthyAq.length} Districts AQI > 100)`,
      detail: unhealthyAq.slice(0, 4).map((a: any) => `${a.district} (AQI ${Math.round(a.us_aqi)})`).join(" • "),
      detectedAt: formatDetectedTime(unhealthyAq[0]?.observed_at ?? airQuality?.last_updated_at),
    });
  }

  const highWaves = (extendedHazards?.coastal_waves?.items || []).filter((w: any) => w.risk_level === "High");
  if (highWaves.length > 0) {
    activeAlerts.push({
      id: "coastal_waves",
      severity: "HIGH",
      hazardKey: "coastal_waves",
      title: `High Coastal Waves & Surge (${highWaves.length} Sectors)`,
      detail: highWaves.slice(0, 3).map((w: any) => `${w.sector} (${w.wave_24h_peak_m}m)`).join(" • "),
      detectedAt: formatDetectedTime(extendedHazards?.coastal_waves?.last_detected_at),
    });
  }

  const highDengueCount = extendedHazards?.dengue?.high_suitability_count ?? 0;
  if (highDengueCount > 0) {
    const topDs = (extendedHazards?.dengue?.items || []).slice(0, 3);
    activeAlerts.push({
      id: "dengue",
      severity: "ADVISORY",
      hazardKey: "dengue",
      title: `Dengue High Climatic Suitability (${highDengueCount} DS Divisions)`,
      detail: topDs.map((d: any) => `${d.ds_division} (${d.district}: ${d.dengue_suitability_score}/100)`).join(" • "),
      detectedAt: formatDetectedTime(extendedHazards?.dengue?.last_detected_at),
    });
  }

  const swRisk = extendedHazards?.space_weather?.current?.risk_level;
  if (swRisk && swRisk !== "Low") {
    activeAlerts.push({
      id: "space_weather",
      severity: swRisk === "Extreme" || swRisk === "High" ? "HIGH" : "ADVISORY",
      hazardKey: "space_weather",
      title: `Geomagnetic Storm (${extendedHazards.space_weather.current.g_scale})`,
      detail: extendedHazards.space_weather.current.sri_lanka_impact,
      detectedAt: formatDetectedTime(extendedHazards?.space_weather?.last_detected_at),
    });
  }

  // Colombo FIR (VCCF) — Sri Lanka Airspace & Aircraft Emergencies
  const avData = extendedHazards?.aviation;
  const avEmerg = avData?.emergencies_and_alerts?.count ?? 0;
  const avMissed = avData?.missed_signals?.count ?? 0;
  const avRadio = avData?.radio_disturbances?.count ?? 0;
  const avSevWx = avData?.severe_weather_warning?.count ?? 0;
  const avTotalAlerts = avEmerg + avMissed + avRadio + avSevWx;
  if (avTotalAlerts > 0) {
    const parts: string[] = [];
    if (avEmerg > 0) parts.push(`Emergencies (${avEmerg}): ${(avData.emergencies_and_alerts.flight_numbers || []).slice(0, 3).join(", ")}`);
    if (avMissed > 0) parts.push(`Missed Signals (${avMissed}): ${(avData.missed_signals.flight_numbers || []).slice(0, 3).join(", ")}`);
    if (avRadio > 0) parts.push(`Radio Disturbances (${avRadio}): ${(avData.radio_disturbances.flight_numbers || []).slice(0, 3).join(", ")}`);
    if (avSevWx > 0) parts.push(`Severe Weather (${avSevWx}): ${(avData.severe_weather_warning.flight_numbers || []).slice(0, 3).join(", ")}`);
    activeAlerts.push({
      id: "aviation",
      severity: avEmerg > 0 || avMissed > 0 ? "CRITICAL" : "HIGH",
      hazardKey: "aviation",
      title: `Colombo FIR (VCCF) Aviation Alert (${avTotalAlerts} Aircraft)`,
      detail: parts.join(" • "),
      detectedAt: formatDetectedTime(avData?.last_detected_at),
    });
  }

  const sevRank: Record<string, number> = { CRITICAL: 0, HIGH: 1, ADVISORY: 2 };
  activeAlerts.sort((a, b) => sevRank[a.severity] - sevRank[b.severity]);

  const criticalCount = activeAlerts.filter((a) => a.severity === "CRITICAL").length;
  const highCount = activeAlerts.filter((a) => a.severity === "HIGH").length;
  const advisoryCount = activeAlerts.filter((a) => a.severity === "ADVISORY").length;
  const visibleAlerts = alertFilter === "ALL" ? activeAlerts : activeAlerts.filter((a) => a.severity === alertFilter);

  function renderAlertIcon(key: HazardMapKey) {
    switch (key) {
      case "landslides":
        return <ShieldAlert className="w-4 h-4" />;
      case "rivers":
      case "coastal_waves":
      case "tsunami":
        return <Waves className="w-4 h-4" />;
      case "reservoir_spillway":
        return <Gauge className="w-4 h-4" />;
      case "urban_flash_flood":
        return <Droplets className="w-4 h-4" />;
      case "fires":
        return <Flame className="w-4 h-4" />;
      case "power":
        return <Activity className="w-4 h-4" />;
      case "lightning":
        return <CloudLightning className="w-4 h-4" />;
      case "air_quality":
        return <Wind className="w-4 h-4" />;
      case "cyclone":
        return <CloudRain className="w-4 h-4" />;
      case "dengue":
        return <Bug className="w-4 h-4" />;
      case "space_weather":
        return <Radio className="w-4 h-4" />;
      case "aviation":
        return <Plane className="w-4 h-4" />;
      default:
        return <AlertTriangle className="w-4 h-4" />;
    }
  }

  const cardBase =
    "rounded-2xl border border-slate-800 hover:border-sky-500/60 bg-slate-900/70 p-4 sm:p-5 flex flex-col gap-3 transition cursor-pointer group overflow-hidden";

  return (
    <div className="min-h-screen flex flex-col bg-slate-950 text-slate-100 overflow-x-hidden">
      {/* Compact Live Header */}
      <header className="sticky top-0 z-30 border-b border-slate-800/90 bg-slate-950/95 backdrop-blur">
        <div className="max-w-[1600px] mx-auto px-3 sm:px-4 py-3 flex flex-wrap items-center justify-between gap-2.5">
          <div className="flex items-center gap-2.5 sm:gap-3 min-w-0">
            <div className="w-9 h-9 sm:w-10 sm:h-10 rounded-xl bg-gradient-to-br from-rose-500 via-red-500 to-amber-500 flex items-center justify-center font-black text-white text-xs sm:text-sm tracking-wider shadow-lg shadow-rose-950/50 shrink-0">
              SOS
            </div>
            <div className="min-w-0">
              <h1 className="text-sm sm:text-base font-extrabold tracking-tight text-white truncate">
                Sri Lanka SOS — Live Multi-Hazard & Emergency Alerts
              </h1>
              <p className="text-[11px] text-slate-400 truncate">
                16 Live Hazard Feeds • 14,043 GN & 339 DS Divisions • Colombo FIR (VCCF) • SLST
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2 shrink-0">
            <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-emerald-950/60 border border-emerald-500/30 text-[11px] sm:text-xs text-emerald-300 font-medium">
              <span className={`w-2 h-2 rounded-full ${isInitialSyncing ? "bg-sky-400 animate-ping" : "bg-emerald-400 animate-pulse"}`} />
              {isInitialSyncing && !lastSyncedAt
                ? "Loading live feeds..."
                : isInitialSyncing
                ? `Refreshing live • ${lastSyncedAt}`
                : `Auto-Sync Live${lastSyncedAt ? ` • ${lastSyncedAt}` : ""}`}
            </span>
          </div>
        </div>
      </header>

      {/* Main Content */}
      <main className="flex-1 max-w-[1600px] w-full mx-auto px-3 sm:px-4 py-4 sm:py-5 space-y-5">
        {/* TOP ACTIVE ALERTS COMMAND BOX */}
        <section
          className={`relative overflow-hidden rounded-3xl border shadow-2xl backdrop-blur-xl transition-all ${
            criticalCount > 0
              ? "border-rose-500/50 bg-gradient-to-br from-rose-950/55 via-slate-900/95 to-slate-950 shadow-rose-950/40"
              : highCount > 0
              ? "border-amber-500/45 bg-gradient-to-br from-amber-950/40 via-slate-900/95 to-slate-950 shadow-amber-950/30"
              : activeAlerts.length > 0
              ? "border-sky-500/45 bg-gradient-to-br from-sky-950/40 via-slate-900/95 to-slate-950 shadow-sky-950/30"
              : "border-emerald-500/45 bg-gradient-to-br from-emerald-950/40 via-slate-900/95 to-slate-950 shadow-emerald-950/30"
          }`}
        >
          {/* Ambient Glow & Top Accent Strip */}
          <div
            className={`pointer-events-none absolute -top-24 -right-24 w-72 h-72 rounded-full blur-3xl opacity-20 ${
              criticalCount > 0
                ? "bg-rose-500"
                : highCount > 0
                ? "bg-amber-400"
                : activeAlerts.length > 0
                ? "bg-sky-400"
                : "bg-emerald-400"
            }`}
          />
          <div
            className={`h-1.5 w-full ${
              criticalCount > 0
                ? "bg-gradient-to-r from-rose-600 via-orange-400 to-rose-600"
                : highCount > 0
                ? "bg-gradient-to-r from-amber-500 via-yellow-300 to-orange-500"
                : activeAlerts.length > 0
                ? "bg-gradient-to-r from-sky-500 via-cyan-300 to-indigo-500"
                : "bg-gradient-to-r from-emerald-500 via-teal-300 to-emerald-500"
            }`}
          />

          <div className="relative p-5 sm:p-6 space-y-5">
            {/* Command Header Row */}
            <div className="flex flex-wrap items-center justify-between gap-4">
              <div className="flex items-center gap-3.5">
                <div
                  className={`relative p-3 rounded-2xl border shadow-inner ${
                    criticalCount > 0
                      ? "bg-rose-500/20 text-rose-300 border-rose-400/40"
                      : highCount > 0
                      ? "bg-amber-500/20 text-amber-300 border-amber-400/40"
                      : activeAlerts.length > 0
                      ? "bg-sky-500/20 text-sky-300 border-sky-400/40"
                      : "bg-emerald-500/20 text-emerald-300 border-emerald-400/40"
                  }`}
                >
                  {activeAlerts.length > 0 ? (
                    <>
                      <AlertTriangle className="w-6 h-6" />
                      <span className="absolute -top-1 -right-1 flex h-3 w-3">
                        <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-rose-400 opacity-80" />
                        <span className="relative inline-flex rounded-full h-3 w-3 bg-rose-500 ring-2 ring-slate-950" />
                      </span>
                    </>
                  ) : (
                    <CheckCircle2 className="w-6 h-6" />
                  )}
                </div>
                <div>
                  <div className="flex flex-wrap items-center gap-2.5">
                    <h2 className="text-base sm:text-lg font-extrabold text-white tracking-tight">
                      Active Sri Lanka Hazard Alerts
                    </h2>
                    <span
                      className={`text-[11px] font-mono font-semibold px-2.5 py-0.5 rounded-full border ${
                        criticalCount > 0
                          ? "bg-rose-500/20 text-rose-200 border-rose-400/40"
                          : highCount > 0
                          ? "bg-amber-500/20 text-amber-200 border-amber-400/40"
                          : "bg-sky-500/20 text-sky-200 border-sky-400/40"
                      }`}
                    >
                      {activeAlerts.length} Active • 16 Live Feeds
                    </span>
                  </div>
                  <p className="text-xs text-slate-400 mt-0.5">
                    National multi-hazard command center • Click any alert to open its interactive Sri Lanka map (SLST)
                  </p>
                </div>
              </div>

              {/* Filter Pills + Collapse Toggle */}
              <div className="flex flex-wrap items-center gap-2.5">
                {activeAlerts.length > 0 && (
                  <div className="flex items-center gap-1 bg-slate-950/90 p-1 rounded-xl border border-slate-800/90 shadow-inner">
                    {(
                      [
                        { k: "ALL", label: `All`, count: activeAlerts.length, dot: "bg-slate-300", active: "bg-slate-800 text-white shadow" },
                        { k: "CRITICAL", label: `Critical`, count: criticalCount, dot: "bg-rose-500", active: "bg-rose-600/90 text-white shadow shadow-rose-900/50" },
                        { k: "HIGH", label: `High`, count: highCount, dot: "bg-amber-400", active: "bg-amber-500 text-slate-950 font-bold" },
                        { k: "ADVISORY", label: `Advisory`, count: advisoryCount, dot: "bg-sky-400", active: "bg-sky-500 text-slate-950 font-bold" },
                      ] as const
                    ).map((tab) => (
                      <button
                        key={tab.k}
                        type="button"
                        onClick={() => setAlertFilter(tab.k)}
                        className={`px-2.5 py-1.5 rounded-lg text-[11px] font-mono inline-flex items-center gap-1.5 transition ${
                          alertFilter === tab.k ? tab.active : "text-slate-400 hover:text-slate-200 hover:bg-slate-900/70"
                        }`}
                      >
                        <span className={`w-1.5 h-1.5 rounded-full ${alertFilter === tab.k ? "bg-current" : tab.dot}`} />
                        {tab.label}
                        <span className="opacity-80">({tab.count})</span>
                      </button>
                    ))}
                  </div>
                )}
                <button
                  type="button"
                  onClick={() => setAlertsExpanded((v) => !v)}
                  className="px-3 py-1.5 rounded-xl bg-slate-900/90 hover:bg-slate-800 border border-slate-700/80 text-xs text-slate-200 font-medium transition"
                >
                  {alertsExpanded ? "Minimize" : "Expand"}
                </button>
              </div>
            </div>

            {/* Alert Cards Grid */}
            {alertsExpanded && (
              <>
                {activeAlerts.length === 0 ? (
                  <div className="rounded-2xl bg-emerald-950/35 border border-emerald-700/40 px-5 py-4 text-xs text-emerald-200 flex items-center justify-between gap-2">
                    <span className="flex items-center gap-2.5 font-medium">
                      <CheckCircle2 className="w-4 h-4 text-emerald-400 shrink-0" />
                      All clear — no elevated or critical hazard alerts currently active across Sri Lanka.
                    </span>
                    <span className="text-[11px] font-mono text-emerald-300/80 shrink-0">{lastSyncedAt}</span>
                  </div>
                ) : visibleAlerts.length === 0 ? (
                  <div className="rounded-2xl bg-slate-950/75 border border-slate-800 px-5 py-4 text-xs text-slate-400">
                    No active alerts in the <span className="font-mono text-slate-200 font-semibold">{alertFilter}</span> category right now.
                  </div>
                ) : (
                  <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-3.5">
                    {visibleAlerts.map((al) => {
                      const isCrit = al.severity === "CRITICAL";
                      const isHigh = al.severity === "HIGH";
                      const chips = al.detail.split(" • ").filter(Boolean);
                      return (
                        <button
                          key={al.id}
                          type="button"
                          onClick={() => setActiveMapHazard(al.hazardKey)}
                          className={`group/al relative overflow-hidden text-left rounded-2xl border p-4 transition-all duration-200 hover:-translate-y-0.5 hover:shadow-xl flex flex-col justify-between gap-3 ${
                            isCrit
                              ? "bg-gradient-to-b from-rose-950/60 to-slate-950/95 border-rose-500/40 hover:border-rose-400/80 shadow-rose-950/30"
                              : isHigh
                              ? "bg-gradient-to-b from-amber-950/45 to-slate-950/95 border-amber-500/35 hover:border-amber-400/80 shadow-amber-950/20"
                              : "bg-gradient-to-b from-slate-900/90 to-slate-950/95 border-slate-800 hover:border-sky-400/70"
                          }`}
                        >
                          {/* Vertical Severity Glow Bar */}
                          <span
                            className={`absolute left-0 top-3 bottom-3 w-1 rounded-r-full ${
                              isCrit ? "bg-rose-500" : isHigh ? "bg-amber-400" : "bg-sky-400"
                            }`}
                          />

                          <div className="pl-2 space-y-2.5">
                            <div className="flex items-start justify-between gap-2.5">
                              <div className="flex items-center gap-2.5 min-w-0">
                                <span
                                  className={`p-2 rounded-xl border shrink-0 ${
                                    isCrit
                                      ? "bg-rose-500/20 text-rose-300 border-rose-500/30"
                                      : isHigh
                                      ? "bg-amber-500/20 text-amber-300 border-amber-500/30"
                                      : "bg-sky-500/15 text-sky-300 border-sky-500/25"
                                  }`}
                                >
                                  {renderAlertIcon(al.hazardKey)}
                                </span>
                                <span className="text-[13px] font-bold text-white leading-snug">{al.title}</span>
                              </div>
                              <span
                                className={`text-[10px] font-mono font-bold px-2.5 py-0.5 rounded-full shrink-0 tracking-wider ${
                                  isCrit
                                    ? "bg-rose-500 text-white shadow-sm shadow-rose-500/50"
                                    : isHigh
                                    ? "bg-amber-400 text-slate-950 shadow-sm shadow-amber-400/30"
                                    : "bg-sky-500/20 text-sky-300 border border-sky-400/40"
                                }`}
                              >
                                {al.severity}
                              </span>
                            </div>

                            {/* Organized Location / Metric Chips */}
                            <div className="flex flex-wrap gap-1.5">
                              {chips.map((chip, idx) => (
                                <span
                                  key={idx}
                                  className="text-[11px] font-medium text-slate-200 bg-slate-900/95 border border-slate-800 px-2.5 py-1 rounded-lg"
                                >
                                  {chip}
                                </span>
                              ))}
                            </div>
                          </div>

                          <div className="pl-2 pt-2.5 border-t border-slate-800/80 flex flex-wrap items-center justify-between gap-2 text-[10px] font-mono">
                            <span className="text-slate-400 truncate">Detected: {al.detectedAt}</span>
                            <div className="flex items-center gap-1.5 shrink-0">
                              {(al.hazardKey === "reservoir_spillway" ||
                                al.hazardKey === "rivers" ||
                                al.hazardKey === "landslides" ||
                                al.hazardKey === "urban_flash_flood") && (
                                <span
                                  role="button"
                                  tabIndex={0}
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    openAffectedDivisions(
                                      al.hazardKey,
                                      "GN",
                                      `Affected GN Divisions — ${al.title}`,
                                      `Live affected Grama Niladhari divisions • Detected ${al.detectedAt}`
                                    );
                                  }}
                                  onKeyDown={(e) => {
                                    if (e.key === "Enter") {
                                      e.stopPropagation();
                                      openAffectedDivisions(
                                        al.hazardKey,
                                        "GN",
                                        `Affected GN Divisions — ${al.title}`,
                                        `Live affected Grama Niladhari divisions • Detected ${al.detectedAt}`
                                      );
                                    }
                                  }}
                                  className="text-amber-300 hover:text-white bg-amber-500/15 hover:bg-amber-500/30 border border-amber-500/35 px-2 py-1 rounded-lg transition cursor-pointer underline underline-offset-2"
                                >
                                  Affected GNs
                                </span>
                              )}
                              {(al.hazardKey === "lightning" || al.hazardKey === "dengue") && (
                                <span
                                  role="button"
                                  tabIndex={0}
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    openAffectedDivisions(
                                      al.hazardKey,
                                      "DS",
                                      `Affected DS Divisions — ${al.title}`,
                                      `Live affected Divisional Secretariat divisions • Detected ${al.detectedAt}`
                                    );
                                  }}
                                  onKeyDown={(e) => {
                                    if (e.key === "Enter") {
                                      e.stopPropagation();
                                      openAffectedDivisions(
                                        al.hazardKey,
                                        "DS",
                                        `Affected DS Divisions — ${al.title}`,
                                        `Live affected Divisional Secretariat divisions • Detected ${al.detectedAt}`
                                      );
                                    }
                                  }}
                                  className="text-emerald-300 hover:text-white bg-emerald-500/15 hover:bg-emerald-500/30 border border-emerald-500/35 px-2 py-1 rounded-lg transition cursor-pointer underline underline-offset-2"
                                >
                                  Affected DS Divisions
                                </span>
                              )}
                              <span className="text-sky-300 group-hover/al:text-white bg-sky-500/10 group-hover/al:bg-sky-500/30 border border-sky-500/20 px-2 py-1 rounded-lg inline-flex items-center gap-1 transition">
                                <MapPin className="w-3 h-3" /> Map →
                              </span>
                            </div>
                          </div>
                        </button>
                      );
                    })}
                  </div>
                )}
              </>
            )}
          </div>
        </section>

        <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
          {/* CARD 1: LANDSLIDES */}
          <section className={cardBase} onClick={() => setActiveMapHazard("landslides")}>
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div className="flex items-center gap-2.5">
                <div className="p-2 rounded-lg bg-rose-500/15 text-rose-400">
                  <ShieldAlert className="w-5 h-5" />
                </div>
                <div>
                  <h2 className="text-sm font-semibold text-white flex items-center gap-2">
                    Landslide Risk (14,043 GN Divisions)
                    <span className="text-[10px] font-normal px-1.5 py-0.5 rounded bg-slate-800 text-sky-300 inline-flex items-center gap-1 group-hover:bg-sky-500/20">
                      <MapPin className="w-3 h-3" /> Map
                    </span>
                  </h2>
                  <p className="text-[11px] text-slate-400">
                    30m FABDEM + NBRO 1:10k/50k Geology + Multi-Storm ML + {extendedHazards?.ground_rainfall?.summary?.active_gauges ?? "400+"} Live Gauges
                  </p>
                </div>
              </div>
              <div className="text-right">
                <div className="text-lg font-bold font-mono text-rose-300">
                  {peakGn?.dynamic_risk_score != null ? `${(peakGn.dynamic_risk_score * 100).toFixed(1)}%` : "—"}
                </div>
                <div className="text-[10px] text-slate-400">Peak: {peakGn?.name ?? "—"} ({peakGn?.dynamic_risk_level ?? "—"})</div>
              </div>
            </div>

            <div className="flex items-center justify-between gap-2" onClick={(e) => e.stopPropagation()}>
              <input
                value={gnFilter}
                onChange={(e) => {
                  const val = e.target.value;
                  setGnFilter(val);
                  gnFilterRef.current = val;
                  if (gnDebounceRef.current) clearTimeout(gnDebounceRef.current);
                  gnDebounceRef.current = setTimeout(() => {
                    apiGet(`/api/v1/analytics/gn-division?limit=100${val ? `&q=${encodeURIComponent(val)}` : ""}`)
                      .then(setGnStats)
                      .catch(() => {});
                  }, 250);
                }}
                placeholder="Search any of 14,043 GN divisions..."
                className="w-full rounded-lg bg-slate-950 border border-slate-700 px-3 py-1.5 text-xs text-white focus:outline-none focus:border-rose-400"
              />
            </div>

            <div className="max-h-60 overflow-y-auto overflow-x-auto">
              <table className="w-full text-xs text-left">
                <thead className="text-slate-400 border-b border-slate-800 sticky top-0 bg-slate-900">
                  <tr>
                    <th className="py-1.5 pr-2">GN Division</th>
                    <th className="py-1.5 pr-2">District</th>
                    <th className="py-1.5 pr-2">Slope</th>
                    <th className="py-1.5 pr-2">Ensemble Risk</th>
                    <th className="py-1.5">48h Rain</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/70">
                  {(gnStats?.items || []).slice(0, 15).map((g: any) => (
                    <tr key={g.gn_code}>
                      <td className="py-1.5 pr-2 font-medium text-white">{g.name}</td>
                      <td className="py-1.5 pr-2 text-slate-400">{g.district}</td>
                      <td className="py-1.5 pr-2 font-mono">{g.slope_deg}°</td>
                      <td className="py-1.5 pr-2 font-mono text-rose-300 font-semibold">
                        {g.dynamic_risk_score != null ? `${(g.dynamic_risk_score * 100).toFixed(1)}% (${g.dynamic_risk_level})` : "—"}
                      </td>
                      <td className="py-1.5 font-mono text-sky-300">{g.rain_48h_mm ?? "—"} mm</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="text-[10px] font-mono text-slate-400 border-t border-slate-800/80 pt-2">
              Last detected / scored: <span className="text-slate-200">{formatDetectedTime(peakGn?.observed_at ?? weather?.observed_at)}</span>
            </p>
          </section>

          {/* CARD 2: RIVER WATER LEVEL & FLOOD RISK */}
          <section className={cardBase} onClick={() => setActiveMapHazard("rivers")}>
            <div className="flex items-start justify-between gap-2">
              <div className="flex items-center gap-2.5">
                <div className="p-2 rounded-lg bg-sky-500/15 text-sky-400">
                  <Waves className="w-5 h-5" />
                </div>
                <div>
                  <h2 className="text-sm font-semibold text-white flex items-center gap-2">
                    River Water Levels & Flood Risk
                    <span className="text-[10px] font-normal px-1.5 py-0.5 rounded bg-slate-800 text-sky-300 inline-flex items-center gap-1 group-hover:bg-sky-500/20">
                      <MapPin className="w-3 h-3" /> Map
                    </span>
                  </h2>
                  <p className="text-[11px] text-slate-400">Sri Lanka Irrigation Dept Live Gauges ({liveRivers?.count ?? 0}) + 24h Projection</p>
                </div>
              </div>
              <div className="text-right">
                <div className={`text-lg font-bold font-mono ${elevatedRiversCount > 0 ? "text-rose-400" : "text-emerald-400"}`}>
                  {elevatedRiversCount} / {liveRivers?.count ?? 0}
                </div>
                <div className="text-[10px] text-slate-400">Elevated / Total Gauges</div>
              </div>
            </div>

            <div className="max-h-72 overflow-y-auto overflow-x-auto">
              <table className="w-full text-xs text-left">
                <thead className="text-slate-400 border-b border-slate-800 sticky top-0 bg-slate-900">
                  <tr>
                    <th className="py-1.5 pr-2">Station (Basin)</th>
                    <th className="py-1.5 pr-2">Level (m)</th>
                    <th className="py-1.5 pr-2">Alert / Minor</th>
                    <th className="py-1.5 pr-2">Now</th>
                    <th className="py-1.5">24h Proj.</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/70">
                  {(liveRivers?.items || []).slice(0, 15).map((rv: any, idx: number) => (
                    <tr key={idx}>
                      <td className="py-1.5 pr-2 font-medium text-white">
                        {rv.gauge ?? "—"} <span className="text-slate-400 font-normal">({rv.basin ?? "—"})</span>
                      </td>
                      <td className="py-1.5 pr-2 font-mono text-sky-300">{rv.water_level_m ?? "—"}</td>
                      <td className="py-1.5 pr-2 font-mono text-slate-400">
                        {rv.alert_level_m ?? "—"} / {rv.minor_flood_m ?? "—"}
                      </td>
                      <td className="py-1.5 pr-2 font-mono">
                        <span className={rv.current_stage === "Normal" ? "text-emerald-400" : "text-rose-400 font-semibold"}>
                          {rv.current_stage ?? "—"}
                        </span>
                      </td>
                      <td className="py-1.5 font-mono text-amber-300">
                        <div>
                          {rv.projected_stage_24h ?? "—"}
                          {rv.projected_level_24h_m != null ? ` (${rv.projected_level_24h_m}m)` : ""}
                        </div>
                        {Number(rv.spillway_stage_rise_m || 0) > 0 && (
                          <div className="text-[10px] text-rose-300">
                            +{rv.spillway_stage_rise_m}m spillway ({rv.upstream_spilling_reservoirs || "Upstream"})
                          </div>
                        )}
                        {rv.routing_eta_summary && (
                          <div className="text-[10px] text-cyan-300">
                            🌊 {rv.routing_eta_summary}
                          </div>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="text-[10px] font-mono text-slate-400 border-t border-slate-800/80 pt-2">
              Last detected gauge reading: <span className="text-slate-200">{formatDetectedTime(liveRivers?.items?.[0]?.observed_at)}</span>
            </p>
          </section>

          {/* 30m HAND + SENTINEL-1 ML COMPOUND BASIN FLOOD MODELS (RIVER + URBAN FLASH) */}
          <BasinFloodModelsCard basinModels={basinModels} />

          {/* LIVE GROUND VERIFICATION ("IS IT FLOODING HERE?") — Full Hindcast Scorecard moved to /model-scorecard */}
          <FloodValidationAndReportsCard mode="verify_only" />

          {/* CARD 3: CYCLONE RISKS */}
          <section className={cardBase} onClick={() => setActiveMapHazard("cyclone")}>
            <div className="flex items-start justify-between gap-2">
              <div className="flex items-center gap-2.5">
                <div className="p-2 rounded-lg bg-indigo-500/15 text-indigo-400">
                  <CloudRain className="w-5 h-5" />
                </div>
                <div>
                  <h2 className="text-sm font-semibold text-white flex items-center gap-2">
                    Cyclone Risk (Bay of Bengal & Arabian Sea)
                    <span className="text-[10px] font-normal px-1.5 py-0.5 rounded bg-slate-800 text-sky-300 inline-flex items-center gap-1 group-hover:bg-sky-500/20">
                      <MapPin className="w-3 h-3" /> Map
                    </span>
                  </h2>
                  <p className="text-[11px] text-slate-400">GDACS Live Tropical Cyclones + Sri Lanka MSLP & Gale Wind</p>
                </div>
              </div>
              <span
                className={`text-xs font-mono px-2.5 py-1 rounded-md border ${
                  cyclone?.risk_level?.startsWith("High") || cyclone?.risk_level?.startsWith("Elevated")
                    ? "bg-rose-950 text-rose-300 border-rose-700"
                    : cyclone?.risk_level?.startsWith("Watch")
                    ? "bg-amber-950 text-amber-300 border-amber-700"
                    : "bg-emerald-950 text-emerald-300 border-emerald-700"
                }`}
              >
                {cyclone?.risk_level ?? "Low (No Active Cyclone)"}
              </span>
            </div>

            <div className="grid grid-cols-3 gap-2.5 text-xs">
              <div className="rounded-lg bg-slate-950 border border-slate-800 p-2.5">
                <div className="text-[10px] text-slate-400">Min Pressure (SL)</div>
                <div className="text-base font-bold font-mono text-indigo-300 mt-0.5">
                  {cyclone?.sri_lanka_atmosphere?.min_pressure_hpa ?? "—"} hPa
                </div>
                <div className="text-[10px] text-slate-500">{cyclone?.sri_lanka_atmosphere?.min_pressure_district ?? "—"}</div>
              </div>
              <div className="rounded-lg bg-slate-950 border border-slate-800 p-2.5">
                <div className="text-[10px] text-slate-400">Max Live Wind</div>
                <div className="text-base font-bold font-mono text-sky-300 mt-0.5">
                  {cyclone?.sri_lanka_atmosphere?.max_current_wind_kmh ?? "—"} km/h
                </div>
                <div className="text-[10px] text-slate-500">{cyclone?.sri_lanka_atmosphere?.max_wind_district ?? "—"}</div>
              </div>
              <div className="rounded-lg bg-slate-950 border border-slate-800 p-2.5">
                <div className="text-[10px] text-slate-400">7d Forecast Peak</div>
                <div className="text-base font-bold font-mono text-amber-300 mt-0.5">
                  {cyclone?.sri_lanka_atmosphere?.forecast_7d_peak_wind_kmh ?? "—"} km/h
                </div>
                <div className="text-[10px] text-slate-500">25-district max</div>
              </div>
            </div>

            {(cyclone?.active_cyclones || []).length === 0 ? (
              <div className="rounded-lg bg-slate-950/80 border border-slate-800 p-3 text-xs text-slate-400">
                No active GDACS tropical cyclones in the Bay of Bengal or Arabian Sea (North Indian Ocean) in the last 10 days.
              </div>
            ) : (
              <div className="space-y-1.5 max-h-36 overflow-y-auto">
                {(cyclone?.active_cyclones || []).map((c: any) => (
                  <div key={c.event_id} className="rounded-lg bg-slate-950 border border-slate-800 p-2.5 text-xs flex items-center justify-between">
                    <div>
                      <span className="font-semibold text-white">{c.name}</span>{" "}
                      <span className="text-slate-400">({c.alert_level})</span>
                    </div>
                    <span className="font-mono text-indigo-300">{Math.round(c.distance_to_sl_km)} km from SL</span>
                  </div>
                ))}
              </div>
            )}
            <p className="text-[10px] font-mono text-slate-400 border-t border-slate-800/80 pt-2">
              Last detected cyclone: <span className="text-slate-200">{cyclone?.active_cyclones?.[0]?.to_date ? formatDetectedTime(cyclone.active_cyclones[0].to_date) : "None in last 10d"}</span> • Last checked: <span className="text-slate-300">{formatDetectedTime(cyclone?.last_updated_at)}</span>
            </p>
            <p className="text-[10px] text-slate-500">{cyclone?.disclaimer}</p>
          </section>

          {/* CARD 4: ACTIVE FIRES / THERMAL ANOMALIES (ALWAYS AUTO-SYNC) */}
          <section className={cardBase} onClick={() => setActiveMapHazard("fires")}>
            <div className="flex items-start justify-between gap-2">
              <div className="flex items-center gap-2.5">
                <div className="p-2 rounded-lg bg-orange-500/15 text-orange-400">
                  <Flame className="w-5 h-5" />
                </div>
                <div>
                  <h2 className="text-sm font-semibold text-white flex items-center gap-2">
                    Active Fires / Thermal Anomalies (24h — {fires?.count ?? 0})
                    <span className="text-[10px] font-normal px-1.5 py-0.5 rounded bg-slate-800 text-sky-300 inline-flex items-center gap-1 group-hover:bg-sky-500/20">
                      <MapPin className="w-3 h-3" /> Map
                    </span>
                  </h2>
                  <p className="text-[11px] text-slate-400">NASA LANCE FIRMS (VIIRS S-NPP, NOAA-20, NOAA-21 375m & MODIS 1km)</p>
                </div>
              </div>
              <span className="inline-flex items-center gap-1.5 text-[11px] font-mono px-2.5 py-1 rounded-md bg-emerald-950 text-emerald-300 border border-emerald-700">
                <span className="w-1.5 h-1.5 rounded-full bg-emerald-400 animate-pulse" />
                Auto-Sync ON
              </span>
            </div>

            <div className="max-h-56 overflow-y-auto overflow-x-auto">
              <table className="w-full text-xs text-left">
                <thead className="text-slate-400 border-b border-slate-800 sticky top-0 bg-slate-900">
                  <tr>
                    <th className="py-1.5 pr-2">GN / DS / District</th>
                    <th className="py-1.5 pr-2">Coordinates</th>
                    <th className="py-1.5 pr-2">Sensor</th>
                    <th className="py-1.5 pr-2">FRP</th>
                    <th className="py-1.5">Intensity</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/70">
                  {(fires?.items || []).length === 0 ? (
                    <tr>
                      <td colSpan={5} className="py-6 text-center text-slate-400">
                        No active thermal anomalies detected over Sri Lanka in the last 24h (4/4 NASA satellites live • auto-synced every 10m).
                      </td>
                    </tr>
                  ) : (
                    (fires?.items || []).slice(0, 12).map((f: any, idx: number) => (
                      <tr key={idx}>
                        <td className="py-1.5 pr-2">
                          <div className="font-medium text-white">{f.gn_division ?? f.district}</div>
                          <div className="text-[10px] text-slate-400">{f.ds_division ?? "—"} DS • {f.district}</div>
                        </td>
                        <td className="py-1.5 pr-2 font-mono text-[11px] text-sky-300">
                          {f.lat != null && f.lon != null ? `${Number(f.lat).toFixed(4)}, ${Number(f.lon).toFixed(4)}` : "—"}
                        </td>
                        <td className="py-1.5 pr-2 font-mono text-slate-300">{f.sensor}</td>
                        <td className="py-1.5 pr-2 font-mono text-orange-300">{f.frp_mw ?? "—"} MW</td>
                        <td className="py-1.5 font-mono text-amber-300">{f.intensity_class}</td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
            <p className="text-[10px] font-mono text-slate-400 border-t border-slate-800/80 pt-2">
              Last detected fire: <span className="text-slate-200">{latestFireDetected}</span> • Last satellite scan: <span className="text-slate-300">{formatDetectedTime(fires?.last_updated_at)}</span>
            </p>
          </section>

          {/* CARD 5: POWER BLACKOUTS (ALWAYS AUTO-SYNC) */}
          <section className={cardBase} onClick={() => setActiveMapHazard("power")}>
            <div className="flex items-start justify-between gap-2">
              <div className="flex items-center gap-2.5">
                <div className="p-2 rounded-lg bg-amber-500/15 text-amber-400">
                  <Activity className="w-5 h-5" />
                </div>
                <div>
                  <h2 className="text-sm font-semibold text-white flex items-center gap-2">
                    Power Blackout Areas (NASA VIIRS 610m Satellite)
                    <span className="text-[10px] font-normal px-1.5 py-0.5 rounded bg-slate-800 text-sky-300 inline-flex items-center gap-1 group-hover:bg-sky-500/20">
                      <MapPin className="w-3 h-3" /> Area Map
                    </span>
                  </h2>
                  <p className="text-[11px] text-slate-400">
                    Dual-Sat NOAA-20 + NOAA-21 VIIRS BRDF ({powerOutages?.viirs_image_date ?? "—"}) • 4-Wk Stability &amp; 01:30 AM Clear-Sky QC
                  </p>
                </div>
              </div>
              <div className="flex flex-col items-end gap-1">
                <span className="inline-flex items-center gap-1.5 text-[11px] font-mono px-2.5 py-0.5 rounded-md bg-emerald-950 text-emerald-300 border border-emerald-700">
                  <span className="w-1.5 h-1.5 rounded-full bg-emerald-400 animate-pulse" />
                  Auto-Sync ON
                </span>
                <div className={`text-xs font-bold font-mono ${powerAlertCount > 0 || (powerOutages?.outage_zones_count ?? 0) > 0 ? "text-rose-400" : "text-emerald-400"}`}>
                  {powerOutages?.outage_zones_count ?? 0} Blackout Areas ({Number(powerOutages?.total_blackout_area_km2 ?? 0).toFixed(1)} km²)
                </div>
              </div>
            </div>

            <div className="max-h-56 overflow-y-auto overflow-x-auto">
              <table className="w-full text-xs text-left">
                <thead className="text-slate-400 border-b border-slate-800 sticky top-0 bg-slate-900">
                  <tr>
                    <th className="py-1.5 pr-2">GN / DS / District</th>
                    <th className="py-1.5 pr-2">Blackout Area</th>
                    <th className="py-1.5 pr-2">NTL (Now/Base)</th>
                    <th className="py-1.5 pr-2">Drop %</th>
                    <th className="py-1.5">Status</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/70">
                  {(powerOutages?.items || []).slice(0, 12).map((p: any) => (
                    <tr key={p.district}>
                      <td className="py-1.5 pr-2">
                        <div className="font-medium text-white">{p.gn_division ?? p.district}</div>
                        <div className="text-[10px] text-slate-400">{p.ds_division ?? "—"} DS • {p.district}</div>
                      </td>
                      <td className="py-1.5 pr-2 font-mono text-[11px] text-rose-300">
                        {Number(p.blackout_area_km2 ?? 0) > 0
                          ? `${Number(p.blackout_area_km2).toFixed(1)} km² (${p.blackout_zones_count ?? 1})`
                          : Number(p.dimmed_area_km2 ?? 0) > 0
                          ? `${Number(p.dimmed_area_km2).toFixed(1)} km² dim`
                          : <span className="text-slate-500">0.0 km²</span>}
                      </td>
                      <td className="py-1.5 pr-2 font-mono text-slate-300">
                        {p.latest_ntl_dn != null ? `${p.latest_ntl_dn} / ${p.baseline_ntl_dn ?? "—"}` : "—"}
                      </td>
                      <td className="py-1.5 pr-2 font-mono">
                        {p.radiance_drop_pct != null ? `${p.radiance_drop_pct > 0 ? "-" : "+"}${Math.abs(p.radiance_drop_pct).toFixed(1)}%` : "—"}
                      </td>
                      <td className="py-1.5 font-mono text-[11px]">
                        <span
                          className={
                            p.outage_proxy_status === "possible_outage_drop"
                              ? "text-rose-400 font-semibold"
                              : p.outage_proxy_status === "normal_illumination"
                              ? "text-emerald-400"
                              : "text-amber-300"
                          }
                        >
                          {p.outage_proxy_status}
                        </span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="text-[10px] font-mono text-slate-400 border-t border-slate-800/80 pt-2">
              Last detected VIIRS overpass: <span className="text-slate-200">{formatDetectedTime(powerOutages?.latest_cmr_granules?.[0]?.time_start ?? powerOutages?.viirs_image_date)}</span> • Outage alert: <span className="text-slate-300">{latestPowerOutageItem ? `${latestPowerOutageItem.gn_division ?? latestPowerOutageItem.district}` : "None"}</span> • Sync: {formatDetectedTime(powerOutages?.last_updated_at)}
            </p>
          </section>

          {/* CARD 6: AIR QUALITY (aq.cea.lk + CAMS) */}
          <section className={cardBase} onClick={() => setActiveMapHazard("air_quality")}>
            <div className="flex items-start justify-between gap-2">
              <div className="flex items-center gap-2.5">
                <div className="p-2 rounded-lg bg-emerald-500/15 text-emerald-400">
                  <Wind className="w-5 h-5" />
                </div>
                <div>
                  <h2 className="text-sm font-semibold text-white flex items-center gap-2">
                    Air Quality (CEA aq.cea.lk + Live 25-District AQI)
                    <span className="text-[10px] font-normal px-1.5 py-0.5 rounded bg-slate-800 text-sky-300 inline-flex items-center gap-1 group-hover:bg-sky-500/20">
                      <MapPin className="w-3 h-3" /> Map
                    </span>
                  </h2>
                  <p className="text-[11px] text-slate-400">
                    {airQuality?.cea_official_stations_count ?? 0} Official CEA Stations Linked • Copernicus CAMS Hourly
                  </p>
                </div>
              </div>
              <div className="flex items-center gap-2">
                <span className="text-sm font-bold font-mono text-emerald-300">
                  Max AQI {worstAq?.us_aqi != null ? Math.round(worstAq.us_aqi) : "—"}
                </span>
                <a
                  href="https://aq.cea.lk/"
                  target="_blank"
                  rel="noreferrer"
                  onClick={(e) => e.stopPropagation()}
                  className="text-[11px] px-2 py-0.5 rounded bg-emerald-950 text-emerald-300 border border-emerald-700 hover:bg-emerald-900"
                >
                  aq.cea.lk ↗
                </a>
              </div>
            </div>

            <div className="max-h-56 overflow-y-auto overflow-x-auto">
              <table className="w-full text-xs text-left">
                <thead className="text-slate-400 border-b border-slate-800 sticky top-0 bg-slate-900">
                  <tr>
                    <th className="py-1.5 pr-2">District</th>
                    <th className="py-1.5 pr-2">US AQI</th>
                    <th className="py-1.5 pr-2">PM2.5</th>
                    <th className="py-1.5 pr-2">PM10</th>
                    <th className="py-1.5">Category</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/70">
                  {(airQuality?.items || []).slice(0, 12).map((a: any) => (
                    <tr key={a.district}>
                      <td className="py-1.5 pr-2 font-medium text-white">{a.district}</td>
                      <td className="py-1.5 pr-2 font-mono font-semibold text-emerald-300">
                        {a.us_aqi != null ? Math.round(a.us_aqi) : "—"}
                      </td>
                      <td className="py-1.5 pr-2 font-mono text-slate-300">{a.pm2_5_ugm3 ?? "—"} µg/m³</td>
                      <td className="py-1.5 pr-2 font-mono text-slate-400">{a.pm10_ugm3 ?? "—"} µg/m³</td>
                      <td className="py-1.5 text-[11px] text-slate-300">{a.aqi_category}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="text-[10px] font-mono text-slate-400 border-t border-slate-800/80 pt-2">
              Last detected AQ reading: <span className="text-slate-200">{formatDetectedTime(worstAq?.observed_at ?? airQuality?.last_updated_at)}</span>
            </p>
          </section>

          {/* CARD 7: EARTHQUAKES (SRI LANKA & INDIAN OCEAN) */}
          <section className={cardBase} onClick={() => setActiveMapHazard("earthquakes")}>
            <div className="flex items-start justify-between gap-2">
              <div className="flex items-center gap-2.5">
                <div className="p-2 rounded-lg bg-purple-500/15 text-purple-400">
                  <Mountain className="w-5 h-5" />
                </div>
                <div>
                  <h2 className="text-sm font-semibold text-white flex items-center gap-2">
                    Earthquakes (Sri Lanka & Indian Ocean)
                    <span className="text-[10px] font-normal px-1.5 py-0.5 rounded bg-slate-800 text-sky-300 inline-flex items-center gap-1 group-hover:bg-sky-500/20">
                      <MapPin className="w-3 h-3" /> Map
                    </span>
                  </h2>
                  <p className="text-[11px] text-slate-400">Live EMSC / USGS Seismic Feed • Auto-updates every 15m</p>
                </div>
              </div>
              <div className="text-right">
                <div className="text-lg font-bold font-mono text-purple-300">
                  {earthquakes?.sri_lanka_count_30d ?? 0} SL
                </div>
                <div className="text-[10px] text-slate-400">{earthquakes?.indian_ocean_count ?? 0} Indian Ocean (10d)</div>
              </div>
            </div>

            <div className="max-h-56 overflow-y-auto overflow-x-auto">
              <table className="w-full text-xs text-left">
                <thead className="text-slate-400 border-b border-slate-800 sticky top-0 bg-slate-900">
                  <tr>
                    <th className="py-1.5 pr-2">Mag</th>
                    <th className="py-1.5 pr-2">Region</th>
                    <th className="py-1.5 pr-2">Depth</th>
                    <th className="py-1.5">Dist to SL</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/70">
                  {(earthquakes?.items || []).length === 0 ? (
                    <tr>
                      <td colSpan={4} className="py-6 text-center text-slate-400">
                        No recent M≥2.0 earthquakes in Sri Lanka or M≥4.0 in the Indian Ocean.
                      </td>
                    </tr>
                  ) : (
                    (earthquakes?.items || []).slice(0, 10).map((eq: any) => (
                      <tr key={eq.event_id}>
                        <td className="py-1.5 pr-2 font-mono font-bold text-purple-300">M {eq.magnitude}</td>
                        <td className="py-1.5 pr-2 text-white">{eq.place}</td>
                        <td className="py-1.5 pr-2 font-mono text-slate-400">{eq.depth_km} km</td>
                        <td className="py-1.5 font-mono text-slate-300">{Math.round(eq.distance_to_sl_km)} km</td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
            <p className="text-[10px] font-mono text-slate-400 border-t border-slate-800/80 pt-2">
              Last detected quake: <span className="text-slate-200">{formatDetectedTime(earthquakes?.items?.[0]?.event_time_utc)}</span> • Last scan: <span className="text-slate-300">{formatDetectedTime(earthquakes?.last_updated_at)}</span>
            </p>
          </section>

          {/* CARD 8: TSUNAMI THREATS TO SRI LANKA */}
          <section className={cardBase} onClick={() => setActiveMapHazard("tsunami")}>
            <div className="flex items-start justify-between gap-2">
              <div className="flex items-center gap-2.5">
                <div className="p-2 rounded-lg bg-cyan-500/15 text-cyan-400">
                  <Compass className="w-5 h-5" />
                </div>
                <div>
                  <h2 className="text-sm font-semibold text-white flex items-center gap-2">
                    Tsunami Threats to Sri Lanka
                    <span className="text-[10px] font-normal px-1.5 py-0.5 rounded bg-slate-800 text-sky-300 inline-flex items-center gap-1 group-hover:bg-sky-500/20">
                      <MapPin className="w-3 h-3" /> Map
                    </span>
                  </h2>
                  <p className="text-[11px] text-slate-400">Sumatra-Andaman, Java & Makran Subduction Screening</p>
                </div>
              </div>
              <span
                className={`text-xs font-mono px-2.5 py-1 rounded-md border ${
                  tsunami?.overall_threat_level && tsunami.overall_threat_level !== "No Threat"
                    ? "bg-rose-950 text-rose-300 border-rose-700"
                    : "bg-emerald-950 text-emerald-300 border-emerald-700"
                }`}
              >
                {tsunami?.overall_threat_level ?? "No Threat"}
              </span>
            </div>

            <div className="max-h-44 overflow-y-auto space-y-1.5">
              {(tsunami?.recent_ocean_events || []).slice(0, 6).map((ev: any) => (
                <div
                  key={ev.event_id}
                  className="rounded-lg bg-slate-950 border border-slate-800 px-3 py-2 text-xs flex items-center justify-between gap-2"
                >
                  <div className="truncate">
                    <span className="font-mono font-semibold text-cyan-300">M{ev.magnitude}</span>{" "}
                    <span className="text-slate-200">{ev.place}</span>
                  </div>
                  <span className="font-mono text-[11px] text-slate-400 whitespace-nowrap">
                    ETA ~{ev.est_tsunami_eta_hours}h • {ev.tsunami_threat_level}
                  </span>
                </div>
              ))}
            </div>
            <p className="text-[10px] font-mono text-slate-400 border-t border-slate-800/80 pt-2">
              Last detected ocean event: <span className="text-slate-200">{formatDetectedTime(tsunami?.recent_ocean_events?.[0]?.event_time_utc)}</span> • Last screened: <span className="text-slate-300">{formatDetectedTime(tsunami?.last_updated_at)}</span>
            </p>
            <p className="text-[10px] text-amber-200/80 bg-amber-950/30 border border-amber-800/40 rounded-lg p-2">
              {tsunami?.disclaimer ?? "Screening indicator only — NOT an official DMC / Dept. of Meteorology tsunami warning."}
            </p>
          </section>

          {/* CARD 9: LIGHTNING & SEVERE THUNDERSTORMS (339 DS DIVISIONS) */}
          <section className={cardBase} onClick={() => setActiveMapHazard("lightning")}>
            <div className="flex items-start justify-between gap-2">
              <div className="flex items-center gap-2.5">
                <div className="p-2 rounded-lg bg-yellow-500/15 text-yellow-400">
                  <CloudLightning className="w-5 h-5" />
                </div>
                <div>
                  <h2 className="text-sm font-semibold text-white flex items-center gap-2">
                    Lightning &amp; Thunderstorms ({extendedHazards?.lightning?.ds_count ?? 339} DS Divisions)
                    <span className="text-[10px] font-normal px-1.5 py-0.5 rounded bg-slate-800 text-sky-300 inline-flex items-center gap-1 group-hover:bg-sky-500/20">
                      <MapPin className="w-3 h-3" /> Map
                    </span>
                  </h2>
                  <p className="text-[11px] text-slate-400">Hour-by-Hour Storm Timing (SLST) • Lightning, Squall Gusts &amp; Safety Actions</p>
                </div>
              </div>
              <div className="text-right">
                <div className="text-lg font-bold font-mono text-yellow-300">
                  {lightningTimeMode === "now3h"
                    ? `${extendedHazards?.lightning?.ds_active_now_3h_count ?? 0} Active (<3h)`
                    : `${extendedHazards?.lightning?.ds_high_count ?? extendedHazards?.lightning?.elevated_count ?? 0} High Today`}
                </div>
                <div className="text-[10px] text-slate-400">
                  {extendedHazards?.lightning?.ds_elevated_count ?? 0} / {extendedHazards?.lightning?.ds_count ?? 339} Watch+ (24h)
                </div>
              </div>
            </div>
            {/* Official Sri Lanka Aviation + Met Dept Live Strike Ground-Truth Strip */}
            {(() => {
              const avWx = extendedHazards?.lightning?.aviation_weather;
              const liveLt = extendedHazards?.lightning?.live_strikes;
              const sigs: any[] = avWx?.active_sigmets || [];
              const landSigs = sigs.filter(sigmetAffectsSriLanka);
              const offshoreSigs = sigs.filter((s: any) => !sigmetAffectsSriLanka(s));
              const metars: any[] = avWx?.metars || [];
              const tafs: any[] = avWx?.tafs || [];
              const strikes60m = Number(liveLt?.count_60m ?? 0);
              const land60m = Number(liveLt?.land_strikes_60m ?? 0);
              const hasLandStorm = landSigs.length > 0 || land60m > 0;
              return (
                <div
                  className={`rounded-xl border px-3 py-2 text-[11px] space-y-1.5 ${
                    hasLandStorm
                      ? "bg-rose-950/50 border-rose-500/50"
                      : offshoreSigs.length > 0
                      ? "bg-slate-950/85 border-sky-500/35"
                      : "bg-slate-950/80 border-slate-800"
                  }`}
                  onClick={(e) => e.stopPropagation()}
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="font-semibold text-white flex items-center gap-1.5">
                      <span
                        className={`w-2 h-2 rounded-full ${
                          hasLandStorm
                            ? "bg-rose-400 animate-ping"
                            : offshoreSigs.length > 0
                            ? "bg-sky-400"
                            : "bg-emerald-400"
                        }`}
                      />
                      Colombo FIR (VCCF) SIGMET:
                      <span
                        className={
                          landSigs.length > 0
                            ? "text-rose-300 font-mono"
                            : offshoreSigs.length > 0
                            ? "text-sky-300 font-mono"
                            : "text-emerald-300 font-mono"
                        }
                      >
                        {landSigs.length > 0
                          ? `${landSigs.length} Over SL`
                          : offshoreSigs.length > 0
                          ? `${offshoreSigs.length} Offshore (Aviation Only)`
                          : "0 Active"}
                      </span>
                    </span>
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span
                        className={`text-[10px] font-mono px-1.5 py-0.5 rounded border ${
                          land60m > 0
                            ? "bg-amber-500/25 text-amber-200 border-amber-500/50 animate-pulse"
                            : strikes60m > 0
                            ? "bg-sky-500/15 text-sky-200 border-sky-500/30"
                            : "bg-slate-800 text-slate-300 border-slate-700"
                        }`}
                        title="Real-time lightning strike detections from Sri Lanka Dept. of Meteorology (meteo.gov.lk)"
                      >
                        ⚡ Met Dept Detector (60m): {land60m > 0 ? `${land60m} Over SL` : "0 Over SL"}
                        {strikes60m > land60m ? ` • ${strikes60m - land60m} Offshore` : ""}
                      </span>
                      {tafs.length > 0 && (
                        <span
                          className={`text-[10px] font-mono px-1.5 py-0.5 rounded ${
                            tafs.some((t: any) => t.ts_forecast)
                              ? "bg-amber-500/20 text-amber-200"
                              : "bg-slate-800 text-slate-300"
                          }`}
                          title={tafs.map((t: any) => t.raw_taf).join(" | ")}
                        >
                          {tafs[0].icao} TAF: {tafs.some((t: any) => t.ts_forecast) ? "TS Forecast" : "No TS"}
                        </span>
                      )}
                    </div>
                  </div>
                  {landSigs.length > 0 && (
                    <div className="text-[11px] font-mono text-rose-200">
                      ⚡ OVER SRI LANKA: {landSigs.map((s: any) => `${s.summary}${s.valid_to_slst ? ` (until ${s.valid_to_slst})` : ""}`).join(" • ")}
                    </div>
                  )}
                  {offshoreSigs.length > 0 && (
                    <div className="text-[11px] font-mono text-sky-200/90">
                      ✈ OFFSHORE OCEAN ONLY (No Land Impact):{" "}
                      {offshoreSigs
                        .map((s: any) => {
                          const distTag =
                            s.distance_to_sl_km != null
                              ? ` • ~${Math.round(Number(s.distance_to_sl_km))} km ${s.bearing_from_sl || ""} of SL`
                              : "";
                          return `${s.summary}${distTag}${s.valid_to_slst ? ` (until ${s.valid_to_slst})` : ""}`;
                        })
                        .join(" • ")}
                    </div>
                  )}
                  {metars.length > 0 && (
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="text-[10px] text-slate-400">Live Airport METAR:</span>
                      {metars.map((m: any) => (
                        <span
                          key={m.icao}
                          title={m.raw_metar}
                          className={`text-[10px] font-mono px-1.5 py-0.5 rounded border ${
                            m.ts_observed
                              ? "bg-rose-500/25 text-rose-200 border-rose-500/50 animate-pulse"
                              : m.cb_or_vcts_observed
                              ? "bg-amber-500/20 text-amber-200 border-amber-500/40"
                              : "bg-slate-900 text-slate-300 border-slate-700"
                          }`}
                        >
                          {m.station_name} ({m.icao}): {m.ts_observed ? "ACTIVE TS" : m.cb_or_vcts_observed ? "CB/VCTS" : "Clear"}
                        </span>
                      ))}
                    </div>
                  )}
                </div>
              );
            })()}
            <div className="flex flex-wrap items-center gap-2" onClick={(e) => e.stopPropagation()}>
              <div className="inline-flex rounded-lg bg-slate-950 p-0.5 border border-slate-800 shrink-0">
                <button
                  type="button"
                  onClick={() => setLightningTimeMode("now3h")}
                  className={`px-2 py-1 rounded-md text-[11px] font-semibold transition ${
                    lightningTimeMode === "now3h"
                      ? "bg-amber-500/25 text-amber-200 border border-amber-400/40"
                      : "text-slate-400 hover:text-white"
                  }`}
                >
                  Now (Next 3h)
                </button>
                <button
                  type="button"
                  onClick={() => setLightningTimeMode("today24h")}
                  className={`px-2 py-1 rounded-md text-[11px] font-semibold transition ${
                    lightningTimeMode === "today24h"
                      ? "bg-yellow-500/25 text-yellow-200 border border-yellow-400/40"
                      : "text-slate-400 hover:text-white"
                  }`}
                >
                  Today Peak (24h)
                </button>
              </div>
              <input
                value={lightningDsFilter}
                onChange={(e) => setLightningDsFilter(e.target.value)}
                placeholder="Search any of 339 DS divisions or district..."
                className="flex-1 min-w-[160px] rounded-lg bg-slate-950 border border-slate-700 px-3 py-1.5 text-xs text-white focus:outline-none focus:border-yellow-400"
              />
            </div>
            <div className="max-h-56 overflow-y-auto overflow-x-auto">
              <table className="w-full text-xs text-left">
                <thead className="text-slate-400 border-b border-slate-800 sticky top-0 bg-slate-900">
                  <tr>
                    <th className="py-1.5 pr-2">DS Division &amp; Action Advice</th>
                    <th className="py-1.5 pr-2">When (SLST)</th>
                    <th className="py-1.5 pr-2">Rain / Gusts</th>
                    <th className="py-1.5">Threat</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/70">
                  {[...(extendedHazards?.lightning?.ds_items || extendedHazards?.lightning?.items || [])]
                    .sort((a: any, b: any) =>
                      lightningTimeMode === "now3h"
                        ? Number(b.now_3h_score ?? 0) - Number(a.now_3h_score ?? 0)
                        : Number(b.lightning_risk_score ?? 0) - Number(a.lightning_risk_score ?? 0)
                    )
                    .filter((it: any) => {
                      const q = lightningDsFilter.trim().toLowerCase();
                      if (!q) return true;
                      return (
                        String(it.ds_division || "").toLowerCase().includes(q) ||
                        String(it.district || "").toLowerCase().includes(q)
                      );
                    })
                    .slice(0, 15)
                    .map((it: any, idx: number) => {
                      const effLevel =
                        lightningTimeMode === "now3h"
                          ? it.now_3h_risk_level ?? "Low"
                          : it.risk_level ?? "Low";
                      const effScore =
                        lightningTimeMode === "now3h"
                          ? it.now_3h_score ?? 0
                          : it.lightning_risk_score ?? 0;
                      const friendlyLabel =
                        effLevel === "Extreme"
                          ? "Severe Storm"
                          : effLevel === "High"
                          ? "High Risk"
                          : effLevel === "Moderate"
                          ? "Watch"
                          : "Safe";
                      return (
                        <tr
                          key={`${it.district}-${it.ds_division || idx}`}
                          title={`Technical: CAPE ${it.cape_24h_peak_jkg} J/kg • CIN ${it.cin_jkg ?? 0} • LI ${it.min_lifted_index ?? 0} • Deep Cloud ${it.deep_cloud_pct ?? 0}%`}
                        >
                          <td className="py-1.5 pr-2">
                            <div className="font-medium text-white">
                              {it.ds_division ?? it.district}{" "}
                              <span className="text-[10px] text-slate-400 font-normal">({it.district})</span>
                            </div>
                            <div className="text-[10px] text-slate-400 leading-snug">
                              {it.practical_advice ?? it.trigger_summary ?? ""}
                            </div>
                          </td>
                          <td className="py-1.5 pr-2 font-mono text-[11px] text-yellow-200 whitespace-nowrap">
                            {lightningTimeMode === "now3h"
                              ? effLevel === "Low"
                                ? "Clear (<3h)"
                                : it.storm_timing_status || "Next 3h"
                              : it.peak_window_slst || "Clear (Next 24h)"}
                          </td>
                          <td className="py-1.5 pr-2 font-mono text-[11px] text-sky-300 whitespace-nowrap">
                            {it.convective_rain_peak_mm ?? 0} mm/h • {Math.round(Number(it.wind_gusts_kmh ?? 0))} km/h
                          </td>
                          <td className="py-1.5 font-mono whitespace-nowrap">
                            <span
                              className={
                                effLevel === "Extreme" || effLevel === "High"
                                  ? "text-rose-400 font-semibold"
                                  : effLevel === "Moderate"
                                  ? "text-amber-300 font-medium"
                                  : "text-emerald-400"
                              }
                            >
                              {friendlyLabel} ({effScore})
                            </span>
                          </td>
                        </tr>
                      );
                    })}
                </tbody>
              </table>
            </div>
            <div className="rounded-lg bg-yellow-950/25 border border-yellow-700/30 px-2.5 py-1.5 text-[10px] text-yellow-200/90">
              <b>Safety (30-30 Rule):</b> If thunder follows lightning within 30s, move inside a solid building immediately • Unplug routers/TVs • Stay away from trees, paddy fields &amp; beaches • Emergency: <b>117</b>
            </div>
            <p className="text-[10px] font-mono text-slate-400 border-t border-slate-800/80 pt-2">
              Last detected: <span className="text-slate-200">{formatDetectedTime(extendedHazards?.lightning?.last_detected_at)}</span>
            </p>
          </section>

          {/* CARD 10: RESERVOIR SPILLWAY & DAM RELEASE RISK */}
          <section className={cardBase} onClick={() => setActiveMapHazard("reservoir_spillway")}>
            <div className="flex items-start justify-between gap-2">
              <div className="flex items-center gap-2.5">
                <div className="p-2 rounded-lg bg-blue-500/15 text-blue-400">
                  <Gauge className="w-5 h-5" />
                </div>
                <div>
                  <h2 className="text-sm font-semibold text-white flex items-center gap-2">
                    Reservoir Spillway & Downstream Flood Risk
                    <span className="text-[10px] font-normal px-1.5 py-0.5 rounded bg-slate-800 text-sky-300 inline-flex items-center gap-1 group-hover:bg-sky-500/20">
                      <MapPin className="w-3 h-3" /> Map
                    </span>
                  </h2>
                  <p className="text-[11px] text-slate-400">Mahaweli WMS + Irrigation Dept ({extendedHazards?.reservoir_spillway?.count ?? 0}) • Downstream River Impact</p>
                </div>
              </div>
              <div className="text-right">
                <div className={`text-lg font-bold font-mono ${(extendedHazards?.reservoir_spillway?.spilling_or_high_count ?? 0) > 0 ? "text-rose-400" : "text-emerald-400"}`}>
                  {extendedHazards?.reservoir_spillway?.spilling_or_high_count ?? 0} Spilling / Critical
                </div>
                <div className="text-[10px] text-slate-400">{extendedHazards?.reservoir_spillway?.downstream_impact_count ?? 0} Downstream River Impacts</div>
              </div>
            </div>
            <div className="max-h-56 overflow-y-auto overflow-x-auto">
              <table className="w-full text-xs text-left">
                <thead className="text-slate-400 border-b border-slate-800 sticky top-0 bg-slate-900">
                  <tr>
                    <th className="py-1.5 pr-2">Reservoir (District • Basin)</th>
                    <th className="py-1.5 pr-2">Storage / Spill</th>
                    <th className="py-1.5 pr-2">Status</th>
                    <th className="py-1.5">Downstream Flood Impact</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/70">
                  {(extendedHazards?.reservoir_spillway?.items || []).slice(0, 12).map((it: any, idx: number) => (
                    <tr key={idx}>
                      <td className="py-1.5 pr-2">
                        <div className="font-medium text-white">{it.reservoir}</div>
                        <div className="text-[10px] text-slate-400">
                          {it.district} • {it.receiving_river_basin ?? it.authority}
                          {it.last_detected_at ? ` • ${String(it.last_detected_at).slice(0, 10)}` : ""}
                        </div>
                      </td>
                      <td className="py-1.5 pr-2 font-mono text-sky-300">
                        {it.storage_pct}%{Number(it.spill_m3s || 0) > 0 ? ` • ${it.spill_m3s} m³/s` : ""}
                      </td>
                      <td className="py-1.5 pr-2 font-mono">
                        <span className={it.spill_risk_score >= 80 ? "text-rose-400 font-semibold" : it.spill_risk_score >= 60 ? "text-amber-300" : "text-emerald-400"}>
                          {it.spill_status}
                        </span>
                      </td>
                      <td className="py-1.5 text-[11px] text-slate-300">{it.downstream_flood_contribution ?? "None"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="text-[10px] font-mono text-slate-400 border-t border-slate-800/80 pt-2">
              Recent reports only (&le;24h SLST): <span className="text-slate-200">{formatDetectedTime(extendedHazards?.reservoir_spillway?.last_detected_at)}</span>
              {Number(extendedHazards?.reservoir_spillway?.stale_excluded_count || 0) > 0 && (
                <span className="text-slate-500"> • {extendedHazards.reservoir_spillway.stale_excluded_count} older reports excluded</span>
              )}
            </p>
          </section>

          {/* CARD 11: URBAN FLASH FLOOD / DRAINAGE OVERFLOW (14,043 GN LEVEL) */}
          <section className={cardBase} onClick={() => setActiveMapHazard("urban_flash_flood")}>
            <div className="flex items-start justify-between gap-2">
              <div className="flex items-center gap-2.5">
                <div className="p-2 rounded-lg bg-cyan-500/15 text-cyan-400">
                  <Droplets className="w-5 h-5" />
                </div>
                <div>
                  <h2 className="text-sm font-semibold text-white flex items-center gap-2">
                    Urban Flash Flood ({(extendedHazards?.urban_flash_flood?.gn_total ?? 3739).toLocaleString()} Urban GNs Only)
                    <span className="text-[10px] font-normal px-1.5 py-0.5 rounded bg-slate-800 text-sky-300 inline-flex items-center gap-1 group-hover:bg-sky-500/20">
                      <MapPin className="w-3 h-3" /> Map
                    </span>
                  </h2>
                  <p className="text-[11px] text-slate-400">
                    Villages Excluded (Built-Up &ge;15% or &ge;1,500/km²) • SCS-CN + {extendedHazards?.ground_rainfall?.summary?.active_gauges ?? 380}+ Live Gauges + Tide Lock
                  </p>
                </div>
              </div>
              <div className="text-right">
                <div className="text-lg font-bold font-mono text-cyan-300">
                  {extendedHazards?.urban_flash_flood?.gn_elevated_count ?? 0} GNs
                </div>
                <div className="text-[10px] text-slate-400">Elevated ({extendedHazards?.urban_flash_flood?.elevated_count ?? 0}/25 Dist.)</div>
              </div>
            </div>
            {extendedHazards?.ground_rainfall?.summary && (
              <div
                className="rounded-lg border border-slate-800 bg-slate-950/80 px-2.5 py-1.5 text-[10px] text-slate-300 flex flex-wrap items-center justify-between gap-2"
                onClick={(e) => e.stopPropagation()}
              >
                <span>
                  Live Rain Mesh:{" "}
                  <span className="font-mono text-cyan-300">
                    {extendedHazards.ground_rainfall.summary.active_gauges}/{extendedHazards.ground_rainfall.summary.total_gauges} gauges
                  </span>{" "}
                  ({extendedHazards.ground_rainfall.summary.districts_covered}/25 dist • {extendedHazards.ground_rainfall.summary.raining_now_gauges} raining now)
                </span>
                <span className="font-mono text-slate-400">75-pt Grid + Tide Lock</span>
              </div>
            )}
            <div className="flex items-center gap-2" onClick={(e) => e.stopPropagation()}>
              <input
                value={flashGnFilter}
                onChange={(e) => {
                  const val = e.target.value;
                  setFlashGnFilter(val);
                  if (flashDebounceRef.current) clearTimeout(flashDebounceRef.current);
                  if (!val.trim()) {
                    setFlashGnItems(null);
                    return;
                  }
                  flashDebounceRef.current = setTimeout(() => {
                    apiGet(`/api/v1/hazards/extended/urban-flash-flood/gn?limit=120&q=${encodeURIComponent(val)}`)
                      .then((res: any) => setFlashGnItems(res?.items || []))
                      .catch(() => {});
                  }, 250);
                }}
                placeholder="Search urban/town GN divisions (villages excluded)..."
                className="w-full rounded-lg bg-slate-950 border border-slate-700 px-3 py-1.5 text-xs text-white focus:outline-none focus:border-cyan-400"
              />
            </div>
            <div className="max-h-52 overflow-y-auto overflow-x-auto">
              <table className="w-full text-xs text-left">
                <thead className="text-slate-400 border-b border-slate-800 sticky top-0 bg-slate-900">
                  <tr>
                    <th className="py-1.5 pr-2">GN Division (DS • District)</th>
                    <th className="py-1.5 pr-2">1h / 3h Rain</th>
                    <th className="py-1.5 pr-2">Runoff / HAND</th>
                    <th className="py-1.5">Risk</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/70">
                  {(flashGnItems ?? extendedHazards?.urban_flash_flood?.gn_items ?? []).slice(0, 15).map((it: any) => (
                    <tr key={it.gn_code}>
                      <td className="py-1.5 pr-2">
                        <div className="font-medium text-white">{it.gn_division}</div>
                        <div className="text-[10px] text-slate-400">{it.ds_division} DS • {it.district}</div>
                      </td>
                      <td className="py-1.5 pr-2 font-mono text-sky-300">
                        <div>{it.rain_1h_peak_mm} / {it.rain_3h_peak_mm} mm</div>
                        <div className="text-[10px] text-slate-400">
                          {it.peak_window_slst && it.peak_window_slst !== "Dry / Light"
                            ? it.peak_window_slst
                            : it.ground_rain_24h_mm > 0
                            ? `Obs 24h: ${it.ground_rain_24h_mm}mm`
                            : "Dry / Light"}
                        </div>
                      </td>
                      <td className="py-1.5 pr-2 font-mono text-cyan-300">{it.urban_runoff_3h_mm} mm • {it.hand_m}m</td>
                      <td className="py-1.5 font-mono">
                        <span className={it.risk_level === "Extreme" || it.risk_level === "High" ? "text-rose-400 font-semibold" : it.risk_level === "Moderate" ? "text-amber-300" : "text-emerald-400"}>
                          {it.risk_level} ({it.drainage_risk_score})
                        </span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="text-[10px] font-mono text-slate-400 border-t border-slate-800/80 pt-2">
              Last detected: <span className="text-slate-200">{formatDetectedTime(extendedHazards?.urban_flash_flood?.last_detected_at)}</span>
            </p>
          </section>

          {/* CARD 12: COASTAL HIGH WAVES, RIP CURRENTS & STORM SURGE */}
          <section className={cardBase} onClick={() => setActiveMapHazard("coastal_waves")}>
            <div className="flex items-start justify-between gap-2">
              <div className="flex items-center gap-2.5">
                <div className="p-2 rounded-lg bg-teal-500/15 text-teal-400">
                  <Waves className="w-5 h-5" />
                </div>
                <div>
                  <h2 className="text-sm font-semibold text-white flex items-center gap-2">
                    Coastal High Waves, Rip Currents & Storm Surge
                    <span className="text-[10px] font-normal px-1.5 py-0.5 rounded bg-slate-800 text-sky-300 inline-flex items-center gap-1 group-hover:bg-sky-500/20">
                      <MapPin className="w-3 h-3" /> Map
                    </span>
                  </h2>
                  <p className="text-[11px] text-slate-400">Open-Meteo Marine (ECMWF WAM) • 12 Sri Lanka Coastal Sectors</p>
                </div>
              </div>
              <div className="text-right">
                <div className="text-lg font-bold font-mono text-teal-300">
                  {extendedHazards?.coastal_waves?.items?.[0]?.wave_24h_peak_m ?? "—"} m
                </div>
                <div className="text-[10px] text-slate-400">Max 24h Wave</div>
              </div>
            </div>
            <div className="max-h-52 overflow-y-auto overflow-x-auto">
              <table className="w-full text-xs text-left">
                <thead className="text-slate-400 border-b border-slate-800 sticky top-0 bg-slate-900">
                  <tr>
                    <th className="py-1.5 pr-2">Coastal Sector</th>
                    <th className="py-1.5 pr-2">Now / Peak</th>
                    <th className="py-1.5 pr-2">Rip / Surge</th>
                    <th className="py-1.5">Level</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/70">
                  {(extendedHazards?.coastal_waves?.items || []).slice(0, 12).map((it: any) => (
                    <tr key={it.sector}>
                      <td className="py-1.5 pr-2 font-medium text-white">{it.sector}</td>
                      <td className="py-1.5 pr-2 font-mono text-teal-300">{it.wave_height_m} / {it.wave_24h_peak_m} m</td>
                      <td className="py-1.5 pr-2 font-mono text-slate-300">{it.rip_current_risk} • {it.storm_surge_est_cm}cm</td>
                      <td className="py-1.5 font-mono">
                        <span className={it.risk_level === "High" ? "text-rose-400 font-semibold" : it.risk_level === "Moderate" ? "text-amber-300" : "text-emerald-400"}>
                          {it.risk_level}
                        </span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="text-[10px] font-mono text-slate-400 border-t border-slate-800/80 pt-2">
              Last detected: <span className="text-slate-200">{formatDetectedTime(extendedHazards?.coastal_waves?.last_detected_at)}</span>
            </p>
          </section>

          {/* CARD 13: COASTAL EROSION & MARINE OIL-SPILL / ALGAL BLOOM WATCH */}
          <section className={cardBase} onClick={() => setActiveMapHazard("coastal_erosion")}>
            <div className="flex items-start justify-between gap-2">
              <div className="flex items-center gap-2.5">
                <div className="p-2 rounded-lg bg-emerald-500/15 text-emerald-400">
                  <Anchor className="w-5 h-5" />
                </div>
                <div>
                  <h2 className="text-sm font-semibold text-white flex items-center gap-2">
                    Coastal Erosion & Marine Oil-Spill / Algal Bloom Watch
                    <span className="text-[10px] font-normal px-1.5 py-0.5 rounded bg-slate-800 text-sky-300 inline-flex items-center gap-1 group-hover:bg-sky-500/20">
                      <MapPin className="w-3 h-3" /> Map
                    </span>
                  </h2>
                  <p className="text-[11px] text-slate-400">Wave Energy Flux (kW/m), SST Algal Index & E–W Shipping Corridor</p>
                </div>
              </div>
              <div className="text-right">
                <div className="text-lg font-bold font-mono text-emerald-300">
                  {extendedHazards?.coastal_erosion?.items?.[0]?.wave_energy_kw_m ?? "—"} kW/m
                </div>
                <div className="text-[10px] text-slate-400">Peak Wave Power</div>
              </div>
            </div>
            <div className="max-h-52 overflow-y-auto overflow-x-auto">
              <table className="w-full text-xs text-left">
                <thead className="text-slate-400 border-b border-slate-800 sticky top-0 bg-slate-900">
                  <tr>
                    <th className="py-1.5 pr-2">Sector</th>
                    <th className="py-1.5 pr-2">Erosion (kW/m)</th>
                    <th className="py-1.5 pr-2">SST / Algal</th>
                    <th className="py-1.5">Shipping Lane</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/70">
                  {(extendedHazards?.coastal_erosion?.items || []).slice(0, 12).map((it: any) => (
                    <tr key={it.sector}>
                      <td className="py-1.5 pr-2 font-medium text-white">{it.sector}</td>
                      <td className="py-1.5 pr-2 font-mono text-amber-300">{it.wave_energy_kw_m} ({it.erosion_risk_level})</td>
                      <td className="py-1.5 pr-2 font-mono text-cyan-300">{it.sea_surface_temp_c}°C • {it.algal_bloom_risk}</td>
                      <td className="py-1.5 text-[11px] text-slate-300">{it.shipping_lane_exposure}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="text-[10px] font-mono text-slate-400 border-t border-slate-800/80 pt-2">
              Last detected: <span className="text-slate-200">{formatDetectedTime(extendedHazards?.coastal_erosion?.last_detected_at)}</span>
            </p>
          </section>

          {/* CARD 14: DENGUE / VECTOR-BORNE CLIMATE OUTBREAK RISK (DS DIVISION LEVEL) */}
          <section className={cardBase} onClick={() => setActiveMapHazard("dengue")}>
            <div className="flex items-start justify-between gap-2">
              <div className="flex items-center gap-2.5">
                <div className="p-2 rounded-lg bg-lime-500/15 text-lime-400">
                  <Bug className="w-5 h-5" />
                </div>
                <div>
                  <h2 className="text-sm font-semibold text-white flex items-center gap-2">
                    Dengue / Vector-Borne Climate Risk ({extendedHazards?.dengue?.count ?? 0} DS Divisions)
                    <span className="text-[10px] font-normal px-1.5 py-0.5 rounded bg-slate-800 text-sky-300 inline-flex items-center gap-1 group-hover:bg-sky-500/20">
                      <MapPin className="w-3 h-3" /> Map
                    </span>
                  </h2>
                  <p className="text-[11px] text-slate-400">DS-Level Aedes Suitability (14d Rain × Lapse-Adj Temp × Density)</p>
                </div>
              </div>
              <div className="text-right">
                <div className="text-lg font-bold font-mono text-lime-300">
                  {extendedHazards?.dengue?.high_suitability_count ?? 0} / {extendedHazards?.dengue?.count ?? 0}
                </div>
                <div className="text-[10px] text-slate-400">High Suitability DS</div>
              </div>
            </div>
            <div className="flex items-center gap-2" onClick={(e) => e.stopPropagation()}>
              <input
                value={dengueFilter}
                onChange={(e) => setDengueFilter(e.target.value)}
                placeholder="Search any DS division or district..."
                className="w-full rounded-lg bg-slate-950 border border-slate-700 px-3 py-1.5 text-xs text-white focus:outline-none focus:border-lime-400"
              />
            </div>
            <div className="max-h-52 overflow-y-auto overflow-x-auto">
              <table className="w-full text-xs text-left">
                <thead className="text-slate-400 border-b border-slate-800 sticky top-0 bg-slate-900">
                  <tr>
                    <th className="py-1.5 pr-2">DS Division (District)</th>
                    <th className="py-1.5 pr-2">14d Rain</th>
                    <th className="py-1.5 pr-2">Temp / RH</th>
                    <th className="py-1.5">Suitability</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/70">
                  {(extendedHazards?.dengue?.items || [])
                    .filter((it: any) => {
                      const q = dengueFilter.trim().toLowerCase();
                      if (!q) return true;
                      return (
                        String(it.ds_division || "").toLowerCase().includes(q) ||
                        String(it.district || "").toLowerCase().includes(q)
                      );
                    })
                    .slice(0, 15)
                    .map((it: any, idx: number) => (
                      <tr key={`${it.district}-${it.ds_division}-${idx}`}>
                        <td className="py-1.5 pr-2">
                          <div className="font-medium text-white">{it.ds_division ?? it.district}</div>
                          <div className="text-[10px] text-slate-400">{it.district} • {it.pop_density_km2 ?? "—"} /km²</div>
                        </td>
                        <td className="py-1.5 pr-2 font-mono text-sky-300">{it.breeding_rain_14d_mm} mm</td>
                        <td className="py-1.5 pr-2 font-mono text-slate-300">{it.temperature_c}°C • {it.humidity_pct}%</td>
                        <td className="py-1.5 font-mono">
                          <span className={it.risk_level === "High" ? "text-rose-400 font-semibold" : it.risk_level === "Moderate" ? "text-amber-300" : "text-emerald-400"}>
                            {it.dengue_suitability_score}/100 ({it.risk_level})
                          </span>
                        </td>
                      </tr>
                    ))}
                </tbody>
              </table>
            </div>
            <p className="text-[10px] font-mono text-slate-400 border-t border-slate-800/80 pt-2">
              Last detected: <span className="text-slate-200">{formatDetectedTime(extendedHazards?.dengue?.last_detected_at)}</span>
            </p>
          </section>

          {/* CARD 15: GEOMAGNETIC / SPACE WEATHER STORMS */}
          <section className={cardBase} onClick={() => setActiveMapHazard("space_weather")}>
            <div className="flex items-start justify-between gap-2">
              <div className="flex items-center gap-2.5">
                <div className="p-2 rounded-lg bg-fuchsia-500/15 text-fuchsia-400">
                  <Radio className="w-5 h-5" />
                </div>
                <div>
                  <h2 className="text-sm font-semibold text-white flex items-center gap-2">
                    Geomagnetic / Space Weather Storms
                    <span className="text-[10px] font-normal px-1.5 py-0.5 rounded bg-slate-800 text-sky-300 inline-flex items-center gap-1 group-hover:bg-sky-500/20">
                      <MapPin className="w-3 h-3" /> Map
                    </span>
                  </h2>
                  <p className="text-[11px] text-slate-400">Live NOAA SWPC Planetary Kp, IMF Bz & GOES X-Ray Flux</p>
                </div>
              </div>
              <span
                className={`text-xs font-mono px-2.5 py-1 rounded-md border ${
                  extendedHazards?.space_weather?.current?.risk_level === "Extreme" || extendedHazards?.space_weather?.current?.risk_level === "High"
                    ? "bg-rose-950 text-rose-300 border-rose-700"
                    : extendedHazards?.space_weather?.current?.risk_level === "Moderate"
                    ? "bg-amber-950 text-amber-300 border-amber-700"
                    : "bg-emerald-950 text-emerald-300 border-emerald-700"
                }`}
              >
                {extendedHazards?.space_weather?.current?.g_scale ?? "G0 (Quiet)"}
              </span>
            </div>

            <div className="grid grid-cols-3 gap-2.5 text-xs">
              <div className="rounded-lg bg-slate-950 border border-slate-800 p-2.5">
                <div className="text-[10px] text-slate-400">Planetary Kp</div>
                <div className="text-base font-bold font-mono text-fuchsia-300 mt-0.5">
                  Kp {extendedHazards?.space_weather?.current?.kp_index ?? "—"}
                </div>
                <div className="text-[10px] text-slate-500">NOAA Geomagnetic</div>
              </div>
              <div className="rounded-lg bg-slate-950 border border-slate-800 p-2.5">
                <div className="text-[10px] text-slate-400">Solar X-Ray</div>
                <div className="text-base font-bold font-mono text-amber-300 mt-0.5">
                  {extendedHazards?.space_weather?.current?.xray_class ?? "—"}
                </div>
                <div className="text-[10px] text-slate-500">{extendedHazards?.space_weather?.current?.r_scale ?? "R0"}</div>
              </div>
              <div className="rounded-lg bg-slate-950 border border-slate-800 p-2.5">
                <div className="text-[10px] text-slate-400">Solar Wind Bz</div>
                <div className="text-base font-bold font-mono text-sky-300 mt-0.5">
                  {extendedHazards?.space_weather?.current?.imf_bz_nt != null ? `${extendedHazards.space_weather.current.imf_bz_nt} nT` : "—"}
                </div>
                <div className="text-[10px] text-slate-500">IMF North/South</div>
              </div>
            </div>

            <div className="rounded-lg bg-slate-950/80 border border-slate-800 p-2.5 text-xs text-slate-300">
              <span className="text-slate-400">Sri Lanka GNSS / Grid / HF Impact: </span>
              {extendedHazards?.space_weather?.current?.sri_lanka_impact ?? "Loading NOAA SWPC telemetry..."}
            </div>
            <p className="text-[10px] font-mono text-slate-400 border-t border-slate-800/80 pt-2">
              Last detected telemetry: <span className="text-slate-200">{formatDetectedTime(extendedHazards?.space_weather?.last_detected_at)}</span>
            </p>
          </section>

          {/* CARD 16: COLOMBO FIR (VCCF) — SRI LANKA AIRSPACE & AIRCRAFT EMERGENCIES */}
          <section className={cardBase} onClick={() => setActiveMapHazard("aviation")}>
            <div className="flex items-start justify-between gap-2">
              <div className="flex items-center gap-2.5">
                <div className="p-2 rounded-lg bg-sky-500/15 text-sky-400">
                  <Plane className="w-5 h-5" />
                </div>
                <div>
                  <h2 className="text-sm font-semibold text-white flex items-center gap-2">
                    Colombo FIR (VCCF) — Aircraft Emergencies
                    <span className="text-[10px] font-normal px-1.5 py-0.5 rounded bg-slate-800 text-sky-300 inline-flex items-center gap-1 group-hover:bg-sky-500/20">
                      <MapPin className="w-3 h-3" /> Map
                    </span>
                  </h2>
                  <p className="text-[11px] text-slate-400">Sri Lanka Air Traffic Control Region • Live ADS-B Radar (Auto-refreshes every 30s)</p>
                </div>
              </div>
              <div className="text-right">
                <div className={`text-lg font-bold font-mono ${avTotalAlerts > 0 ? "text-amber-300" : "text-emerald-400"}`}>
                  {avData?.summary?.total_aircraft ?? 0} Aircraft
                </div>
                <div className="text-[10px] text-slate-400">
                  {avData?.summary?.airborne ?? 0} Airborne • {avData?.summary?.on_ground ?? 0} On Ground
                </div>
              </div>
            </div>

            <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs">
              <div className={`rounded-lg border p-2 ${avEmerg > 0 ? "bg-rose-950/60 border-rose-500/60" : "bg-slate-950 border-slate-800"}`}>
                <div className="text-[10px] text-slate-400">Emergencies</div>
                <div className={`text-base font-bold font-mono ${avEmerg > 0 ? "text-rose-400" : "text-emerald-400"}`}>{avEmerg}</div>
              </div>
              <div className={`rounded-lg border p-2 ${avMissed > 0 ? "bg-rose-950/60 border-rose-500/60" : "bg-slate-950 border-slate-800"}`}>
                <div className="text-[10px] text-slate-400">Missed Signals</div>
                <div className={`text-base font-bold font-mono ${avMissed > 0 ? "text-rose-400" : "text-emerald-400"}`}>{avMissed}</div>
              </div>
              <div className={`rounded-lg border p-2 ${avSevWx > 0 ? "bg-amber-950/50 border-amber-500/60" : "bg-slate-950 border-slate-800"}`}>
                <div className="text-[10px] text-slate-400">Severe Weather</div>
                <div className={`text-base font-bold font-mono ${avSevWx > 0 ? "text-amber-300" : "text-emerald-400"}`}>{avSevWx}</div>
              </div>
              <div className={`rounded-lg border p-2 ${avRadio > 0 ? "bg-orange-950/50 border-orange-500/60" : "bg-slate-950 border-slate-800"}`}>
                <div className="text-[10px] text-slate-400">Radio Disturb.</div>
                <div className={`text-base font-bold font-mono ${avRadio > 0 ? "text-orange-300" : "text-emerald-400"}`}>{avRadio}</div>
              </div>
            </div>

            <div className="max-h-52 overflow-y-auto overflow-x-auto">
              <table className="w-full text-xs text-left">
                <thead className="text-slate-400 border-b border-slate-800 sticky top-0 bg-slate-900">
                  <tr>
                    <th className="py-1.5 pr-2">Flight (Type)</th>
                    <th className="py-1.5 pr-2">Route</th>
                    <th className="py-1.5 pr-2">Alt / Spd</th>
                    <th className="py-1.5">Status / Alert</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/70">
                  {[
                    ...(avData?.emergencies_and_alerts?.aircraft || []).map((a: any) => ({ ...a, _tag: "EMERGENCY", _cls: "text-rose-400 font-bold" })),
                    ...(avData?.missed_signals?.aircraft || []).map((a: any) => ({ ...a, _tag: "MISSED SIGNAL", _cls: "text-rose-400 font-semibold" })),
                    ...(avData?.radio_disturbances?.aircraft || []).map((a: any) => ({ ...a, _tag: "RADIO DISTURB.", _cls: "text-orange-300 font-semibold" })),
                    ...(avData?.severe_weather_warning?.aircraft || []).map((a: any) => ({ ...a, _tag: a.weather_hazard || "SEVERE WEATHER", _cls: "text-amber-300 font-semibold" })),
                    ...(avData?.on_ground?.aircraft || []).map((a: any) => ({ ...a, _tag: "On Ground", _cls: "text-emerald-400" })),
                    ...(avData?.airborne?.aircraft || []).map((a: any) => ({ ...a, _tag: "Airborne", _cls: "text-sky-300" })),
                  ]
                    .filter((a: any, idx: number, arr: any[]) => {
                      const key = a.icao24 ? String(a.icao24) : `${a.flight_number || ""}_${a.lat}_${a.lon}`;
                      return arr.findIndex((x) => (x.icao24 ? String(x.icao24) : `${x.flight_number || ""}_${x.lat}_${x.lon}`) === key) === idx;
                    })
                    .map((ac: any, idx: number) => (
                      <tr key={`${ac.icao24 || ac.flight_number}-${idx}`}>
                        <td className="py-1.5 pr-2 font-medium text-white">
                          {ac.flight_number || ac.callsign || "—"}{" "}
                          <span className="text-[10px] text-slate-400 font-normal">({ac.type || "—"})</span>
                        </td>
                        <td className="py-1.5 pr-2 font-mono text-slate-300">
                          {ac.origin || "—"} → {ac.destination || "—"}
                        </td>
                        <td className="py-1.5 pr-2 font-mono text-slate-300">
                          {ac.alt_ft != null ? `${Number(ac.alt_ft).toLocaleString()}ft` : "—"} • {ac.speed_kts ?? "—"}kt
                        </td>
                        <td className={`py-1.5 font-mono text-[11px] ${ac._cls}`}>{ac._tag}</td>
                      </tr>
                    ))}
                </tbody>
              </table>
            </div>
            <p className="text-[10px] font-mono text-slate-400 border-t border-slate-800/80 pt-2">
              Last detected radar: <span className="text-slate-200">{formatDetectedTime(avData?.last_detected_at)}</span>
            </p>
          </section>

          {/* BOTTOM LINK TO DEDICATED MODEL HINDCAST SCORECARD & VALIDATION PAGE */}
          <section className="lg:col-span-2 rounded-2xl border border-emerald-500/30 bg-slate-900/90 hover:border-emerald-400/60 transition p-4 sm:p-5 shadow-lg">
            <Link
              href="/model-scorecard"
              className="flex flex-wrap items-center justify-between gap-3 group"
            >
              <div className="flex items-center gap-3">
                <div className="p-2.5 rounded-xl bg-emerald-500/15 text-emerald-300 border border-emerald-500/30">
                  <Award className="w-5 h-5" />
                </div>
                <div>
                  <h2 className="text-sm font-semibold text-white group-hover:text-emerald-200 transition flex flex-wrap items-center gap-2">
                    Model Hindcast Scorecard &amp; Live Ground Verification (&ldquo;Is It Flooding Here?&rdquo;)
                    <span className="text-[10px] font-mono px-2 py-0.5 rounded-full bg-emerald-500/15 text-emerald-300 border border-emerald-500/30">
                      37 Reaches • 10-Yr SAR + 31-Yr GloFAS
                    </span>
                  </h2>
                  <p className="text-[11px] text-slate-400 mt-0.5">
                    Inspect full ROC-AUC, Precision / FAR, 2016 Roanu / 2017 SW Monsoon / 2025 Cyclone Ditwah hindcasts, Tier 1–3 false-alarm guards &amp; engineered flood bunds
                  </p>
                </div>
              </div>
              <span className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-emerald-500/15 group-hover:bg-emerald-500/25 text-emerald-200 border border-emerald-500/40 text-xs font-semibold shrink-0 transition">
                Open Full Scorecard
                <ArrowRight className="w-4 h-4 group-hover:translate-x-0.5 transition-transform" />
              </span>
            </Link>
          </section>
        </div>
      </main>

      {/* Interactive Hazard Map Modal Popup */}
      <HazardMapModal
        hazard={activeMapHazard}
        onClose={() => setActiveMapHazard(null)}
        data={{
          gnStats,
          liveRivers,
          cyclone,
          weather,
          fires,
          powerOutages,
          airQuality,
          earthquakes,
          tsunami,
          extendedHazards,
        }}
      />

      {/* Affected GN / DS Divisions Popup Modal */}
      <AffectedDivisionsModal
        open={divModal.open}
        onClose={() => setDivModal((prev) => ({ ...prev, open: false }))}
        title={divModal.title}
        subtitle={divModal.subtitle}
        divisionType={divModal.divisionType}
        loading={divModal.loading}
        items={divModal.items}
        onOpenMap={() => {
          const hk = divModal.hazardKey;
          setDivModal((prev) => ({ ...prev, open: false }));
          setActiveMapHazard(hk);
        }}
      />

      {/* Compact Footer */}
      <footer className="border-t border-slate-800/80 bg-slate-950 px-3 sm:px-4 py-3 text-[11px] text-slate-500">
        <div className="max-w-[1600px] mx-auto flex flex-wrap items-center justify-between gap-2">
          <span>
            Sri Lanka SOS Live Command Dashboard • Observed: {formatSriLankaDateTime(weather?.observed_at)}
          </span>
          <div className="flex flex-wrap items-center gap-3">
            <Link href="/model-scorecard" className="text-emerald-400 hover:text-emerald-300 font-semibold transition">
              Model Hindcast Scorecard &amp; Validation →
            </Link>
            <span>
              Modelled &amp; satellite indicators only — always follow official DMC, NBRO, Met Dept, GSMB, and CEA advisories.
            </span>
          </div>
        </div>
      </footer>
    </div>
  );
}
