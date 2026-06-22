"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { api } from "@/lib/api";
import type { Opportunity, Regime } from "@/lib/types";
import { FeedTable } from "@/components/feed-table";
import { FeedCards } from "@/components/feed-cards";
import { RegimeStrip } from "@/components/regime-strip";
import { BucketTabs } from "@/components/bucket-tabs";

export default function HomePage() {
  const [regime, setRegime] = useState<Regime | null>(null);
  const [bucket, setBucket] = useState("hot");
  const [opps, setOpps] = useState<Opportunity[]>([]);
  const [oppsLoading, setOppsLoading] = useState(true);
  const [q, setQ] = useState("");

  const loadFeed = useCallback(async (b: string, silent = false) => {
    if (!silent) setOppsLoading(true);
    try {
      setOpps(await api.opportunities(b, 50));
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

  useEffect(() => {
    loadRegime();
  }, [loadRegime]);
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

  // Client-side quick filter by symbol / asset (the feed is already small).
  const shown = useMemo(() => {
    const needle = q.trim().toUpperCase();
    if (!needle) return opps;
    return opps.filter(
      (o) =>
        o.symbol.toUpperCase().includes(needle) ||
        o.base_asset.toUpperCase().includes(needle) ||
        o.venue.toUpperCase().includes(needle),
    );
  }, [opps, q]);

  return (
    <div className="mx-auto flex h-full max-w-[1600px] flex-col px-4 pt-10">
      {/* Fixed chrome */}
      <header className="flex shrink-0 flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2.5">
          <h1 className="text-lg font-semibold text-ink sm:text-xl">Perp Opportunities</h1>
          <span className="inline-flex items-center gap-1.5 text-[11px] text-muted">
            <span className="relative flex h-1.5 w-1.5">
              <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-accent opacity-60" />
              <span className="relative inline-flex h-1.5 w-1.5 rounded-full bg-accent" />
            </span>
            Live
          </span>
        </div>
        <input
          value={q}
          onChange={(e) => setQ(e.target.value)}
          placeholder="Search token / exchange…"
          className="w-full rounded-lg border border-edge bg-card px-3 py-1.5 text-sm text-ink outline-none placeholder:text-muted/70 focus:border-accent/50 sm:w-64"
        />
      </header>

      <div className="shrink-0 pt-4">
        <RegimeStrip regime={regime} />
      </div>
      <div className="shrink-0 pb-3 pt-4">
        <BucketTabs active={bucket} onChange={setBucket} />
      </div>

      {/* Only the table scrolls */}
      <div className="min-h-0 flex-1">
        {oppsLoading && !opps.length ? (
          <div className="rounded-xl border border-edge bg-card p-10 text-center text-sm text-muted">
            Reading the tape…
          </div>
        ) : shown.length ? (
          <>
            <div className="hidden h-full sm:block">
              <FeedTable rows={shown} />
            </div>
            <div className="h-full sm:hidden">
              <FeedCards rows={shown} />
            </div>
          </>
        ) : (
          <div className="rounded-xl border border-edge bg-card p-10 text-center text-sm text-muted">
            {q
              ? `Nothing matches “${q}” in this bucket.`
              : "No opportunities in this bucket right now. Try another tab."}
          </div>
        )}
      </div>

      <p className="shrink-0 py-2.5 text-[11px] text-muted/80">
        Market intelligence and ranking only. Not financial advice, not a trading
        signal, not price prediction.
      </p>
    </div>
  );
}
