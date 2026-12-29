"use client";

import React, { useState } from "react";
import { apiPost } from "@/lib/api";

export default function LandslidePredictor() {
  const [slope, setSlope] = useState(28);
  const [elev, setElev] = useState(620);
  const [rain48, setRain48] = useState(320);
  const [rain7d, setRain7d] = useState(540);
  const [smap, setSmap] = useState(0.43);
  const [ndvi, setNdvi] = useState(0.75);
  const [result, setResult] = useState<any>(null);
  const [loading, setLoading] = useState(false);

  async function runPrediction(e: React.FormEvent) {
    e.preventDefault();
    setLoading(true);
    try {
      const res = await apiPost("/api/v1/landslide/predict", {
        Raw_Slope_Value: slope,
        Raw_SRTM_Elevation: elev,
        Raw_IMERG_48hr: rain48,
        Raw_IMERG_7day: rain7d,
        Raw_SMAP_Moisture: smap,
        Raw_NDVI: ndvi,
      });
      setResult(res);
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-5 space-y-4">
      <div>
        <h3 className="text-base font-semibold text-white">Interactive ML Risk Estimator (Random Forest + XGBoost)</h3>
        <p className="text-xs text-slate-400 mt-0.5">
          Evaluate separate static susceptibility and dynamic rainfall-moisture risk indicators trained on QC-validated Cyclone Ditwah data.
        </p>
      </div>
      <form onSubmit={runPrediction} className="grid grid-cols-2 md:grid-cols-3 gap-3 text-xs">
        <label className="space-y-1">
          <span className="text-slate-400">Slope (°)</span>
          <input type="number" step="0.5" value={slope} onChange={(e) => setSlope(Number(e.target.value))} className="w-full rounded-lg bg-slate-950 border border-slate-700 px-2.5 py-1.5 text-white" />
        </label>
        <label className="space-y-1">
          <span className="text-slate-400">Elevation DSM (m)</span>
          <input type="number" value={elev} onChange={(e) => setElev(Number(e.target.value))} className="w-full rounded-lg bg-slate-950 border border-slate-700 px-2.5 py-1.5 text-white" />
        </label>
        <label className="space-y-1">
          <span className="text-slate-400">48h Rainfall (mm)</span>
          <input type="number" value={rain48} onChange={(e) => setRain48(Number(e.target.value))} className="w-full rounded-lg bg-slate-950 border border-slate-700 px-2.5 py-1.5 text-white" />
        </label>
        <label className="space-y-1">
          <span className="text-slate-400">7-Day Rainfall (mm)</span>
          <input type="number" value={rain7d} onChange={(e) => setRain7d(Number(e.target.value))} className="w-full rounded-lg bg-slate-950 border border-slate-700 px-2.5 py-1.5 text-white" />
        </label>
        <label className="space-y-1">
          <span className="text-slate-400">SMAP Moisture (m³/m³)</span>
          <input type="number" step="0.01" min="0" max="0.65" value={smap} onChange={(e) => setSmap(Number(e.target.value))} className="w-full rounded-lg bg-slate-950 border border-slate-700 px-2.5 py-1.5 text-white" />
        </label>
        <label className="space-y-1">
          <span className="text-slate-400">NDVI</span>
          <input type="number" step="0.02" min="-1" max="1" value={ndvi} onChange={(e) => setNdvi(Number(e.target.value))} className="w-full rounded-lg bg-slate-950 border border-slate-700 px-2.5 py-1.5 text-white" />
        </label>
        <div className="col-span-2 md:col-span-3">
          <button type="submit" disabled={loading} className="px-4 py-2 rounded-lg bg-sky-600 hover:bg-sky-500 text-white font-medium transition">
            {loading ? "Scoring Models..." : "Compute Static & Dynamic Risk Estimate"}
          </button>
        </div>
      </form>

      {result && (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3 pt-2 border-t border-slate-800 text-xs">
          <div className="rounded-lg bg-slate-950 border border-slate-800 p-3">
            <div className="text-slate-400">Static Landslide Susceptibility (Ensemble)</div>
            <div className="text-xl font-bold text-amber-400 mt-1">
              {(result.static_susceptibility.score * 100).toFixed(1)}% ({result.static_susceptibility.level})
            </div>
          </div>
          <div className="rounded-lg bg-slate-950 border border-slate-800 p-3">
            <div className="text-slate-400">Dynamic Landslide Risk (Ensemble)</div>
            <div className="text-xl font-bold text-rose-400 mt-1">
              {(result.dynamic_risk_indicator.score * 100).toFixed(1)}% ({result.dynamic_risk_indicator.level})
            </div>
          </div>
          <div className="md:col-span-2 rounded-lg bg-amber-950/40 border border-amber-800/60 p-2.5 text-amber-200">
            <strong>Scientific Notice:</strong> {result.disclaimer}
          </div>
        </div>
      )}
    </div>
  );
}
