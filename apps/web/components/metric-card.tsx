export function MetricCard({
  label,
  value,
  hint,
  tone,
}: {
  label: string;
  value: string;
  hint?: string;
  tone?: "up" | "down" | "neutral";
}) {
  const toneColor =
    tone === "up" ? "text-emerald-400" : tone === "down" ? "text-rose-400" : "text-ink";
  return (
    <div className="rounded-lg border border-edge bg-card p-3">
      <div className="text-[11px] uppercase tracking-wide text-muted">{label}</div>
      <div className={`mt-1 text-lg font-semibold tabular-nums ${toneColor}`}>{value}</div>
      {hint ? <div className="mt-0.5 text-[11px] text-muted">{hint}</div> : null}
    </div>
  );
}
