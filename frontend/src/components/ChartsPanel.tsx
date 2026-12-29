"use client";

import React from "react";
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

export function RainfallBarChart({ data }: { data: { label: string; mm: number | null }[] }) {
  return (
    <div className="h-64 w-full">
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={data}>
          <CartesianGrid strokeDasharray="3 3" stroke="#1e293b" />
          <XAxis dataKey="label" stroke="#94a3b8" fontSize={11} />
          <YAxis stroke="#94a3b8" fontSize={11} unit=" mm" />
          <Tooltip
            contentStyle={{ backgroundColor: "#0f172a", borderColor: "#334155", borderRadius: 8, fontSize: 12 }}
          />
          <Bar dataKey="mm" fill="#38bdf8" radius={[4, 4, 0, 0]} name="Accumulation (mm)" />
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}

export function ForecastTrendChart({
  data,
}: {
  data: { date: string; temp_max_c: number; temp_min_c: number; rainfall_mm: number }[];
}) {
  return (
    <div className="h-64 w-full">
      <ResponsiveContainer width="100%" height="100%">
        <AreaChart data={data}>
          <CartesianGrid strokeDasharray="3 3" stroke="#1e293b" />
          <XAxis dataKey="date" stroke="#94a3b8" fontSize={11} />
          <YAxis stroke="#94a3b8" fontSize={11} />
          <Tooltip
            contentStyle={{ backgroundColor: "#0f172a", borderColor: "#334155", borderRadius: 8, fontSize: 12 }}
          />
          <Area type="monotone" dataKey="temp_max_c" stroke="#f97316" fill="#f97316" fillOpacity={0.18} name="Max Temp (°C)" />
          <Area type="monotone" dataKey="temp_min_c" stroke="#38bdf8" fill="#38bdf8" fillOpacity={0.15} name="Min Temp (°C)" />
          <Area type="monotone" dataKey="rainfall_mm" stroke="#22d3ee" fill="#22d3ee" fillOpacity={0.28} name="Rainfall (mm)" />
        </AreaChart>
      </ResponsiveContainer>
    </div>
  );
}
