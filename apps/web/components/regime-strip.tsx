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

  // While loading, show a subtle shimmer instead of "—" placeholders.
  if (!regime) {
    return (
      <div className="flex flex-wrap gap-x-6 gap-y-2">
        {items.map((it) => (
          <div
            key={it.label}
            className="h-4 w-16 animate-pulse rounded bg-edge/60"
          />
        ))}
      </div>
    );
  }

  return (
    <div className="flex flex-wrap items-baseline gap-x-6 gap-y-2 text-[13px]">
      {items.map((it) => (
        <div key={it.label} className="flex items-baseline gap-1.5">
          <span className="font-medium tabular-nums text-ink">{it.value ?? 0}</span>
          <span className="text-xs text-muted">{it.label}</span>
        </div>
      ))}
    </div>
  );
}
