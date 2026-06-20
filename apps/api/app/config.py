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

    # Comma-separated list of enabled connector slugs.
    enabled_venues: str = "binance,bybit"

    # Cap markets collected per venue to keep MVP collection fast and within rate limits.
    max_markets_per_venue: int = 40

    # HTTP client settings for collectors.
    http_timeout_seconds: float = 30.0

    # Allow the frontend dev server.
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"

    @property
    def venue_list(self) -> list[str]:
        return [v.strip() for v in self.enabled_venues.split(",") if v.strip()]

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


settings = Settings()
