"use client";

import React, { useEffect, useState } from "react";
import { API_BASE, apiGet, apiPost } from "@/lib/api";

export default function ApiServicesPanel() {
  const [usage, setUsage] = useState<any>(null);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [org, setOrg] = useState("");
  const [token, setToken] = useState<string | null>(null);
  const [keyName, setKeyName] = useState("Production Integration");
  const [createdKey, setCreatedKey] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    apiGet("/api/v1/auth/usage").then(setUsage).catch(() => {});
  }, []);

  async function handleRegister(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    try {
      const res = await apiPost("/api/v1/auth/register", {
        email,
        password,
        organization: org,
        full_name: org || email.split("@")[0],
      });
      setToken(res.access_token);
    } catch (err: any) {
      setError(err.message);
    }
  }

  async function handleCreateKey() {
    if (!token) return;
    setError(null);
    try {
      const res = await apiPost(
        "/api/v1/auth/api-keys",
        { name: keyName, scopes: "read:all" },
        { Authorization: `Bearer ${token}` }
      );
      setCreatedKey(res.api_key);
    } catch (err: any) {
      setError(err.message);
    }
  }

  const endpoints = [
    ["GET", "/api/v1/weather/current", "Live nationwide or district weather"],
    ["GET", "/api/v1/weather/forecast", "7-day district weather forecast (GFS/IFS)"],
    ["GET", "/api/v1/rainfall/accumulation", "1h, 3h, 6h, 12h, 24h, 48h, 72h, 7d, 14d, 30d rainfall"],
    ["GET", "/api/v1/soil-moisture/latest", "SMAP-aligned surface & root-zone soil moisture"],
    ["GET", "/api/v1/satellite/sentinel1", "Sentinel-1 GRD VV/VH backscatter catalog"],
    ["GET", "/api/v1/satellite/sentinel2", "Sentinel-2 L2A NDVI & Bare Soil Index"],
    ["GET", "/api/v1/terrain", "ALOS AW3D30 / SRTM DSM elevation, slope, aspect"],
    ["GET", "/api/v1/landslide/susceptibility", "Static landslide susceptibility + spatial CV metrics"],
    ["GET", "/api/v1/landslide/monitoring", "Dynamic rainfall-moisture landslide risk indicator"],
    ["POST", "/api/v1/landslide/predict", "On-demand RF + XGBoost point risk scoring"],
    ["GET", "/api/v1/flood/susceptibility", "Terrain-based flood susceptibility & river basins"],
    ["GET", "/api/v1/analytics/gn-division", "Resolution-annotated GN-division analytics"],
  ];

  return (
    <div className="space-y-6">
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-5 space-y-4">
          <div className="flex items-center justify-between">
            <h3 className="text-base font-semibold text-white">Commercial API Key Provisioning</h3>
            <a
              href={`${API_BASE}/docs`}
              target="_blank"
              rel="noreferrer"
              className="text-xs text-sky-400 hover:underline"
            >
              Open Swagger Docs ↗
            </a>
          </div>
          <p className="text-xs text-slate-400">
            API keys are stored strictly as SHA-256 hashes in SQLite with per-key sliding-window rate limits (300 req/min) and usage logging.
          </p>

          {!token ? (
            <form onSubmit={handleRegister} className="space-y-3 text-xs">
              <input
                type="email"
                required
                placeholder="Work email (e.g. analyst@company.lk)"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                className="w-full rounded-lg bg-slate-950 border border-slate-700 px-3 py-2 text-white"
              />
              <input
                type="password"
                required
                minLength={8}
                placeholder="Password (min 8 chars)"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                className="w-full rounded-lg bg-slate-950 border border-slate-700 px-3 py-2 text-white"
              />
              <input
                type="text"
                placeholder="Organization"
                value={org}
                onChange={(e) => setOrg(e.target.value)}
                className="w-full rounded-lg bg-slate-950 border border-slate-700 px-3 py-2 text-white"
              />
              <button className="px-4 py-2 rounded-lg bg-sky-600 hover:bg-sky-500 text-white font-medium">
                Register Developer Account
              </button>
            </form>
          ) : (
            <div className="space-y-3 text-xs">
              <div className="text-emerald-400">Authenticated. Generate a hashed API key:</div>
              <div className="flex gap-2">
                <input
                  value={keyName}
                  onChange={(e) => setKeyName(e.target.value)}
                  className="flex-1 rounded-lg bg-slate-950 border border-slate-700 px-3 py-2 text-white"
                />
                <button
                  onClick={handleCreateKey}
                  className="px-4 py-2 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white font-medium"
                >
                  Generate Key
                </button>
              </div>
              {createdKey && (
                <div className="rounded-lg bg-slate-950 border border-emerald-700/70 p-3 font-mono text-[11px] break-all text-emerald-300">
                  X-API-Key: {createdKey}
                </div>
              )}
            </div>
          )}
          {error && <div className="text-xs text-rose-400">{error}</div>}
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-5 space-y-3">
          <h3 className="text-base font-semibold text-white">Live API Telemetry (SQLite Usage Logs)</h3>
          <div className="grid grid-cols-2 gap-3">
            <div className="rounded-lg bg-slate-950 border border-slate-800 p-3">
              <div className="text-xs text-slate-400">Total Logged Requests</div>
              <div className="text-2xl font-bold text-sky-400 mt-1">{usage?.total_requests ?? "—"}</div>
            </div>
            <div className="rounded-lg bg-slate-950 border border-slate-800 p-3">
              <div className="text-xs text-slate-400">Avg Response Latency</div>
              <div className="text-2xl font-bold text-emerald-400 mt-1">
                {usage?.avg_latency_ms != null ? `${usage.avg_latency_ms} ms` : "—"}
              </div>
            </div>
          </div>
          <div className="text-xs text-slate-400 pt-1">
            Sample curl request:
            <pre className="mt-1.5 rounded-lg bg-slate-950 border border-slate-800 p-2.5 overflow-x-auto text-sky-300">
              {`curl -H "X-API-Key: lw_live_..." "${API_BASE}/api/v1/rainfall/accumulation?district=Ratnapura"`}
            </pre>
          </div>
        </div>
      </div>

      <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
        <h3 className="text-base font-semibold text-white mb-3">Versioned API v1 Endpoint Catalog</h3>
        <div className="overflow-x-auto">
          <table className="w-full text-xs text-left">
            <thead className="text-slate-400 border-b border-slate-800">
              <tr>
                <th className="py-2 pr-4">Method</th>
                <th className="py-2 pr-4">Endpoint</th>
                <th className="py-2">Description</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/70">
              {endpoints.map(([method, path, desc]) => (
                <tr key={path}>
                  <td className="py-2 pr-4 font-mono">
                    <span className={method === "POST" ? "text-amber-400" : "text-emerald-400"}>{method}</span>
                  </td>
                  <td className="py-2 pr-4 font-mono text-sky-300">{path}</td>
                  <td className="py-2 text-slate-300">{desc}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
