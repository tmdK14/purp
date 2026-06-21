"use client";

export const BUCKETS: { key: string; label: string }[] = [
  { key: "hot", label: "Hot Right Now" },
  { key: "clean", label: "Cleanest" },
  { key: "oi_expansion", label: "OI Expansion" },
  { key: "crowded_long", label: "Crowded Longs" },
  { key: "crowded_short", label: "Crowded Shorts" },
  { key: "high_risk", label: "High Risk" },
];

export function BucketTabs({
  active,
  onChange,
}: {
  active: string;
  onChange: (key: string) => void;
}) {
  return (
    <div className="flex gap-2 overflow-x-auto pb-1 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
      {BUCKETS.map((b) => (
        <button
          key={b.key}
          onClick={() => onChange(b.key)}
          className={`whitespace-nowrap rounded-full px-3 py-1.5 text-sm transition-colors ${
            active === b.key
              ? "bg-mint font-semibold text-panel"
              : "bg-card text-muted ring-1 ring-edge hover:text-ink"
          }`}
        >
          {b.label}
        </button>
      ))}
    </div>
  );
}
