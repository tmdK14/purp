"use client";

import { ArrowLeft, Bot, Check, ChevronDown, Loader2 } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { FormEvent, useMemo, useState } from "react";

import { ConnectWallet } from "@/components/connect-wallet";
import { api } from "@/lib/api";
import type { AgentControls } from "@/lib/types";
import { useWallet } from "@/lib/wallet";

type Risk = "conservative" | "balanced" | "aggressive";
type Direction = "long_only" | "short_only" | "long_short";
type Frequency = "low" | "medium" | "high";

const RISK_DEFAULTS: Record<Risk, Pick<AgentControls, "per_trade_fraction" | "max_daily_loss_pct" | "max_drawdown_pct">> = {
  conservative: { per_trade_fraction: 0.02, max_daily_loss_pct: 0.03, max_drawdown_pct: 0.10 },
  balanced: { per_trade_fraction: 0.05, max_daily_loss_pct: 0.05, max_drawdown_pct: 0.20 },
  aggressive: { per_trade_fraction: 0.10, max_daily_loss_pct: 0.10, max_drawdown_pct: 0.30 },
};

const PROGRESS = [
  "Creating identity",
  "Compiling strategy",
  "Running simulation",
  "Starting runtime",
];

export default function CreateAgentPage() {
  const router = useRouter();
  const { token, ready } = useWallet();
  const [name, setName] = useState("");
  const [markets, setMarkets] = useState("BTC, ETH");
  const [objective, setObjective] = useState("");
  const [risk, setRisk] = useState<Risk>("balanced");
  const [direction, setDirection] = useState<Direction>("long_short");
  const [frequency, setFrequency] = useState<Frequency>("medium");
  const [leverage, setLeverage] = useState(2);
  const [startingBalance, setStartingBalance] = useState(10_000);
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState(-1);
  const [error, setError] = useState("");
  const [createdId, setCreatedId] = useState<number | null>(null);

  const marketList = useMemo(
    () => Array.from(new Set(markets.split(/[,\s]+/).map((value) => value.trim().toUpperCase()).filter(Boolean))).slice(0, 8),
    [markets],
  );

  async function launch(event: FormEvent) {
    event.preventDefault();
    if (!token || busy || !name.trim() || !objective.trim() || marketList.length === 0) return;
    setBusy(true);
    setError("");
    setProgress(0);
    const attempt = `${Date.now()}-${Math.random().toString(36).slice(2, 9)}`;

    try {
      const controls: AgentControls = {
        risk_level: risk,
        trade_frequency: frequency,
        max_leverage: leverage,
        direction,
        venues: ["hyperliquid", "lighter"],
        use_market_signals: true,
        mode: "paper",
        ...RISK_DEFAULTS[risk],
      };
      const goal = [
        objective.trim(),
        `Trade only: ${marketList.join(", ")}.`,
        `Direction: ${direction.replaceAll("_", " ")}. Risk: ${risk}.`,
      ].join("\n\n");

      const agent = await api.createAgent(token, {
        name: name.trim(),
        goal_text: goal,
        controls,
        idempotency_key: `agent-${attempt}`,
      });
      setCreatedId(agent.id);

      setProgress(1);
      // Three are generated internally so validation can choose the first route
      // that has real data coverage. The user still launches once and sees one
      // selected strategy, not a route-comparison workflow.
      const routes = await api.generateRoutes(token, agent.id, 3);
      const route = routes.find((candidate) => candidate.validation_status !== "invalid");
      if (!route) throw new Error("No strategy could be validated against the available market data.");

      setProgress(2);
      const test = await api.testRoute(token, route.id, "historical");
      if (test.status !== "complete") throw new Error(test.error || "The strategy simulation did not complete.");
      await api.approveRoute(token, route.id);

      setProgress(3);
      const deployment = await api.deployAgent(token, agent.id, {
        mode: "paper",
        starting_equity_usd: Math.max(100, startingBalance || 10_000),
        idempotency_key: `runtime-${attempt}`,
      });
      // Make the launch feel alive immediately. The scheduled worker remains the
      // durable runtime; a failed first manual tick is non-fatal and will retry.
      await api.runDeploymentNow(token, deployment.id).catch(() => null);
      router.push(`/agents/?id=${agent.id}`);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "The agent could not be launched.");
      setBusy(false);
    }
  }

  return (
    <div className="mx-auto w-full max-w-[1050px] px-4 py-6 sm:py-8">
      <Link href="/" className="inline-flex items-center gap-1.5 text-xs text-muted hover:text-ink">
        <ArrowLeft className="size-3.5" /> Back to agents
      </Link>

      <div className="mt-5 grid gap-8 lg:grid-cols-[minmax(0,1fr)_310px]">
        <main>
          <h1 className="text-2xl font-semibold tracking-tight text-ink">Launch agent</h1>
          <p className="mt-1.5 text-sm text-muted">Give it an identity and a trading objective. Purp handles the strategy, simulation and paper runtime.</p>

          <form onSubmit={launch} className="mt-7 space-y-5">
            <Field label="Name" hint="32 characters max">
              <input value={name} onChange={(event) => setName(event.target.value.slice(0, 32))} placeholder="Agent name" className={INPUT} />
            </Field>

            <Field label="Markets" hint="Separate symbols with commas">
              <input value={markets} onChange={(event) => setMarkets(event.target.value)} placeholder="BTC, ETH, SOL" className={`${INPUT} font-mono uppercase`} />
            </Field>

            <Field label="Trading objective" hint="Plain language is enough">
              <textarea
                value={objective}
                onChange={(event) => setObjective(event.target.value)}
                rows={5}
                placeholder="Follow strong momentum when funding is still neutral. Exit when momentum breaks and never chase a large move."
                className={`${INPUT} min-h-32 resize-y py-3 leading-relaxed`}
              />
            </Field>

            <Field label="Risk" hint="Hard limits enforced by the runtime">
              <div className="grid grid-cols-3 gap-2">
                {(["conservative", "balanced", "aggressive"] as Risk[]).map((option) => (
                  <button
                    key={option}
                    type="button"
                    onClick={() => setRisk(option)}
                    className={`rounded-lg border px-3 py-2.5 text-left text-xs capitalize ${risk === option ? "border-accent/70 bg-accent/10 text-ink" : "border-edge bg-card text-muted hover:text-ink"}`}
                  >
                    {option}
                  </button>
                ))}
              </div>
            </Field>

            <Field label="Starting balance" hint="Simulated USD">
              <div className="relative">
                <span className="absolute left-3 top-1/2 -translate-y-1/2 text-sm text-muted">$</span>
                <input
                  type="number"
                  min={100}
                  max={10_000_000}
                  step={100}
                  value={startingBalance}
                  onChange={(event) => setStartingBalance(Number(event.target.value))}
                  className={`${INPUT} pl-7 tabular-nums`}
                />
              </div>
            </Field>

            <details className="group rounded-lg border border-edge bg-card">
              <summary className="flex cursor-pointer list-none items-center justify-between px-3.5 py-3 text-sm text-ink">
                Advanced
                <ChevronDown className="size-4 text-muted transition-transform group-open:rotate-180" />
              </summary>
              <div className="grid gap-4 border-t border-edge p-3.5 sm:grid-cols-3">
                <SmallSelect label="Direction" value={direction} onChange={(value) => setDirection(value as Direction)}>
                  <option value="long_short">Long & short</option>
                  <option value="long_only">Long only</option>
                  <option value="short_only">Short only</option>
                </SmallSelect>
                <SmallSelect label="Frequency" value={frequency} onChange={(value) => setFrequency(value as Frequency)}>
                  <option value="low">Low</option>
                  <option value="medium">Medium</option>
                  <option value="high">High</option>
                </SmallSelect>
                <SmallSelect label="Max leverage" value={String(leverage)} onChange={(value) => setLeverage(Number(value))}>
                  {[1, 2, 3, 4, 5].map((value) => <option key={value} value={value}>{value}×</option>)}
                </SmallSelect>
              </div>
            </details>

            {!token && ready ? (
              <div className="rounded-lg border border-edge bg-card p-3.5">
                <p className="text-xs text-muted">Connect once to own and manage the agent.</p>
                <div className="mt-2"><ConnectWallet compact /></div>
              </div>
            ) : (
              <button
                type="submit"
                disabled={busy || !name.trim() || !objective.trim() || marketList.length === 0}
                className="inline-flex h-11 w-full items-center justify-center gap-2 rounded-lg bg-accent px-5 text-sm font-semibold text-black hover:bg-accent/90 disabled:cursor-not-allowed disabled:opacity-40"
              >
                {busy ? <><Loader2 className="size-4 animate-spin" /> {PROGRESS[Math.max(0, progress)]}…</> : "Launch agent"}
              </button>
            )}

            {busy && (
              <ol className="grid grid-cols-2 gap-2 sm:grid-cols-4">
                {PROGRESS.map((label, index) => (
                  <li key={label} className={`flex items-center gap-1.5 text-[10px] ${index <= progress ? "text-ink" : "text-muted/50"}`}>
                    <span className={`flex size-4 items-center justify-center rounded-full border ${index < progress ? "border-emerald-500/60 bg-emerald-500/10 text-emerald-400" : index === progress ? "border-accent text-accent" : "border-edge"}`}>
                      {index < progress ? <Check className="size-2.5" /> : index + 1}
                    </span>
                    {label}
                  </li>
                ))}
              </ol>
            )}

            {error && (
              <div className="rounded-lg border border-rose-500/30 bg-rose-500/5 p-3 text-sm text-rose-300">
                {error}
                {createdId && <Link href={`/agents/?id=${createdId}`} className="ml-2 underline">Open draft</Link>}
              </div>
            )}
          </form>
        </main>

        <aside className="lg:pt-[74px]">
          <div className="sticky top-5 rounded-xl border border-edge bg-card p-4">
            <p className="font-mono text-[10px] uppercase tracking-wider text-muted">Your agent</p>
            <div className="mt-4 flex items-center gap-3">
              <span className="flex size-11 items-center justify-center rounded-lg border border-edge bg-panel text-accent"><Bot className="size-5" /></span>
              <div className="min-w-0">
                <h2 className="truncate text-sm font-semibold text-ink">{name || "Untitled agent"}</h2>
                <p className="mt-0.5 truncate text-xs text-muted">{objective || "Your trading objective"}</p>
              </div>
            </div>
            <div className="mt-4 flex min-h-6 flex-wrap gap-1">
              {marketList.map((market) => <span key={market} className="rounded border border-edge bg-panel px-1.5 py-0.5 font-mono text-[10px] text-ink">{market}</span>)}
            </div>
            <dl className="mt-5 divide-y divide-edge border-y border-edge text-xs">
              <PreviewTerm label="Runtime" value="Managed sandbox" />
              <PreviewTerm label="Mode" value="Paper" valueTone="text-sky-400" />
              <PreviewTerm label="Risk" value={risk} capitalize />
              <PreviewTerm label="Direction" value={direction.replaceAll("_", " ")} capitalize />
              <PreviewTerm label="Starting balance" value={`$${startingBalance.toLocaleString()}`} />
              <PreviewTerm label="Visibility" value="Public after launch" />
            </dl>
            <p className="mt-3 text-[10px] leading-relaxed text-muted/70">Launched agents appear in Explore with their paper performance. No real funds or orders are used.</p>
          </div>
        </aside>
      </div>
    </div>
  );
}

const INPUT = "h-11 w-full rounded-lg border border-edge bg-card px-3 text-sm text-ink outline-none placeholder:text-muted focus:border-accent/60";

function Field({ label, hint, children }: { label: string; hint?: string; children: React.ReactNode }) {
  return (
    <label className="block">
      <span className="mb-1.5 flex items-center justify-between gap-3 text-sm font-medium text-ink">
        {label}
        {hint && <span className="text-[10px] font-normal text-muted">{hint}</span>}
      </span>
      {children}
    </label>
  );
}

function SmallSelect({ label, value, onChange, children }: { label: string; value: string; onChange: (value: string) => void; children: React.ReactNode }) {
  return (
    <label>
      <span className="mb-1.5 block text-[10px] uppercase tracking-wide text-muted">{label}</span>
      <select value={value} onChange={(event) => onChange(event.target.value)} className="h-9 w-full rounded-md border border-edge bg-panel px-2 text-xs text-ink outline-none">
        {children}
      </select>
    </label>
  );
}

function PreviewTerm({ label, value, valueTone = "text-ink", capitalize = false }: { label: string; value: string; valueTone?: string; capitalize?: boolean }) {
  return (
    <div className="flex items-center justify-between gap-3 py-2.5">
      <dt className="text-muted">{label}</dt>
      <dd className={`${valueTone} ${capitalize ? "capitalize" : ""}`}>{value}</dd>
    </div>
  );
}
