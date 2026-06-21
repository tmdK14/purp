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
    <>
      {/* Mobile: a single dropdown — no horizontal scroll / cut-off tabs. */}
      <select
        value={active}
        onChange={(e) => onChange(e.target.value)}
        aria-label="Opportunity bucket"
        className="w-full rounded-md border border-edge bg-card px-3 py-2 text-sm font-medium text-ink outline-none focus:border-accent focus:ring-1 focus:ring-accent sm:hidden"
      >
        {BUCKETS.map((b) => (
          <option key={b.key} value={b.key}>
            {b.label}
          </option>
        ))}
      </select>

      {/* Desktop: underlined tab bar. */}
      <div className="hidden gap-5 border-b border-edge text-[13px] sm:flex">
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
    </>
  );
}
