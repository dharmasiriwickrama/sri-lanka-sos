"use client";

import React, { useEffect, useRef, useState } from "react";
import { Building2, Layers, MapPin, Radio, ShieldCheck, Waves, X } from "lucide-react";
import { apiGet } from "@/lib/api";
import { formatSriLankaDateTime } from "@/lib/time";

type StageKey = "minor_flood_2m" | "major_flood_4m" | "critical_flood_6m";
type ViewMode = "live" | StageKey;

const STAGE_LABELS: Record<StageKey, { short: string; badge: string; fill: string; stroke: string }> = {
  minor_flood_2m: { short: "Minor Flood", badge: "bg-sky-500/20 text-sky-300 border-sky-500/40", fill: "#38bdf8", stroke: "#0284c7" },
  major_flood_4m: { short: "Major Flood", badge: "bg-blue-500/20 text-blue-300 border-blue-500/40", fill: "#2563eb", stroke: "#1d4ed8" },
  critical_flood_6m: { short: "Critical Flood", badge: "bg-indigo-500/25 text-indigo-200 border-indigo-400/50", fill: "#4f46e5", stroke: "#312e81" },
};

interface Props {
  basinModels: any;
}

export default function BasinFloodModelsCard({ basinModels }: Props) {
  const [viewMode, setViewMode] = useState<ViewMode>("live");
  const [basinSearch, setBasinSearch] = useState<string>("");
  const [mapStage, setMapStage] = useState<StageKey>("major_flood_4m");
  const [selectedBasin, setSelectedBasin] = useState<any | null>(null);
  const [geojsonLoading, setGeojsonLoading] = useState(false);
  const [geojsonError, setGeojsonError] = useState<string | null>(null);
  const mapContainerRef = useRef<HTMLDivElement | null>(null);
  const mapRef = useRef<any>(null);

  const basins: any[] = basinModels?.basins || [];

  useEffect(() => {
    if (!selectedBasin || !mapContainerRef.current) return;
    let cancelled = false;
    setGeojsonLoading(true);
    setGeojsonError(null);

    (async () => {
      try {
        const maplibregl = (await import("maplibre-gl")).default;
        const gj = await apiGet(
          `/api/v1/hydrology/basin-models/${encodeURIComponent(selectedBasin.basin_key)}/geojson?stage=${mapStage}`
        );
        if (cancelled || !mapContainerRef.current) return;

        if (mapRef.current) {
          mapRef.current.remove();
          mapRef.current = null;
        }

        const [west, south, east, north] = selectedBasin.bbox_wgs84 || [79.8, 6.0, 81.8, 9.8];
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
          zoom: 11,
        });
        mapRef.current = map;
        map.addControl(new maplibregl.NavigationControl(), "top-right");

        map.on("load", () => {
          if (cancelled) return;
          const styleCfg = STAGE_LABELS[mapStage];
          map.addSource("hand-flood", { type: "geojson", data: gj });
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
                styleCfg.fill,
              ],
              "fill-opacity": [
                "match",
                ["get", "depth_band"],
                "ankle_knee",
                0.42,
                "waist_chest",
                0.56,
                "severe",
                0.68,
                0.48,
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
                styleCfg.stroke,
              ],
              "line-width": 1.3,
            },
          });

          // Interactive click popup showing human-relatable depth guidance & SAR/JRC confidence
          map.on("click", "hand-flood-fill", (e: any) => {
            const props = e.features?.[0]?.properties || {};
            const rangeTxt = props.depth_range_m || STAGE_LABELS[mapStage].short;
            const guidance =
              props.safety_guidance || "Potential flood inundation zone. Follow official DMC (117) guidance.";
            const conf = props.confidence_tier || "30m Bare-Earth FABDEM HAND";
            const areaTxt = props.area_km2 != null ? `${Number(props.area_km2).toFixed(2)} km²` : "";
            new maplibregl.Popup({ maxWidth: "280px" })
              .setLngLat(e.lngLat)
              .setHTML(
                `<div style="font-family:sans-serif;font-size:12px;color:#0f172a;line-height:1.4">
                  <div style="font-weight:700;margin-bottom:3px">Flood Depth: ${rangeTxt}</div>
                  <div style="margin-bottom:4px">${guidance}</div>
                  <div style="font-size:11px;color:#475569">Confidence: <b>${conf}</b>${areaTxt ? ` • Band area: ${areaTxt}` : ""}</div>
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
            { padding: 28, duration: 400 }
          );
        });
      } catch (err: any) {
        if (!cancelled) setGeojsonError(err?.message || "Failed to load 30m HAND flood polygon");
      } finally {
        if (!cancelled) setGeojsonLoading(false);
      }
    })();

    return () => {
      cancelled = true;
      if (mapRef.current) {
        mapRef.current.remove();
        mapRef.current = null;
      }
    };
  }, [selectedBasin, mapStage]);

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
    setMapStage(targetStage);
    setSelectedBasin(b);
  };

  const activeFloodCount = basins.filter((b) => Boolean(b.active_hand_scenario)).length;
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
                30m HAND + Sentinel-1 ML Compound Basin Flood Models (River + Urban Flash)
                <span className="text-[10px] font-mono px-2 py-0.5 rounded-full bg-cyan-500/15 text-cyan-300 border border-cyan-500/30">
                  {basins.length} Basins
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
                DMC-Calibrated 30m HAND • SoilGrids + WorldCover SCS-CN • Sentinel-1 SAR ML • Live Irrigation &amp; Navy FloodMS Coupling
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

        <div className="flex items-center justify-between gap-2">
          <input
            value={basinSearch}
            onChange={(e) => setBasinSearch(e.target.value)}
            placeholder={`Search all ${basins.length} Sri Lanka districts / river basins (e.g. Colombo, Horana, Polonnaruwa, Ampara, Jaffna)...`}
            className="w-full rounded-lg bg-slate-950 border border-slate-700 px-3 py-1.5 text-xs text-white focus:outline-none focus:border-cyan-400"
          />
        </div>

        <div className="overflow-x-auto max-h-96 overflow-y-auto">
          <table className="w-full text-xs text-left">
            <thead className="text-slate-400 border-b border-slate-800 sticky top-0 bg-slate-900">
              <tr>
                <th className="py-2 pr-3">Basin &amp; Live Gauge Stage</th>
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

                const statusBadge =
                  liveStatus.includes("Major") || liveStatus.includes("Critical")
                    ? "bg-rose-500/20 text-rose-300"
                    : liveStatus.includes("Minor") || liveStatus.includes("Alert")
                    ? "bg-amber-500/20 text-amber-300"
                    : "bg-emerald-500/15 text-emerald-300";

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
                        <span className={`px-1.5 py-0.2 rounded font-mono ${statusBadge}`}>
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
                      <td colSpan={4} className="py-2 pr-3 text-[11px] text-emerald-300/90 font-mono">
                        Normal (Below DMC Alert — No active overbank flood; switch to Sim buttons to preview stages)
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

        <p className="text-[10px] font-mono text-slate-400 border-t border-slate-800/80 pt-2 flex flex-wrap justify-between gap-2">
          <span>
            Models updated via GitHub Actions:{" "}
            <span className="text-slate-200">{formatSriLankaDateTime(basinModels?.updated_at_utc)}</span>
          </span>
          <span>Live Now tracks active DMC flood stage • Sim buttons preview Minor / Major / Critical footprints</span>
        </p>
      </section>

      {selectedBasin && (
        <div
          className="fixed inset-0 z-50 bg-slate-950/80 backdrop-blur-sm flex items-center justify-center p-3 sm:p-6"
          onClick={() => setSelectedBasin(null)}
        >
          <div
            className="w-full max-w-4xl rounded-2xl border border-slate-700 bg-slate-900 shadow-2xl overflow-hidden flex flex-col max-h-[90vh]"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-3 border-b border-slate-800 bg-slate-950/70">
              <div>
                <h3 className="text-sm font-bold text-white flex items-center gap-2">
                  <Waves className="w-4 h-4 text-cyan-400" />
                  {selectedBasin.name} — 30m HAND ({STAGE_LABELS[mapStage].short})
                </h3>
                <p className="text-[11px] text-slate-400">
                  Gauge: {selectedBasin.live_gauge_matched || selectedBasin.reference_gauge} • Live Level:{" "}
                  {selectedBasin.live_water_level_m != null
                    ? `${selectedBasin.live_water_level_m.toFixed(2)} m (${selectedBasin.live_status} • ${selectedBasin.hydrograph_trend || "Steady"})`
                    : "Normal"}
                </p>
              </div>
              <div className="flex items-center gap-2">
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
                  onClick={() => setSelectedBasin(null)}
                  className="p-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300"
                  aria-label="Close map"
                >
                  <X className="w-4 h-4" />
                </button>
              </div>
            </div>

            <div className="relative w-full h-[420px] sm:h-[480px] bg-slate-950">
              <div ref={mapContainerRef} className="w-full h-full" />
              {geojsonLoading && (
                <div className="absolute inset-0 bg-slate-950/60 flex items-center justify-center text-xs text-cyan-200 font-mono">
                  Loading 30m HAND flood polygon...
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
                  <b>0.25–0.5m</b> Ankle–Knee (Roads risky)
                </span>
                <span className="inline-flex items-center gap-1.5">
                  <span className="w-3 h-3 rounded-sm bg-blue-600 inline-block" />
                  <b>0.5–1.5m</b> Waist–Chest (Move upstairs)
                </span>
                <span className="inline-flex items-center gap-1.5">
                  <span className="w-3 h-3 rounded-sm bg-purple-600 border border-rose-500 inline-block" />
                  <b>&gt;1.5m</b> Severe (Evacuate)
                </span>
              </div>
              <span className="font-mono text-[10px] text-rose-300">
                Emergency DMC Hotline: <b>117</b> • Click shaded zone for confidence &amp; guidance
              </span>
            </div>

            {(() => {
              const sc = getScenarioByKey(selectedBasin, mapStage);
              const facs: any[] = (selectedBasin.critical_facilities_by_scenario?.[mapStage] || []).filter(
                (f: any) => f.name && f.name !== "nan"
              );
              const cal = selectedBasin.fluvial_calibration || {};
              return (
                <div className="px-4 py-3 border-t border-slate-800 bg-slate-950/60 text-xs flex flex-wrap items-center justify-between gap-3">
                  <div className="flex flex-wrap gap-4 font-mono">
                    <span className="text-sky-300">Area: {sc ? `${Number(sc.inundated_area_km2).toFixed(1)} km²` : "—"}</span>
                    <span className="text-amber-300">Roads: {sc ? `${Number(sc.roads_inundated_km).toFixed(1)} km` : "—"}</span>
                    <span className="text-white">Buildings: {sc?.buildings_flooded ?? "—"}</span>
                    <span className="text-rose-300">
                      Est. Damage: {sc ? `$${(Number(sc.estimated_damage_usd) / 1_000_000).toFixed(2)}M USD` : "—"}
                    </span>
                    {cal.hand_vs_sar_jrc_csi != null && (
                      <span className="text-emerald-300">
                        SAR/JRC CSI: {(Number(cal.hand_vs_sar_jrc_csi) * 100).toFixed(1)}% (att {cal.calibrated_attenuation_m_per_km}m/km)
                      </span>
                    )}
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
            })()}
          </div>
        </div>
      )}
    </>
  );
}
