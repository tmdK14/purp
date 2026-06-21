// Flat translucent pills for dark mode: low-saturation fills, bright text.
export const TAG_STYLES: Record<string, string> = {
  Hot: "bg-rose-500/15 text-rose-300",
  Clean: "bg-emerald-500/15 text-emerald-300",
  "OI Expansion": "bg-violet-500/15 text-violet-300",
  "Crowded Longs": "bg-amber-500/15 text-amber-300",
  "Crowded Shorts": "bg-amber-500/15 text-amber-300",
  "Thin Liquidity": "bg-orange-500/15 text-orange-300",
  "Wide Spread": "bg-orange-500/15 text-orange-300",
  "High Volatility": "bg-fuchsia-500/15 text-fuchsia-300",
  "Basis Divergence": "bg-cyan-500/15 text-cyan-300",
  "Strong Flow": "bg-sky-500/15 text-sky-300",
  "Dead Market": "bg-zinc-500/15 text-zinc-400",
  Neutral: "bg-white/5 text-muted",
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
