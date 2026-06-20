"use client";

import { useCallback, useEffect, useState } from "react";
import { api } from "@/lib/api";
import type { MarketFilters, MarketRow, Venue } from "@/lib/types";
import { Filters } from "@/components/filters";
import { MarketTable } from "@/components/market-table";

export default function ScreenerPage() {
  const [rows, setRows] = useState<MarketRow[]>([]);
  const [venues, setVenues] = useState<Venue[]>([]);
  const [filters, setFilters] = useState<MarketFilters>({ sort_by: "quality" });
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async (f: MarketFilters) => {
    setLoading(true);
    setError(null);
    try {
      const data = await api.markets(f);
      setRows(data);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to load markets");
      setRows([]);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    api.venues().then(setVenues).catch(() => setVenues([]));
  }, []);

  useEffect(() => {
    load(filters);
  }, [filters, load]);

  const refresh = useCallback(async () => {
    setRefreshing(true);
    setError(null);
    try {
      await api.collectOnce();
      await load(filters);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Collection failed");
    } finally {
      setRefreshing(false);
    }
  }, [filters, load]);

  const best = rows.filter(
    (r) => (r.quality_score ?? 0) >= 60 && (r.interest_score ?? 0) >= 60,
  ).length;

  return (
    <div>
      <div className="mb-4">
        <h1 className="text-xl font-semibold text-white">Perpetual market screener</h1>
        <p className="mt-1 max-w-3xl text-sm text-muted">
          Markets ranked by <span className="text-emerald-300">Quality</span> (how clean
          and tradable conditions are) and{" "}
          <span className="text-violet-300">Interest</span> (whether something is happening
          right now — OI expansion, volume spikes, funding distortion, basis divergence).
        </p>
      </div>

      <Filters
        filters={filters}
        venues={venues}
        onChange={setFilters}
        onRefresh={refresh}
        refreshing={refreshing}
      />

      <div className="mb-3 flex items-center gap-4 text-xs text-muted">
        <span>{loading ? "Loading…" : `${rows.length} markets`}</span>
        <span>
          <span className="text-emerald-300">{best}</span> high-quality + high-interest
        </span>
      </div>

      {error ? (
        <div className="mb-4 rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-sm text-rose-200">
          {error}. Is the backend running on{" "}
          <code className="text-rose-100">localhost:8000</code>? Try “Refresh data”.
        </div>
      ) : null}

      {loading && !rows.length ? (
        <div className="rounded-lg border border-edge bg-card p-10 text-center text-muted">
          Loading markets…
        </div>
      ) : (
        <MarketTable rows={rows} />
      )}
    </div>
  );
}
