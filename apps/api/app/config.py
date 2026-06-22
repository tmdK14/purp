"""Application configuration loaded from environment variables.

Keep this venue-agnostic: the product is a universal data/execution router,
and connectors (Binance, Bybit, ... later OKX/Hyperliquid/Drift/dYdX) are just
plugins that populate a normalized data layer.
"""
from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="PURP_", extra="ignore")

    # SQLite for local MVP; schema is portable to PostgreSQL/TimescaleDB.
    database_url: str = "sqlite:///./purp.db"

    # Comma-separated list of enabled connector slugs. Available connectors:
    #   CEX: binance, bybit
    #   DEX: hyperliquid, dydx, aster, lighter, variational, drift
    # `binance` is omitted: our proxy (Decodo) blocks crypto/financial targets by
    # category, so Binance only ever returns 403 and falls back to mock data.
    # `drift` is omitted: its data API WAF-blocks datacenter IPs. Re-enable either
    # via PURP_ENABLED_VENUES once a Binance-capable / Drift-capable proxy is set.
    enabled_venues: str = "bybit,hyperliquid,dydx,aster,lighter,variational"

    # Max markets listed per venue. 0 = unlimited (collect EVERY perp pair).
    max_markets_per_venue: int = 0

    # Order books (+ Binance per-symbol open interest) are fetched only for the
    # top-N most liquid pairs per venue, to stay within exchange rate limits while
    # still listing every pair. 0 = fetch for all (slow / rate-limit risk).
    orderbook_top_n: int = 250

    # HTTP client settings for collectors.
    http_timeout_seconds: float = 30.0

    # Keep the screener pre-populated without a manual "Refresh data": run the
    # collector once on startup, then (if > 0) refresh every N seconds. Railway's
    # SQLite DB is wiped on each deploy, so this repopulates it automatically.
    auto_collect: bool = True
    collect_interval_seconds: int = 300
    # Keep only the most recent N snapshots per market (retention / speed).
    snapshot_retention_per_market: int = 300

    # Optional outbound proxy for collectors. Exchanges (Binance/Bybit) block many
    # datacenter IPs; set this to an exchange-reachable (residential) proxy when
    # hosting on a blocked cloud IP. Empty = direct.
    #
    # Two ways to supply credentials:
    #   1. Full URL in http_proxy, e.g. http://user:pass@host:port
    #   2. http_proxy as scheme://host:port PLUS proxy_username / proxy_password
    #      (preferred — credentials are URL-encoded for you, so special characters
    #       like '=' in the password are safe).
    http_proxy: str = ""
    proxy_username: str = ""
    proxy_password: str = ""

    # Exact origins allowed by CORS (the dev server by default). Production
    # origins are matched by cors_origin_regex below, so they work even if this
    # env var is never set on the host.
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"

    # Regex for production origins: the purp.win apex + any subdomain (www, …) and
    # the Cloudflare Pages project domain + its per-deploy preview subdomains.
    # An origin is allowed if it matches the exact list OR this regex.
    cors_origin_regex: str = (
        r"https://([a-z0-9-]+\.)?(purp\.win|purp-win\.pages\.dev)"
    )

    @property
    def venue_list(self) -> list[str]:
        return [v.strip() for v in self.enabled_venues.split(",") if v.strip()]

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


settings = Settings()
