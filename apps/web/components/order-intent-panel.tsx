"use client";

// Order ticket (V3). A pre-trade model, not an order. The trader sets side, size,
// leverage and hold; the backend returns margin, slippage off the live book,
// funding over the hold, a liquidation mark and clip-vs-OI. Routing only: the CTA
// hands off to the venue's own book. No custody, no order placement.

import { useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import type { OrderPreview } from "@/lib/types";
import { fmtNum, fmtPrice, fmtUsd } from "@/lib/format";
import { TradeButton } from "./trade-button";

const HOLD_PRESETS = [
  { label: "8h", hours: 8 },
  { label: "1d", hours: 24 },
  { label: "3d", hours: 72 },
  { label: "7d", hours: 168 },
];

// Trim a converted size to a sensible precision for the input box.
function trimSize(n: number): string {
  if (!Number.isFinite(n) || n <= 0) return "";
  return String(Number(n.toPrecision(6)));
}

// One label/value row in the ticket readout.
function Row({
  label,
  value,
  sub,
  tone = "ink",
}: {
  label: string;
  value: string;
  sub?: string;
  tone?: "ink" | "up" | "down";
}) {
  const color = tone === "up" ? "text-emerald-400" : tone === "down" ? "text-rose-400" : "text-ink";
  return (
    <div className="flex items-baseline justify-between gap-3 py-1.5">
      <span className="font-mono text-[11px] uppercase tracking-wider text-muted/70">{label}</span>
      <span className="text-right">
        <span className={`font-mono text-[13px] font-medium tabular-nums ${color}`}>{value}</span>
        {sub ? <span className="ml-1.5 font-mono text-[10px] tabular-nums text-muted/60">{sub}</span> : null}
      </span>
    </div>
  );
}

export function OrderIntentPanel({
  marketId,
  venue,
  baseAsset,
  referencePrice,
}: {
  marketId: string;
  venue: string;
  baseAsset: string;
  referencePrice: number | null;
}) {
  const [side, setSide] = useState<"long" | "short">("long");
  const [unit, setUnit] = useState<"usd" | "base">("usd");
  const [size, setSize] = useState<string>("10000");
  const [leverage, setLeverage] = useState<number>(5);
  const [holdingHours, setHoldingHours] = useState<number>(8);

  const [preview, setPreview] = useState<OrderPreview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const seq = useRef(0);

  // Switching units converts the amount at the reference price so the position
  // stays roughly constant, instead of reading "10000" USD as 10000 coins.
  function switchUnit(next: "usd" | "base") {
    if (next === unit) return;
    const n = Number(size);
    if (referencePrice && Number.isFinite(n) && n > 0) {
      setSize(trimSize(next === "base" ? n / referencePrice : n * referencePrice));
    }
    setUnit(next);
  }

  useEffect(() => {
    const n = Number(size);
    if (!Number.isFinite(n) || n <= 0) {
      setPreview(null);
      setError(null);
      return;
    }
    const id = ++seq.current;
    setLoading(true);
    const t = setTimeout(() => {
      api
        .orderPreview(marketId, {
          side,
          ...(unit === "usd" ? { size_usd: n } : { size_base: n }),
          leverage,
          holding_hours: holdingHours,
        })
        .then((p) => {
          if (id !== seq.current) return; // a newer request superseded this one
          setPreview(p);
          setError(null);
        })
        .catch(() => {
          if (id !== seq.current) return;
          setError("Could not price this clip. Adjust size or leverage.");
        })
        .finally(() => {
          if (id === seq.current) setLoading(false);
        });
    }, 300); // debounce typing / slider drag
    return () => clearTimeout(t);
  }, [marketId, side, unit, size, leverage, holdingHours]);

  const fundingCost = preview?.funding.cost_usd ?? null;
  const fundingValue =
    fundingCost == null
      ? "n/a"
      : `${fundingCost > 0 ? "−" : fundingCost < 0 ? "+" : ""}${fmtUsd(Math.abs(fundingCost))}`;
  const slip = preview?.slippage;
  const slipValue = slip?.slippage_bps == null ? "n/a" : `${fmtNum(slip.slippage_bps, 1)} bps`;
  const oiPct = preview?.open_interest_context.notional_vs_oi_pct ?? null;

  const isLong = side === "long";
  const accentRing = isLong ? "focus:border-emerald-400/50" : "focus:border-rose-400/50";

  return (
    <section className="rounded-xl border border-edge bg-card p-3.5">
      <div className="flex items-center justify-between">
        <h2 className="font-mono text-[11px] font-semibold uppercase tracking-wider text-muted">
          Order ticket
        </h2>
        <span className="font-mono text-[9px] uppercase tracking-wider text-muted/60">
          Model · no execution
        </span>
      </div>

      {/* Side */}
      <div className="mt-3 grid grid-cols-2 gap-2">
        {(["long", "short"] as const).map((s) => {
          const active = side === s;
          const tone = s === "long" ? "emerald" : "rose";
          return (
            <button
              key={s}
              onClick={() => setSide(s)}
              aria-pressed={active}
              className={`rounded-lg py-2 font-mono text-[13px] font-semibold uppercase tracking-wide transition-colors ${
                active
                  ? tone === "emerald"
                    ? "bg-emerald-500/15 text-emerald-300 ring-1 ring-emerald-400/40"
                    : "bg-rose-500/15 text-rose-300 ring-1 ring-rose-400/40"
                  : "border border-edge text-muted hover:text-ink"
              }`}
            >
              {s}
            </button>
          );
        })}
      </div>

      {/* Size + unit toggle */}
      <div className="mt-3">
        <div className="mb-1 flex items-center justify-between">
          <span className="font-mono text-[10px] uppercase tracking-wider text-muted/70">Size</span>
          <span className="flex overflow-hidden rounded border border-edge font-mono text-[10px]">
            {(["usd", "base"] as const).map((u) => (
              <button
                key={u}
                type="button"
                onClick={() => switchUnit(u)}
                aria-pressed={unit === u}
                className={`px-1.5 py-0.5 font-medium transition-colors ${
                  unit === u ? "bg-accent/15 text-accent" : "text-muted hover:text-ink"
                }`}
              >
                {u === "usd" ? "USD" : baseAsset}
              </button>
            ))}
          </span>
        </div>
        <input
          type="number"
          inputMode="decimal"
          min={0}
          value={size}
          onChange={(e) => setSize(e.target.value)}
          className={`w-full rounded-lg border border-edge bg-panel px-3 py-2 font-mono text-[15px] tabular-nums text-ink outline-none ${accentRing}`}
        />
      </div>

      {/* Leverage slider */}
      <div className="mt-3">
        <div className="mb-1.5 flex items-center justify-between">
          <span className="font-mono text-[10px] uppercase tracking-wider text-muted/70">Leverage</span>
          <span className="font-mono text-[13px] font-semibold tabular-nums text-ink">{leverage}×</span>
        </div>
        <input
          type="range"
          min={1}
          max={50}
          step={1}
          value={leverage}
          onChange={(e) => setLeverage(Number(e.target.value))}
          className="w-full accent-[#ef5ca1]"
        />
        <div className="mt-0.5 flex justify-between font-mono text-[9px] text-muted/50">
          <span>1×</span>
          <span>25×</span>
          <span>50×</span>
        </div>
      </div>

      {/* Hold */}
      <div className="mt-3">
        <div className="mb-1 font-mono text-[10px] uppercase tracking-wider text-muted/70">Hold</div>
        <div className="grid grid-cols-4 gap-1.5">
          {HOLD_PRESETS.map((h) => (
            <button
              key={h.label}
              onClick={() => setHoldingHours(h.hours)}
              aria-pressed={holdingHours === h.hours}
              className={`rounded-md border py-1.5 font-mono text-[12px] font-medium transition-colors ${
                holdingHours === h.hours
                  ? "border-accent/40 bg-accent/10 text-accent"
                  : "border-edge text-muted hover:text-ink"
              }`}
            >
              {h.label}
            </button>
          ))}
        </div>
      </div>

      {/* Low-confidence note: monochrome, not an alarm */}
      {preview?.low_confidence ? (
        <div className="mt-3 rounded-md border-l-2 border-muted/40 bg-panel/60 px-2.5 py-1.5 text-[11px] leading-snug text-muted">
          {preview.confidence_note || "Verify before routing."}
        </div>
      ) : null}

      {/* Readout */}
      <div className={`mt-3 border-t border-edge pt-1 ${loading ? "opacity-60" : ""}`}>
        {error ? (
          <div className="rounded-md border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-[12px] text-rose-300">
            {error}
          </div>
        ) : preview ? (
          <>
            <Row
              label="Notional"
              value={fmtUsd(preview.notional_usd)}
              sub={preview.base_size != null ? `${trimSize(preview.base_size)} ${baseAsset}` : undefined}
            />
            <Row label="Margin" value={fmtUsd(preview.margin_required_usd)} sub={`${leverage}×`} />
            <Row
              label="Est. fill"
              value={preview.estimated_entry_price != null ? fmtPrice(preview.estimated_entry_price) : "·"}
              sub={slip?.slippage_usd != null ? `${slipValue} · ${fmtUsd(slip.slippage_usd)}` : slipValue}
              tone={slip?.beyond_book ? "down" : "ink"}
            />
            <Row
              label={`Funding ${fmtNum(preview.holding_hours, 0)}h`}
              value={fundingValue}
              tone={fundingCost != null && fundingCost > 0 ? "down" : fundingCost != null && fundingCost < 0 ? "up" : "ink"}
            />
            <Row
              label="Liq. price"
              value={preview.liquidation.liquidation_price != null ? fmtPrice(preview.liquidation.liquidation_price) : "·"}
              sub={preview.liquidation.distance_pct != null ? `${fmtNum(preview.liquidation.distance_pct, 1)}% away` : "no leverage"}
              tone={preview.liquidation.liquidation_price != null ? "down" : "ink"}
            />
            <Row label="Clip vs OI" value={oiPct != null ? `${fmtNum(oiPct, 2)}%` : "n/a"} />
          </>
        ) : (
          <div className="py-2 text-[12px] text-muted">Set a size to price the clip.</div>
        )}
      </div>

      {/* Warnings */}
      {preview && preview.warnings.length > 0 ? (
        <div className="mt-2 flex flex-wrap gap-1.5">
          {preview.warnings.map((w) => (
            <span key={w} className="rounded border border-edge bg-panel/60 px-1.5 py-0.5 font-mono text-[10px] text-muted">
              {w}
            </span>
          ))}
        </div>
      ) : null}

      {/* Handoff */}
      <div className="mt-3">
        <TradeButton
          venue={preview?.venue ?? venue}
          tradeUrl={preview?.trade_url ?? null}
          isDeepLink={preview?.is_deep_link ?? false}
          stale={preview?.stale ?? false}
          className="w-full"
        />
        <p className="mt-2 font-mono text-[10px] leading-snug text-muted/70">
          {preview?.disclaimer ?? "Model output on cached book. Not an order, not advice."}
        </p>
      </div>
    </section>
  );
}
