"use client";

import { useEffect, useMemo, useState } from "react";
import { useRouter } from "next/navigation";

import { api } from "@/lib/api";
import type { StrategyMarketplace } from "@/lib/types";
import { TokenAvatar } from "@/components/token-avatar";
import { Loading } from "@/components/loading";

const pct = (v: number) => `${v >= 0 ? "+" : ""}${v.toFixed(1)}%`;
const tone = (v: number) => (v > 0 ? "text-emerald-400" : v < 0 ? "text-rose-400" : "text-muted");

type SortKey = "return_pct" | "vs_hold_pct" | "contributing_wallets" | "track_days";

const TH =
  "whitespace-nowrap px-2 py-2 font-medium first:pl-3 last:pr-3 sm:px-3 sm:first:pl-4 sm:last:pr-4";
const TD =
  "whitespace-nowrap px-2 py-2.5 tabular-nums first:pl-3 last:pr-3 sm:px-3 sm:first:pl-4 sm:last:pr-4";

// Seven columns will not fit a phone, so the secondary ones drop away by width.
// What survives everywhere is the vault, its call, and the two return numbers —
// enough to scan the list without sideways scrolling.
const COL_ALLOCATION = "hidden sm:table-cell";
const COL_PROS = "hidden md:table-cell";
const COL_DAYS = "hidden md:table-cell";
const RETRY_DELAY_MS = 5000;

export default function VaultsPage() {
  const router = useRouter();
  const [strategies, setStrategies] = useState<StrategyMarketplace[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);
  const [sortKey, setSortKey] = useState<SortKey>("vs_hold_pct");
  const [dir, setDir] = useState<"asc" | "desc">("desc");

  useEffect(() => {
    let active = true;
    let retryTimer: ReturnType<typeof setTimeout> | undefined;

    async function loadStrategies() {
      try {
        const next = await api.strategies();
        if (!active) return;
        setStrategies(next);
        setError(false);
      } catch {
        if (!active) return;
        setError(true);
        retryTimer = setTimeout(() => void loadStrategies(), RETRY_DELAY_MS);
      } finally {
        if (active) setLoading(false);
      }
    }

    void loadStrategies();
    return () => {
      active = false;
      if (retryTimer) clearTimeout(retryTimer);
    };
  }, []);

  const sorted = useMemo(() => {
    return [...strategies].sort((a, b) =>
      dir === "asc" ? a[sortKey] - b[sortKey] : b[sortKey] - a[sortKey],
    );
  }, [strategies, sortKey, dir]);

  function toggle(key: SortKey) {
    if (key === sortKey) setDir((d) => (d === "asc" ? "desc" : "asc"));
    else {
      setSortKey(key);
      setDir("desc");
    }
  }

  return (
    <div className="mx-auto max-w-[1000px] px-4 py-8">
      <header className="mb-5">
        <h1 className="text-xl font-bold leading-none text-ink">Vaults</h1>
      </header>

      {loading ? <Loading /> : null}
      {error ? <State text="Couldn’t reach the server. Reconnecting…" /> : null}
      {!loading && !error && strategies.length === 0 ? (
        <State text="No vaults listed yet. They appear once the cohort covers a coin." />
      ) : null}

      {sorted.length ? (
        <div className="overflow-x-auto rounded-xl border border-edge bg-card">
          <table className="w-full text-left text-sm">
            <thead className="border-b border-edge font-mono text-[10px] uppercase tracking-wider text-muted/70">
              <tr>
                <th className={TH}>Vault</th>
                <th className={`${TH} text-center`}>Call</th>
                <th className={`${TH} text-right ${COL_ALLOCATION}`}>Allocation</th>
                <SortTh label="Wallets" k="contributing_wallets" sortKey={sortKey} dir={dir} onClick={toggle} className={COL_PROS} />
                <SortTh label="PnL" k="return_pct" sortKey={sortKey} dir={dir} onClick={toggle} />
                <SortTh label="Vs hold" k="vs_hold_pct" sortKey={sortKey} dir={dir} onClick={toggle} />
                <SortTh label="Days" k="track_days" sortKey={sortKey} dir={dir} onClick={toggle} className={COL_DAYS} />
              </tr>
            </thead>
            <tbody>
              {sorted.map((s) => {
                const side = s.current_allocation > 0 ? "long" : s.current_allocation < 0 ? "short" : "flat";
                const exposure = Math.abs(s.current_allocation) * 100;
                return (
                  <tr
                    key={s.strategy_id}
                    onClick={() => router.push(`/vaults/detail?id=${s.strategy_id}`)}
                    className="cursor-pointer border-b border-edge/70 last:border-0 hover:bg-white/[0.025]"
                  >
                    <td className={TD}>
                      <div className="flex items-center gap-2.5">
                        <TokenAvatar asset={s.coin} />
                        <span className="font-semibold text-ink">{s.coin}</span>
                      </div>
                    </td>
                    <td className={`${TD} text-center`}>
                      <span
                        className={`font-mono text-[11px] uppercase tracking-wider ${
                          side === "long" ? "text-emerald-400" : side === "short" ? "text-rose-400" : "text-muted"
                        }`}
                      >
                        {side}
                      </span>
                    </td>
                    <td className={`${TD} text-right ${COL_ALLOCATION} ${side === "flat" ? "text-muted" : "text-ink"}`}>
                      {side === "flat" ? "in cash" : `${exposure.toFixed(0)}%`}
                    </td>
                    <td className={`${TD} text-right text-muted ${COL_PROS}`}>{s.contributing_wallets}</td>
                    <td className={`${TD} text-right ${tone(s.return_pct)}`}>{pct(s.return_pct)}</td>
                    <td className={`${TD} text-right ${tone(s.vs_hold_pct)}`}>{pct(s.vs_hold_pct)}</td>
                    <td className={`${TD} text-right text-muted ${COL_DAYS}`}>{s.track_days.toFixed(0)}d</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      ) : null}
    </div>
  );
}

function SortTh({
  label, k, sortKey, dir, onClick, className = "",
}: {
  label: string;
  k: SortKey;
  sortKey: SortKey;
  dir: "asc" | "desc";
  onClick: (k: SortKey) => void;
  className?: string;
}) {
  const on = k === sortKey;
  return (
    <th
      onClick={() => onClick(k)}
      className={`${TH} cursor-pointer select-none text-right hover:text-ink ${on ? "text-ink" : ""} ${className}`}
    >
      {label}
      {on ? <span className="ml-1">{dir === "desc" ? "↓" : "↑"}</span> : null}
    </th>
  );
}

function State({ text }: { text: string }) {
  return <div className="rounded-xl border border-edge bg-card p-10 text-center text-sm text-muted">{text}</div>;
}
