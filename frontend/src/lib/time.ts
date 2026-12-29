/**
 * Consistent Sri Lanka Standard Time (SLST / Asia/Colombo, UTC+05:30) formatting helpers.
 */

const SL_DATETIME_FMT = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Asia/Colombo",
  year: "numeric",
  month: "short",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  hour12: true,
});

const SL_TIME_FMT = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Asia/Colombo",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: true,
});

/** Format any ISO timestamp, UTC string, or Open-Meteo Asia/Colombo timestamp into Sri Lanka Time (SLST). */
export function formatSriLankaDateTime(val?: string | null): string {
  if (!val) return "—";
  const s = String(val).trim();
  if (!s) return "—";

  // Preserve pure date strings (e.g., "2026/12/24", "2026-12-27", "24-Dec") without adding a fake midnight time
  if (/^\d{4}[-/]\d{2}[-/]\d{2}$/.test(s) || /^\d{1,2}-[A-Za-z]{3}$/.test(s)) {
    return `${s} (SLST)`;
  }

  // If timestamp has date+time with NO timezone offset (e.g. Open-Meteo timezone=Asia/Colombo "2026-12-28T19:00"),
  // append "+05:30" so JS parses it as Sri Lanka Time regardless of client browser timezone.
  let normalized = s.replace(" ", "T");
  if (/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?$/.test(normalized)) {
    normalized = `${normalized}+05:30`;
  }

  const dt = new Date(normalized);
  if (Number.isNaN(dt.getTime())) return s;
  return `${SL_DATETIME_FMT.format(dt)} SLST`;
}

/** Format current clock time in Sri Lanka Standard Time (SLST). */
export function formatSriLankaClockNow(): string {
  return `${SL_TIME_FMT.format(new Date())} SLST`;
}

/** Convert NASA FIRMS UTC acq_date ("YYYY-MM-DD") + acq_time_utc ("HHMM") into Sri Lanka Time (SLST). */
export function formatFirmsUtcToSLST(acqDate?: string | null, acqTimeUtc?: string | null): string {
  if (!acqDate) return "None in last 24h";
  const t = String(acqTimeUtc ?? "0000").padStart(4, "0");
  const hh = t.slice(0, 2);
  const mm = t.slice(2, 4);
  const dt = new Date(`${acqDate}T${hh}:${mm}:00Z`);
  if (Number.isNaN(dt.getTime())) return `${acqDate} ${t}`;
  return `${SL_DATETIME_FMT.format(dt)} SLST`;
}
