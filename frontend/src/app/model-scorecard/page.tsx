import React from "react";
import Link from "next/link";
import { ArrowLeft, Award, ShieldCheck } from "lucide-react";
import FloodValidationAndReportsCard from "@/components/FloodValidationAndReportsCard";

export const metadata = {
  title: "Model Hindcast Scorecard & Live Ground Verification — Sri Lanka SOS",
  description:
    "Transparent 37-reach 30m FABDEM flood validation, 2016/2017/2025 event hindcasts, Tier 1–3 false-alarm guards, engineered flood bunds, and live ground verification for Sri Lanka SOS.",
};

export default function ModelScorecardPage() {
  return (
    <div className="min-h-screen bg-slate-950 text-slate-100 flex flex-col">
      <header className="sticky top-0 z-30 border-b border-slate-800/80 bg-slate-950/90 backdrop-blur-md">
        <div className="max-w-[1600px] mx-auto px-3 sm:px-5 py-3 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <Link
              href="/"
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-slate-900 hover:bg-slate-800 border border-slate-700 text-xs font-semibold text-sky-300 transition"
            >
              <ArrowLeft className="w-3.5 h-3.5" />
              Back to Live Dashboard
            </Link>
            <div>
              <h1 className="text-sm sm:text-base font-bold text-white flex items-center gap-2">
                <Award className="w-4 h-4 text-emerald-400" />
                Sri Lanka SOS — Model Hindcast Scorecard &amp; Ground Verification
              </h1>
              <p className="text-[11px] text-slate-400">
                37-Reach 30m Bare-Earth FABDEM HAND + Sentinel-1 ML Empirical Validation • Tier 1–3 False-Alarm Guards
              </p>
            </div>
          </div>
          <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-emerald-950/60 border border-emerald-500/30 text-[11px] text-emerald-300 font-medium">
            <ShieldCheck className="w-3.5 h-3.5" />
            5-Fold Spatial Block CV • Land-Only Validation
          </span>
        </div>
      </header>

      <main className="flex-1 max-w-[1600px] w-full mx-auto px-3 sm:px-5 py-5 space-y-5">
        <FloodValidationAndReportsCard mode="both" />
      </main>

      <footer className="border-t border-slate-800/80 bg-slate-950 px-3 sm:px-5 py-3 text-[11px] text-slate-500">
        <div className="max-w-[1600px] mx-auto flex flex-wrap items-center justify-between gap-2">
          <span>Sri Lanka SOS — Scientific Validation &amp; Ground-Truth Calibration</span>
          <Link href="/" className="text-sky-400 hover:text-sky-300 font-medium">
            ← Return to Live Multi-Hazard Command Dashboard
          </Link>
        </div>
      </footer>
    </div>
  );
}
