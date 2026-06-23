"use client";

import { useEffect, useState } from "react";

// Logo strategy (≈90% coverage):
//  1. static CoinGecko map shipped at /token-logos.json (broad, current crypto)
//  2. Financial Modeling Prep stock image by ticker (tokenized equities)
//  3. deterministic letter monogram (commodities, points, ultra-obscure tokens)

let mapPromise: Promise<Record<string, string>> | null = null;
function loadLogoMap(): Promise<Record<string, string>> {
  if (!mapPromise) {
    mapPromise = fetch("/token-logos.json")
      .then((r) => (r.ok ? r.json() : {}))
      .catch(() => ({}));
  }
  return mapPromise;
}

// Pre-IPO names are private companies, not crypto tickers — resolve them to a
// brand logo by company domain (Clearbit) before any crypto/stock fallback.
const COMPANY_DOMAINS: Record<string, string> = {
  SPCX: "spacex.com",
  OPENAI: "openai.com",
  ANTHROPIC: "anthropic.com",
  XAI: "x.ai",
  STRIPE: "stripe.com",
  DATABRICKS: "databricks.com",
  ZHIPU: "zhipuai.cn",
  MINIMAX: "minimaxi.com",
};

// Venues tag leveraged perps with multiplier prefixes (1000PEPE, kSHIB, 1MBABYDOGE).
// Try the raw ticker first, then the de-multiplied base.
function candidates(asset: string): string[] {
  const s = (asset || "").toUpperCase();
  const out = [s];
  for (const pre of ["1000000", "100000", "10000", "1000", "1M", "K"]) {
    if (s.startsWith(pre) && s.length > pre.length) out.push(s.slice(pre.length));
  }
  return out;
}

function hashHue(s: string): number {
  let h = 0;
  for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) % 360;
  return h;
}

export function TokenAvatar({ asset, size = 26 }: { asset: string; size?: number }) {
  const [map, setMap] = useState<Record<string, string> | null>(null);
  const [idx, setIdx] = useState(0);

  useEffect(() => {
    let on = true;
    loadLogoMap().then((m) => on && setMap(m));
    return () => {
      on = false;
    };
  }, []);

  const cands = candidates(asset);
  const urls: string[] = [];
  // Pre-IPO company brand first (de-multiplexing irrelevant for these tickers).
  const domain = COMPANY_DOMAINS[(asset || "").toUpperCase()];
  if (domain) urls.push(`https://logo.clearbit.com/${domain}`);
  if (map) {
    for (const c of cands) {
      if (map[c]) {
        urls.push(map[c]);
        break;
      }
    }
  }
  const exact = cands[0];
  if (exact && /^[A-Z0-9]{1,6}$/.test(exact)) {
    urls.push(`https://financialmodelingprep.com/image-stock/${exact}.png`);
  }

  if (map && idx < urls.length) {
    return (
      // eslint-disable-next-line @next/next/no-img-element
      <img
        key={urls[idx]}
        src={urls[idx]}
        onError={() => setIdx((i) => i + 1)}
        width={size}
        height={size}
        loading="lazy"
        alt=""
        className="shrink-0 rounded-full bg-card object-cover"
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
