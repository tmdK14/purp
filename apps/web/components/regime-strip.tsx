import type { Regime } from "@/lib/types";

export function RegimeStrip({ regime }: { regime: Regime | null }) {
  const items: { label: string; value: number | undefined }[] = [
    { label: "Scanned", value: regime?.markets_scanned },
    { label: "Hot", value: regime?.hot },
    { label: "OI expansion", value: regime?.oi_expansion },
    { label: "Crowded longs", value: regime?.crowded_longs },
    { label: "Crowded shorts", value: regime?.crowded_shorts },
    { label: "Thin liquidity", value: regime?.thin_liquidity },
  ];
  return (
    <div className="flex flex-wrap items-baseline gap-x-5 gap-y-2 text-sm">
      {items.map((it) => (
        <div key={it.label} className="flex items-baseline gap-1.5">
          <span className="font-semibold tabular-nums text-ink">{it.value ?? "—"}</span>
          <span className="text-xs text-muted">{it.label}</span>
        </div>
      ))}
    </div>
  );
}
