// Horizon over which OI/volume "change" is measured by the backend. Keep in
// sync with PURP_CHANGE_WINDOW_SECONDS (config.change_window_seconds, default 1h)
// so the UI never implies a different window than what was actually computed.
export const CHANGE_WINDOW_LABEL = "1h";

export function fmtUsd(v: number | null | undefined, compact = true): string {
  if (v == null) return "·";
  if (compact) {
    const abs = Math.abs(v);
    if (abs >= 1e9) return `$${(v / 1e9).toFixed(2)}B`;
    if (abs >= 1e6) return `$${(v / 1e6).toFixed(2)}M`;
    if (abs >= 1e3) return `$${(v / 1e3).toFixed(1)}K`;
    return `$${v.toFixed(2)}`;
  }
  return `$${v.toLocaleString()}`;
}

export function fmtPrice(v: number | null | undefined): string {
  if (v == null) return "·";
  if (v >= 1000) return v.toLocaleString(undefined, { maximumFractionDigits: 2 });
  if (v >= 1) return v.toFixed(3);
  return v.toPrecision(4);
}

export function fmtPct(v: number | null | undefined, digits = 2): string {
  if (v == null) return "·";
  const s = v.toFixed(digits);
  return `${v > 0 ? "+" : ""}${s}%`;
}

export function fmtFunding(v: number | null | undefined): string {
  if (v == null) return "·";
  return `${(v * 100).toFixed(4)}%`;
}

// Annualized funding (APR), so rates are comparable across venues whose funding
// intervals differ (1h vs 8h). `v` is a fraction, e.g. 0.1095 -> "+10.9%".
export function fmtFundingApr(v: number | null | undefined): string {
  if (v == null) return "·";
  return `${v > 0 ? "+" : ""}${(v * 100).toFixed(1)}%`;
}

export function fmtNum(v: number | null | undefined, digits = 2): string {
  if (v == null) return "·";
  return v.toFixed(digits);
}

// API timestamps are UTC but serialized naive (no trailing "Z"), which
// `new Date(...)` would parse as LOCAL time — shifting every point by the
// viewer's UTC offset and pushing recent data out of short chart windows.
// Parse explicitly as UTC unless an offset is already present.
export function parseApiTime(ts: string): number {
  const hasTz = /[zZ]$|[+-]\d\d:?\d\d$/.test(ts);
  return Date.parse(hasTz ? ts : `${ts}Z`);
}

// Compact "time since" for data-freshness display: 8s / 3m / 1.4h.
export function fmtAge(seconds: number | null | undefined): string {
  if (seconds == null) return "—";
  if (seconds < 60) return `${Math.round(seconds)}s`;
  if (seconds < 3600) return `${Math.round(seconds / 60)}m`;
  return `${(seconds / 3600).toFixed(1)}h`;
}
