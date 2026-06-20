const TAG_STYLES: Record<string, string> = {
  Hot: "bg-rose-50 text-rose-700 ring-rose-200",
  Clean: "bg-emerald-50 text-emerald-700 ring-emerald-200",
  "OI Expansion": "bg-violet-50 text-violet-700 ring-violet-200",
  "Crowded Longs": "bg-amber-50 text-amber-700 ring-amber-200",
  "Crowded Shorts": "bg-amber-50 text-amber-700 ring-amber-200",
  "Thin Liquidity": "bg-orange-50 text-orange-700 ring-orange-200",
  "Wide Spread": "bg-orange-50 text-orange-700 ring-orange-200",
  "High Volatility": "bg-fuchsia-50 text-fuchsia-700 ring-fuchsia-200",
  "Basis Divergence": "bg-cyan-50 text-cyan-700 ring-cyan-200",
  "Strong Flow": "bg-sky-50 text-sky-700 ring-sky-200",
  "Dead Market": "bg-zinc-100 text-zinc-500 ring-zinc-200",
  Neutral: "bg-card text-muted ring-edge",
};

export function StatusTag({ tag }: { tag: string }) {
  const style = TAG_STYLES[tag] ?? "bg-card text-muted ring-edge";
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
