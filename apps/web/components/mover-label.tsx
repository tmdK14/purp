// Character badges for a Mover. Monochrome-forward to match the brand: emerald
// for a clean breakout, sky for confirmations, neutral grey for the rest. No
// yellow. Computed server-side (opportunities.mover_labels).
const MOVER_STYLES: Record<string, string> = {
  "Clean Breakout": "bg-emerald-500/10 text-emerald-300/90",
  "Confirmed by OI": "bg-sky-500/10 text-sky-300/90",
  "Confirmed by Volume": "bg-sky-500/10 text-sky-300/90",
  "Volatility-Adjusted Move": "bg-white/[0.05] text-zinc-300",
  "High-Vol Chop": "bg-white/[0.05] text-zinc-400",
};

export function MoverLabels({ labels, max }: { labels: string[]; max?: number }) {
  if (!labels?.length) return null;
  const shown = max != null ? labels.slice(0, max) : labels;
  return (
    <span className="flex flex-wrap items-center gap-1">
      {shown.map((l) => (
        <span
          key={l}
          className={`whitespace-nowrap rounded px-1.5 py-0.5 font-mono text-[9px] uppercase tracking-wide ${
            MOVER_STYLES[l] ?? "bg-white/[0.05] text-muted"
          }`}
        >
          {l}
        </span>
      ))}
    </span>
  );
}
