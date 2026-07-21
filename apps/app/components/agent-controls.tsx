"use client";

import { useState } from "react";

import type { AgentControls } from "@/lib/types";

/** The small set of optional controls from §5.
 *
 * Every numeric field here is a *ceiling*, enforced server-side by the route
 * validator — a proposed strategy that exceeds one is marked invalid and cannot
 * be approved. Nothing in this panel is advisory.
 */
function AgentControlsPanel({
  controls, onSave, busy,
}: {
  controls: AgentControls;
  onSave: (next: AgentControls) => void;
  busy: boolean;
}) {
  const [draft, setDraft] = useState<AgentControls>(controls);
  const set = <K extends keyof AgentControls>(key: K, value: AgentControls[K]) =>
    setDraft((prev) => ({ ...prev, [key]: value }));

  const dirty = JSON.stringify(draft) !== JSON.stringify(controls);

  return (
    <div className="space-y-4 rounded-lg border border-edge bg-card p-4">
      <div>
        <h3 className="text-sm font-semibold text-ink">Controls</h3>
        <p className="mt-0.5 text-[11px] text-muted">
          Hard limits. A route that exceeds any of these fails validation and cannot be approved.
        </p>
      </div>

      <Choice
        label="Risk level"
        value={draft.risk_level}
        options={["conservative", "balanced", "aggressive"]}
        onChange={(v) => set("risk_level", v as AgentControls["risk_level"])}
      />
      <Choice
        label="Direction"
        value={draft.direction}
        options={["long_only", "short_only", "long_short"]}
        labels={{ long_only: "Long only", short_only: "Short only", long_short: "Long / short" }}
        onChange={(v) => set("direction", v as AgentControls["direction"])}
      />
      <Choice
        label="Trade frequency"
        value={draft.trade_frequency}
        options={["low", "medium", "high"]}
        onChange={(v) => set("trade_frequency", v as AgentControls["trade_frequency"])}
      />

      <Slider
        label="Maximum leverage"
        value={draft.max_leverage ?? 1}
        min={1} max={10} step={0.5} format={(v) => `${v}×`}
        onChange={(v) => set("max_leverage", v)}
      />
      <Slider
        label="Capital per trade"
        value={draft.per_trade_fraction ?? 0.02}
        min={0.005} max={0.5} step={0.005} format={(v) => `${(v * 100).toFixed(1)}%`}
        onChange={(v) => set("per_trade_fraction", v)}
      />
      <Slider
        label="Daily loss limit"
        value={draft.max_daily_loss_pct ?? 0.05}
        min={0.01} max={0.25} step={0.01} format={(v) => `${(v * 100).toFixed(0)}%`}
        onChange={(v) => set("max_daily_loss_pct", v)}
      />
      <Slider
        label="Maximum drawdown"
        value={draft.max_drawdown_pct ?? 0.2}
        min={0.05} max={0.5} step={0.01} format={(v) => `${(v * 100).toFixed(0)}%`}
        onChange={(v) => set("max_drawdown_pct", v)}
      />

      <div className="space-y-2 border-t border-edge pt-3">
        <Toggle label="Use wallet signals" value={draft.use_wallet_signals ?? true}
          onChange={(v) => set("use_wallet_signals", v)} />
        <Toggle label="Use market signals" value={draft.use_market_signals ?? true}
          onChange={(v) => set("use_market_signals", v)} />
        <Toggle label="Use news" value={draft.use_news ?? false}
          onChange={(v) => set("use_news", v)}
          note="Not collected yet — routes needing it will be marked unsupported." />
        <Toggle label="Consult other agents" value={draft.consult_other_agents ?? false}
          onChange={(v) => set("consult_other_agents", v)} note="Arrives with the agent network." />
        <Toggle label="Require my approval for each trade" value={draft.require_trade_approval ?? true}
          onChange={(v) => set("require_trade_approval", v)} />
      </div>

      <button
        type="button"
        disabled={!dirty || busy}
        onClick={() => onSave(draft)}
        className="w-full rounded-md border border-edge bg-panel px-3 py-2 text-sm text-ink transition-colors hover:border-accent/50 disabled:cursor-not-allowed disabled:opacity-40"
      >
        {busy ? "Applying…" : dirty ? "Apply controls" : "No changes"}
      </button>
      {dirty && (
        <p className="text-[11px] text-muted">
          Applying creates a new profile version. Existing routes keep their current
          specification until you regenerate or revise them.
        </p>
      )}
    </div>
  );
}

function Choice({
  label, value, options, labels, onChange,
}: {
  label: string; value?: string; options: string[];
  labels?: Record<string, string>; onChange: (v: string) => void;
}) {
  return (
    <div>
      <div className="mb-1.5 text-[11px] uppercase tracking-wide text-muted">{label}</div>
      <div className="flex gap-1">
        {options.map((option) => (
          <button
            key={option}
            type="button"
            onClick={() => onChange(option)}
            className={`flex-1 rounded-md border px-2 py-1.5 text-xs capitalize transition-colors ${
              value === option
                ? "border-accent/60 bg-accent/10 text-ink"
                : "border-edge bg-panel text-muted hover:text-ink"
            }`}
          >
            {labels?.[option] ?? option.replace(/_/g, " ")}
          </button>
        ))}
      </div>
    </div>
  );
}

function Slider({
  label, value, min, max, step, format, onChange,
}: {
  label: string; value: number; min: number; max: number; step: number;
  format: (v: number) => string; onChange: (v: number) => void;
}) {
  return (
    <div>
      <div className="mb-1 flex items-baseline justify-between">
        <span className="text-[11px] uppercase tracking-wide text-muted">{label}</span>
        <span className="text-xs tabular-nums text-ink">{format(value)}</span>
      </div>
      <input
        type="range" min={min} max={max} step={step} value={value}
        onChange={(e) => onChange(Number(e.target.value))}
        aria-label={label}
        className="w-full accent-accent"
      />
    </div>
  );
}

function Toggle({
  label, value, onChange, note,
}: { label: string; value: boolean; onChange: (v: boolean) => void; note?: string }) {
  return (
    <label className="flex cursor-pointer items-start gap-2 text-sm text-ink">
      <input
        type="checkbox" checked={value} onChange={(e) => onChange(e.target.checked)}
        className="mt-0.5 accent-accent"
      />
      <span>
        {label}
        {note && <span className="block text-[11px] text-muted">{note}</span>}
      </span>
    </label>
  );
}

export { AgentControlsPanel };
