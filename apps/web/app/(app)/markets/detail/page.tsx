"use client";

import { Suspense, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { api } from "@/lib/api";
import type { MarketDetail, MarketRow, SeriesPoint } from "@/lib/types";
import { fmtFunding, fmtNum, fmtPct, fmtPrice, fmtUsd } from "@/lib/format";
import { scoreColor } from "@/components/score-badge";
import { SCORE_TIP } from "@/components/feed-table";
import { StatusTags } from "@/components/status-tags";
import { TokenAvatar } from "@/components/token-avatar";
import { ChartPanel, Sparkline } from "@/components/market-detail-chart";

interface Series {
  price: SeriesPoint[];
  volume: SeriesPoint[];
  funding: SeriesPoint[];
  oi: SeriesPoint[];
}

const RISK_FLAG_COPY: Record<string, string> = {
  "Crowded Longs": "Long positioning is crowding.",
  "Crowded Shorts": "Short positioning is crowding.",
  "Wide Spread": "Spread is wide; execution cost is higher.",
  "Thin Liquidity": "Book is thin; size will slip on fills.",
  "High Volatility": "Realized volatility is elevated.",
  "Basis Divergence": "Perp is trading off index (basis).",
};

type Driver = { label: string; value: string; tone: "up" | "down" | "flat" };

// The "why it's hot" reasoning, as data chips instead of prose.
function drivers(snap: Record<string, number | null>, ob: Record<string, number | null>): Driver[] {
  const out: Driver[] = [];
  if (snap.open_interest_usd != null)
    out.push({ label: "OI", value: fmtUsd(snap.open_interest_usd), tone: "flat" });
  if (snap.volume_24h != null)
    out.push({ label: "Vol", value: fmtUsd(snap.volume_24h), tone: "flat" });
  if (snap.funding_rate != null)
    out.push({
      label: "Funding",
      value: fmtFunding(snap.funding_rate),
      tone: snap.funding_rate >= 0 ? "up" : "down",
    });
  if (ob.spread_bps != null)
    out.push({ label: "Spread", value: `${fmtNum(ob.spread_bps, 1)}bps`, tone: "flat" });
  if (snap.basis_bps != null)
    out.push({
      label: "Basis",
      value: `${fmtNum(snap.basis_bps, 1)}bps`,
      tone: snap.basis_bps >= 0 ? "up" : "down",
    });
  return out;
}

const TONE: Record<string, string> = {
  up: "text-emerald-400/90",
  down: "text-rose-400/90",
  flat: "text-ink",
};

// Chart timeframes. History is bounded by snapshot retention (~a day), so the
// useful windows are intraday; "All" shows everything collected.
const RANGES: { label: string; hours: number }[] = [
  { label: "1H", hours: 1 },
  { label: "6H", hours: 6 },
  { label: "24H", hours: 24 },
  { label: "All", hours: Infinity },
];

function sliceRange(points: SeriesPoint[], hours: number): SeriesPoint[] {
  if (!isFinite(hours)) return points;
  const cutoff = Date.now() - hours * 3_600_000;
  return points.filter((p) => new Date(p.timestamp).getTime() >= cutoff);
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
    return `${base} is most active on ${leader.venue}${
      tighter ? `, with a tighter spread than ${other.venue}.` : ` versus ${other.venue}.`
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
              {["Exchange", "Score", "Spread", "OI", "Funding"].map((c) => (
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
                  <td className={`px-3 py-2 font-semibold tabular-nums ${scoreColor(p.interest_score)}`}>
                    {p.interest_score == null ? "·" : Math.round(p.interest_score)}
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
  if (!detail) return <div className="text-muted">Loading market…</div>;

  const snap = (detail.latest_snapshot ?? {}) as Record<string, number | null>;
  const ob = (detail.latest_orderbook ?? {}) as Record<string, number | null>;
  const tags = detail.status_tags.filter(Boolean);
  const driverChips = drivers(snap, ob);
  const change = snap.price_change_24h;
  const up = (change ?? 0) >= 0;
  const watch = tags.filter((t) => t in RISK_FLAG_COPY);

  return (
    <div className="space-y-6">
      <Link href="/feed" className="text-sm text-muted hover:text-ink">
        ← Feed
      </Link>

      {/* Header: logo · ticker · price + 24h · score, over a live sparkline */}
      <div className="overflow-hidden rounded-2xl border border-edge bg-card">
        <div className="flex flex-wrap items-center gap-4 px-4 pt-4 sm:px-5">
          <TokenAvatar asset={detail.base_asset} size={44} />
          <div className="min-w-0">
            <h1 className="text-2xl font-bold leading-none text-ink">{detail.base_asset}</h1>
            <div className="mt-1 text-xs text-muted">
              {detail.venue} · {detail.symbol}
            </div>
          </div>

          <div className="ml-auto text-right">
            <div className="text-2xl font-bold tabular-nums text-ink">
              {fmtPrice(snap.mark_price)}
            </div>
            <div
              className={`text-sm font-medium tabular-nums ${up ? "text-emerald-400/90" : "text-rose-400/90"}`}
            >
              {change == null ? "·" : fmtPct(change)} 24h
            </div>
          </div>

          <div className="text-right" title={SCORE_TIP}>
            <div className="cursor-help text-[10px] uppercase tracking-wide text-muted">Score</div>
            <div className={`text-4xl font-bold leading-none tabular-nums ${scoreColor(detail.interest_score)}`}>
              {detail.interest_score == null ? "·" : Math.round(detail.interest_score)}
            </div>
          </div>
        </div>

        <div className="mt-3 px-1">
          <Sparkline data={series?.price ?? []} up={up} />
        </div>

        {/* Drivers + tags inline, no headings — numbers do the talking */}
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2 border-t border-edge px-4 py-3 sm:px-5">
          {driverChips.map((d) => (
            <span key={d.label} className="text-[13px] tabular-nums">
              <span className="text-muted">{d.label} </span>
              <span className={TONE[d.tone]}>{d.value}</span>
            </span>
          ))}
          {tags.length ? (
            <div className="ml-auto flex flex-wrap gap-1.5">
              <StatusTags tags={tags} />
            </div>
          ) : null}
        </div>
      </div>

      {/* What to watch — only when there's something real to flag. */}
      {watch.length ? (
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1.5 text-xs text-muted">
          <span className="uppercase tracking-wide text-muted/60">Watch</span>
          {watch.map((t) => (
            <span key={t} className="rounded-md bg-white/[0.04] px-2 py-0.5">
              {RISK_FLAG_COPY[t]}
            </span>
          ))}
        </div>
      ) : null}

      {/* Same asset across exchanges */}
      <VenueComparison base={detail.base_asset} current={detail.venue} />

      {/* Charts + timeframe selector */}
      <div className="space-y-3">
        <div className="flex items-center justify-end gap-1">
          {RANGES.map((r) => (
            <button
              key={r.label}
              onClick={() => setRange(r.hours)}
              aria-pressed={range === r.hours}
              className={`rounded-md px-2 py-1 text-[11px] font-medium transition-colors ${
                range === r.hours
                  ? "bg-accent/15 text-accent"
                  : "text-muted hover:text-ink"
              }`}
            >
              {r.label}
            </button>
          ))}
        </div>
        <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
          <ChartPanel title="Price" data={sliceRange(series?.price ?? [], range)} color="#a78bfa" area />
          <ChartPanel title="Open interest" data={sliceRange(series?.oi ?? [], range)} color="#34d399" area />
          <ChartPanel title="Funding" data={sliceRange(series?.funding ?? [], range)} color="#fbbf24" />
          <ChartPanel title="Volume" data={sliceRange(series?.volume ?? [], range)} color="#38bdf8" area />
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
    <div className="mx-auto max-w-[1600px] px-4 py-6">
      <Suspense fallback={<div className="text-muted">Loading market…</div>}>
        <DetailWithParams />
      </Suspense>
    </div>
  );
}
