"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { api, buildQuery } from "@/lib/api";
import type { MarketFilters, MarketRow, Venue } from "@/lib/types";
import { Filters } from "@/components/filters";
import { MarketTable } from "@/components/market-table";
import { Loading, Spinner } from "@/components/loading";

export default function ScreenerPage() {
  const [rows, setRows] = useState<MarketRow[]>([]);
  const [venues, setVenues] = useState<Venue[]>([]);
  const [filters, setFilters] = useState<MarketFilters>({ sort_by: "quality" });
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async (f: MarketFilters, silent = false) => {
    if (!silent) setLoading(true);
    setError(null);
    try {
      setRows(await api.markets(f));
    } catch (e) {
      if (!silent) {
        setError(e instanceof Error ? e.message : "Failed to load markets");
        setRows([]);
      }
    } finally {
      if (!silent) setLoading(false);
    }
  }, []);

  useEffect(() => {
    api.venues().then(setVenues).catch(() => setVenues([]));
  }, []);

  // Refetch only when API-relevant filters change (the tags filter is client-side).
  const query = buildQuery(filters);
  useEffect(() => {
    load(filters);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [query, load]);

  const refresh = useCallback(async () => {
    setRefreshing(true);
    setError(null);
    try {
      await api.collectStart();
      const deadline = Date.now() + 5 * 60 * 1000;
      while (Date.now() < deadline) {
        await new Promise((r) => setTimeout(r, 4000));
        let running = true;
        try {
          running = (await api.collectStatus()).running;
        } catch {
          /* transient */
        }
        await load(filters, true);
        if (!running) break;
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : "Collection failed");
    } finally {
      setRefreshing(false);
    }
  }, [filters, load]);

  const displayRows = useMemo(() => {
    const sel = filters.tags;
    if (!sel || sel.length === 0) return rows;
    return rows.filter((r) => r.status_tags?.some((t) => sel.includes(t)));
  }, [rows, filters.tags]);

  return (
    <div className="mx-auto max-w-[1600px] space-y-5 px-4 py-6">
      <header className="flex items-end justify-between">
        <div>
          <h1 className="text-xl font-semibold text-ink sm:text-2xl">Screener</h1>
          <p className="mt-1 text-sm text-muted">Every market. For power users.</p>
        </div>
        <span className="flex items-center text-xs text-muted">
          {loading ? <Spinner size={16} className="text-accent" /> : `${displayRows.length} markets`}
        </span>
      </header>

      <div className="flex flex-col gap-4 lg:flex-row lg:items-start">
        <aside className="lg:order-last lg:w-64 lg:shrink-0">
          <div className="lg:sticky lg:top-[69px]">
            <Filters
              filters={filters}
              venues={venues}
              onChange={setFilters}
              onRefresh={refresh}
              refreshing={refreshing}
            />
          </div>
        </aside>

        <div className="min-w-0 flex-1">
          {error ? (
            <div className="mb-4 rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-sm text-rose-300">
              {error}
            </div>
          ) : null}
          {loading && !rows.length ? (
            <Loading className="rounded-lg" />
          ) : (
            <MarketTable rows={displayRows} />
          )}
        </div>
      </div>
    </div>
  );
}
