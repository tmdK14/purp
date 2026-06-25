// Restrained, low-chroma pills on a near-black + pink brand. Only up/down keep a
// hue (green = clean, rose = hot/risk); everything else is neutral grey so the
// feed stays calm and nothing reads as yellow. Brand pink is kept out of data
// tags on purpose: it is reserved for chrome (logo, focus, live cue).
export const TAG_STYLES: Record<string, string> = {
  Hot: "bg-rose-500/10 text-rose-300/90",
  Clean: "bg-emerald-500/10 text-emerald-300/90",
  "Strong Flow": "bg-sky-500/10 text-sky-300/90",
  "OI Expansion": "bg-white/[0.05] text-zinc-300",
  "Basis Divergence": "bg-white/[0.05] text-zinc-300",
  // Caution signals: neutral grey, not amber (off-brand on this palette).
  "Crowded Longs": "bg-white/[0.05] text-zinc-300",
  "Crowded Shorts": "bg-white/[0.05] text-zinc-300",
  "Thin Liquidity": "bg-white/[0.05] text-zinc-300",
  "Wide Spread": "bg-white/[0.05] text-zinc-300",
  "High Volatility": "bg-white/[0.05] text-zinc-300",
  "Dead Market": "bg-white/[0.05] text-zinc-500",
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
  if (!tags?.length) return <span className="text-muted">·</span>;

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
