"use client";

export const BUCKETS: { key: string; label: string }[] = [
  { key: "hot", label: "Hot" },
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
    <div className="flex gap-5 overflow-x-auto border-b border-edge text-[13px] [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
      {BUCKETS.map((b) => (
        <button
          key={b.key}
          onClick={() => onChange(b.key)}
          className={`-mb-px shrink-0 border-b-2 pb-2 transition-colors ${
            active === b.key
              ? "border-mint font-medium text-ink"
              : "border-transparent text-muted hover:text-ink"
          }`}
        >
          {b.label}
        </button>
      ))}
    </div>
  );
}
