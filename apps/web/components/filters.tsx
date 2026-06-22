"use client";

import type { MarketFilters, Venue } from "@/lib/types";
import { FILTERABLE_TAGS, TAG_STYLES } from "./status-tags";

const SORTS = [
  { value: "quality", label: "Quality" },
  { value: "interest", label: "Interest" },
  { value: "volume", label: "Volume" },
  { value: "oi_change", label: "OI Change" },
  { value: "funding", label: "Funding distortion" },
];

const FIELD =
  "w-full rounded border border-edge bg-panel px-2 py-1.5 text-sm text-ink outline-none focus:border-accent focus:ring-1 focus:ring-accent";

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

  const selectedTags = filters.tags ?? [];
  const toggleTag = (tag: string) => {
    const next = selectedTags.includes(tag)
      ? selectedTags.filter((t) => t !== tag)
      : [...selectedTags, tag];
    set({ tags: next.length ? next : undefined });
  };

  return (
    <div className="flex flex-col gap-3 rounded-lg border border-edge bg-card p-3">
      <div className="flex items-center justify-between">
        <span className="text-xs font-semibold uppercase tracking-wide text-muted">
          Filters
        </span>
      </div>

      <label className="flex flex-col gap-1 text-xs text-muted">
        Asset search
        <input
          value={filters.asset ?? ""}
          onChange={(e) => set({ asset: e.target.value || undefined })}
          placeholder="BTC, SOL…"
          className={`${FIELD} placeholder:text-muted/70`}
        />
      </label>

      <label className="flex flex-col gap-1 text-xs text-muted">
        Exchange
        <select
          value={filters.venue ?? ""}
          onChange={(e) => set({ venue: e.target.value || undefined })}
          className={FIELD}
        >
          <option value="">All exchanges</option>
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
          className={FIELD}
        >
          <option value="">CEX + DEX</option>
          <option value="CEX">CEX</option>
          <option value="DEX">DEX</option>
        </select>
      </label>

      <label className="flex flex-col gap-1.5 text-xs text-muted">
        <span className="flex items-center justify-between">
          Min quality <span className="tabular-nums text-ink">{filters.min_quality ?? 0}</span>
        </span>
        <input
          type="range"
          min={0}
          max={100}
          value={filters.min_quality ?? 0}
          onChange={(e) => set({ min_quality: Number(e.target.value) || undefined })}
          className="w-full accent-accent"
        />
      </label>

      <label className="flex flex-col gap-1.5 text-xs text-muted">
        <span className="flex items-center justify-between">
          Min interest <span className="tabular-nums text-ink">{filters.min_interest ?? 0}</span>
        </span>
        <input
          type="range"
          min={0}
          max={100}
          value={filters.min_interest ?? 0}
          onChange={(e) => set({ min_interest: Number(e.target.value) || undefined })}
          className="w-full accent-accent"
        />
      </label>

      <label className="flex flex-col gap-1 text-xs text-muted">
        Sort by
        <select
          value={filters.sort_by ?? "quality"}
          onChange={(e) => set({ sort_by: e.target.value })}
          className={FIELD}
        >
          {SORTS.map((s) => (
            <option key={s.value} value={s.value}>
              {s.label}
            </option>
          ))}
        </select>
      </label>

      <div className="flex flex-col gap-1.5 text-xs text-muted">
        <span className="flex items-center justify-between">
          Tags
          {selectedTags.length ? (
            <button
              type="button"
              onClick={() => set({ tags: undefined })}
              className="font-medium text-accent hover:underline"
            >
              clear
            </button>
          ) : null}
        </span>
        <div className="flex flex-wrap gap-1">
          {FILTERABLE_TAGS.map((tag) => {
            const on = selectedTags.includes(tag);
            return (
              <button
                key={tag}
                type="button"
                aria-pressed={on}
                onClick={() => toggleTag(tag)}
                className={`whitespace-nowrap rounded px-1.5 py-0.5 text-[11px] font-medium ${
                  on
                    ? TAG_STYLES[tag]
                    : "bg-transparent text-muted ring-1 ring-edge hover:text-ink hover:ring-accent/50"
                }`}
              >
                {tag}
              </button>
            );
          })}
        </div>
      </div>

      <label className="flex items-center gap-2 text-xs text-muted">
        <input
          type="checkbox"
          checked={filters.hide_dead ?? false}
          onChange={(e) => set({ hide_dead: e.target.checked })}
          className="accent-accent"
        />
        Hide dead markets
      </label>

      <button
        onClick={onRefresh}
        disabled={refreshing}
        className="mt-1 w-full rounded-md border border-edge bg-card px-3 py-2 text-sm font-medium text-ink hover:border-accent/40 hover:text-accent active:scale-[0.99] disabled:opacity-50"
      >
        {refreshing ? "Collecting…" : "Refresh data"}
      </button>
    </div>
  );
}
