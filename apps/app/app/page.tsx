"use client";

import { Activity, Bot, Search, SlidersHorizontal } from "lucide-react";
import Link from "next/link";
import { useEffect, useMemo, useState } from "react";

import { Loading } from "@/components/loading";
import { TokenAvatar } from "@/components/token-avatar";
import { api } from "@/lib/api";
import type { ExploreAgent, StrategyMarketplace } from "@/lib/types";

type Source = "all" | "community" | "purp";
type Sort = "active" | "new" | "return" | "drawdown";

type LaunchRow = {
  key: string;
  source: Exclude<Source, "all">;
  name: string;
  description: string;
  owner: string;
  markets: string[];
  strategy: string;
  mode: "paper" | "shadow" | "live";
  status: string;
  equity: number | null;
  returnPct: number;
  drawdownPct: number;
  tradeCount: number | null;
  trackDays: number;
  winRate: number | null;
  side: string;
  lastActive: string | null;
  launchedAt: string;
  href: string;
};

const RETRY_MS = 5000;

export default function LaunchpadPage() {
  const [agents, setAgents] = useState<ExploreAgent[]>([]);
  const [vaults, setVaults] = useState<StrategyMarketplace[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);
  const [query, setQuery] = useState("");
  const [source, setSource] = useState<Source>("all");
  const [sort, setSort] = useState<Sort>("active");

  useEffect(() => {
    let alive = true;
    let retry: ReturnType<typeof setTimeout> | undefined;
    async function load() {
      const [agentResult, vaultResult] = await Promise.allSettled([
        api.exploreAgents(),
        api.strategies(),
      ]);
      if (!alive) return;
      if (agentResult.status === "fulfilled") setAgents(agentResult.value);
      if (vaultResult.status === "fulfilled") setVaults(vaultResult.value);
      const failed = agentResult.status === "rejected" && vaultResult.status === "rejected";
      setError(failed);
      setLoading(false);
      if (failed) retry = setTimeout(() => void load(), RETRY_MS);
    }
    void load();
    return () => {
      alive = false;
      if (retry) clearTimeout(retry);
    };
  }, []);

  const rows = useMemo<LaunchRow[]>(() => {
    const community = agents.map((agent): LaunchRow => ({
      key: `agent-${agent.id}`,
      source: "community",
      name: agent.name,
      description: agent.description,
      owner: agent.owner_label,
      markets: agent.markets,
      strategy: agent.strategy || "Rule-based trading agent",
      mode: agent.mode,
      status: agent.status,
      equity: agent.equity_usd,
      returnPct: agent.net_return_pct * 100,
      drawdownPct: agent.max_drawdown_pct * 100,
      tradeCount: agent.trade_count,
      trackDays: ageDays(agent.created_at),
      winRate: agent.win_rate == null ? null : agent.win_rate * 100,
      side: agent.current_side,
      lastActive: agent.last_trade_at || agent.last_run_at,
      launchedAt: agent.created_at,
      href: `/agent/?id=${agent.id}`,
    }));
    const purp = vaults.map((vault): LaunchRow => ({
      key: `vault-${vault.strategy_id}`,
      source: "purp",
      name: vault.name || `${vault.coin} Consensus`,
      description: vault.description,
      owner: "purp",
      markets: [vault.coin],
      strategy: vault.signal_reason || "Skilled-wallet consensus",
      mode: "paper",
      status: vault.status === "paused" ? "paused" : "running",
      equity: vault.nav,
      returnPct: vault.return_pct,
      drawdownPct: vault.max_drawdown_pct,
      tradeCount: null,
      trackDays: vault.track_days,
      winRate: null,
      side: vault.current_allocation > 0 ? "long" : vault.current_allocation < 0 ? "short" : "flat",
      lastActive: vault.signal_age_seconds == null
        ? null
        : new Date(Date.now() - vault.signal_age_seconds * 1000).toISOString(),
      launchedAt: new Date(Date.now() - vault.track_days * 86_400_000).toISOString(),
      href: `/vaults/detail?id=${vault.strategy_id}`,
    }));
    return [...community, ...purp];
  }, [agents, vaults]);

  const visible = useMemo(() => {
    const needle = query.trim().toLowerCase();
    const filtered = rows.filter((row) => {
      if (source !== "all" && row.source !== source) return false;
      if (!needle) return true;
      return [row.name, row.description, row.strategy, row.owner, ...row.markets]
        .join(" ")
        .toLowerCase()
        .includes(needle);
    });
    return filtered.sort((a, b) => {
      if (sort === "return") return b.returnPct - a.returnPct;
      if (sort === "drawdown") return a.drawdownPct - b.drawdownPct;
      if (sort === "new") return Date.parse(b.launchedAt) - Date.parse(a.launchedAt);
      return Date.parse(b.lastActive || b.launchedAt) - Date.parse(a.lastActive || a.launchedAt);
    });
  }, [query, rows, sort, source]);

  return (
    <div className="mx-auto w-full max-w-[1180px] px-4 py-6 sm:py-8">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center">
        <label className="relative min-w-0 flex-1">
          <Search className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-muted" />
          <input
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Search agents, markets, strategies or creators"
            className="h-11 w-full rounded-lg border border-edge bg-card pl-10 pr-3 text-sm text-ink outline-none placeholder:text-muted focus:border-accent/60"
          />
        </label>
        <Link
          href="/create"
          className="inline-flex h-11 shrink-0 items-center justify-center rounded-lg bg-accent px-5 text-sm font-semibold text-black hover:bg-accent/90"
        >
          Create agent
        </Link>
      </div>

      <section className="mt-8" aria-labelledby="agents-heading">
        <div className="flex flex-wrap items-end justify-between gap-4">
          <div>
            <div className="flex items-center gap-2">
              <h1 id="agents-heading" className="text-2xl font-semibold tracking-tight text-ink">Explore agents</h1>
              {rows.length > 0 && (
                <span className="rounded-full border border-edge px-2 py-0.5 font-mono text-[10px] text-muted">
                  {rows.length} launched
                </span>
              )}
            </div>
            <p className="mt-1 text-sm text-muted">Trading agents running in public managed sandboxes.</p>
          </div>
          <div className="flex items-center gap-1.5 text-xs">
            <SlidersHorizontal className="mr-1 size-3.5 text-muted" />
            <Select value={sort} onChange={(value) => setSort(value as Sort)}>
              <option value="active">Recent activity</option>
              <option value="new">Newest</option>
              <option value="return">Return</option>
              <option value="drawdown">Lowest drawdown</option>
            </Select>
          </div>
        </div>

        <div className="mt-5 flex gap-1 border-b border-edge">
          <Tab active={source === "all"} onClick={() => setSource("all")}>All</Tab>
          <Tab active={source === "purp"} onClick={() => setSource("purp")}>Purp strategies</Tab>
          <Tab active={source === "community"} onClick={() => setSource("community")}>Community</Tab>
        </div>

        {loading && <div className="py-14"><Loading /></div>}
        {error && !loading && (
          <div className="border-b border-edge py-12 text-center text-sm text-muted">Couldn&apos;t reach the agent market. Reconnecting…</div>
        )}
        {!loading && !error && visible.length === 0 && (
          <div className="border-b border-edge py-14 text-center">
            <p className="text-sm text-ink">No agents found.</p>
            <p className="mt-1 text-xs text-muted">Try another search or launch the first one.</p>
          </div>
        )}

        {visible.length > 0 && (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[900px] text-left">
              <thead className="border-b border-edge font-mono text-[10px] uppercase tracking-wider text-muted/70">
                <tr>
                  <Th>Agent</Th>
                  <Th>Trading</Th>
                  <Th>Status</Th>
                  <Th align="right">PnL</Th>
                  <Th align="right">Drawdown</Th>
                  <Th align="right">Track record</Th>
                  <Th>Last active</Th>
                </tr>
              </thead>
              <tbody>
                {visible.map((row) => <AgentRow key={row.key} row={row} />)}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <p className="mt-5 text-[11px] leading-relaxed text-muted/70">
        All performance shown here is simulated unless explicitly marked live. Past paper performance does not guarantee future results.
      </p>
    </div>
  );
}

function AgentRow({ row }: { row: LaunchRow }) {
  return (
    <tr className="group border-b border-edge/75 hover:bg-white/[0.025]">
      <td className="py-3.5 pl-2 pr-5">
        <Link href={row.href} className="flex min-w-[270px] items-center gap-3">
          {row.source === "purp" ? (
            <TokenAvatar asset={row.markets[0] || "PURP"} />
          ) : (
            <span className="flex size-8 shrink-0 items-center justify-center rounded-md border border-edge bg-panel text-accent">
              <Bot className="size-4" />
            </span>
          )}
          <span className="min-w-0">
            <span className="flex items-center gap-2">
              <span className="truncate text-sm font-semibold text-ink group-hover:text-accent">{row.name}</span>
              {row.source === "purp" && <span className="rounded border border-accent/30 px-1.5 py-0.5 font-mono text-[9px] uppercase text-accent">Purp</span>}
            </span>
            <span className="mt-0.5 block max-w-[340px] truncate text-xs text-muted">{row.description || row.strategy}</span>
            <span className="mt-0.5 block font-mono text-[10px] text-muted/60">by {row.owner}</span>
          </span>
        </Link>
      </td>
      <td className="px-3 py-3.5">
        <div className="flex max-w-[180px] flex-wrap gap-1">
          {row.markets.slice(0, 4).map((market) => (
            <span key={market} className="rounded border border-edge bg-panel px-1.5 py-0.5 font-mono text-[10px] text-ink">{market}</span>
          ))}
          {row.markets.length > 4 && <span className="text-[10px] text-muted">+{row.markets.length - 4}</span>}
        </div>
        <span className={`mt-1.5 block font-mono text-[10px] uppercase ${sideTone(row.side)}`}>{row.side}</span>
      </td>
      <td className="px-3 py-3.5">
        <span className="inline-flex items-center gap-1.5 text-xs text-ink">
          <span className={`size-1.5 rounded-full ${row.status === "running" ? "bg-emerald-400" : "bg-amber-400"}`} />
          {row.status === "running" ? "Trading" : "Paused"}
        </span>
        <span className="mt-1 block font-mono text-[9px] uppercase text-muted">{row.mode} sandbox</span>
      </td>
      <TdNumber tone={returnTone(row.returnPct)}>{signed(row.returnPct)}</TdNumber>
      <TdNumber tone={row.drawdownPct > 15 ? "text-rose-400" : "text-muted"}>{row.drawdownPct.toFixed(1)}%</TdNumber>
      <td className="px-3 py-3.5 text-right">
        <span className="block text-xs tabular-nums text-ink">{row.trackDays < 1 ? "New" : `${row.trackDays.toFixed(0)}d`}</span>
        <span className="mt-1 block text-[10px] tabular-nums text-muted">
          {row.tradeCount == null ? "forward record" : `${row.tradeCount} trades`}
        </span>
      </td>
      <td className="py-3.5 pl-5 pr-2">
        <span className="inline-flex items-center gap-1.5 whitespace-nowrap text-xs text-muted">
          <Activity className="size-3" />
          {relativeTime(row.lastActive || row.launchedAt)}
        </span>
      </td>
    </tr>
  );
}

function Tab({ active, onClick, children }: { active: boolean; onClick: () => void; children: React.ReactNode }) {
  return (
    <button
      type="button"
      onClick={onClick}
      className={`border-b-2 px-3 py-2 text-sm ${active ? "border-accent text-ink" : "border-transparent text-muted hover:text-ink"}`}
    >
      {children}
    </button>
  );
}

function Select({ value, onChange, children }: { value: string; onChange: (value: string) => void; children: React.ReactNode }) {
  return (
    <select value={value} onChange={(event) => onChange(event.target.value)} className="rounded-md border border-edge bg-card px-2.5 py-1.5 text-xs text-ink outline-none">
      {children}
    </select>
  );
}

function Th({ children, align = "left" }: { children: React.ReactNode; align?: "left" | "right" }) {
  return <th className={`whitespace-nowrap px-3 py-2.5 font-medium first:pl-2 last:pr-2 ${align === "right" ? "text-right" : ""}`}>{children}</th>;
}

function TdNumber({ children, tone }: { children: React.ReactNode; tone: string }) {
  return <td className={`px-3 py-3.5 text-right text-sm font-medium tabular-nums ${tone}`}>{children}</td>;
}

function signed(value: number) {
  return `${value > 0 ? "+" : ""}${value.toFixed(1)}%`;
}

function returnTone(value: number) {
  return value > 0 ? "text-emerald-400" : value < 0 ? "text-rose-400" : "text-muted";
}

function sideTone(side: string) {
  return side === "long" ? "text-emerald-400" : side === "short" ? "text-rose-400" : "text-muted";
}

function ageDays(iso: string) {
  return Math.max(0, (Date.now() - Date.parse(iso)) / 86_400_000);
}

function relativeTime(iso: string) {
  const seconds = Math.max(0, Math.floor((Date.now() - Date.parse(iso)) / 1000));
  if (seconds < 60) return "now";
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ago`;
  if (seconds < 86_400) return `${Math.floor(seconds / 3600)}h ago`;
  return `${Math.floor(seconds / 86_400)}d ago`;
}
