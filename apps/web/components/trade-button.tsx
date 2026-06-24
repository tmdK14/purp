"use client";

// External trade-routing CTA. Purp never executes — it hands the trader the
// fastest path to the venue's own market page. Three honest states:
//   * deep link known      -> "Trade on <venue>"  (opens the exact instrument)
//   * only venue home known -> "Open venue"
//   * nothing known         -> disabled "Trade link unavailable"
// Stale data still links out, but warns the trader to verify first.

export function TradeButton({
  venue,
  tradeUrl,
  isDeepLink,
  stale = false,
  variant = "primary",
  className = "",
}: {
  venue: string;
  tradeUrl: string | null;
  isDeepLink: boolean;
  stale?: boolean;
  variant?: "primary" | "secondary";
  className?: string;
}) {
  const label = !tradeUrl
    ? "Trade link unavailable"
    : isDeepLink
      ? `Trade on ${venue}`
      : "Open venue";

  const base =
    "inline-flex items-center justify-center gap-1.5 rounded-full px-4 py-2 text-sm font-semibold transition-opacity";

  if (!tradeUrl) {
    return (
      <button
        disabled
        title="No external link is known for this venue yet."
        className={`${base} cursor-not-allowed border border-edge text-muted/60 ${className}`}
      >
        {label}
      </button>
    );
  }

  const tone =
    variant === "primary"
      ? "bg-accent text-panel hover:opacity-90"
      : "border border-edge text-ink hover:border-accent/50";

  return (
    <a
      href={tradeUrl}
      target="_blank"
      rel="noopener noreferrer"
      title={
        stale
          ? "Data is delayed for this venue — verify the market on the venue before trading."
          : `Open ${venue} in a new tab`
      }
      className={`${base} ${tone} ${className}`}
    >
      {label}
      <span aria-hidden>↗</span>
      {stale ? <span className="text-[10px] font-normal opacity-80">· delayed</span> : null}
    </a>
  );
}
