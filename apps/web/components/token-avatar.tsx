"use client";

import { useState } from "react";

// Real ticker logos with a clean letter fallback. Logos come from the static
// cryptocurrency-icons set (covers majors); anything without art falls back to a
// deterministic, low-saturation monogram so the row never looks broken.
function hashHue(s: string): number {
  let h = 0;
  for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) % 360;
  return h;
}

function logoTicker(asset: string): string {
  // Strip common perp multiplier prefixes (1000PEPE, 1000SHIB, …) for the lookup.
  return (asset || "").toLowerCase().replace(/^1000/, "");
}

export function TokenAvatar({ asset, size = 26 }: { asset: string; size?: number }) {
  const [failed, setFailed] = useState(false);
  const ticker = logoTicker(asset);

  if (!failed && ticker) {
    return (
      // eslint-disable-next-line @next/next/no-img-element
      <img
        src={`https://cdn.jsdelivr.net/npm/cryptocurrency-icons@0.18.1/svg/color/${ticker}.svg`}
        onError={() => setFailed(true)}
        width={size}
        height={size}
        loading="lazy"
        alt=""
        className="shrink-0 rounded-full"
      />
    );
  }

  const hue = hashHue(asset || "?");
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
      {(asset || "?").slice(0, 2).toUpperCase()}
    </span>
  );
}
