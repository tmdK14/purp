"use client";

export const BUCKETS: { key: string; label: string }[] = [
  { key: "hot", label: "Hot" },
  { key: "movers", label: "Movers" },
  { key: "clean", label: "Cleanest" },
  { key: "oi_expansion", label: "OI Expansion" },
  { key: "crowded_long", label: "Crowded Longs" },
  { key: "crowded_short", label: "Crowded Shorts" },
  { key: "high_risk", label: "High Risk" },
  // Not a ranking bucket: swaps the dataset to the pre-IPO asset class, which
  // ranks by raw activity server-side and never mixes with the crypto feed.
  { key: "pre_ipo", label: "Pre-IPO" },
];

export function BucketTabs({
  active,
  onChange,
}: {
  active: string;
  onChange: (key: string) => void;
}) {
  return (
    <div className="-mx-1 flex gap-1.5 overflow-x-auto px-1 py-1 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
      {BUCKETS.map((b) => {
        const on = active === b.key;
        return (
          <button
            key={b.key}
            onClick={() => onChange(b.key)}
            aria-pressed={on}
            className={`shrink-0 whitespace-nowrap rounded-full px-3 py-1.5 text-[13px] font-medium transition-colors ${
              on
                ? "bg-accent/15 text-accent ring-1 ring-accent/30"
                : "text-muted ring-1 ring-edge hover:text-ink hover:ring-edge/80"
            }`}
          >
            {b.label}
          </button>
        );
      })}
    </div>
  );
}
