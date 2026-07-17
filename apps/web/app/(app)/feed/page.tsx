"use client";

import { useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useMemo, useState } from "react";
import { api } from "@/lib/api";
import type { Opportunity, Regime } from "@/lib/types";
import { FeedTable } from "@/components/feed-table";
import { FeedCards } from "@/components/feed-cards";
import { RegimeStrip } from "@/components/regime-strip";
import { BucketTabs, BUCKETS } from "@/components/bucket-tabs";
import { FreshnessBadge, freshestAge } from "@/components/freshness";

function FeedContent() {
  // Honor ?bucket= so the old /pre-ipo URL can land directly on its tab.
  const requested = useSearchParams().get("bucket");
  const initial = BUCKETS.some((b) => b.key === requested) ? (requested as string) : "hot";
  const [regime, setRegime] = useState<Regime | null>(null);
  const [bucket, setBucket] = useState(initial);
  const [opps, setOpps] = useState<Opportunity[]>([]);
  const [oppsLoading, setOppsLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const [q, setQ] = useState("");

  const loadFeed = useCallback(async (b: string, silent = false) => {
    if (!silent) setOppsLoading(true);
    try {
      // Pre-IPO is an asset class, not a ranking bucket: the server keeps it
      // segregated from crypto and ranks it by raw activity on its own path.
      setOpps(b === "pre_ipo" ? await api.opportunities("hot", 50, "pre_ipo") : await api.opportunities(b, 50));
      setFailed(false);
    } catch {
      // Surface a connection failure as distinct from an empty bucket, and keep
      // the last good rows on a silent blip rather than blanking the feed. The
      // 30s poll keeps retrying, so a cold/restarting backend recovers on its own.
      setFailed(true);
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
      {/* Fixed chrome: just search + a small live cue. */}
      <header className="flex shrink-0 items-center gap-3">
        <input
          value={q}
          onChange={(e) => setQ(e.target.value)}
          placeholder={bucket === "pre_ipo" ? "Search company / venue" : "Search token / exchange"}
          className="min-w-0 flex-1 rounded-lg border border-edge bg-card px-3 py-1.5 text-sm text-ink outline-none placeholder:text-muted/70 focus:border-accent/50 sm:max-w-xs"
        />
        <FreshnessBadge
          ageSeconds={freshestAge(shown)}
          stale={shown.length > 0 && shown.every((o) => o.stale)}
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
        ) : failed && !opps.length ? (
          <div className="rounded-xl border border-edge bg-card p-10 text-center text-sm text-muted">
            Couldn’t reach the server. Reconnecting…
          </div>
        ) : shown.length ? (
          <>
            {/* Pre-IPO rows label by company (base asset) and sort client-side,
                matching how the standalone page presented them. */}
            <div className="hidden h-full sm:block">
              <FeedTable rows={shown} sortable={bucket === "pre_ipo"} labelBase={bucket === "pre_ipo"} />
            </div>
            <div className="h-full sm:hidden">
              <FeedCards rows={shown} labelBase={bucket === "pre_ipo"} />
            </div>
          </>
        ) : (
          <div className="rounded-xl border border-edge bg-card p-10 text-center text-sm text-muted">
            {q
              ? `Nothing matches “${q}” in this bucket.`
              : bucket === "pre_ipo"
                ? "No pre-IPO markets available right now."
                : "No opportunities in this bucket right now. Try another tab."}
          </div>
        )}
      </div>
    </div>
  );
}

export default function HomePage() {
  // useSearchParams requires a Suspense boundary in the app router.
  return (
    <Suspense
      fallback={
        <div className="mx-auto flex h-full max-w-[1600px] flex-col px-4 pt-10">
          <div className="rounded-xl border border-edge bg-card p-10 text-center text-sm text-muted">
            Reading the tape…
          </div>
        </div>
      }
    >
      <FeedContent />
    </Suspense>
  );
}
