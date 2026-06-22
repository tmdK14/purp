// Score → colour tiers, kept slightly desaturated to match the calm palette.
export function scoreColor(score: number | null | undefined): string {
  if (score == null) return "text-muted";
  if (score >= 75) return "text-emerald-400/90";
  if (score >= 50) return "text-sky-400/90";
  if (score >= 30) return "text-amber-400/90";
  return "text-rose-400/90";
}
