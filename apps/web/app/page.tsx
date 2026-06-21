"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { api, buildQuery } from "@/lib/api";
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

  const load = useCallback(async (f: MarketFilters, silent = false) => {
    if (!silent) setLoading(true);
    setError(null);
    try {
      const data = await api.markets(f);
      setRows(data);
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

  // Only refetch when API-relevant filters change (buildQuery omits `tags`),
  // so toggling tags filters the already-loaded rows instantly.
  const query = buildQuery(filters);
  useEffect(() => {
    load(filters);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [query, load]);

  const refresh = useCallback(async () => {
    setRefreshing(true);
    setError(null);
    try {
      await api.collectStart(); // returns immediately; collection runs server-side
      // Poll status and quietly reload rows so the table fills in as the job
      // progresses, instead of blocking on the multi-minute run.
      const deadline = Date.now() + 5 * 60 * 1000;
      while (Date.now() < deadline) {
        await new Promise((r) => setTimeout(r, 4000));
        let running = true;
        try {
          const st = await api.collectStatus();
          running = st.running;
        } catch {
          /* transient — keep polling */
        }
        await load(filters, true); // silent: don't flip the loading overlay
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

  const best = displayRows.filter(
    (r) => (r.quality_score ?? 0) >= 60 && (r.interest_score ?? 0) >= 60,
  ).length;

  return (
    <div className="flex flex-col gap-4 lg:flex-row lg:items-start">
      <aside className="order-first lg:order-last lg:w-64 lg:shrink-0">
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
        <div className="mb-3 flex items-center gap-4 text-xs text-muted">
          <span className="font-medium text-ink">
            {loading
              ? "Loading…"
              : `${displayRows.length} market${displayRows.length === 1 ? "" : "s"}`}
          </span>
          <span>
            <span className="font-semibold text-emerald-600">{best}</span> high-quality +
            high-interest
          </span>
        </div>

        {error ? (
          <div className="mb-4 rounded-lg border border-rose-200 bg-rose-50 p-3 text-sm text-rose-700">
            {error}. Is the backend running on{" "}
            <code className="font-medium text-rose-800">localhost:8000</code>? Try “Refresh data”.
          </div>
        ) : null}

        {loading && !rows.length ? (
          <div className="rounded-lg border border-edge bg-card p-10 text-center text-muted">
            Loading markets…
          </div>
        ) : (
          <MarketTable rows={displayRows} />
        )}
      </div>
    </div>
  );
}
