export function scoreColor(score: number | null | undefined): string {
  if (score == null) return "bg-card text-muted ring-1 ring-edge";
  if (score >= 75) return "bg-emerald-50 text-emerald-700 ring-1 ring-emerald-200";
  if (score >= 50) return "bg-sky-50 text-sky-700 ring-1 ring-sky-200";
  if (score >= 30) return "bg-amber-50 text-amber-700 ring-1 ring-amber-200";
  return "bg-rose-50 text-rose-700 ring-1 ring-rose-200";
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
