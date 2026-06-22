"use client";

import { useCallback, useEffect, useState } from "react";
import { api } from "@/lib/api";
import type { Opportunity, Regime } from "@/lib/types";
import { OpportunityCard } from "@/components/opportunity-card";
import { RegimeStrip } from "@/components/regime-strip";
import { BucketTabs } from "@/components/bucket-tabs";

export default function HomePage() {
  // --- Hot Opportunities feed (primary, mobile-first) ---
  const [regime, setRegime] = useState<Regime | null>(null);
  const [bucket, setBucket] = useState("hot");
  const [opps, setOpps] = useState<Opportunity[]>([]);
  const [oppsLoading, setOppsLoading] = useState(true);

  const loadFeed = useCallback(async (b: string, silent = false) => {
    if (!silent) setOppsLoading(true);
    try {
      setOpps(await api.opportunities(b, 10));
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
    </div>
  );
}
