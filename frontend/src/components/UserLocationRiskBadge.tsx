"use client";

import React from "react";
import { Crosshair, MapPin, ShieldAlert, X } from "lucide-react";
import type { UserLocationRiskProfile } from "@/lib/userLocation";

interface Props {
  risk: UserLocationRiskProfile | null;
  focusHazard?: string;
  onRecenter?: () => void;
  onClose?: () => void;
}

export default function UserLocationRiskBadge({ risk, focusHazard, onRecenter, onClose }: Props) {
  if (!risk) return null;

  const lvl = String(risk.overall_risk_level || "LOW").toUpperCase();
  const badgeCls =
    lvl === "EXTREME"
      ? "bg-rose-600 text-white"
      : lvl === "HIGH"
      ? "bg-amber-400 text-slate-950"
      : lvl === "MODERATE"
      ? "bg-sky-500 text-slate-950"
      : "bg-emerald-500/20 text-emerald-300 border border-emerald-500/40";

  const borderCls =
    lvl === "EXTREME"
      ? "border-rose-500/70"
      : lvl === "HIGH"
      ? "border-amber-400/70"
      : lvl === "MODERATE"
      ? "border-sky-400/60"
      : "border-cyan-500/50";

  const loc = risk.location;
  const h = risk.hazards || {};
  const rv = h.river_flood || {};
  const uf = h.urban_flash_flood || {};
  const ls = h.landslide || {};
  const lt = h.lightning || {};
  const sp = h.reservoir_spillway || {};
  const aq = h.air_quality || {};
  const rg = h.nearest_rain_gauge;

  const focusSummary = (() => {
    if (focusHazard === "landslides") {
      return `Landslide ML: ${ls.level || "Low"} (${ls.score_pct ?? 0}% • Slope ${loc.slope_deg ?? "—"}° • 48h ${ls.rain_48h_mm ?? 0}mm)`;
    }
    if (focusHazard === "rivers" || focusHazard === "hand_30m") {
      const g = rv.nearest_gauge;
      const gl = rv.glofas_7day;
      return `River: ${rv.level || "Normal"} • ${rv.hand_floodplain_zone || "—"} (HAND ${loc.hand_30m_m ?? "—"}m)${
        g ? ` • ${g.gauge} (${g.distance_km}km)` : ""
      }${gl ? ` • 7d GloFAS: ${gl.return_period_outlook}` : ""}`;
    }
    if (focusHazard === "urban_flash_flood") {
      return `Urban Flash Flood: ${uf.level || "Low"} (${uf.score ?? 0}/100 • 1h ${uf.rain_1h_peak_mm ?? 0}mm • ${uf.peak_window_slst || "Dry"})`;
    }
    if (focusHazard === "lightning") {
      return `Lightning: ${lt.level || "Low"} • ${lt.peak_window_slst || "Clear"} • ${lt.strikes_within_20km_60m ?? 0} live strikes (<20km)`;
    }
    if (focusHazard === "reservoir_spillway") {
      const ns = sp.nearest_spilling;
      return ns
        ? `Nearest Spilling: ${ns.reservoir} (${ns.storage_pct}%${ns.spill_m3s ? `, ${ns.spill_m3s} m³/s` : ""})`
        : `Reservoir Spillway: ${sp.level || "Normal"} (${sp.spilling_in_district ?? 0} in ${loc.district})`;
    }
    if (focusHazard === "air_quality") {
      return `Air Quality: ${aq.level || "Good"} (US AQI ${aq.us_aqi ?? "—"} • PM2.5 ${aq.pm2_5 ?? "—"} µg/m³)`;
    }
    return null;
  })();

  return (
    <div
      className={`absolute bottom-3 right-3 z-20 w-[305px] max-w-[90vw] rounded-xl bg-slate-950/95 backdrop-blur-md border ${borderCls} p-3 text-xs text-slate-100 shadow-2xl space-y-2`}
    >
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="flex items-center gap-1.5 flex-wrap">
            <MapPin className="w-3.5 h-3.5 text-sky-400 shrink-0" />
            <span className="font-bold text-white truncate">{loc.gn_division}</span>
            <span className={`text-[9px] font-mono font-bold px-1.5 py-0.5 rounded ${badgeCls}`}>{lvl}</span>
          </div>
          <div className="text-[10px] text-slate-400 truncate">
            {loc.ds_division} DS • {loc.district} • Elev {loc.elev_m ?? "—"}m • HAND {loc.hand_30m_m ?? "—"}m
          </div>
        </div>
        <div className="flex items-center gap-1 shrink-0">
          {onRecenter && (
            <button
              type="button"
              onClick={onRecenter}
              title="Center map on your location"
              className="p-1 rounded bg-slate-800 hover:bg-slate-700 text-sky-300"
            >
              <Crosshair className="w-3.5 h-3.5" />
            </button>
          )}
          {onClose && (
            <button
              type="button"
              onClick={onClose}
              title="Hide your location panel"
              className="p-1 rounded bg-slate-800 hover:bg-slate-700 text-slate-300"
            >
              <X className="w-3.5 h-3.5" />
            </button>
          )}
        </div>
      </div>

      {!risk.in_sri_lanka && (
        <div className="rounded bg-amber-950/70 border border-amber-500/40 px-2 py-1 text-[10px] text-amber-200">
          GPS is outside Sri Lanka (~{risk.snap_distance_km} km away). Showing nearest Sri Lanka GN risk.
        </div>
      )}

      {focusSummary && (
        <div className="rounded-lg bg-slate-900 border border-slate-800 px-2.5 py-1.5 text-[11px] text-cyan-200 font-medium leading-snug">
          {focusSummary}
        </div>
      )}

      <div className="grid grid-cols-2 gap-1 text-[10px] font-mono">
        <div className="rounded bg-slate-900/90 border border-slate-800 px-2 py-1">
          <span className="text-slate-400">River: </span>
          <span className={rv.level === "Normal" ? "text-emerald-300" : "text-rose-300 font-bold"}>{rv.level || "Normal"}</span>
        </div>
        <div className="rounded bg-slate-900/90 border border-slate-800 px-2 py-1">
          <span className="text-slate-400">Flash: </span>
          <span className={uf.level === "Low" ? "text-emerald-300" : "text-amber-300 font-bold"}>
            {uf.level || "Low"} ({uf.score ?? 0})
          </span>
        </div>
        <div className="rounded bg-slate-900/90 border border-slate-800 px-2 py-1">
          <span className="text-slate-400">Landslide: </span>
          <span className={ls.level === "Low" ? "text-emerald-300" : "text-rose-300 font-bold"}>
            {ls.level || "Low"} ({ls.score_pct ?? 0}%)
          </span>
        </div>
        <div className="rounded bg-slate-900/90 border border-slate-800 px-2 py-1">
          <span className="text-slate-400">Storm: </span>
          <span className={lt.level === "Low" ? "text-emerald-300" : "text-yellow-300 font-bold"}>{lt.level || "Low"}</span>
        </div>
      </div>

      {rg && (
        <div className="text-[10px] font-mono text-slate-300 truncate">
          Nearest Rain ({rg.distance_km}km): <span className="text-sky-300">{rg.station_name}</span> ({rg.rain_24h_mm ?? 0}mm/24h)
        </div>
      )}

      {(risk.active_hazards_here || []).length > 0 && (
        <div className="flex items-start gap-1.5 text-[10px] text-amber-200 bg-amber-950/40 border border-amber-500/30 rounded px-2 py-1">
          <ShieldAlert className="w-3.5 h-3.5 shrink-0 mt-0.5 text-amber-400" />
          <span>{risk.active_hazards_here.join(" • ")}</span>
        </div>
      )}
    </div>
  );
}
