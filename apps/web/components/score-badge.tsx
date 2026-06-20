export function scoreColor(score: number | null | undefined): string {
  if (score == null) return "bg-edge text-muted";
  if (score >= 75) return "bg-emerald-500/15 text-emerald-300 ring-1 ring-emerald-500/30";
  if (score >= 50) return "bg-sky-500/15 text-sky-300 ring-1 ring-sky-500/30";
  if (score >= 30) return "bg-amber-500/15 text-amber-300 ring-1 ring-amber-500/30";
  return "bg-rose-500/15 text-rose-300 ring-1 ring-rose-500/30";
}

export function ScoreBadge({
  score,
  label,
}: {
  score: number | null | undefined;
  label?: string;
}) {
  return (
    <span
      className={`inline-flex min-w-[2.75rem] items-center justify-center rounded-md px-2 py-0.5 text-sm font-semibold tabular-nums ${scoreColor(
        score,
      )}`}
      title={label}
    >
      {score == null ? "—" : Math.round(score)}
    </span>
  );
}
