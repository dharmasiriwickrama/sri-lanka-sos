"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import {
  ArrowRight,
  Award,
  Camera,
  CheckCircle2,
  Compass,
  Droplets,
  Search,
  ShieldCheck,
  ThumbsDown,
  ThumbsUp,
  AlertTriangle,
} from "lucide-react";
import { apiGet, apiPost } from "@/lib/api";
import { formatSriLankaDateTime } from "@/lib/time";

type PanelTab = "verify" | "hindcast";
export type ValidationCardMode = "both" | "verify_only" | "hindcast_only";

const DEPTH_OPTIONS = [
  { key: "dry", short: "Dry / No Flood", desc: "Calibrates false alarms", color: "border-emerald-500/40 bg-emerald-500/15 text-emerald-200" },
  { key: "ankle", short: "Ankle (0.1–0.3m)", desc: "Road puddles / curbs", color: "border-sky-500/40 bg-sky-500/15 text-sky-200" },
  { key: "knee", short: "Knee (0.3–0.6m)", desc: "Vehicles risky", color: "border-blue-500/40 bg-blue-500/20 text-blue-200" },
  { key: "waist", short: "Waist (0.6–1.2m)", desc: "Move upstairs", color: "border-amber-500/40 bg-amber-500/20 text-amber-200" },
  { key: "chest_plus", short: "Chest+ (>1.2m)", desc: "Severe / Evacuate", color: "border-rose-500/50 bg-rose-500/20 text-rose-200" },
];

const AGREEMENT_BADGE: Record<string, { label: string; cls: string }> = {
  confirmed_hit: { label: "Model Hit Verified", cls: "bg-emerald-500/20 text-emerald-200 border-emerald-500/40" },
  true_negative: { label: "Model Dry Confirmed", cls: "bg-sky-500/15 text-sky-200 border-sky-500/35" },
  false_alarm_dry: { label: "False-Alarm Calibration Flag", cls: "bg-amber-500/20 text-amber-200 border-amber-500/40" },
  under_predicted: { label: "Local Flood Signal (Calibrating)", cls: "bg-rose-500/20 text-rose-200 border-rose-500/40" },
};

async function compressPhotoToDataUrl(file: File): Promise<string> {
  const imgUrl = URL.createObjectURL(file);
  try {
    const img = await new Promise<HTMLImageElement>((resolve, reject) => {
      const el = new Image();
      el.onload = () => resolve(el);
      el.onerror = reject;
      el.src = imgUrl;
    });
    const maxW = 640;
    const scale = img.width > maxW ? maxW / img.width : 1;
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(img.width * scale));
    canvas.height = Math.max(1, Math.round(img.height * scale));
    const ctx = canvas.getContext("2d");
    if (!ctx) throw new Error("Canvas unavailable");
    ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
    let dataUrl = canvas.toDataURL("image/jpeg", 0.68);
    if (dataUrl.length > 200_000) {
      dataUrl = canvas.toDataURL("image/jpeg", 0.45);
    }
    if (dataUrl.length > 215_000) {
      throw new Error("Compressed photo still exceeds 160 KB; please pick a smaller image.");
    }
    return dataUrl;
  } finally {
    URL.revokeObjectURL(imgUrl);
  }
}

export default function FloodValidationAndReportsCard({
  mode = "both",
}: {
  mode?: ValidationCardMode;
}) {
  const [tab, setTab] = useState<PanelTab>(mode === "verify_only" ? "verify" : "hindcast");
  const [scorecard, setScorecard] = useState<any | null>(null);
  const [reportsData, setReportsData] = useState<any | null>(null);
  const [reachSearch, setReachSearch] = useState("");

  // Citizen submission state
  const [gnQuery, setGnQuery] = useState("");
  const [gnMatches, setGnMatches] = useState<any[]>([]);
  const [selectedGn, setSelectedGn] = useState<any | null>(null);
  const [gpsCoord, setGpsCoord] = useState<{ lat: number; lon: number } | null>(null);
  const [gpsStatus, setGpsStatus] = useState<string>("");
  const [depthClass, setDepthClass] = useState<string>("dry");
  const [hazardType, setHazardType] = useState<string>("river_flood");
  const [reporterName, setReporterName] = useState<string>("");
  const [note, setNote] = useState<string>("");
  const [photoDataUrl, setPhotoDataUrl] = useState<string | null>(null);
  const [photoError, setPhotoError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [submitFeedback, setSubmitFeedback] = useState<{ ok: boolean; msg: string } | null>(null);
  const [expandedPhoto, setExpandedPhoto] = useState<string | null>(null);

  const loadAll = () => {
    if (mode !== "verify_only") {
      apiGet("/api/v1/validation/hindcast-scorecard").then(setScorecard).catch(() => {});
    }
    apiGet("/api/v1/validation/field-reports?hours=168&limit=40").then(setReportsData).catch(() => {});
  };

  useEffect(() => {
    loadAll();
  }, [mode]);

  const handleUseGps = () => {
    if (!navigator.geolocation) {
      setGpsStatus("Browser geolocation unavailable — search your GN division instead.");
      return;
    }
    setGpsStatus("Locating GPS...");
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        const lat = Number(pos.coords.latitude.toFixed(5));
        const lon = Number(pos.coords.longitude.toFixed(5));
        if (lat < 5.8 || lat > 10.0 || lon < 79.4 || lon > 82.05) {
          setGpsStatus(`GPS (${lat}, ${lon}) is outside Sri Lanka — search a Sri Lanka GN division instead.`);
          return;
        }
        setGpsCoord({ lat, lon });
        setSelectedGn(null);
        setGpsStatus(`GPS locked: ${lat}, ${lon} (auto-snaps to nearest GN)`);
      },
      (err) => {
        setGpsStatus(`GPS denied/failed (${err.message}) — search your GN division instead.`);
      },
      { enableHighAccuracy: true, timeout: 10000 }
    );
  };

  const handleGnSearch = (val: string) => {
    setGnQuery(val);
    if (val.trim().length < 2) {
      setGnMatches([]);
      return;
    }
    apiGet(`/api/v1/analytics/gn-division?limit=10&q=${encodeURIComponent(val.trim())}`)
      .then((res) => setGnMatches(res?.items || []))
      .catch(() => setGnMatches([]));
  };

  const handlePhotoChange = async (e: React.ChangeEvent<HTMLInputElement>) => {
    setPhotoError(null);
    const f = e.target.files?.[0];
    if (!f) {
      setPhotoDataUrl(null);
      return;
    }
    try {
      const url = await compressPhotoToDataUrl(f);
      setPhotoDataUrl(url);
    } catch (err: any) {
      setPhotoError(err?.message || "Failed to process image");
      setPhotoDataUrl(null);
    }
  };

  const handleSubmitReport = async (e: React.FormEvent) => {
    e.preventDefault();
    setSubmitFeedback(null);
    if (!selectedGn && !gpsCoord) {
      setSubmitFeedback({ ok: false, msg: "Please click 'Use My GPS' or select a Sri Lanka GN division first." });
      return;
    }
    setSubmitting(true);
    try {
      const res = await apiPost("/api/v1/validation/field-reports", {
        lat: gpsCoord ? gpsCoord.lat : selectedGn?.lat,
        lon: gpsCoord ? gpsCoord.lon : selectedGn?.lon,
        gn_code: selectedGn?.gn_code || null,
        depth_class: depthClass,
        hazard_type: hazardType,
        reporter_name: reporterName.trim() || "Citizen Observer",
        note: note.trim(),
        photo_data_url: photoDataUrl,
      });
      const rep = res?.report;
      const ag = AGREEMENT_BADGE[rep?.model_agreement]?.label || rep?.model_agreement;
      setSubmitFeedback({
        ok: true,
        msg: `Saved for ${rep?.gn_division} (${rep?.district}) — ${ag}. Thank you for calibrating Sri Lanka SOS!`,
      });
      setNote("");
      setPhotoDataUrl(null);
      loadAll();
    } catch (err: any) {
      setSubmitFeedback({ ok: false, msg: err?.message || "Failed to submit report." });
    } finally {
      setSubmitting(false);
    }
  };

  const handleVote = async (id: number, action: "confirm" | "dispute") => {
    try {
      await apiPost(`/api/v1/validation/field-reports/${id}/verify`, { action });
      loadAll();
    } catch {
      // ignore transient network errors
    }
  };

  const nat = scorecard?.national_37_reaches_summary || {};
  const lsVal = scorecard?.landslide_30m_fabdem_validation || {};
  const liveCal = reportsData?.calibration_summary || scorecard?.live_crowdsourced_calibration || {};
  const gtCal = scorecard?.ground_truth_calibration || null;
  const gtEvents: any[] = gtCal?.events || [];
  const gtPolders: any[] = gtCal?.engineered_polders || [];
  const events: any[] = scorecard?.historical_events || [];
  const allReaches: any[] = scorecard?.per_reach_validation || [];
  const filteredReaches = reachSearch.trim()
    ? allReaches.filter((r) => String(r.name || "").toLowerCase().includes(reachSearch.trim().toLowerCase()))
    : allReaches;
  const reports: any[] = reportsData?.items || [];

  const activeTab: PanelTab = mode === "verify_only" ? "verify" : mode === "hindcast_only" ? "hindcast" : tab;

  return (
    <section
      className={`lg:col-span-2 rounded-2xl border ${
        mode === "verify_only" ? "border-cyan-500/30" : "border-emerald-500/30"
      } bg-slate-900/90 p-5 shadow-lg space-y-4`}
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex items-center gap-2.5">
          <div
            className={`p-2 rounded-lg ${
              mode === "verify_only" ? "bg-cyan-500/15 text-cyan-300" : "bg-emerald-500/15 text-emerald-300"
            }`}
          >
            {mode === "verify_only" ? <Droplets className="w-5 h-5" /> : <Award className="w-5 h-5" />}
          </div>
          <div>
            <h2 className="text-sm font-semibold text-white flex flex-wrap items-center gap-2">
              {mode === "verify_only" ? (
                <>
                  Live Ground Verification (&ldquo;Is It Flooding Here?&rdquo;)
                  <span className="text-[10px] font-mono px-2 py-0.5 rounded-full bg-cyan-500/15 text-cyan-200 border border-cyan-500/30">
                    {liveCal.reports_7d_total ?? 0} Reports (7d)
                  </span>
                </>
              ) : (
                <>
                  Model Hindcast Scorecard &amp; Live Ground Verification (&ldquo;Is It Flooding Here?&rdquo;)
                  <span className="text-[10px] font-mono px-2 py-0.5 rounded-full bg-emerald-500/15 text-emerald-300 border border-emerald-500/30">
                    10-Yr SAR + 31-Yr GloFAS + Citizen Truth
                  </span>
                </>
              )}
            </h2>
            <p className="text-[11px] text-slate-400">
              {mode === "verify_only"
                ? "Report live dry or flooded conditions with depth & photo to verify alerts and auto-calibrate 30m flood accuracy"
                : "Transparent validation across 2016 Roanu, 2017 SW Monsoon & 2025 Cyclone Ditwah + live citizen depth/dry calibration"}
            </p>
          </div>
        </div>

        {mode === "verify_only" ? (
          <Link
            href="/model-scorecard"
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-emerald-500/15 hover:bg-emerald-500/25 text-emerald-200 border border-emerald-500/35 text-xs font-semibold transition"
          >
            <Award className="w-3.5 h-3.5" />
            Model Hindcast Scorecard
            <ArrowRight className="w-3.5 h-3.5" />
          </Link>
        ) : mode === "both" ? (
          <div className="inline-flex rounded-lg bg-slate-950 p-1 border border-slate-800">
            <button
              type="button"
              onClick={() => setTab("hindcast")}
              className={`px-3 py-1 rounded-md text-xs font-semibold inline-flex items-center gap-1.5 transition ${
                activeTab === "hindcast"
                  ? "bg-emerald-500/20 text-emerald-200 border border-emerald-500/40"
                  : "text-slate-400 hover:text-white"
              }`}
            >
              <ShieldCheck className="w-3.5 h-3.5" />
              Hindcast Scorecard ({nat.reaches_evaluated ?? 37} Reaches)
            </button>
            <button
              type="button"
              onClick={() => setTab("verify")}
              className={`px-3 py-1 rounded-md text-xs font-semibold inline-flex items-center gap-1.5 transition ${
                activeTab === "verify"
                  ? "bg-cyan-500/20 text-cyan-200 border border-cyan-500/40"
                  : "text-slate-400 hover:text-white"
              }`}
            >
              <Droplets className="w-3.5 h-3.5" />
              Is It Flooding Here? ({liveCal.reports_7d_total ?? 0})
            </button>
          </div>
        ) : null}
      </div>

      {activeTab === "hindcast" ? (
        <div className="space-y-4">
          {/* National Empirical Accuracy KPI Strip */}
          <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-2.5 text-xs">
            <div className="rounded-xl bg-slate-950 border border-slate-800 p-2.5">
              <div className="text-[10px] text-slate-400">37-Reach ROC-AUC</div>
              <div className="text-base font-bold font-mono text-emerald-300 mt-0.5">
                {nat.mean_roc_auc_pct != null ? `${nat.mean_roc_auc_pct}%` : "—"}
              </div>
              <div className="text-[9px] text-slate-500">5-fold Spatial Block CV</div>
            </div>
            <div className="rounded-xl bg-slate-950 border border-slate-800 p-2.5">
              <div className="text-[10px] text-slate-400">Hit Rate (Recall)</div>
              <div className="text-base font-bold font-mono text-sky-300 mt-0.5">
                {nat.mean_hit_rate_recall_pct != null ? `${nat.mean_hit_rate_recall_pct}%` : "—"}
              </div>
              <div className="text-[9px] text-slate-500">vs 10-Yr Sentinel-1 SAR</div>
            </div>
            <div className="rounded-xl bg-slate-950 border border-slate-800 p-2.5">
              <div className="text-[10px] text-slate-400">False Alarm Ratio</div>
              <div className="text-base font-bold font-mono text-amber-300 mt-0.5">
                {nat.mean_false_alarm_ratio_pct != null ? `${nat.mean_false_alarm_ratio_pct}%` : "—"}
              </div>
              <div className="text-[9px] text-slate-500">1 − Precision (lower=better)</div>
            </div>
            <div className="rounded-xl bg-slate-950 border border-slate-800 p-2.5">
              <div className="text-[10px] text-slate-400">HAND vs SAR/JRC CSI</div>
              <div className="text-base font-bold font-mono text-cyan-300 mt-0.5">
                {nat.mean_hand_vs_sar_jrc_csi_pct != null ? `${nat.mean_hand_vs_sar_jrc_csi_pct}%` : "—"}
              </div>
              <div className="text-[9px] text-slate-500">30m FABDEM physics overlap</div>
            </div>
            <div className="rounded-xl bg-slate-950 border border-slate-800 p-2.5">
              <div className="text-[10px] text-slate-400">30m Landslide AUC</div>
              <div className="text-base font-bold font-mono text-rose-300 mt-0.5">
                {lsVal.dynamic_xgb_spatial_auc_pct != null ? `${lsVal.dynamic_xgb_spatial_auc_pct}%` : "—"}
              </div>
              <div className="text-[9px] text-slate-500">FABDEM v1.2 • 51 spatial blks</div>
            </div>
            <div className="rounded-xl bg-slate-950 border border-slate-800 p-2.5">
              <div className="text-[10px] text-slate-400">Live Ground Reports</div>
              <div className="text-base font-bold font-mono text-white mt-0.5">
                {liveCal.reports_7d_total ?? 0} <span className="text-[10px] text-slate-400">7d</span>
              </div>
              <div className="text-[9px] text-slate-500">
                {liveCal.live_hit_rate_pct != null ? `Hit ${liveCal.live_hit_rate_pct}%` : "Click Verify tab to add"}
              </div>
            </div>
          </div>

          {/* 3 Historical Sri Lanka Flood Event Hindcasts */}
          <div className="grid grid-cols-1 lg:grid-cols-3 gap-3">
            {events.map((ev) => (
              <div key={ev.event_id} className="rounded-xl border border-slate-800 bg-slate-950/75 p-3.5 space-y-2.5">
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <h3 className="text-xs font-bold text-white leading-snug">{ev.title}</h3>
                    <div className="text-[10px] font-mono text-slate-400">Peak date: {ev.peak_date}</div>
                  </div>
                  <span
                    className={`text-[10px] font-mono px-2 py-0.5 rounded shrink-0 ${
                      String(ev.glofas_detection_ratio || "").startsWith("0/")
                        ? "bg-amber-500/20 text-amber-200 border border-amber-500/40"
                        : "bg-emerald-500/15 text-emerald-300 border border-emerald-500/35"
                    }`}
                  >
                    GloFAS: {ev.glofas_detection_ratio}
                  </span>
                </div>

                {/* Real GloFAS Reanalysis Peak Badges */}
                <div className="flex flex-wrap gap-1">
                  {(ev.glofas_reanalysis_hits || []).map((g: any, i: number) => (
                    <span
                      key={i}
                      className={`text-[10px] font-mono px-1.5 py-0.5 rounded border ${
                        g.detected
                          ? "bg-emerald-950/70 text-emerald-200 border-emerald-600/40"
                          : "bg-amber-950/70 text-amber-200 border-amber-600/40"
                      }`}
                    >
                      {g.river}: {g.peak_m3s} m³/s ({g.return_period})
                    </span>
                  ))}
                </div>

                {/* Real Disk-Computed 30m FABDEM HAND Metrics for this Event's Reaches */}
                {ev.hand_sar_metrics && (
                  <div className="grid grid-cols-3 gap-1.5 text-[10px] font-mono bg-slate-900/90 rounded-lg p-2 border border-slate-800/80">
                    <div>
                      <span className="text-slate-400 block">30m AUC</span>
                      <span className="text-emerald-300 font-bold">{ev.hand_sar_metrics.mean_roc_auc_pct ?? "—"}%</span>
                    </div>
                    <div>
                      <span className="text-slate-400 block">Hit / FAR</span>
                      <span className="text-sky-300 font-bold">
                        {ev.hand_sar_metrics.mean_hit_rate_recall_pct ?? "—"}% / {ev.hand_sar_metrics.mean_false_alarm_ratio_pct ?? "—"}%
                      </span>
                    </div>
                    <div>
                      <span className="text-slate-400 block">Major Area</span>
                      <span className="text-white font-bold">{ev.hand_sar_metrics.major_stage_inundated_km2 ?? "—"} km²</span>
                    </div>
                  </div>
                )}

                <p className="text-[10px] text-slate-300 leading-relaxed">{ev.official_benchmark}</p>
                <p className="text-[10px] text-amber-200/90 leading-relaxed border-t border-slate-800/80 pt-1.5">
                  <b>Hydrologist Note:</b> {ev.honest_note}
                </p>
              </div>
            ))}
          </div>

          {/* Transparent Per-Reach Validation Table */}
          <div className="rounded-xl border border-slate-800 bg-slate-950/60 p-3 space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-xs font-semibold text-white">Per-Reach Empirical Validation (All {allReaches.length} 30m FABDEM Reaches)</span>
              <input
                value={reachSearch}
                onChange={(e) => setReachSearch(e.target.value)}
                placeholder="Filter reach (e.g. Colombo, Horana, Ratnapura, Peradeniya)..."
                className="rounded-lg bg-slate-900 border border-slate-700 px-2.5 py-1 text-[11px] text-white w-64 focus:outline-none focus:border-emerald-400"
              />
            </div>
            <div className="max-h-44 overflow-y-auto overflow-x-auto">
              <table className="w-full text-[11px] text-left">
                <thead className="text-slate-400 border-b border-slate-800 sticky top-0 bg-slate-950">
                  <tr>
                    <th className="py-1 pr-2">Basin / Reach</th>
                    <th className="py-1 pr-2">Spatial ROC-AUC</th>
                    <th className="py-1 pr-2">Hit Rate (Recall)</th>
                    <th className="py-1 pr-2">False Alarm (FAR)</th>
                    <th className="py-1 pr-2">F1 Score</th>
                    <th className="py-1 pr-2">HAND vs SAR CSI</th>
                    <th className="py-1">Ground-Truth HAND Offset</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/70">
                  {filteredReaches.map((r) => (
                    <tr key={r.basin_key}>
                      <td className="py-1 pr-2 text-white font-medium">{r.name}</td>
                      <td className="py-1 pr-2 font-mono text-emerald-300 font-semibold">{r.roc_auc_pct != null ? `${r.roc_auc_pct}%` : "—"}</td>
                      <td className="py-1 pr-2 font-mono text-sky-300">{r.hit_rate_pct != null ? `${r.hit_rate_pct}%` : "—"}</td>
                      <td className="py-1 pr-2 font-mono text-amber-300">{r.false_alarm_ratio_pct != null ? `${r.false_alarm_ratio_pct}%` : "—"}</td>
                      <td className="py-1 pr-2 font-mono text-slate-200">{r.f1_pct != null ? `${r.f1_pct}%` : "—"}</td>
                      <td className="py-1 pr-2 font-mono text-cyan-300">{r.hand_vs_sar_csi_pct != null ? `${r.hand_vs_sar_csi_pct}%` : "—"}</td>
                      <td className="py-1 font-mono">
                        {r.calibration_status === "calibrated" ? (
                          <span className="text-emerald-300 font-semibold">
                            {Number(r.hand_offset_m) > 0 ? "+" : ""}
                            {Number(r.hand_offset_m).toFixed(2)}m ({r.field_reports_count} rpts)
                          </span>
                        ) : (
                          <span className="text-slate-500">
                            0.00m ({r.field_reports_count ?? 0}/3)
                          </span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          {/* Spatial False-Positive Reduction & Event-by-Event Ground-Truth Calibration */}
          {gtCal && (
            <div className="space-y-3">
              {/* Tier 1-3 Active False-Alarm Guards Strip */}
              {gtCal.false_alarm_guards_live && (
                <div className="rounded-xl border border-sky-500/25 bg-slate-950/80 p-3 space-y-2">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-xs font-semibold text-white">Active Multi-Tier Flood False-Alarm Reduction Guards (Tier 1–3)</span>
                    <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-sky-500/15 text-sky-200 border border-sky-500/30">
                      Live Telemetry QC + Physical Masks + Per-Gauge Rating Curves
                    </span>
                  </div>
                  <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-2 text-[10px] font-mono">
                    <div className="rounded-lg bg-slate-900/80 border border-slate-800 px-2.5 py-1.5">
                      <div className="text-slate-400">River Spikes Blocked</div>
                      <div className="text-emerald-300 font-bold text-xs mt-0.5">
                        {gtCal.false_alarm_guards_live.river_sensor_spikes_quarantined ?? 0} quarantined
                      </div>
                    </div>
                    <div className="rounded-lg bg-slate-900/80 border border-slate-800 px-2.5 py-1.5">
                      <div className="text-slate-400">Rain Buddy-Check QC</div>
                      <div className="text-cyan-300 font-bold text-xs mt-0.5">
                        {gtCal.false_alarm_guards_live.rain_buddy_outliers_dampened ?? 0} outliers dampened
                      </div>
                    </div>
                    <div className="rounded-lg bg-slate-900/80 border border-slate-800 px-2.5 py-1.5">
                      <div className="text-slate-400">2-of-5 Corroboration</div>
                      <div className="text-sky-300 font-bold text-xs mt-0.5">
                        {gtCal.false_alarm_guards_live.corroborated_river_alerts ?? 0} confirmed •{" "}
                        {gtCal.false_alarm_guards_live.single_source_river_watches ?? 0} verifying
                      </div>
                    </div>
                    <div className="rounded-lg bg-slate-900/80 border border-slate-800 px-2.5 py-1.5">
                      <div className="text-slate-400">DMC Rating Curves</div>
                      <div className="text-amber-200 font-bold text-xs mt-0.5">
                        {gtCal.false_alarm_guards_live.per_gauge_rating_curves_count ?? 13} key basins
                      </div>
                    </div>
                    <div className="rounded-lg bg-slate-900/80 border border-slate-800 px-2.5 py-1.5">
                      <div className="text-slate-400">Spatial Masks Active</div>
                      <div className="text-white font-bold text-xs mt-0.5">
                        {gtCal.false_alarm_guards_live.engineered_polders_masked ?? 4} Bunds • E01–E04 Decks
                      </div>
                    </div>
                  </div>
                </div>
              )}

              <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
              {/* Engineered Flood-Bund Protected Polders */}
              <div className="rounded-xl border border-emerald-500/25 bg-slate-950/75 p-3 space-y-2">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-xs font-semibold text-white">Engineered Flood-Bund Masking ({gtPolders.length} Polders)</span>
                  <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-emerald-500/15 text-emerald-300 border border-emerald-500/30">
                    Minor Masked • Major Overtop
                  </span>
                </div>
                <div className="space-y-1.5 text-[10px]">
                  {gtPolders.map((p: any) => (
                    <div key={p.polder_id} className="rounded-lg bg-slate-900/80 border border-slate-800 px-2.5 py-1.5">
                      <div className="font-semibold text-emerald-200 flex items-center justify-between gap-2">
                        <span>{p.name}</span>
                        <span className="font-mono text-slate-400">Crest ~{p.bund_crest_m}m</span>
                      </div>
                      <div className="text-slate-400 mt-0.5">{p.protected_areas_summary}</div>
                    </div>
                  ))}
                </div>
              </div>

              {/* Event-by-Event Ground-Truth Calibration Log */}
              <div className="rounded-xl border border-cyan-500/25 bg-slate-950/75 p-3 space-y-2">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-xs font-semibold text-white">Event-by-Event Citizen Ground-Truth Calibration</span>
                  <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-cyan-500/15 text-cyan-200 border border-cyan-500/30">
                    {gtCal.calibrated_reaches_count ?? 0} Auto-Tuned Reaches
                  </span>
                </div>
                {gtEvents.length === 0 ? (
                  <div className="rounded-lg bg-slate-900/70 border border-slate-800 p-3 text-[11px] text-slate-400 space-y-1">
                    <div>No verified field calibration events logged in the past {gtCal.window_days ?? 180} days yet.</div>
                    <div className="text-[10px] text-slate-500">
                      Every verified <b>Is It Flooding Here?</b> report (flood depth or dry false-alarm check) is grouped by 72h event window to track Hit Rate / FAR / CSI and auto-tune per-basin HAND offsets (&plusmn;0.8m) once &ge;3 verified signals accumulate.
                    </div>
                  </div>
                ) : (
                  <div className="space-y-1.5 max-h-48 overflow-y-auto pr-1 text-[10px]">
                    {gtEvents.map((ev: any) => (
                      <div key={ev.event_index} className="rounded-lg bg-slate-900/80 border border-slate-800 px-2.5 py-1.5 space-y-1">
                        <div className="flex items-center justify-between gap-2 font-mono">
                          <span className="font-bold text-white">{ev.date_window}</span>
                          <span className="text-cyan-300">{ev.verified_reports} verified rpts</span>
                        </div>
                        <div className="flex flex-wrap gap-2 font-mono text-[10px]">
                          <span className="text-emerald-300">Hits: {ev.confirmed_hits}</span>
                          <span className="text-amber-300">Dry FA: {ev.false_alarm_dry}</span>
                          <span className="text-rose-300">Missed: {ev.under_predicted}</span>
                          {ev.hit_rate_pct != null && <span className="text-sky-300">POD {ev.hit_rate_pct}%</span>}
                          {ev.far_pct != null && <span className="text-amber-200">FAR {ev.far_pct}%</span>}
                          {ev.csi_pct != null && <span className="text-cyan-200">CSI {ev.csi_pct}%</span>}
                        </div>
                        {ev.districts?.length > 0 && (
                          <div className="text-slate-400">Districts: {ev.districts.join(", ")}</div>
                        )}
                      </div>
                    ))}
                  </div>
                )}
              </div>
              </div>
            </div>
          )}

          {(scorecard?.honest_scientific_caveats || []).length > 0 && (
            <div className="rounded-lg bg-slate-950/80 border border-slate-800 px-3 py-2 text-[10px] text-slate-400 space-y-1">
              <div className="font-semibold text-slate-200">Scientific Transparency &amp; Model Scope:</div>
              {(scorecard.honest_scientific_caveats || []).map((c: string, idx: number) => (
                <div key={idx}>• {c}</div>
              ))}
            </div>
          )}
        </div>
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
          {/* Left: Interactive "Is It Flooding Here?" Submission Form */}
          <form onSubmit={handleSubmitReport} className="rounded-xl border border-cyan-500/30 bg-slate-950/80 p-4 space-y-3">
            <div className="flex items-center justify-between gap-2">
              <h3 className="text-xs font-bold text-white flex items-center gap-1.5">
                <Droplets className="w-4 h-4 text-cyan-400" />
                Submit Ground Truth (&ldquo;Is It Flooding Here?&rdquo;)
              </h3>
              <button
                type="button"
                onClick={handleUseGps}
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-cyan-500/20 hover:bg-cyan-500/30 text-cyan-200 border border-cyan-500/40 text-[11px] font-semibold transition"
              >
                <Compass className="w-3.5 h-3.5" /> Use My GPS
              </button>
            </div>

            {gpsStatus && <div className="text-[11px] font-mono text-cyan-300">{gpsStatus}</div>}

            {/* GN Division Search Picker */}
            <div className="space-y-1">
              <label className="text-[10px] uppercase tracking-wider text-slate-400 font-semibold">
                Or Search Your GN Division (14,043 Sri Lanka GNs)
              </label>
              <div className="relative">
                <Search className="w-3.5 h-3.5 text-slate-400 absolute left-2.5 top-2.5" />
                <input
                  value={gnQuery}
                  onChange={(e) => handleGnSearch(e.target.value)}
                  placeholder="Type GN division or town (e.g. Wellampitiya, Horana, Peradeniya)..."
                  className="w-full rounded-lg bg-slate-900 border border-slate-700 pl-8 pr-3 py-1.5 text-xs text-white focus:outline-none focus:border-cyan-400"
                />
              </div>
              {gnMatches.length > 0 && (
                <div className="rounded-lg border border-slate-700 bg-slate-900 max-h-36 overflow-y-auto divide-y divide-slate-800">
                  {gnMatches.map((g: any) => (
                    <button
                      key={g.gn_code}
                      type="button"
                      onClick={() => {
                        setSelectedGn(g);
                        setGpsCoord(null);
                        setGpsStatus("");
                        setGnQuery(`${g.name} (${g.ds_division} DS • ${g.district})`);
                        setGnMatches([]);
                      }}
                      className="w-full text-left px-2.5 py-1.5 text-xs hover:bg-slate-800 text-slate-200 flex justify-between"
                    >
                      <span className="font-semibold text-white">{g.name}</span>
                      <span className="text-[10px] text-slate-400">
                        {g.ds_division} • {g.district}
                      </span>
                    </button>
                  ))}
                </div>
              )}
              {selectedGn && (
                <div className="text-[11px] font-mono text-emerald-300">
                  Selected: {selectedGn.name} ({selectedGn.ds_division} DS • {selectedGn.district})
                </div>
              )}
            </div>

            {/* Water Depth Selector */}
            <div className="space-y-1.5">
              <label className="text-[10px] uppercase tracking-wider text-slate-400 font-semibold">
                Observed Water Depth on Ground
              </label>
              <div className="grid grid-cols-2 sm:grid-cols-3 gap-1.5">
                {DEPTH_OPTIONS.map((opt) => (
                  <button
                    key={opt.key}
                    type="button"
                    onClick={() => setDepthClass(opt.key)}
                    className={`text-left rounded-lg border p-2 transition ${
                      depthClass === opt.key
                        ? `${opt.color} ring-1 ring-white/40`
                        : "border-slate-800 bg-slate-900/70 text-slate-300 hover:border-slate-600"
                    }`}
                  >
                    <div className="text-[11px] font-bold">{opt.short}</div>
                    <div className="text-[9px] opacity-80">{opt.desc}</div>
                  </button>
                ))}
              </div>
            </div>

            {/* Hazard Type + Optional Name + Photo */}
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
              <select
                value={hazardType}
                onChange={(e) => setHazardType(e.target.value)}
                className="rounded-lg bg-slate-900 border border-slate-700 px-2.5 py-1.5 text-xs text-white focus:outline-none focus:border-cyan-400"
              >
                <option value="river_flood">River Overbank Flood</option>
                <option value="urban_flash_flood">Urban Street / Drain Flash Flood</option>
                <option value="reservoir_spill">Reservoir Spillway Downstream</option>
                <option value="landslide_runoff">Hillside Slope Runoff / Mudflow</option>
              </select>
              <input
                value={reporterName}
                onChange={(e) => setReporterName(e.target.value)}
                maxLength={60}
                placeholder="Your name (optional)"
                className="rounded-lg bg-slate-900 border border-slate-700 px-2.5 py-1.5 text-xs text-white focus:outline-none focus:border-cyan-400"
              />
            </div>

            <textarea
              value={note}
              onChange={(e) => setNote(e.target.value)}
              maxLength={300}
              rows={2}
              placeholder="Road/landmark condition (e.g. Main road near bridge passable / knee-deep water on lane)..."
              className="w-full rounded-lg bg-slate-900 border border-slate-700 px-2.5 py-1.5 text-xs text-white focus:outline-none focus:border-cyan-400"
            />

            <div className="flex flex-wrap items-center justify-between gap-2">
              <label className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg bg-slate-900 hover:bg-slate-800 border border-slate-700 text-xs text-slate-200 cursor-pointer">
                <Camera className="w-3.5 h-3.5 text-cyan-300" />
                <span>{photoDataUrl ? "Photo attached (compressed)" : "Attach Ground Photo (optional)"}</span>
                <input type="file" accept="image/*" capture="environment" onChange={handlePhotoChange} className="hidden" />
              </label>

              <button
                type="submit"
                disabled={submitting}
                className="px-4 py-1.5 rounded-lg bg-emerald-500 hover:bg-emerald-400 disabled:opacity-50 text-slate-950 font-bold text-xs transition"
              >
                {submitting ? "Submitting..." : "Submit Ground Report"}
              </button>
            </div>
            {photoError && <div className="text-[11px] text-rose-300">{photoError}</div>}
            {submitFeedback && (
              <div
                className={`rounded-lg px-3 py-2 text-xs border ${
                  submitFeedback.ok
                    ? "bg-emerald-950/60 border-emerald-500/40 text-emerald-200"
                    : "bg-rose-950/60 border-rose-500/40 text-rose-200"
                }`}
              >
                {submitFeedback.msg}
              </div>
            )}
          </form>

          {/* Right: Live Citizen Verification Feed & Model Calibration Stats */}
          <div className="rounded-xl border border-slate-800 bg-slate-950/75 p-4 flex flex-col gap-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-xs font-bold text-white flex items-center gap-1.5">
                <CheckCircle2 className="w-4 h-4 text-emerald-400" />
                Recent Sri Lanka Ground Verifications (7d)
              </h3>
              <div className="flex flex-wrap gap-1.5 text-[10px] font-mono">
                <span className="px-2 py-0.5 rounded bg-emerald-500/15 text-emerald-300">
                  Hits: {liveCal.confirmed_hits ?? 0}
                </span>
                <span className="px-2 py-0.5 rounded bg-sky-500/15 text-sky-300">
                  Dry OK: {liveCal.true_negatives_dry ?? 0}
                </span>
                <span className="px-2 py-0.5 rounded bg-amber-500/15 text-amber-300">
                  False Flags: {liveCal.false_alarm_flags_dry ?? 0}
                </span>
              </div>
            </div>

            <div className="space-y-2 max-h-[340px] overflow-y-auto pr-1">
              {reports.length === 0 ? (
                <div className="rounded-lg border border-slate-800 bg-slate-900/60 p-4 text-xs text-slate-400 text-center space-y-1">
                  <AlertTriangle className="w-4 h-4 text-cyan-400 mx-auto" />
                  <div>No citizen field reports in the last 7 days yet.</div>
                  <div className="text-[11px] text-slate-500">
                    Even submitting a <b>Dry / No Flood</b> report helps calibrate false alarms at your GN division!
                  </div>
                </div>
              ) : (
                reports.map((r) => {
                  const ag = AGREEMENT_BADGE[r.model_agreement] || {
                    label: r.model_agreement,
                    cls: "bg-slate-800 text-slate-300 border-slate-700",
                  };
                  return (
                    <div key={r.id} className="rounded-lg border border-slate-800 bg-slate-900/80 p-2.5 space-y-1.5">
                      <div className="flex items-start justify-between gap-2">
                        <div>
                          <div className="text-xs font-bold text-white">
                            {r.gn_division}{" "}
                            <span className="font-normal text-slate-400">
                              ({r.ds_division} DS • {r.district})
                            </span>
                          </div>
                          <div className="text-[10px] font-mono text-cyan-300">
                            {r.depth_label}
                            {r.hand_30m_m != null ? ` • 30m HAND ${r.hand_30m_m}m` : ""}
                            {r.matched_gauge ? ` • Gauge: ${r.matched_gauge} (${r.model_predicted_stage})` : ""}
                          </div>
                        </div>
                        <span className={`text-[9px] font-mono px-1.5 py-0.5 rounded border shrink-0 ${ag.cls}`}>
                          {ag.label}
                        </span>
                      </div>

                      {r.note && <p className="text-[11px] text-slate-300">{r.note}</p>}

                      {r.photo_data_url && (
                        <button
                          type="button"
                          onClick={() => setExpandedPhoto(r.photo_data_url)}
                          className="block rounded-md overflow-hidden border border-slate-700 hover:border-cyan-400 transition"
                        >
                          {/* eslint-disable-next-line @next/next/no-img-element */}
                          <img src={r.photo_data_url} alt="Ground flood photo" className="h-24 w-auto object-cover" />
                        </button>
                      )}

                      <div className="flex flex-wrap items-center justify-between gap-2 pt-1 border-t border-slate-800/80 text-[10px] font-mono text-slate-400">
                        <span>
                          {r.reporter_name} • {formatSriLankaDateTime(r.created_at)}
                        </span>
                        <div className="flex items-center gap-1.5">
                          <button
                            type="button"
                            onClick={() => handleVote(r.id, "confirm")}
                            className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-emerald-500/15 hover:bg-emerald-500/25 text-emerald-300 border border-emerald-500/30"
                          >
                            <ThumbsUp className="w-3 h-3" /> Confirm ({r.confirm_count})
                          </button>
                          <button
                            type="button"
                            onClick={() => handleVote(r.id, "dispute")}
                            className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-slate-800 hover:bg-slate-700 text-slate-300 border border-slate-700"
                          >
                            <ThumbsDown className="w-3 h-3" /> ({r.dispute_count})
                          </button>
                        </div>
                      </div>
                    </div>
                  );
                })
              )}
            </div>
          </div>
        </div>
      )}

      {expandedPhoto && (
        <div
          className="fixed inset-0 z-50 bg-slate-950/90 flex items-center justify-center p-4"
          onClick={() => setExpandedPhoto(null)}
        >
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img
            src={expandedPhoto}
            alt="Verified ground flood photo"
            className="max-w-full max-h-[85vh] rounded-xl border border-slate-700 shadow-2xl"
          />
        </div>
      )}
    </section>
  );
}
