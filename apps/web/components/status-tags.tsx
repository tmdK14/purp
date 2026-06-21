// Flat, low-saturation pills (no ring) so tags read as quiet highlights.
export const TAG_STYLES: Record<string, string> = {
  Hot: "bg-rose-50 text-rose-600",
  Clean: "bg-emerald-50 text-emerald-600",
  "OI Expansion": "bg-violet-50 text-violet-600",
  "Crowded Longs": "bg-amber-50 text-amber-600",
  "Crowded Shorts": "bg-amber-50 text-amber-600",
  "Thin Liquidity": "bg-orange-50 text-orange-600",
  "Wide Spread": "bg-orange-50 text-orange-600",
  "High Volatility": "bg-fuchsia-50 text-fuchsia-600",
  "Basis Divergence": "bg-cyan-50 text-cyan-600",
  "Strong Flow": "bg-sky-50 text-sky-600",
  "Dead Market": "bg-zinc-100 text-zinc-500",
  Neutral: "bg-card text-muted",
};

// Tags a user can filter by, ordered most-useful first. "Neutral" is omitted —
// it's the absence of any signal, not something you'd filter for.
export const FILTERABLE_TAGS: string[] = [
  "Hot",
  "Clean",
  "Strong Flow",
  "OI Expansion",
  "Crowded Longs",
  "Crowded Shorts",
  "Thin Liquidity",
  "Wide Spread",
  "High Volatility",
  "Basis Divergence",
  "Dead Market",
];

export function StatusTag({ tag }: { tag: string }) {
  const style = TAG_STYLES[tag] ?? "bg-card text-muted";
  return (
    <span className={`whitespace-nowrap rounded px-1.5 py-0.5 text-[11px] font-medium ${style}`}>
      {tag}
    </span>
  );
}

export function StatusTags({ tags, max }: { tags: string[]; max?: number }) {
  if (!tags?.length) return <span className="text-muted">—</span>;

  // `max` caps the total number of visible slots (chips + the "+N" overflow
  // badge), so rows stay a uniform height instead of stacking many tags.
  const overflow = max != null && tags.length > max;
  const shown = overflow ? tags.slice(0, max - 1) : tags;
  const rest = overflow ? tags.slice(max - 1) : [];

  return (
    <div className="flex flex-wrap gap-1">
      {shown.map((t) => (
        <StatusTag key={t} tag={t} />
      ))}
      {rest.length ? (
        <span
          className="whitespace-nowrap rounded bg-card px-1.5 py-0.5 text-[11px] font-medium text-muted"
          title={rest.join(", ")}
        >
          +{rest.length}
        </span>
      ) : null}
    </div>
  );
}
