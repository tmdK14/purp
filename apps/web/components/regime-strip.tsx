import type { Regime } from "@/lib/types";

export function RegimeStrip({ regime }: { regime: Regime | null }) {
  const items: { label: string; value: number | undefined; color: string }[] = [
    { label: "Markets scanned", value: regime?.markets_scanned, color: "text-ink" },
    { label: "Hot now", value: regime?.hot, color: "text-rose-400" },
    { label: "OI expansion", value: regime?.oi_expansion, color: "text-violet-400" },
    { label: "Crowded longs", value: regime?.crowded_longs, color: "text-amber-400" },
    { label: "Crowded shorts", value: regime?.crowded_shorts, color: "text-amber-400" },
    { label: "Thin liquidity", value: regime?.thin_liquidity, color: "text-orange-400" },
  ];
  return (
    <div className="grid grid-cols-3 gap-2 sm:grid-cols-6">
      {items.map((it) => (
        <div key={it.label} className="rounded-lg border border-edge bg-card px-3 py-2">
          <div className={`text-lg font-bold tabular-nums ${it.color}`}>
            {it.value ?? "—"}
          </div>
          <div className="text-[11px] leading-tight text-muted">{it.label}</div>
        </div>
      ))}
    </div>
  );
}
