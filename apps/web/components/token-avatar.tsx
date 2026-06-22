// A compact letter-avatar standing in for a token logo (we don't have real
// per-asset art). Colour is derived deterministically from the symbol and kept
// low-saturation so the table reads calm — token identity, not a rainbow.
function hashHue(s: string): number {
  let h = 0;
  for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) % 360;
  return h;
}

export function TokenAvatar({
  asset,
  size = 26,
}: {
  asset: string;
  size?: number;
}) {
  const hue = hashHue(asset || "?");
  const letters = (asset || "?").slice(0, 2).toUpperCase();
  return (
    <span
      aria-hidden
      className="inline-flex shrink-0 items-center justify-center rounded-full font-semibold leading-none"
      style={{
        width: size,
        height: size,
        fontSize: size * 0.4,
        background: `hsl(${hue} 28% 20%)`,
        color: `hsl(${hue} 45% 72%)`,
        border: `1px solid hsl(${hue} 30% 28%)`,
      }}
    >
      {letters}
    </span>
  );
}
