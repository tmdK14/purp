"use client";

import { Suspense, useEffect, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { api } from "@/lib/api";
import type { MarketDetail, SeriesPoint } from "@/lib/types";
import { fmtFunding, fmtNum, fmtPrice, fmtUsd } from "@/lib/format";
import { ScoreBadge } from "@/components/score-badge";
import { StatusTags } from "@/components/status-tags";
import { MetricCard } from "@/components/metric-card";
import { ChartPanel } from "@/components/market-detail-chart";

interface Series {
  price: SeriesPoint[];
  volume: SeriesPoint[];
  funding: SeriesPoint[];
  oi: SeriesPoint[];
}

function MarketDetailView({ marketId }: { marketId: string }) {
  const [detail, setDetail] = useState<MarketDetail | null>(null);
  const [series, setSeries] = useState<Series | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!marketId) return;
    let alive = true;
    (async () => {
      try {
        const [d, pv, funding, oi] = await Promise.all([
          api.detail(marketId),
          api.priceVolume(marketId),
          api.funding(marketId),
          api.openInterest(marketId),
        ]);
        if (!alive) return;
        setDetail(d);
        setSeries({ price: pv.price, volume: pv.volume, funding, oi });
      } catch (e) {
        if (alive) setError(e instanceof Error ? e.message : "Failed to load market");
      }
    })();
    return () => {
      alive = false;
    };
  }, [marketId]);

  if (!marketId) {
    return (
      <div className="text-muted">
        No market selected. <Link href="/" className="underline">Back to screener</Link>
      </div>
    );
  }
  if (error) {
    return (
      <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 p-4 text-sm text-rose-200">
        {error}. <Link href="/" className="underline">Back to screener</Link>
      </div>
    );
  }
  if (!detail) {
    return <div className="text-muted">Loading market…</div>;
  }

  const snap = (detail.latest_snapshot ?? {}) as Record<string, number | null>;
  const ob = (detail.latest_orderbook ?? {}) as Record<string, number | null>;
  const scores = (detail.latest_scores ?? {}) as Record<string, number | null>;

  return (
    <div>
      <Link href="/" className="text-sm text-muted hover:text-white">
        ← Screener
      </Link>

      <div className="mt-3 flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold text-white">
            {detail.base_asset}-PERP
            <span className="ml-2 text-base text-muted">{detail.symbol}</span>
          </h1>
          <div className="text-sm text-muted">
            {detail.venue} · {detail.contract_type} perp
          </div>
        </div>
        <div className="flex items-center gap-6">
          <div className="text-center">
            <div className="text-[11px] uppercase text-muted">Quality</div>
            <ScoreBadge score={detail.quality_score} />
          </div>
          <div className="text-center">
            <div className="text-[11px] uppercase text-muted">Interest</div>
            <ScoreBadge score={detail.interest_score} />
          </div>
        </div>
      </div>

      <div className="mt-3">
        <StatusTags tags={detail.status_tags.filter(Boolean)} />
      </div>

      <div className="mt-4 rounded-lg border border-edge bg-card p-4 text-sm leading-relaxed text-zinc-200">
        {detail.explanation || "No explanation generated yet."}
      </div>

      <div className="mt-5 grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
        <MetricCard label="Mark price" value={fmtPrice(snap.mark_price)} />
        <MetricCard label="Index price" value={fmtPrice(snap.index_price)} />
        <MetricCard
          label="Basis (bps)"
          value={fmtNum(snap.basis_bps, 1)}
          tone={(snap.basis_bps ?? 0) >= 0 ? "up" : "down"}
        />
        <MetricCard
          label="Funding"
          value={fmtFunding(snap.funding_rate)}
          tone={(snap.funding_rate ?? 0) >= 0 ? "up" : "down"}
        />
        <MetricCard label="Open interest" value={fmtUsd(snap.open_interest_usd)} />
        <MetricCard label="24h volume" value={fmtUsd(snap.volume_24h)} />
        <MetricCard label="Spread (bps)" value={fmtNum(ob.spread_bps, 2)} />
        <MetricCard
          label="OB imbalance"
          value={ob.orderbook_imbalance == null ? "—" : fmtNum(ob.orderbook_imbalance, 2)}
        />
        <MetricCard label="Best bid" value={fmtPrice(ob.best_bid)} />
        <MetricCard label="Best ask" value={fmtPrice(ob.best_ask)} />
        <MetricCard label="Depth ±10bps (bid)" value={fmtUsd(ob.depth_10bps_bid)} />
        <MetricCard label="Depth ±50bps (bid)" value={fmtUsd(ob.depth_50bps_bid)} />
      </div>

      <h2 className="mt-6 mb-2 text-sm font-medium uppercase tracking-wide text-muted">
        Component scores
      </h2>
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
        {[
          ["Liquidity", scores.liquidity_score],
          ["Activity", scores.activity_score],
          ["Positioning", scores.positioning_score],
          ["Funding", scores.funding_score],
          ["Structure", scores.structure_score],
          ["Volatility", scores.volatility_score],
        ].map(([label, v]) => (
          <MetricCard
            key={label as string}
            label={label as string}
            value={v == null ? "—" : String(Math.round(v as number))}
          />
        ))}
      </div>

      <h2 className="mt-6 mb-2 text-sm font-medium uppercase tracking-wide text-muted">
        History
      </h2>
      <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
        <ChartPanel title="Mark price" data={series?.price ?? []} color="#a78bfa" area />
        <ChartPanel title="Open interest (USD)" data={series?.oi ?? []} color="#34d399" area />
        <ChartPanel title="Funding rate" data={series?.funding ?? []} color="#f59e0b" />
        <ChartPanel title="24h volume" data={series?.volume ?? []} color="#38bdf8" area />
      </div>
    </div>
  );
}

function DetailWithParams() {
  const params = useSearchParams();
  return <MarketDetailView marketId={params.get("id") ?? ""} />;
}

export default function MarketDetailPage() {
  return (
    <Suspense fallback={<div className="text-muted">Loading market…</div>}>
      <DetailWithParams />
    </Suspense>
  );
}
