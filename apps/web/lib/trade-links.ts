// Client-side trade-link resolver.
//
// Mirrors apps/api/app/services/trade_links.py so the feed can render a venue
// link for every row WITHOUT a per-row API round-trip. Keep the two in sync —
// the backend remains the source of truth for the detail/comparison endpoints;
// this is purely a latency optimization for the dense feed.

const VENUE_HOME: Record<string, string> = {
  hyperliquid: "https://app.hyperliquid.xyz/trade",
  bybit: "https://www.bybit.com/trade/usdt",
  okx: "https://www.okx.com/trade-swap",
  "coinbase-intl": "https://www.coinbase.com/intl-derivatives",
  dydx: "https://dydx.trade/trade",
  "trade-xyz": "https://app.hyperliquid.xyz/trade",
  bitget: "https://www.bitget.com/futures/usdt",
  "kraken-futures": "https://futures.kraken.com/trade",
  aster: "https://www.asterdex.com/en/trade/pro/futures",
  lighter: "https://app.lighter.xyz/trade",
  variational: "https://variational.io",
  binance: "https://www.binance.com/en/futures",
};

const QUOTE_TOKENS = ["USDT", "USDC", "USDE", "BUSD", "TUSD", "USD", "PERP"];

export function canonicalBaseAsset(symbol: string, baseAsset?: string | null): string {
  if (baseAsset && baseAsset.trim()) return baseAsset.trim().toUpperCase();
  const s = (symbol || "").trim().toUpperCase();
  if (!s) return "";
  const head = s.split(/[/:\-_]/)[0];
  for (const q of QUOTE_TOKENS) {
    if (head !== q && head.endsWith(q) && head.length > q.length) {
      return head.slice(0, head.length - q.length);
    }
  }
  return head;
}

export function buildTradeUrl(
  venueSlug: string,
  symbol: string,
  baseAsset?: string | null,
): string | null {
  const slug = (venueSlug || "").trim().toLowerCase();
  const sym = (symbol || "").trim();
  const base = (baseAsset || canonicalBaseAsset(sym)).toUpperCase();
  if (!slug || !base) return null;

  switch (slug) {
    case "hyperliquid":
      return `https://app.hyperliquid.xyz/trade/${base}`;
    case "bybit":
      return `https://www.bybit.com/trade/usdt/${sym}`;
    case "okx":
      return `https://www.okx.com/trade-swap/${base.toLowerCase()}-usdt-swap`;
    case "dydx":
      return `https://dydx.trade/trade/${sym.includes("-") ? sym : `${base}-USD`}`;
    case "bitget":
      return `https://www.bitget.com/futures/usdt/${sym}`;
    case "binance":
      return `https://www.binance.com/en/futures/${sym}`;
    case "aster":
      return `https://www.asterdex.com/en/trade/pro/futures/${sym}`;
    case "lighter":
      return `https://app.lighter.xyz/trade/${base}`;
    default:
      return null;
  }
}

export interface ResolvedTradeLink {
  trade_url: string | null;
  is_deep_link: boolean;
  venue_home: string | null;
}

export function resolveTradeLink(
  venueSlug: string,
  symbol: string,
  baseAsset?: string | null,
): ResolvedTradeLink {
  const slug = (venueSlug || "").trim().toLowerCase();
  const deep = buildTradeUrl(slug, symbol, baseAsset);
  const home = VENUE_HOME[slug] ?? null;
  return { trade_url: deep ?? home, is_deep_link: deep !== null, venue_home: home };
}

import type { BestVenueEntry } from "./types";

export interface FeedTradeTarget {
  url: string | null;
  label: string; // text shown before the ↗ glyph
  title: string;
  routesToBest: boolean; // true when we route to a venue other than the row's own
}

// Resolve a feed row's Trade action. Prefers the asset's batch-resolved BEST
// venue (so the feed routes to the cleanest execution), and falls back to the
// row's own venue when no best-venue entry is available. Surfaces the best venue
// name in the label when it differs, so routing away is never a surprise.
export function feedTradeTarget(
  row: {
    venue: string;
    venue_slug: string;
    symbol: string;
    base_asset: string;
    stale: boolean;
  },
  best?: BestVenueEntry | null,
): FeedTradeTarget {
  const own = resolveTradeLink(row.venue_slug, row.symbol, row.base_asset);
  const useBest = !!best?.trade_url;
  const url = useBest ? best!.trade_url : own.trade_url;
  const isDeep = useBest ? best!.is_deep_link : own.is_deep_link;
  const routesToBest = useBest && best!.venue !== row.venue;

  if (!url) {
    return { url: null, label: "—", title: "No external link known for this venue yet.", routesToBest: false };
  }
  if (routesToBest) {
    const exec = best!.execution_score != null ? ` · Exec ${Math.round(best!.execution_score)}` : "";
    const verify = best!.low_confidence ? " · verify before routing" : "";
    return {
      url,
      label: best!.venue,
      title: `Best venue for ${row.base_asset}: ${best!.venue}${exec}${verify}`,
      routesToBest: true,
    };
  }
  return {
    url,
    label: isDeep ? "Trade" : "Open",
    title: row.stale
      ? "Data delayed; confirm on venue"
      : isDeep
        ? `Trade ${row.symbol} on ${row.venue}`
        : `Open ${row.venue}`,
    routesToBest: false,
  };
}
