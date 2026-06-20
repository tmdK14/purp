"use client";

import type { MarketFilters, Venue } from "@/lib/types";

const SORTS = [
  { value: "quality", label: "Quality" },
  { value: "interest", label: "Interest" },
  { value: "volume", label: "Volume" },
  { value: "oi_change", label: "OI Change" },
  { value: "funding", label: "Funding distortion" },
];

export function Filters({
  filters,
  venues,
  onChange,
  onRefresh,
  refreshing,
}: {
  filters: MarketFilters;
  venues: Venue[];
  onChange: (next: MarketFilters) => void;
  onRefresh: () => void;
  refreshing: boolean;
}) {
  const set = (patch: Partial<MarketFilters>) => onChange({ ...filters, ...patch });

  return (
    <div className="mb-4 flex flex-wrap items-end gap-3 rounded-lg border border-edge bg-card p-3">
      <label className="flex flex-col gap-1 text-xs text-muted">
        Asset search
        <input
          value={filters.asset ?? ""}
          onChange={(e) => set({ asset: e.target.value || undefined })}
          placeholder="BTC, SOL…"
          className="w-32 rounded border border-edge bg-panel px-2 py-1 text-sm text-white outline-none focus:border-violet-500"
        />
      </label>

      <label className="flex flex-col gap-1 text-xs text-muted">
        Venue
        <select
          value={filters.venue ?? ""}
          onChange={(e) => set({ venue: e.target.value || undefined })}
          className="rounded border border-edge bg-panel px-2 py-1 text-sm text-white outline-none focus:border-violet-500"
        >
          <option value="">All venues</option>
          {venues.map((v) => (
            <option key={v.slug} value={v.slug}>
              {v.name}
            </option>
          ))}
        </select>
      </label>

      <label className="flex flex-col gap-1 text-xs text-muted">
        Type
        <select
          value={filters.market_type ?? ""}
          onChange={(e) => set({ market_type: e.target.value || undefined })}
          className="rounded border border-edge bg-panel px-2 py-1 text-sm text-white outline-none focus:border-violet-500"
        >
          <option value="">CEX + DEX</option>
          <option value="CEX">CEX</option>
          <option value="DEX">DEX</option>
        </select>
      </label>

      <label className="flex flex-col gap-1 text-xs text-muted">
        Min quality: {filters.min_quality ?? 0}
        <input
          type="range"
          min={0}
          max={100}
          value={filters.min_quality ?? 0}
          onChange={(e) => set({ min_quality: Number(e.target.value) || undefined })}
          className="w-32 accent-violet-500"
        />
      </label>

      <label className="flex flex-col gap-1 text-xs text-muted">
        Min interest: {filters.min_interest ?? 0}
        <input
          type="range"
          min={0}
          max={100}
          value={filters.min_interest ?? 0}
          onChange={(e) => set({ min_interest: Number(e.target.value) || undefined })}
          className="w-32 accent-violet-500"
        />
      </label>

      <label className="flex flex-col gap-1 text-xs text-muted">
        Sort by
        <select
          value={filters.sort_by ?? "quality"}
          onChange={(e) => set({ sort_by: e.target.value })}
          className="rounded border border-edge bg-panel px-2 py-1 text-sm text-white outline-none focus:border-violet-500"
        >
          {SORTS.map((s) => (
            <option key={s.value} value={s.value}>
              {s.label}
            </option>
          ))}
        </select>
      </label>

      <label className="flex items-center gap-2 text-xs text-muted">
        <input
          type="checkbox"
          checked={filters.hide_dead ?? false}
          onChange={(e) => set({ hide_dead: e.target.checked })}
          className="accent-violet-500"
        />
        Hide dead markets
      </label>

      <button
        onClick={onRefresh}
        disabled={refreshing}
        className="ml-auto rounded-md bg-violet-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-violet-500 disabled:opacity-50"
      >
        {refreshing ? "Collecting…" : "Refresh data"}
      </button>
    </div>
  );
}
