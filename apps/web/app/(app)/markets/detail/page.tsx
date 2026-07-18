"use client";

import { Suspense, useEffect, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { api } from "@/lib/api";
import type {
  ExecutionPreview,
  MarketDetail,
  SeriesPoint,
  VenueComparison,
} from "@/lib/types";
import { fmtFunding, fmtNum, fmtPct, fmtPrice, fmtUsd, parseApiTime } from "@/lib/format";
import { scoreColor } from "@/components/score-badge";
import { SCORE_TIP } from "@/components/feed-table";
import { StatusTags } from "@/components/status-tags";
import { Loading } from "@/components/loading";
import { TokenAvatar } from "@/components/token-avatar";
import { ChartPanel } from "@/components/market-detail-chart";
import { VenueComparisonTable } from "@/components/venue-comparison-table";
import { ExecutionPreviewPanel } from "@/components/execution-preview";
import { OrderIntentPanel } from "@/components/order-intent-panel";

interface Series {
  price: SeriesPoint[];
  volume: SeriesPoint[];
  funding: SeriesPoint[];
  oi: SeriesPoint[];
}

// One cell in the ticker stat strip: tiny label over a mono value, the way a
// desk terminal stacks its top-bar fields.
function Stat({
  label,
  value,
  tone = "ink",
}: {
  label: string;
  value: string;
  tone?: "ink" | "up" | "down" | "muted";
}) {
  const color =
    tone === "up"
      ? "text-emerald-400"
      : tone === "down"
        ? "text-rose-400"
        : tone === "muted"
          ? "text-muted"
          : "text-ink";
  return (
    <div className="flex flex-col gap-0.5 whitespace-nowrap px-3.5 py-2">
      <span className="font-mono text-[10px] uppercase tracking-wider text-muted/70">{label}</span>
      <span className={`font-mono text-[13px] font-medium tabular-nums ${color}`}>{value}</span>
    </div>
  );
}

function ScoreChip({ label, value, tip }: { label: string; value: number | null; tip?: string }) {
  return (
    <span className="flex flex-col items-end" title={tip}>
      <span className="font-mono text-[9px] uppercase tracking-wider text-muted/70">{label}</span>
      <span className={`font-mono text-[15px] font-semibold leading-none tabular-nums ${scoreColor(value)}`}>
        {value == null ? "·" : Math.round(value)}
      </span>
    </span>
  );
}

const RANGES: { label: string; hours: number }[] = [
  { label: "1H", hours: 1 },
  { label: "6H", hours: 6 },
  { label: "24H", hours: 24 },
  { label: "All", hours: Infinity },
];

function sliceRange(points: SeriesPoint[], hours: number): SeriesPoint[] {
  if (!isFinite(hours)) return points;
  const cutoff = Date.now() - hours * 3_600_000;
  return points.filter((p) => parseApiTime(p.timestamp) >= cutoff);
}

const RISK_TONE: Record<string, "up" | "down" | "muted"> = {
  Low: "up",
  Medium: "muted",
  High: "down",
};

function MarketDetailView({ marketId }: { marketId: string }) {
  const [detail, setDetail] = useState<MarketDetail | null>(null);
  const [series, setSeries] = useState<Series | null>(null);
  const [comparison, setComparison] = useState<VenueComparison | null>(null);
  const [preview, setPreview] = useState<ExecutionPreview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [range, setRange] = useState<number>(24);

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
    // Routing intelligence is best-effort: a failure here must not break the
    // page (e.g. a market with no live cross-venue data yet).
    api.venueComparison(marketId).then((c) => alive && setComparison(c)).catch(() => {});
    api.executionPreview(marketId).then((p) => alive && setPreview(p)).catch(() => {});
    return () => {
      alive = false;
    };
  }, [marketId]);

  if (!marketId)
    return (
      <div className="text-muted">
        No market selected. <Link href="/feed" className="text-accent underline">Back to feed</Link>
      </div>
    );
  if (error)
    return (
      <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 p-4 text-sm text-rose-300">
        {error}. <Link href="/feed" className="underline">Back to feed</Link>
      </div>
    );
  if (!detail) return <Loading className="border-0 bg-transparent" />;

  const snap = (detail.latest_snapshot ?? {}) as Record<string, number | null>;
  const ob = (detail.latest_orderbook ?? {}) as Record<string, number | null>;
  const scores = (detail.latest_scores ?? {}) as Record<string, number | null>;
  const tags = detail.status_tags.filter(Boolean);
  const change = snap.price_change_24h;
  const up = (change ?? 0) >= 0;
  const fr = snap.funding_rate;
  const riskLevel = preview?.risk_level ?? null;
  const price = snap.mark_price ?? snap.last_price ?? null;
  // The best venue to route this asset (when cross-venue data exists). The order
  // ticket prices and routes against this so the rail names a single venue.
  const best =
    comparison?.venues.find((v) => v.market_id === comparison.best_market_id) ?? null;

  return (
    <div className="mx-auto max-w-[1600px] px-3 py-4 sm:px-4">
      <Link href="/feed" className="font-mono text-[11px] uppercase tracking-wider text-muted hover:text-ink">
        ← Feed
      </Link>

      {/* ---- Ticker header: identity + price + scores, then a stat strip ---- */}
      <header className="mt-3 overflow-hidden rounded-xl border border-edge bg-card">
        <div className="flex flex-wrap items-center gap-x-5 gap-y-3 px-4 py-3.5">
          <TokenAvatar asset={detail.base_asset} size={40} />
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <h1 className="text-xl font-bold leading-none text-ink">{detail.base_asset}</h1>
              <span className="rounded border border-edge px-1.5 py-0.5 font-mono text-[10px] uppercase tracking-wider text-muted">
                Perp
              </span>
            </div>
            <div className="mt-1 font-mono text-[11px] text-muted">
              {detail.venue} · {detail.symbol}
            </div>
          </div>

          <div className="flex items-baseline gap-2.5">
            <span className="font-mono text-2xl font-bold leading-none tabular-nums text-ink">
              {fmtPrice(price)}
            </span>
            <span
              className={`rounded px-1.5 py-0.5 font-mono text-[12px] font-semibold tabular-nums ${
                up ? "bg-emerald-500/10 text-emerald-400" : "bg-rose-500/10 text-rose-400"
              }`}
            >
              {change == null ? "·" : fmtPct(change)}
            </span>
          </div>

          <div className="ml-auto flex items-center gap-4">
            <ScoreChip label="Quality" value={detail.quality_score} tip={SCORE_TIP} />
            <ScoreChip label="Interest" value={detail.interest_score} tip={SCORE_TIP} />
            {scores.risk_score != null ? <ScoreChip label="Risk" value={scores.risk_score} /> : null}
          </div>
        </div>

        {/* Top-bar stat strip, horizontally scrollable on narrow screens. */}
        <div className="flex divide-x divide-edge overflow-x-auto border-t border-edge">
          <Stat label="Mark" value={fmtPrice(price)} />
          <Stat label="24h" value={change == null ? "·" : fmtPct(change)} tone={up ? "up" : "down"} />
          <Stat label="24h Vol" value={fmtUsd(snap.volume_24h)} />
          <Stat label="Open Int" value={fmtUsd(snap.open_interest_usd)} />
          <Stat
            label="Funding"
            value={fmtFunding(fr)}
            tone={fr == null ? "muted" : fr >= 0 ? "up" : "down"}
          />
          <Stat label="Spread" value={ob.spread_bps == null ? "·" : `${fmtNum(ob.spread_bps, 2)} bps`} />
          <Stat label="Basis" value={snap.basis_bps == null ? "·" : `${fmtNum(snap.basis_bps, 1)} bps`} />
          {riskLevel ? <Stat label="Risk" value={riskLevel} tone={RISK_TONE[riskLevel] ?? "muted"} /> : null}
        </div>
      </header>

      {/* ---- Body: chart column + sticky trade rail ---- */}
      <div className="mt-4 grid grid-cols-1 gap-4 lg:grid-cols-[1fr_minmax(360px,400px)]">
        {/* Left: charts + desk read */}
        <div className="min-w-0 space-y-4">
          <ChartPanel
            title="Price"
            data={sliceRange(series?.price ?? [], range)}
            color="#ef5ca1"
            area
            height={300}
            headerRight={
              <div className="flex items-center gap-0.5 rounded-lg border border-edge p-0.5">
                {RANGES.map((r) => (
                  <button
                    key={r.label}
                    onClick={() => setRange(r.hours)}
                    aria-pressed={range === r.hours}
                    className={`rounded-md px-2 py-0.5 font-mono text-[11px] font-medium transition-colors ${
                      range === r.hours ? "bg-accent/15 text-accent" : "text-muted hover:text-ink"
                    }`}
                  >
                    {r.label}
                  </button>
                ))}
              </div>
            }
          />

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <ChartPanel title="Open interest" data={sliceRange(series?.oi ?? [], range)} color="#34d399" area height={140} />
            <ChartPanel title="Funding" data={sliceRange(series?.funding ?? [], range)} color="#a1a1aa" height={140} />
            <ChartPanel title="Volume" data={sliceRange(series?.volume ?? [], range)} color="#38bdf8" area height={140} />
          </div>

          {detail.explanation ? (
            <div className="rounded-xl border border-edge bg-card p-4">
              <div className="mb-1.5 font-mono text-[11px] uppercase tracking-wider text-muted">Desk read</div>
              <p className="text-[13px] leading-relaxed text-ink/85">{detail.explanation}</p>
              {tags.length ? (
                <div className="mt-3 flex flex-wrap gap-1.5">
                  <StatusTags tags={tags} />
                </div>
              ) : null}
            </div>
          ) : null}

          {/* Cross-venue routing lives under the charts so the left column keeps
              pace with the (taller) trade rail instead of leaving dead space. */}
          <VenueComparisonTable
            venues={comparison?.venues ?? []}
            bestMarketId={comparison?.best_market_id ?? null}
          />
        </div>

        {/* Right: trade rail (sticky on desktop) */}
        <div className="space-y-4 lg:sticky lg:top-4 lg:self-start">
          <OrderIntentPanel
            marketId={best?.market_id ?? detail.market_id}
            venue={best?.venue ?? detail.venue}
            baseAsset={detail.base_asset}
            referencePrice={price}
            reason={best?.reason}
            execScore={best?.execution_score ?? null}
          />
          <ExecutionPreviewPanel preview={preview} />
        </div>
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
    <Suspense fallback={<div className="mx-auto max-w-[1600px] px-4 py-6"><Loading /></div>}>
      <DetailWithParams />
    </Suspense>
  );
}
