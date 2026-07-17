"use client";

import { useEffect, useMemo, useState } from "react";
import { useRouter } from "next/navigation";

import { api } from "@/lib/api";
import type { StrategyMarketplace } from "@/lib/types";
import { TokenAvatar } from "@/components/token-avatar";

const pct = (v: number) => `${v >= 0 ? "+" : ""}${v.toFixed(1)}%`;
const tone = (v: number) => (v > 0 ? "text-emerald-400" : v < 0 ? "text-rose-400" : "text-muted");

type SortKey = "return_pct" | "vs_hold_pct" | "contributing_wallets" | "track_days";

const TH = "whitespace-nowrap px-3 py-2 font-medium first:pl-4 last:pr-4";
const TD = "whitespace-nowrap px-3 py-2.5 tabular-nums first:pl-4 last:pr-4";

// The strategy name is "{coin} Smart Money"; strip the ticker so the secondary
// label carries the descriptor, not a repeat of the symbol beside it.
function subLabel(name: string, coin: string) {
  const trimmed = name.replace(new RegExp(`^${coin}\\s*`), "").trim();
  return trimmed || name;
}

export default function VaultsPage() {
  const router = useRouter();
  const [strategies, setStrategies] = useState<StrategyMarketplace[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);
  const [sortKey, setSortKey] = useState<SortKey>("vs_hold_pct");
  const [dir, setDir] = useState<"asc" | "desc">("desc");

  useEffect(() => {
    api
      .strategies()
      .then(setStrategies)
      .catch(() => setError(true))
      .finally(() => setLoading(false));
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
      <header className="mb-5 flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-xl font-bold leading-none text-ink">Vaults</h1>
          <div className="mt-1 font-mono text-[11px] text-muted">
            Wallet consensus · forward-recorded · paper
          </div>
        </div>
        <span className="rounded border border-amber-400/25 bg-amber-400/5 px-1.5 py-0.5 font-mono text-[10px] uppercase tracking-wider text-amber-300">
          No deposits
        </span>
      </header>

      {loading ? <State text="Reading the record…" /> : null}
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
                <th className={`${TH} text-right`}>Allocation</th>
                <SortTh label="Pros" k="contributing_wallets" sortKey={sortKey} dir={dir} onClick={toggle} />
                <SortTh label="PnL" k="return_pct" sortKey={sortKey} dir={dir} onClick={toggle} />
                <SortTh label="Vs hold" k="vs_hold_pct" sortKey={sortKey} dir={dir} onClick={toggle} />
                <SortTh label="Days" k="track_days" sortKey={sortKey} dir={dir} onClick={toggle} />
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
                        <div className="min-w-0 leading-tight">
                          <div className="font-semibold text-ink">{s.coin}</div>
                          <div className="truncate text-[11px] text-muted">{subLabel(s.name, s.coin)}</div>
                        </div>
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
                    <td className={`${TD} text-right ${side === "flat" ? "text-muted" : "text-ink"}`}>
                      {side === "flat" ? "in cash" : `${exposure.toFixed(0)}%`}
                    </td>
                    <td className={`${TD} text-right text-muted`}>{s.contributing_wallets}</td>
                    <td className={`${TD} text-right ${tone(s.return_pct)}`}>{pct(s.return_pct)}</td>
                    <td className={`${TD} text-right ${tone(s.vs_hold_pct)}`}>{pct(s.vs_hold_pct)}</td>
                    <td className={`${TD} text-right text-muted`}>{s.track_days.toFixed(0)}d</td>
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
  label, k, sortKey, dir, onClick,
}: {
  label: string;
  k: SortKey;
  sortKey: SortKey;
  dir: "asc" | "desc";
  onClick: (k: SortKey) => void;
}) {
  const on = k === sortKey;
  return (
    <th
      onClick={() => onClick(k)}
      className={`${TH} cursor-pointer select-none text-right hover:text-ink ${on ? "text-ink" : ""}`}
    >
      {label}
      {on ? <span className="ml-1">{dir === "desc" ? "↓" : "↑"}</span> : null}
    </th>
  );
}

function State({ text }: { text: string }) {
  return <div className="rounded-xl border border-edge bg-card p-10 text-center text-sm text-muted">{text}</div>;
}
