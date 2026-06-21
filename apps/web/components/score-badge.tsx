export function scoreColor(score: number | null | undefined): string {
  if (score == null) return "text-muted";
  if (score >= 75) return "text-emerald-600";
  if (score >= 50) return "text-sky-600";
  if (score >= 30) return "text-amber-600";
  return "text-rose-500";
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
      className={`inline-block min-w-[2ch] text-sm font-medium tabular-nums ${scoreColor(score)}`}
      title={label}
    >
      {score == null ? "—" : Math.round(score)}
    </span>
  );
}
