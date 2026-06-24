"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { api } from "@/lib/api";
import type { BestVenueEntry, Opportunity } from "@/lib/types";
import { FeedTable } from "@/components/feed-table";
import { FeedCards } from "@/components/feed-cards";
import { FreshnessBadge, freshestAge } from "@/components/freshness";

export default function PreIpoPage() {
  const [opps, setOpps] = useState<Opportunity[]>([]);
  const [loading, setLoading] = useState(true);
  const [q, setQ] = useState("");
  const [bestVenues, setBestVenues] = useState<Map<string, BestVenueEntry>>(new Map());

  const load = useCallback(async (silent = false) => {
    if (!silent) setLoading(true);
    try {
      setOpps(await api.opportunities("hot", 50, "pre_ipo"));
    } catch {
      if (!silent) setOpps([]);
    } finally {
      if (!silent) setLoading(false);
    }
  }, []);

  const loadBestVenues = useCallback(async () => {
    try {
      const list = await api.bestVenues("pre_ipo");
      setBestVenues(new Map(list.map((e) => [e.base_asset, e])));
    } catch {
      /* keep the last good map */
    }
  }, []);

  useEffect(() => {
    load();
    loadBestVenues();
  }, [load, loadBestVenues]);

  // Keep it live (reads are server-cached, so this is cheap).
  useEffect(() => {
    const id = setInterval(() => {
      load(true);
      loadBestVenues();
    }, 30000);
    return () => clearInterval(id);
  }, [load, loadBestVenues]);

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
      <header className="shrink-0">
        <div className="flex items-center gap-2.5">
          <h1 className="text-lg font-semibold tracking-tight text-ink">Pre-IPO</h1>
          <span className="rounded-full bg-accent/15 px-2 py-0.5 text-[11px] font-medium text-accent ring-1 ring-accent/30">
            New
          </span>
        </div>
        <p className="mt-1 max-w-2xl text-[13px] leading-relaxed text-muted">
          Pre-IPO markets. Live, 24/7
        </p>
      </header>

      <div className="flex shrink-0 items-center gap-3 pt-4">
        <input
          value={q}
          onChange={(e) => setQ(e.target.value)}
          placeholder="Search company / venue"
          className="min-w-0 flex-1 rounded-lg border border-edge bg-card px-3 py-1.5 text-sm text-ink outline-none placeholder:text-muted/70 focus:border-accent/50 sm:max-w-xs"
        />
        <FreshnessBadge
          ageSeconds={freshestAge(shown)}
          stale={shown.length > 0 && shown.every((o) => o.stale)}
        />
      </div>

      <div className="min-h-0 flex-1 pt-4">
        {loading && !opps.length ? (
          <div className="rounded-xl border border-edge bg-card p-10 text-center text-sm text-muted">
            Loading pre-IPO markets…
          </div>
        ) : shown.length ? (
          <>
            <div className="hidden h-full sm:block">
              <FeedTable rows={shown} sortable labelBase bestVenues={bestVenues} />
            </div>
            <div className="h-full sm:hidden">
              <FeedCards rows={shown} labelBase bestVenues={bestVenues} />
            </div>
          </>
        ) : (
          <div className="rounded-xl border border-edge bg-card p-10 text-center text-sm text-muted">
            {q ? `Nothing matches “${q}”.` : "No pre-IPO markets available right now."}
          </div>
        )}
      </div>
    </div>
  );
}
