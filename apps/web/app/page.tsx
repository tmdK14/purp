"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { api, buildQuery } from "@/lib/api";
import type { MarketFilters, MarketRow, Opportunity, Regime, Venue } from "@/lib/types";
import { Filters } from "@/components/filters";
import { MarketTable } from "@/components/market-table";
import { OpportunityCard } from "@/components/opportunity-card";
import { RegimeStrip } from "@/components/regime-strip";
import { BucketTabs } from "@/components/bucket-tabs";

export default function HomePage() {
  // --- Hot Opportunities feed (primary, mobile-first) ---
  const [regime, setRegime] = useState<Regime | null>(null);
  const [bucket, setBucket] = useState("hot");
  const [opps, setOpps] = useState<Opportunity[]>([]);
  const [oppsLoading, setOppsLoading] = useState(true);

  // --- Full screener (secondary, desktop) ---
  const [rows, setRows] = useState<MarketRow[]>([]);
  const [venues, setVenues] = useState<Venue[]>([]);
  const [filters, setFilters] = useState<MarketFilters>({ sort_by: "quality" });
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Desktop-only: the dense screener (thousands of rows) must not mount on mobile.
  const [isDesktop, setIsDesktop] = useState(false);
  useEffect(() => {
    const mq = window.matchMedia("(min-width: 1024px)");
    const update = () => setIsDesktop(mq.matches);
    update();
    mq.addEventListener("change", update);
    return () => mq.removeEventListener("change", update);
  }, []);

  const loadFeed = useCallback(async (b: string, silent = false) => {
    if (!silent) setOppsLoading(true);
    try {
      setOpps(await api.opportunities(b, 30));
    } catch {
      if (!silent) setOpps([]);
    } finally {
      if (!silent) setOppsLoading(false);
    }
  }, []);

  const loadRegime = useCallback(async () => {
    try {
      setRegime(await api.regime());
    } catch {
      /* non-critical */
    }
  }, []);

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
    loadRegime();
  }, [loadRegime]);
  useEffect(() => {
    api.venues().then(setVenues).catch(() => setVenues([]));
  }, []);
  useEffect(() => {
    loadFeed(bucket);
  }, [bucket, loadFeed]);

  // Keep the feed live: silently refresh the active bucket + regime on an
  // interval (reads are cached server-side, so this is cheap).
  useEffect(() => {
    const id = setInterval(() => {
      loadFeed(bucket, true);
      loadRegime();
    }, 30000);
    return () => clearInterval(id);
  }, [bucket, loadFeed, loadRegime]);

  // Refetch the screener only on desktop (where it renders) and only when
  // API-relevant filters change (the tags filter is applied client-side).
  const query = buildQuery(filters);
  useEffect(() => {
    if (isDesktop) load(filters);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [query, load, isDesktop]);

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
      await Promise.all([loadFeed(bucket), loadRegime()]);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Collection failed");
    } finally {
      setRefreshing(false);
    }
  }, [filters, load, loadFeed, loadRegime, bucket]);

  const displayRows = useMemo(() => {
    const sel = filters.tags;
    if (!sel || sel.length === 0) return rows;
    return rows.filter((r) => r.status_tags?.some((t) => sel.includes(t)));
  }, [rows, filters.tags]);

  return (
    <div className="space-y-5">
      {/* Section 1 — Intelligence header */}
      <header>
        <div className="flex items-center gap-2.5">
          <h1 className="text-xl font-semibold text-ink sm:text-2xl">Hot Perp Opportunities</h1>
          <span className="inline-flex items-center gap-1.5 text-[11px] text-muted">
            <span className="relative flex h-1.5 w-1.5">
              <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-mint opacity-60" />
              <span className="relative inline-flex h-1.5 w-1.5 rounded-full bg-mint" />
            </span>
            Live
          </span>
        </div>
        <p className="mt-1 text-sm text-muted">
          Ranked by liquidity, OI expansion, funding distortion, flow, and risk.
        </p>
      </header>

      <RegimeStrip regime={regime} />

      {/* Section 2 & 3 — Buckets + ranked feed */}
      <div className="space-y-3">
        <BucketTabs active={bucket} onChange={setBucket} />
        {oppsLoading && !opps.length ? (
          <div className="rounded-xl border border-edge bg-card p-10 text-center text-muted">
            Reading the tape…
          </div>
        ) : opps.length ? (
          <div className="grid grid-cols-1 gap-3 lg:grid-cols-2 xl:grid-cols-3">
            {opps.map((o) => (
              <OpportunityCard key={o.market_id} o={o} />
            ))}
          </div>
        ) : (
          <div className="rounded-xl border border-edge bg-card p-10 text-center text-muted">
            No opportunities in this bucket right now. Try another tab.
          </div>
        )}
      </div>

      {/* Section 4 — Full screener (desktop / power users only) */}
      {isDesktop ? (
      <section>
        <div className="mb-3 mt-2 flex items-end justify-between border-t border-edge pt-5">
          <div>
            <h2 className="text-sm font-semibold uppercase tracking-wide text-ink">
              Full screener
            </h2>
            <p className="text-xs text-muted">Every market. For power users.</p>
          </div>
          <span className="text-xs text-muted">
            {loading ? "Loading…" : `${displayRows.length} markets`}
          </span>
        </div>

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
              <div className="rounded-lg border border-edge bg-card p-10 text-center text-muted">
                Loading markets…
              </div>
            ) : (
              <MarketTable rows={displayRows} />
            )}
          </div>
        </div>
      </section>
      ) : null}
    </div>
  );
}
