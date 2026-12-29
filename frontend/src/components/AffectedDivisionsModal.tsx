"use client";

import React, { useMemo, useState } from "react";
import { MapPin, Search, X } from "lucide-react";

export interface AffectedDivisionRow {
  code?: string;
  name: string;
  ds_division?: string;
  district: string;
  level: string;
  metric: string;
}

interface AffectedDivisionsModalProps {
  open: boolean;
  onClose: () => void;
  title: string;
  subtitle: string;
  divisionType: "GN" | "DS";
  loading?: boolean;
  items: AffectedDivisionRow[];
  onOpenMap?: () => void;
}

export default function AffectedDivisionsModal({
  open,
  onClose,
  title,
  subtitle,
  divisionType,
  loading = false,
  items,
  onOpenMap,
}: AffectedDivisionsModalProps) {
  const [query, setQuery] = useState("");
  const [districtFilter, setDistrictFilter] = useState("ALL");

  const districts = useMemo(() => {
    const s = new Set<string>();
    for (const it of items) {
      if (it.district) s.add(it.district);
    }
    return Array.from(s).sort();
  }, [items]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return items.filter((it) => {
      if (districtFilter !== "ALL" && it.district !== districtFilter) return false;
      if (!q) return true;
      return (
        it.name.toLowerCase().includes(q) ||
        (it.ds_division || "").toLowerCase().includes(q) ||
        it.district.toLowerCase().includes(q) ||
        it.metric.toLowerCase().includes(q)
      );
    });
  }, [items, query, districtFilter]);

  if (!open) return null;

  return (
    <div
      className="fixed inset-0 z-50 flex items-end sm:items-center justify-center bg-slate-950/85 backdrop-blur-sm p-0 sm:p-4"
      onClick={onClose}
    >
      <div
        className="w-full sm:max-w-4xl max-h-[90vh] flex flex-col rounded-t-2xl sm:rounded-2xl border border-slate-700/80 bg-slate-900 shadow-2xl overflow-hidden"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Modal Header */}
        <div className="px-4 sm:px-5 py-3.5 border-b border-slate-800 bg-slate-950/90 flex items-start justify-between gap-3">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h3 className="text-sm sm:text-base font-bold text-white truncate">{title}</h3>
              <span className="text-[11px] font-mono px-2 py-0.5 rounded-full bg-rose-500/20 text-rose-200 border border-rose-500/40">
                {loading ? "Loading..." : `${filtered.length.toLocaleString()} ${divisionType} Divisions`}
              </span>
            </div>
            <p className="text-[11px] text-slate-400 mt-0.5">{subtitle}</p>
          </div>
          <div className="flex items-center gap-2 shrink-0">
            {onOpenMap && (
              <button
                type="button"
                onClick={onOpenMap}
                className="px-2.5 py-1.5 rounded-lg bg-sky-500/15 hover:bg-sky-500/25 border border-sky-500/40 text-sky-300 text-xs font-medium inline-flex items-center gap-1"
              >
                <MapPin className="w-3.5 h-3.5" /> Map
              </button>
            )}
            <button
              type="button"
              onClick={onClose}
              aria-label="Close popup"
              className="p-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>

        {/* Search & District Filter Bar */}
        <div className="px-4 sm:px-5 py-3 border-b border-slate-800/80 bg-slate-900/95 flex flex-col sm:flex-row gap-2.5">
          <div className="relative flex-1">
            <Search className="w-3.5 h-3.5 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2" />
            <input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder={`Search affected ${divisionType} divisions or district...`}
              className="w-full rounded-lg bg-slate-950 border border-slate-700 pl-8 pr-3 py-2 text-xs text-white focus:outline-none focus:border-sky-400"
            />
          </div>
          <select
            value={districtFilter}
            onChange={(e) => setDistrictFilter(e.target.value)}
            className="rounded-lg bg-slate-950 border border-slate-700 px-3 py-2 text-xs text-slate-200 focus:outline-none focus:border-sky-400"
          >
            <option value="ALL">All Districts ({districts.length})</option>
            {districts.map((d) => (
              <option key={d} value={d}>
                {d}
              </option>
            ))}
          </select>
        </div>

        {/* Scrollable List */}
        <div className="flex-1 overflow-y-auto overflow-x-auto p-3 sm:p-4">
          {loading ? (
            <div className="py-12 text-center text-xs text-slate-400">
              Loading all affected {divisionType} divisions...
            </div>
          ) : filtered.length === 0 ? (
            <div className="py-12 text-center text-xs text-slate-400">
              No affected {divisionType} divisions match your current filter.
            </div>
          ) : (
            <table className="w-full text-xs text-left min-w-[520px]">
              <thead className="text-slate-400 border-b border-slate-800 sticky top-0 bg-slate-900">
                <tr>
                  <th className="py-2 pr-3">{divisionType === "GN" ? "GN Division" : "DS Division"}</th>
                  {divisionType === "GN" && <th className="py-2 pr-3">DS Division</th>}
                  <th className="py-2 pr-3">District</th>
                  <th className="py-2 pr-3">Risk Level</th>
                  <th className="py-2">Live Details</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70">
                {filtered.map((row, idx) => (
                  <tr key={`${row.code || row.name}-${idx}`} className="hover:bg-slate-800/40">
                    <td className="py-2 pr-3 font-semibold text-white">{row.name}</td>
                    {divisionType === "GN" && <td className="py-2 pr-3 text-slate-300">{row.ds_division || "—"}</td>}
                    <td className="py-2 pr-3 text-slate-300">{row.district}</td>
                    <td className="py-2 pr-3 font-mono">
                      <span
                        className={`px-2 py-0.5 rounded-full text-[10px] font-semibold ${
                          row.level.includes("Extreme") || row.level.includes("Very High") || row.level.includes("Major")
                            ? "bg-rose-500/20 text-rose-300 border border-rose-500/40"
                            : row.level.includes("High") || row.level.includes("Watch") || row.level.includes("Alert")
                            ? "bg-amber-500/20 text-amber-300 border border-amber-500/40"
                            : "bg-sky-500/15 text-sky-300 border border-sky-500/30"
                        }`}
                      >
                        {row.level}
                      </span>
                    </td>
                    <td className="py-2 text-[11px] font-mono text-slate-300">{row.metric}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </div>
    </div>
  );
}
