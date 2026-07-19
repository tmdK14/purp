"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useEffect, useMemo, useState } from "react";
import {
  Area,
  AreaChart,
  Bar,
  CartesianGrid,
  ComposedChart,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import { api } from "@/lib/api";
import { Loading } from "@/components/loading";
import { parseApiTime } from "@/lib/format";
import type {
  StrategyCandles, StrategyDetail, StrategyHistoryPoint, StrategyTrade, TradeAction,
} from "@/lib/types";

type Range = "1D" | "7D" | "30D" | "All";

const RANGE_HOURS: Record<Range, number | null> = { "1D": 24, "7D": 168, "30D": 720, All: null };

// Candle count is kept in the readable ~24–90 band by widening the interval as
// the window grows — hourly candles over 30 days would smear into a solid block.
const RANGE_FETCH: Record<Range, { days: number; interval: string }> = {
  "1D": { days: 1, interval: "1h" },
  "7D": { days: 7, interval: "4h" },
  "30D": { days: 30, interval: "1d" },
  All: { days: 90, interval: "1d" },
};

const pct = (v: number, dp = 1) => `${v >= 0 ? "+" : ""}${v.toFixed(dp)}%`;
const tone = (v: number) => (v > 0 ? "text-emerald-400" : v < 0 ? "text-rose-400" : "text-muted");

function usd(v: number) {
  const abs = Math.abs(v);
  if (abs >= 1e9) return `$${(v / 1e9).toFixed(1)}B`;
  if (abs >= 1e6) return `$${(v / 1e6).toFixed(1)}M`;
  if (abs >= 1e3) return `$${(v / 1e3).toFixed(0)}K`;
  return `$${v.toFixed(0)}`;
}

function price(v: number) {
  if (v >= 1000) return `$${v.toLocaleString(undefined, { maximumFractionDigits: 2 })}`;
  return `$${v.toPrecision(v >= 1 ? 5 : 3)}`;
}

function ago(iso: string) {
  const mins = Math.max(0, Math.round((Date.now() - parseApiTime(iso)) / 60000));
  if (mins < 60) return `${mins}m ago`;
  const hours = Math.round(mins / 60);
  return hours < 48 ? `${hours}h ago` : `${Math.round(hours / 24)}d ago`;
}

function duration(seconds: number | null | undefined) {
  if (seconds == null) return "Unknown";
  if (seconds < 60) return `${Math.round(seconds)}s`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ${Math.round(seconds % 60)}s`;
  return `${(seconds / 3600).toFixed(1)}h`;
}

function short(address: string) {
  return `${address.slice(0, 6)}…${address.slice(-4)}`;
}

function stamp(iso: string) {
  const d = new Date(parseApiTime(iso));
  return {
    date: d.toLocaleDateString(undefined, { month: "short", day: "numeric" }),
    time: d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" }),
  };
}

// Signed dollars, kept precise: paper trades size against a 100-unit book, so a
// realized leg is often cents. usd() would round those to "$0".
function signedUsd(v: number) {
  const sign = v > 0 ? "+" : v < 0 ? "−" : "";
  const abs = Math.abs(v);
  return `${sign}$${abs < 100 ? abs.toFixed(2) : abs.toFixed(0)}`;
}

// Open and flip start exposure, close and trim give it back. Colouring by that
// rather than by long/short keeps the ledger readable as a sequence of decisions.
const ACTION_STYLE: Record<TradeAction, string> = {
  open: "border-emerald-400/25 bg-emerald-400/5 text-emerald-400",
  add: "border-emerald-400/25 bg-emerald-400/5 text-emerald-400",
  trim: "border-amber-400/25 bg-amber-400/5 text-amber-300",
  close: "border-edge bg-edge/40 text-muted",
  flip: "border-accent/30 bg-accent/5 text-accent",
};

/** Average entry of the open position, restepped when the vault adds to it.
 *
 * Only added exposure moves the entry: trimming or holding leaves it where it
 * was, and a flip or a move to cash starts a fresh one. Without this the price
 * chart shows where the coin went but not the level the vault actually took it
 * at, which is the only thing that says whether the position is working. */
function withEntry(history: StrategyHistoryPoint[]) {
  let held = 0;
  let entry: number | null = null;
  return history.map((point) => {
    const target = point.target_allocation;
    if (target === 0) {
      held = 0;
      entry = null;
    } else if (held === 0 || Math.sign(target) !== Math.sign(held)) {
      held = target;
      entry = point.price;
    } else if (Math.abs(target) > Math.abs(held) && entry !== null) {
      const added = Math.abs(target) - Math.abs(held);
      entry = (entry * Math.abs(held) + point.price * added) / Math.abs(target);
      held = target;
    } else {
      held = target;
    }
    return { ...point, entry };
  });
}

// The vault's average entry is derived on our own snapshot timeline; the price
// chart runs on the (denser) candle timeline. Map the entry in effect at each
// candle by a step lookup, so the overlay stays correct against real OHLC.
type EntryMark = { ts: number; entry: number | null };

function entryMarks(entered: { timestamp: string; entry: number | null }[]): EntryMark[] {
  return entered
    .map((p) => ({ ts: parseApiTime(p.timestamp), entry: p.entry }))
    .sort((a, b) => a.ts - b.ts);
}

function entryAt(marks: EntryMark[], ts: number): number | null {
  let value: number | null = null;
  for (const m of marks) {
    if (m.ts <= ts) value = m.entry;
    else break;
  }
  return value;
}

function pnlOver(history: StrategyHistoryPoint[], hours: number | null): number | null {
  if (history.length < 2) return null;
  const last = history[history.length - 1];
  if (hours === null) {
    const first = history[0];
    return first.nav > 0 ? (last.nav / first.nav - 1) * 100 : null;
  }
  const cutoff = parseApiTime(last.timestamp) - hours * 3600_000;
  const base = history.find((p) => parseApiTime(p.timestamp) >= cutoff);
  // No datapoint that old yet: report nothing rather than silently measure a
  // shorter window and label it "7D".
  if (!base || base === last || parseApiTime(history[0].timestamp) > cutoff) return null;
  return base.nav > 0 ? (last.nav / base.nav - 1) * 100 : null;
}

function DetailContent() {
  const id = Number(useSearchParams().get("id"));
  const [detail, setDetail] = useState<StrategyDetail | null>(null);
  const [candles, setCandles] = useState<StrategyCandles | null>(null);
  const [error, setError] = useState(false);
  const [priceRange, setPriceRange] = useState<Range>("7D");
  const [navRange, setNavRange] = useState<Range>("All");

  useEffect(() => {
    if (!Number.isFinite(id) || id <= 0) return;
    api.strategyDetail(id).then(setDetail).catch(() => setError(true));
  }, [id]);

  // Refetch candles when the range changes so each window uses an interval that
  // keeps candle count readable. A failure just leaves the price panel empty —
  // it never blocks the rest of the page.
  useEffect(() => {
    if (!Number.isFinite(id) || id <= 0) return;
    const { days, interval } = RANGE_FETCH[priceRange];
    api.strategyCandles(id, days, interval).then(setCandles).catch(() => {});
  }, [id, priceRange]);

  const entered = useMemo(() => withEntry(detail?.history ?? []), [detail]);

  // Real OHLC candles (server falls back to our tick prices for coins Hyperliquid
  // doesn't list), with the entry overlay stepped onto the candle timeline. The
  // fetch is already range-scoped, so no client-side windowing here. Declared with
  // the other hooks, before any early return, so hook order stays stable.
  const priceRows = useMemo(() => {
    const cs = candles?.candles ?? [];
    if (!cs.length)
      return [] as {
        label: string;
        open: number; high: number; low: number; close: number;
        range: [number, number]; entry: number | null;
      }[];
    const marks = entryMarks(entered);
    const intraday = priceRange === "1D";
    return cs.map((c) => {
      const ts = parseApiTime(c.timestamp);
      return {
        label: intraday
          ? new Date(ts).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" })
          : new Date(ts).toLocaleDateString(undefined, { month: "short", day: "numeric" }),
        open: c.open, high: c.high, low: c.low, close: c.close,
        range: [c.low, c.high] as [number, number],
        entry: entryAt(marks, ts),
      };
    });
  }, [candles, entered, priceRange]);

  const clip = (range: Range) => {
    const hours = RANGE_HOURS[range];
    let rows = entered;
    if (hours !== null && entered.length) {
      const cutoff = parseApiTime(entered[entered.length - 1].timestamp) - hours * 3600_000;
      const window = entered.filter((p) => parseApiTime(p.timestamp) >= cutoff);
      if (window.length > 1) rows = window;
    }
    // A day of half-hourly marks all carry the same date, so short ranges label
    // by clock time instead.
    const intraday = range === "1D";
    return rows.map((p) => ({
      ...p,
      label: intraday
        ? new Date(parseApiTime(p.timestamp)).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" })
        : new Date(parseApiTime(p.timestamp)).toLocaleDateString(undefined, { month: "short", day: "numeric" }),
    }));
  };
  const full = clip("All");

  if (!Number.isFinite(id) || id <= 0)
    return (
      <Shell>
        <p className="text-sm text-muted">
          No vault selected. <Link href="/vaults" className="text-accent underline">Back to vaults</Link>
        </p>
      </Shell>
    );
  if (error) return <Shell><State text="Couldn’t reach the server. Reconnecting…" /></Shell>;
  if (!detail) return <Shell><Loading /></Shell>;

  const s = detail.strategy;
  const latest = full[full.length - 1] ?? null;
  const exposure = Math.abs(s.current_allocation) * 100;
  const side = s.current_allocation > 0 ? "long" : s.current_allocation < 0 ? "short" : "cash";
  const longs = detail.drivers.filter((d) => d.side === "long").length;
  const cohortNotional = detail.drivers.reduce((sum, d) => sum + d.notional_usd, 0);
  const acting = s.effective_voices >= s.min_effective_voices;
  const rawSignal = latest?.raw_verdict ?? 0;
  const signalSide = rawSignal > 0 ? "Long" : rawSignal < 0 ? "Short" : "Flat";
  const low = latest?.confidence_low ?? s.confidence_low ?? 0;
  const high = latest?.confidence_high ?? s.confidence_high ?? 0;
  const confidenceLabel =
    low > 0 || high < 0
      ? Math.abs(high - low) < 0.35 ? "High" : "Moderate"
      : "Low";

  const spotPrice = candles?.candles.length
    ? candles.candles[candles.candles.length - 1].close
    : latest?.price ?? null;
  const priceChange =
    priceRows.length > 1 && priceRows[0].open > 0
      ? (priceRows[priceRows.length - 1].close / priceRows[0].open - 1) * 100
      : null;

  const navRows = clip(navRange);
  const vaultRet =
    navRows.length > 1 && navRows[0].nav > 0
      ? (navRows[navRows.length - 1].nav / navRows[0].nav - 1) * 100
      : 0;
  const holdRet =
    navRows.length > 1 && navRows[0].hold_nav > 0
      ? (navRows[navRows.length - 1].hold_nav / navRows[0].hold_nav - 1) * 100
      : 0;

  return (
    <Shell>
      <Link href="/vaults" className="font-mono text-[11px] uppercase tracking-wider text-muted hover:text-ink">
        ← Vaults
      </Link>

      <section className="mt-3">
        <div className="flex items-center gap-2">
          <h1 className="text-xl font-bold leading-none text-ink">{s.coin} vault</h1>
          <span className="rounded border border-amber-400/25 bg-amber-400/5 px-1.5 py-0.5 font-mono text-[10px] uppercase tracking-wider text-amber-300">
            {s.paper ? "Paper" : s.status.replace("_", " ")}
          </span>
        </div>
        <div className="mt-1 font-mono text-[11px] text-muted">{s.name}</div>

        {/* Exposure reads as a split because the rest is cash, not idle capital. */}
        <div className="mt-4 flex items-center gap-3">
          <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-edge">
            <div
              className={`h-full ${side === "long" ? "bg-emerald-400" : side === "short" ? "bg-rose-400" : "bg-muted/40"}`}
              style={{ width: `${Math.max(exposure, 1)}%` }}
            />
          </div>
          <div className="shrink-0 font-mono text-[11px] text-muted">
            <span className={side === "cash" ? "text-muted" : "text-ink"}>
              {exposure.toFixed(0)}% {side}
            </span>
            {" · "}
            {(100 - exposure).toFixed(0)}% USD
          </div>
        </div>

        <div className="mt-4 flex flex-wrap items-center gap-x-5 gap-y-1.5">
          <span className="font-mono text-[10px] uppercase tracking-wider text-muted/70">Vault PnL</span>
          {(["1D", "7D", "All"] as const).map((r) => {
            const v = pnlOver(detail.history, RANGE_HOURS[r]);
            return (
              <span key={r} className="flex items-baseline gap-1.5">
                <span className="font-mono text-[10px] uppercase tracking-wider text-muted/70">{r}</span>
                <span className={`font-mono text-sm font-semibold tabular-nums ${v === null ? "text-muted" : tone(v)}`}>
                  {v === null ? "—" : pct(v)}
                </span>
              </span>
            );
          })}
        </div>
      </section>

      <div className="mt-4 rounded-xl border border-dashed border-edge bg-card/50 px-4 py-3 text-center font-mono text-[11px] uppercase tracking-wider text-muted">
        Deposits closed · paper only
      </div>

      <Panel title="Signal quality">
        <dl className="grid gap-x-6 gap-y-2.5 font-mono text-xs sm:grid-cols-2">
          <Row label="Signal" value={`${signalSide} ${(Math.abs(rawSignal) * 100).toFixed(0)}%`} />
          <Row label="Confidence" value={`${confidenceLabel} [${(low * 100).toFixed(0)}%, ${(high * 100).toFixed(0)}%]`} />
          <Row label="Independent clusters" value={`${(s.independent_clusters ?? s.effective_voices).toFixed(1)}`} />
          <Row label="Qualifying wallets" value={`${s.contributing_wallets}`} />
          <Row label="Data coverage" value={`${((s.data_coverage ?? 0) * 100).toFixed(0)}%`} />
          <Row label="Exposure visibility" value={`${((s.visibility_confidence ?? 0) * 100).toFixed(0)}%`} />
          <Row label="Signal age" value={duration(s.signal_age_seconds)} />
          <Row label="Expected crossing cost" value={`${(s.expected_cost_bps ?? 0).toFixed(1)} bps`} />
          <Row label="Decision" value={(s.signal_reason ?? "no_signal").replaceAll("_", " ")} />
          <Row label="Model" value={s.model_version ?? "vault-signal-v2.0"} />
        </dl>
      </Panel>

      <Panel
        title={`${s.coin} price`}
        right={<RangeTabs value={priceRange} onChange={setPriceRange} options={["1D", "7D", "30D", "All"]} />}
      >
        <div className="mb-2 flex items-baseline gap-2.5">
          <span className="font-mono text-lg font-bold tabular-nums text-ink">
            {spotPrice !== null ? price(spotPrice) : "—"}
          </span>
          {priceChange !== null ? (
            <span className={`font-mono text-xs tabular-nums ${tone(priceChange)}`}>{pct(priceChange)}</span>
          ) : null}
        </div>
        <Chart rows={priceRows} empty="Not enough history yet.">
          <ComposedChart data={priceRows}>
            <CartesianGrid stroke="#202022" vertical={false} />
            <XAxis dataKey="label" stroke="#82828c" tick={{ fontSize: 10 }} minTickGap={28} />
            <YAxis
              stroke="#82828c"
              tick={{ fontSize: 10 }}
              width={54}
              domain={[(min: number) => min * 0.998, (max: number) => max * 1.002]}
            />
            <Tooltip content={<CandleTooltip />} />
            {/* dataKey spans [low, high]; the shape draws the wick over that range
                and the open→close body inside it. */}
            <Bar dataKey="range" shape={<Candle />} isAnimationActive={false} />
            <Line
              type="stepAfter"
              dataKey="entry"
              stroke="#e5e7eb"
              strokeWidth={1}
              strokeDasharray="4 3"
              dot={false}
              connectNulls={false}
              isAnimationActive={false}
              name="Entry"
            />
          </ComposedChart>
        </Chart>
      </Panel>

      <Panel title="Positioning over time">
        <Chart rows={full} empty="Not enough history yet." height={140}>
          <AreaChart data={full}>
            <CartesianGrid stroke="#202022" vertical={false} />
            <XAxis dataKey="label" stroke="#82828c" tick={{ fontSize: 10 }} minTickGap={28} />
            <YAxis stroke="#82828c" tick={{ fontSize: 10 }} domain={[-1, 1]} ticks={[-1, 0, 1]} width={54} />
            <Tooltip contentStyle={TOOLTIP} />
            <ReferenceLine y={0} stroke="#3a3a3e" />
            <Area
              type="stepAfter"
              dataKey="target_allocation"
              stroke="#ef5ca1"
              fill="#ef5ca1"
              fillOpacity={0.16}
              name="Allocation"
            />
          </AreaChart>
        </Chart>
        <Caption>+1 fully long · 0 cash · −1 fully short</Caption>
      </Panel>

      {/* Frontend and API deploy separately; tolerate an API that predates the
          trades field rather than crashing the whole page on it. */}
      <TradeLedger trades={detail.trades ?? []} coin={s.coin} />

      <Panel
        title={`Vault vs. holding ${s.coin}`}
        right={<RangeTabs value={navRange} onChange={setNavRange} options={["1D", "7D", "All"]} />}
      >
        <div className="mb-2 flex flex-wrap gap-x-5 gap-y-1 font-mono text-xs tabular-nums">
          <span className={tone(vaultRet)}>Vault {pct(vaultRet)}</span>
          <span className={tone(holdRet)}>Hold {pct(holdRet)}</span>
          <span className={tone(vaultRet - holdRet)}>Diff {pct(vaultRet - holdRet)}</span>
        </div>
        <Chart rows={navRows} empty="Not enough history yet.">
          <LineChart data={navRows}>
            <CartesianGrid stroke="#202022" vertical={false} />
            <XAxis dataKey="label" stroke="#82828c" tick={{ fontSize: 10 }} minTickGap={28} />
            <YAxis stroke="#82828c" tick={{ fontSize: 10 }} domain={["auto", "auto"]} width={54} />
            <Tooltip contentStyle={TOOLTIP} />
            <Line type="monotone" dataKey="nav" stroke="#ef5ca1" strokeWidth={2} dot={false} name="Vault" />
            <Line type="monotone" dataKey="hold_nav" stroke="#82828c" strokeWidth={1.5} dot={false} name="Hold" />
          </LineChart>
        </Chart>
      </Panel>

      <Panel title="Who's driving it">
        {detail.drivers.length === 0 ? (
          <p className="py-6 text-center text-sm text-muted">No wallets positioned yet.</p>
        ) : (
          <div className="divide-y divide-edge">
            {detail.drivers.map((d) => (
              <div key={d.wallet_id} className="grid grid-cols-[1fr_auto_auto] items-center gap-4 py-2.5">
                <div className="min-w-0">
                  <div className="truncate font-mono text-xs text-ink">{d.label || short(d.address)}</div>
                  <div className="mt-0.5 font-mono text-[11px] text-muted">
                    {d.conviction.toFixed(1)}× book · {usd(d.notional_usd)} · {((d.score_confidence ?? 0) * 100).toFixed(0)}% evidence
                  </div>
                </div>
                <span className="font-mono text-xs tabular-nums text-muted" title="Copyability score">
                  {(d.copyability_score ?? d.skill_score).toFixed(0)}
                </span>
                <span
                  className={`w-12 rounded border px-1.5 py-0.5 text-center font-mono text-[10px] uppercase tracking-wider ${
                    d.side === "long"
                      ? "border-emerald-400/25 bg-emerald-400/5 text-emerald-400"
                      : "border-rose-400/25 bg-rose-400/5 text-rose-400"
                  }`}
                >
                  {d.side}
                </span>
              </div>
            ))}
          </div>
        )}
      </Panel>

      <Panel title="Stats">
        <dl className="space-y-2.5 font-mono text-xs">
          <Row label="Qualifying wallets positioned" value={`${detail.drivers.length} (${longs} long / ${detail.drivers.length - longs} short)`} />
          <Row
            label="Effective voices"
            value={`${s.effective_voices.toFixed(1)} (acts only above ${s.min_effective_voices.toFixed(0)})`}
            valueClass={acting ? "text-ink" : "text-muted"}
          />
          <Row label="Cohort notional" value={usd(cohortNotional)} />
          <Row label="Execution fee" value={`${(s.fees.execution_fee_bps / 100).toFixed(2)}%`} />
          <Row label="Performance fee" value={`${(s.fees.performance_fee_bps / 100).toFixed(1)}%`} />
          <Row label="Max drawdown" value={s.max_drawdown_pct > 0 ? `-${s.max_drawdown_pct.toFixed(2)}%` : "0.00%"} />
          <Row label="Updated" value={latest ? ago(latest.timestamp) : "—"} />
        </dl>
      </Panel>

    </Shell>
  );
}

/** Every paper trade the vault has taken, newest first.
 *
 * Derived server-side from the same snapshot history the charts run on, so the
 * ledger and the NAV line can never tell different stories. Realized PnL lands
 * only on the legs that gave exposure back — trims, closes and the closing half
 * of a flip; opens and adds show a dash rather than a misleading zero. */
function TradeLedger({ trades, coin }: { trades: StrategyTrade[]; coin: string }) {
  const [expanded, setExpanded] = useState(false);
  const SHOWN = 12;

  const realized = trades.reduce((sum, t) => sum + t.realized_pnl_usd, 0);
  const costs = trades.reduce((sum, t) => sum + t.execution_cost_usd, 0);
  const rows = expanded ? trades : trades.slice(0, SHOWN);

  return (
    <Panel
      title="Trade history"
      right={
        <span className="font-mono text-[10px] uppercase tracking-wider text-muted">
          {trades.length} {trades.length === 1 ? "trade" : "trades"}
        </span>
      }
    >
      {trades.length === 0 ? (
        <p className="py-6 text-center text-sm text-muted">
          No trades yet — the vault has never left cash.
        </p>
      ) : (
        <>
          <div className="mb-3 flex flex-wrap gap-x-5 gap-y-1 font-mono text-xs tabular-nums">
            <span className={tone(realized)}>Realized {signedUsd(realized)}</span>
            <span className="text-muted">Costs −${costs.toFixed(2)}</span>
            <span className="text-muted">on a $100 book</span>
          </div>

          <div className="divide-y divide-edge">
            {rows.map((t) => {
              const when = stamp(t.timestamp);
              // Reducing legs realize; opens and adds do not, and printing $0.00
              // for them would read as a scratch rather than "nothing closed".
              const realizes = t.action === "trim" || t.action === "close" || t.action === "flip";
              return (
                <div
                  key={`${t.timestamp}-${t.action}`}
                  className="grid grid-cols-[auto_1fr_auto] items-center gap-3 py-2.5 sm:grid-cols-[auto_auto_1fr_auto]"
                >
                  <div className="font-mono text-[11px] leading-tight text-muted">
                    <div className="text-ink/80">{when.date}</div>
                    <div>{when.time}</div>
                  </div>

                  <span
                    className={`w-12 rounded border px-1.5 py-0.5 text-center font-mono text-[10px] uppercase tracking-wider ${ACTION_STYLE[t.action]}`}
                  >
                    {t.action}
                  </span>

                  <div className="min-w-0 font-mono text-[11px] leading-tight">
                    <div className="truncate text-ink">
                      {t.side === "buy" ? "Bought" : "Sold"} {(Math.abs(t.delta_allocation) * 100).toFixed(0)}% @ {price(t.price)}
                    </div>
                    <div className="truncate text-muted">
                      {fmtAlloc(t.from_allocation)} → {fmtAlloc(t.to_allocation)}
                      {t.entry_price !== null ? ` · entry ${price(t.entry_price)}` : ""}
                    </div>
                  </div>

                  <div className="text-right font-mono text-[11px] leading-tight tabular-nums">
                    <div className={realizes ? tone(t.realized_pnl_usd) : "text-muted"}>
                      {realizes ? signedUsd(t.realized_pnl_usd) : "—"}
                    </div>
                    <div className="text-muted">{usd(t.notional_usd)} {coin}</div>
                  </div>
                </div>
              );
            })}
          </div>

          {trades.length > SHOWN ? (
            <button
              onClick={() => setExpanded((v) => !v)}
              className="mt-3 w-full rounded border border-edge py-1.5 font-mono text-[10px] uppercase tracking-wider text-muted hover:text-ink"
            >
              {expanded ? "Show less" : `Show all ${trades.length}`}
            </button>
          ) : null}

          <Caption>Paper fills marked at the tick price · realized PnL vs. average entry</Caption>
        </>
      )}
    </Panel>
  );
}

/** Allocation as a signed side, e.g. "42% long", "cash". */
function fmtAlloc(v: number) {
  if (v === 0) return "cash";
  return `${(Math.abs(v) * 100).toFixed(0)}% ${v > 0 ? "long" : "short"}`;
}

const TOOLTIP = { background: "#121214", border: "1px solid #202022", fontSize: 11 } as const;

const CANDLE_UP = "#34d399"; // emerald-400
const CANDLE_DOWN = "#f43f5e"; // rose-500

// A single OHLC candle. Recharts gives us the bar box for the [low, high] range
// (y = pixel of high, y + height = pixel of low); we linearly map open and close
// into that box to draw the body, and stroke the full range as the wick.
interface CandleProps {
  x?: number;
  width?: number;
  y?: number;
  height?: number;
  payload?: { open: number; high: number; low: number; close: number };
}

function Candle({ x = 0, width = 0, y = 0, height = 0, payload }: CandleProps) {
  if (!payload) return null;
  const { open, high, low, close } = payload;
  const span = high - low;
  const yFor = (v: number) => (span > 0 ? y + ((high - v) / span) * height : y + height / 2);
  const color = close >= open ? CANDLE_UP : CANDLE_DOWN;
  const top = yFor(Math.max(open, close));
  const bodyH = Math.max(1, yFor(Math.min(open, close)) - top);
  const cx = x + width / 2;
  const bodyW = Math.max(1.5, Math.min(width * 0.7, 14));
  return (
    <g>
      <line x1={cx} x2={cx} y1={y} y2={y + height} stroke={color} strokeWidth={1} />
      <rect x={cx - bodyW / 2} y={top} width={bodyW} height={bodyH} fill={color} />
    </g>
  );
}

interface CandleTooltipProps {
  active?: boolean;
  payload?: { payload: { label: string; open: number; high: number; low: number; close: number; entry: number | null } }[];
}

function CandleTooltip({ active, payload }: CandleTooltipProps) {
  if (!active || !payload?.length) return null;
  const p = payload[0].payload;
  const up = p.close >= p.open;
  return (
    <div className="rounded border border-edge bg-[#121214] px-2 py-1.5 font-mono text-[10px] leading-relaxed">
      <div className="text-muted">{p.label}</div>
      <div style={{ color: up ? CANDLE_UP : CANDLE_DOWN }}>
        O {price(p.open)} · H {price(p.high)} · L {price(p.low)} · C {price(p.close)}
      </div>
      {p.entry != null ? <div className="text-ink/80">entry {price(p.entry)}</div> : null}
    </div>
  );
}

export default function VaultDetailPage() {
  return (
    <Suspense fallback={<Shell><Loading /></Shell>}>
      <DetailContent />
    </Suspense>
  );
}

function Shell({ children }: { children: React.ReactNode }) {
  return <div className="mx-auto max-w-[820px] px-4 py-6">{children}</div>;
}

function Panel({ title, right, children }: { title: string; right?: React.ReactNode; children: React.ReactNode }) {
  return (
    <section className="mt-4 rounded-xl border border-edge bg-card p-4">
      <div className="mb-3 flex items-center justify-between gap-3">
        <div className="font-mono text-[11px] uppercase tracking-wider text-muted">{title}</div>
        {right}
      </div>
      {children}
    </section>
  );
}

function RangeTabs({ value, onChange, options }: { value: Range; onChange: (r: Range) => void; options: Range[] }) {
  return (
    <div className="flex gap-1">
      {options.map((option) => (
        <button
          key={option}
          onClick={() => onChange(option)}
          className={`rounded px-1.5 py-0.5 font-mono text-[10px] uppercase tracking-wider ${
            option === value ? "bg-edge text-ink" : "text-muted hover:text-ink"
          }`}
        >
          {option}
        </button>
      ))}
    </div>
  );
}

function Chart({
  rows, empty, height = 200, children,
}: {
  rows: unknown[]; empty: string; height?: number; children: React.ReactElement;
}) {
  if (rows.length < 2) {
    return (
      <div className="flex items-center justify-center text-center text-sm text-muted" style={{ height }}>
        {empty}
      </div>
    );
  }
  return (
    <div style={{ height }}>
      <ResponsiveContainer width="100%" height="100%">
        {children}
      </ResponsiveContainer>
    </div>
  );
}

function Caption({ children }: { children: React.ReactNode }) {
  return <div className="mt-2 font-mono text-[10px] text-muted/70">{children}</div>;
}

function Row({ label, value, valueClass = "text-ink" }: { label: string; value: string; valueClass?: string }) {
  return (
    <div className="flex justify-between gap-3">
      <dt className="text-muted">{label}</dt>
      <dd className={`tabular-nums ${valueClass}`}>{value}</dd>
    </div>
  );
}

function State({ text }: { text: string }) {
  return <div className="rounded-xl border border-edge bg-card p-10 text-center text-sm text-muted">{text}</div>;
}
