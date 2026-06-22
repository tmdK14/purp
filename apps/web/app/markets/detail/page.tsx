"use client";

import { Suspense, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { api } from "@/lib/api";
import type { MarketDetail, MarketRow, SeriesPoint } from "@/lib/types";
import { fmtFunding, fmtNum, fmtPrice, fmtUsd } from "@/lib/format";
import { scoreColor } from "@/components/score-badge";
import { StatusTags } from "@/components/status-tags";
import { MetricCard } from "@/components/metric-card";
import { ChartPanel } from "@/components/market-detail-chart";

interface Series {
  price: SeriesPoint[];
  volume: SeriesPoint[];
  funding: SeriesPoint[];
  oi: SeriesPoint[];
}

const RISK_COLOR: Record<string, string> = {
  Low: "text-emerald-400",
  Medium: "text-amber-400",
  High: "text-rose-400",
  Unknown: "text-muted",
};

function riskLevel(score: number | null): string {
  if (score == null) return "Unknown";
  if (score >= 70) return "Low";
  if (score >= 45) return "Medium";
  return "High";
}

const RISK_FLAG_COPY: Record<string, string> = {
  "Crowded Longs": "Longs are becoming crowded.",
  "Crowded Shorts": "Shorts are becoming crowded.",
  "Wide Spread": "Spread is wide, reducing tradability.",
  "Thin Liquidity": "Liquidity is thin — fills may slip.",
  "High Volatility": "Volatility is elevated.",
  "Basis Divergence": "Perp price is diverging from index.",
};

function whyHot(snap: Record<string, number | null>, ob: Record<string, number | null>, tags: string[]): string[] {
  const out: string[] = [];
  if (tags.includes("OI Expansion")) out.push("Open interest is expanding, suggesting fresh positioning is entering.");
  if (snap.open_interest_usd != null) out.push(`Open interest stands at ${fmtUsd(snap.open_interest_usd)}.`);
  if (snap.volume_24h != null)
    out.push(`24h volume is ${fmtUsd(snap.volume_24h)}${tags.includes("Strong Flow") ? ", with active flow." : "."}`);
  if (snap.funding_rate != null) {
    const side = snap.funding_rate >= 0 ? "positive" : "negative";
    const crowded = tags.includes("Crowded Longs") || tags.includes("Crowded Shorts");
    out.push(`Funding is ${fmtFunding(snap.funding_rate)} (${side}${crowded ? ", elevated" : ", not extreme"}).`);
  }
  if (ob.spread_bps != null) {
    const band = ob.spread_bps <= 5 ? "tight" : ob.spread_bps <= 15 ? "moderate" : "wide";
    out.push(`Spread is ${fmtNum(ob.spread_bps, 2)} bps (${band}).`);
  }
  if (snap.basis_bps != null) {
    const band = Math.abs(snap.basis_bps) <= 10 ? "normal" : "diverging";
    out.push(`Basis is ${fmtNum(snap.basis_bps, 1)} bps (${band}).`);
  }
  return out;
}

function VenueComparison({ base, current }: { base: string; current: string }) {
  const [peers, setPeers] = useState<MarketRow[]>([]);
  useEffect(() => {
    let alive = true;
    api
      .markets({ asset: base })
      .then((rows) => {
        if (alive) setPeers(rows.filter((r) => r.base_asset.toUpperCase() === base.toUpperCase()));
      })
      .catch(() => setPeers([]));
    return () => {
      alive = false;
    };
  }, [base]);

  const summary = useMemo(() => {
    if (peers.length < 2) return null;
    const byInterest = [...peers].sort((a, b) => (b.interest_score ?? 0) - (a.interest_score ?? 0));
    const leader = byInterest[0];
    const cur = peers.find((p) => p.venue === current) ?? byInterest[0];
    const other = byInterest.find((p) => p.venue !== leader.venue) ?? byInterest[1];
    if (!other) return null;
    const tighter = (leader.spread_bps ?? 1e9) < (other.spread_bps ?? 1e9);
    return `${base} looks ${(leader.quality_score ?? 0) >= (other.quality_score ?? 0) ? "cleaner" : "busier"} on ${leader.venue} than ${other.venue} right now${
      tighter ? " — spread is tighter and interest is stronger." : "."
    }`;
  }, [peers, base, current]);

  if (peers.length < 2) return null;

  return (
    <section>
      <h2 className="mb-2 text-sm font-semibold uppercase tracking-wide text-muted">
        Same asset across exchanges
      </h2>
      {summary ? <p className="mb-3 text-sm text-ink/90">{summary}</p> : null}
      <div className="overflow-hidden rounded-lg border border-edge">
        <table className="w-full text-sm">
          <thead className="bg-card text-xs uppercase tracking-wide text-muted">
            <tr>
              {["Exchange", "Interest", "Quality", "Spread", "OI", "Funding"].map((c) => (
                <th key={c} className="px-3 py-2 text-left font-medium">
                  {c}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {[...peers]
              .sort((a, b) => (b.interest_score ?? 0) - (a.interest_score ?? 0))
              .map((p) => (
                <tr
                  key={p.market_id}
                  className={`border-t border-edge ${p.venue === current ? "bg-mint/5" : ""}`}
                >
                  <td className="px-3 py-2 font-medium text-ink">{p.venue}</td>
                  <td className={`px-3 py-2 tabular-nums ${scoreColor(p.interest_score)}`}>
                    {p.interest_score == null ? "—" : Math.round(p.interest_score)}
                  </td>
                  <td className={`px-3 py-2 tabular-nums ${scoreColor(p.quality_score)}`}>
                    {p.quality_score == null ? "—" : Math.round(p.quality_score)}
                  </td>
                  <td className="px-3 py-2 tabular-nums text-muted">{fmtNum(p.spread_bps, 2)}</td>
                  <td className="px-3 py-2 tabular-nums text-muted">{fmtUsd(p.open_interest_usd)}</td>
                  <td className="px-3 py-2 tabular-nums text-muted">{fmtFunding(p.funding_rate)}</td>
                </tr>
              ))}
          </tbody>
        </table>
      </div>
    </section>
  );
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

  if (!marketId)
    return (
      <div className="text-muted">
        No market selected. <Link href="/" className="text-accent underline">Back to feed</Link>
      </div>
    );
  if (error)
    return (
      <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 p-4 text-sm text-rose-300">
        {error}. <Link href="/" className="underline">Back to feed</Link>
      </div>
    );
  if (!detail) return <div className="text-muted">Loading market…</div>;

  const snap = (detail.latest_snapshot ?? {}) as Record<string, number | null>;
  const ob = (detail.latest_orderbook ?? {}) as Record<string, number | null>;
  const scores = (detail.latest_scores ?? {}) as Record<string, number | null>;
  const tags = detail.status_tags.filter(Boolean);
  const risk = riskLevel(scores.risk_score ?? null);
  const bullets = whyHot(snap, ob, tags);

  return (
    <div className="space-y-6">
      <Link href="/" className="text-sm text-muted hover:text-ink">
        ← Hot feed
      </Link>

      {/* Header + headline scores */}
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold text-ink">
            {detail.base_asset}-PERP
            <span className="ml-2 text-base text-muted">{detail.symbol}</span>
          </h1>
          <div className="text-sm text-muted">
            {detail.venue} · {detail.contract_type} perp · {fmtPrice(snap.mark_price)}
          </div>
        </div>
        <div className="flex items-center gap-6">
          <div className="text-center">
            <div className="text-[10px] uppercase text-muted">Opportunity</div>
            <div className={`text-2xl font-bold tabular-nums ${scoreColor(detail.interest_score)}`}>
              {detail.interest_score == null ? "—" : Math.round(detail.interest_score)}
            </div>
          </div>
          <div className="text-center">
            <div className="text-[10px] uppercase text-muted">Quality</div>
            <div className={`text-2xl font-bold tabular-nums ${scoreColor(detail.quality_score)}`}>
              {detail.quality_score == null ? "—" : Math.round(detail.quality_score)}
            </div>
          </div>
          <div className="text-center">
            <div className="text-[10px] uppercase text-muted">Risk</div>
            <div className={`text-2xl font-bold ${RISK_COLOR[risk]}`}>{risk}</div>
          </div>
        </div>
      </div>

      {/* Top intelligence summary */}
      <div className="rounded-lg border border-edge bg-card p-4 text-sm leading-relaxed text-ink/90">
        {detail.explanation || "No summary generated yet."}
      </div>

      <StatusTags tags={tags} />

      {/* Why this is hot */}
      {bullets.length ? (
        <section>
          <h2 className="mb-2 text-sm font-semibold uppercase tracking-wide text-muted">
            Why this is hot
          </h2>
          <ul className="space-y-1.5 text-sm text-ink/90">
            {bullets.map((b, i) => (
              <li key={i} className="flex gap-2">
                <span className="text-accent">•</span>
                <span>{b}</span>
              </li>
            ))}
          </ul>
        </section>
      ) : null}

      {/* Risk panel */}
      <section>
        <h2 className="mb-2 text-sm font-semibold uppercase tracking-wide text-muted">Risk</h2>
        <div className="rounded-lg border border-edge bg-card p-4">
          <div className="mb-2 text-sm">
            <span className={`font-semibold uppercase ${RISK_COLOR[risk]}`}>{risk} risk</span>
          </div>
          <ul className="space-y-1 text-sm text-muted">
            {tags.filter((t) => t in RISK_FLAG_COPY).length ? (
              tags
                .filter((t) => t in RISK_FLAG_COPY)
                .map((t) => (
                  <li key={t} className="flex gap-2">
                    <span className="text-rose-400">!</span>
                    <span>{RISK_FLAG_COPY[t]}</span>
                  </li>
                ))
            ) : (
              <li>No major risk flags. Conditions look clean right now.</li>
            )}
          </ul>
        </div>
      </section>

      {/* Venue comparison */}
      <VenueComparison base={detail.base_asset} current={detail.venue} />

      {/* Metrics (secondary) */}
      <section>
        <h2 className="mb-2 text-sm font-semibold uppercase tracking-wide text-muted">Metrics</h2>
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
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
          <MetricCard label="Best bid" value={fmtPrice(ob.best_bid)} />
          <MetricCard label="Best ask" value={fmtPrice(ob.best_ask)} />
          <MetricCard label="Depth ±10bps" value={fmtUsd(ob.depth_10bps_bid)} />
          <MetricCard label="Depth ±50bps" value={fmtUsd(ob.depth_50bps_bid)} />
          <MetricCard
            label="OB imbalance"
            value={ob.orderbook_imbalance == null ? "—" : fmtNum(ob.orderbook_imbalance, 2)}
          />
        </div>
      </section>

      {/* History (charts last) */}
      <section>
        <h2 className="mb-2 text-sm font-semibold uppercase tracking-wide text-muted">History</h2>
        <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
          <ChartPanel title="Mark price" data={series?.price ?? []} color="#a78bfa" area />
          <ChartPanel title="Open interest (USD)" data={series?.oi ?? []} color="#34d399" area />
          <ChartPanel title="Funding rate" data={series?.funding ?? []} color="#fbbf24" />
          <ChartPanel title="24h volume" data={series?.volume ?? []} color="#38bdf8" area />
        </div>
      </section>
    </div>
  );
}

function DetailWithParams() {
  const params = useSearchParams();
  return <MarketDetailView marketId={params.get("id") ?? ""} />;
}

export default function MarketDetailPage() {
  return (
    <div className="mx-auto max-w-[1600px] px-4 py-6">
      <Suspense fallback={<div className="text-muted">Loading market…</div>}>
        <DetailWithParams />
      </Suspense>
    </div>
  );
}
