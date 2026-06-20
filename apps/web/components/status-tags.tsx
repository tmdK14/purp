const TAG_STYLES: Record<string, string> = {
  Hot: "bg-rose-500/15 text-rose-300 ring-rose-500/30",
  Clean: "bg-emerald-500/15 text-emerald-300 ring-emerald-500/30",
  "OI Expansion": "bg-violet-500/15 text-violet-300 ring-violet-500/30",
  "Crowded Longs": "bg-amber-500/15 text-amber-300 ring-amber-500/30",
  "Crowded Shorts": "bg-amber-500/15 text-amber-300 ring-amber-500/30",
  "Thin Liquidity": "bg-orange-500/15 text-orange-300 ring-orange-500/30",
  "Wide Spread": "bg-orange-500/15 text-orange-300 ring-orange-500/30",
  "High Volatility": "bg-fuchsia-500/15 text-fuchsia-300 ring-fuchsia-500/30",
  "Basis Divergence": "bg-cyan-500/15 text-cyan-300 ring-cyan-500/30",
  "Strong Flow": "bg-sky-500/15 text-sky-300 ring-sky-500/30",
  "Dead Market": "bg-zinc-500/15 text-zinc-400 ring-zinc-500/30",
  Neutral: "bg-edge text-muted ring-edge",
};

export function StatusTag({ tag }: { tag: string }) {
  const style = TAG_STYLES[tag] ?? "bg-edge text-muted ring-edge";
  return (
    <span className={`rounded px-1.5 py-0.5 text-[11px] font-medium ring-1 ${style}`}>
      {tag}
    </span>
  );
}

export function StatusTags({ tags }: { tags: string[] }) {
  if (!tags?.length) return <span className="text-muted">—</span>;
  return (
    <div className="flex flex-wrap gap-1">
      {tags.map((t) => (
        <StatusTag key={t} tag={t} />
      ))}
    </div>
  );
}
