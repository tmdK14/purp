"use client";

import { fmtAge } from "@/lib/format";

// Honest replacement for a hardcoded "Live" pulse: the badge reflects the
// freshest data actually on screen. Green + pulsing when current, amber and
// non-pulsing ("Delayed") once the data is stale or missing.
export function FreshnessBadge({
  ageSeconds,
  stale,
}: {
  ageSeconds: number | null;
  stale: boolean;
}) {
  const unknown = ageSeconds == null;
  const delayed = stale || unknown;
  const color = delayed ? "bg-amber-400" : "bg-emerald-400";
  const label = unknown
    ? "No data"
    : delayed
      ? `Delayed · ${fmtAge(ageSeconds)}`
      : `Live · ${fmtAge(ageSeconds)} ago`;

  return (
    <span
      className="inline-flex shrink-0 items-center gap-1.5 text-[11px] text-muted"
      title={
        delayed
          ? "Data is older than the normal refresh window — a source may be degraded."
          : "Data is current."
      }
    >
      <span className="relative flex h-1.5 w-1.5">
        {!delayed && (
          <span className={`absolute inline-flex h-full w-full animate-ping rounded-full ${color} opacity-60`} />
        )}
        <span className={`relative inline-flex h-1.5 w-1.5 rounded-full ${color}`} />
      </span>
      {label}
    </span>
  );
}

// Derive the freshest (smallest) age across rows; null if none are known.
export function freshestAge(rows: { age_seconds: number | null }[]): number | null {
  const ages = rows.map((r) => r.age_seconds).filter((a): a is number => a != null);
  return ages.length ? Math.min(...ages) : null;
}
