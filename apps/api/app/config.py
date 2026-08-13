"""Application configuration loaded from environment variables.

Keep this venue-agnostic: the product is a universal data/execution router,
and connectors (Binance, Bybit, ... later OKX/Hyperliquid/Drift/dYdX) are just
plugins that populate a normalized data layer.
"""
from __future__ import annotations

import json
import os
import re
import warnings
from pathlib import Path

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Deprecated paper-simulation environment variables. The corresponding Settings
# fields were removed (paper trading is no longer a runtime mode). These names
# are kept ONLY so an existing production environment that still sets them does
# not break startup -- `env_prefix="PURP_"` + `extra="ignore"` means an unknown
# PURP_* var is already ignored, but we additionally emit a clear deprecation
# warning so operators know the variable does nothing and can remove it. None of
# these ever activate any behavior again.
DEPRECATED_SIMULATION_ENV_VARS: tuple[str, ...] = (
    "PURP_PAPER_TRADING_ENABLED",
    "PURP_SHADOW_MODE_ENABLED",
    "PURP_PAPER_DEPOSITS_ENABLED",
    "PURP_PAPER_WITHDRAWALS_ENABLED",
    "PURP_V1_PAPER_INITIAL_BALANCE",
    "PURP_ALLOW_MOCK_FALLBACK",
)


class SimulationModeRejected(RuntimeError):
    """A deprecated simulation/paper env var was set to an ENABLING value.

    Paper/simulation is not a runtime mode. A request to *select* it (a truthy
    flag, or a non-zero paper balance) is rejected at startup — fail closed —
    rather than silently ignored, so no environment can attempt to turn paper on.
    """


def _is_enabling_value(name: str, raw: str) -> bool:
    """True if ``raw`` is an attempt to ENABLE paper/simulation.

    Boolean flags: truthy = ``1/true/yes/on/enable(d)`` (case-insensitive).
    ``PURP_V1_PAPER_INITIAL_BALANCE``: a non-zero numeric is an enabling value.
    Anything else (``0/false/no/off/""`` or an unparseable balance) is inert.
    """
    v = raw.strip().lower()
    if name == "PURP_V1_PAPER_INITIAL_BALANCE":
        try:
            return float(v) != 0.0
        except ValueError:
            return False
    return v in {"1", "true", "yes", "on", "enable", "enabled"}


def reject_enabled_simulation_env() -> None:
    """Fail closed if any deprecated simulation var is set to an enabling value.

    Present-but-inert values (e.g. ``=false``/``=0``) do NOT raise — they are
    surfaced by :func:`warn_deprecated_simulation_env` — so a leftover disabled
    flag never crashes a deployment, but an attempt to *select* paper does.
    """
    enabling = [
        name
        for name in DEPRECATED_SIMULATION_ENV_VARS
        if name in os.environ and _is_enabling_value(name, os.environ[name])
    ]
    if enabling:
        raise SimulationModeRejected(
            "paper/simulation is not a runtime mode and cannot be enabled; "
            "remove these environment variable(s): " + ", ".join(sorted(enabling))
        )


def warn_deprecated_simulation_env() -> None:
    """Warn (once per construction) for any deprecated simulation env var set.

    Compatibility only: these variables are ignored and activate no behavior.
    Emits both a ``DeprecationWarning`` (for test/CI visibility) and a logger
    warning (for operators reading deployment logs).
    """
    present = [name for name in DEPRECATED_SIMULATION_ENV_VARS if name in os.environ]
    if not present:
        return
    # Lazy import: this runs during `Settings()` construction, which can happen
    # at import time before logging is configured -- `log_event` degrades
    # gracefully, and the import must not create a cycle with app.config.
    from .v1.observability.logging import get_logger, log_event

    logger = get_logger("app.config")
    for name in present:
        message = (
            f"{name} is a deprecated paper-simulation setting; it is ignored and "
            "activates no behavior. Remove it from the environment."
        )
        warnings.warn(message, DeprecationWarning, stacklevel=2)
        log_event(
            logger,
            "WARNING",
            "config.deprecated_simulation_env",
            message,
            variable=name,
        )


def resolve_seed_path(raw: str, here: Path) -> Path:
    """Locate a relative seed file from whichever root the app was deployed under.

    Development runs from the repo, where this module sits five directories deep;
    the container copies `app` under WORKDIR and it sits three. Walking the
    ancestors finds the file either way. Indexing a fixed level instead worked
    locally and raised IndexError in the image — and because the wallet loop logs
    and swallows exceptions, that surfaced only as a cohort that never seeded.
    """
    path = Path(raw)
    if path.is_absolute():
        return path
    for base in here.parents:
        candidate = base / path
        if candidate.exists():
            return candidate
    # Nothing matched; hand back the API-root guess so the caller reports it
    # missing rather than raising here.
    return (here.parents[1] if len(here.parents) > 1 else here.parent) / path


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="PURP_", extra="ignore")

    # Phase 6 WS3: deployment environment. Validated to exactly these three
    # values -- anything else (a typo like "prod" or "local") fails Settings
    # construction rather than silently behaving like development, since
    # environment gates the metrics-token requirement below.
    environment: str = "development"

    # Prometheus metrics endpoint bearer token. staging/production must set
    # this (see `validate_metrics_config`) -- an unauthenticated metrics
    # endpoint leaks internal operational detail outside development. Follows
    # the `admin_token` style: empty by default, required via env in real
    # deployments.
    metrics_token: str = ""
    # Dev-only convenience: lets an operator hit /metrics from localhost
    # without a token. This setting alone does NOT exempt anything -- the
    # request-time check (Task 5) also requires the caller's address to
    # actually be loopback. Defined here now so downstream tasks/config docs
    # have a stable name; the exemption logic itself is out of scope for this
    # task.
    metrics_allow_unauthenticated_loopback: bool = False

    # SQLite for local dev; schema is portable to PostgreSQL/TimescaleDB. In
    # production we point this at a persistent Postgres so history survives deploys
    # (see _resolve_database_url for Railway's injected DATABASE_URL).
    database_url: str = "sqlite:///./purp.db"

    # Phase 6 WS4: directory for database backups (pg_dump artifacts + their
    # metadata/checksums). Empty by default so nothing is ever written unless an
    # operator opts in. Backups are SENSITIVE: they must live OUTSIDE the repo
    # tree (this is intentionally not defaulted to a path under the checkout)
    # and are never committed (see .gitignore). The backup/restore tooling reads
    # this via the CLI; the API never touches it.
    backup_dir: str = ""

    # Comma-separated list of enabled connector slugs. Available connectors:
    #   CEX: binance, bybit, coinbase-intl, bitget, kraken-futures
    #   DEX: hyperliquid, dydx, aster, lighter, variational, drift, trade-xyz
    #   pre-IPO sources: trade-xyz (Hyperliquid HIP-3), coinbase-intl, bitget,
    #     kraken-futures (each filtered to the curated private-company allowlist)
    # `binance` is omitted: our proxy (Decodo) blocks crypto/financial targets by
    # category, so Binance only ever returns 403 and falls back to mock data.
    # `drift` is omitted: its data API WAF-blocks datacenter IPs. Re-enable either
    # via PURP_ENABLED_VENUES once a Binance-capable / Drift-capable proxy is set.
    # NOTE: if PURP_ENABLED_VENUES is set in the host env (Railway), update it there
    # too — this default only applies when the env var is unset.
    enabled_venues: str = (
        "bybit,hyperliquid,dydx,aster,lighter,variational,"
        "trade-xyz,coinbase-intl,bitget,kraken-futures"
    )

    # Max markets listed per venue. 0 = unlimited (collect EVERY perp pair).
    max_markets_per_venue: int = 0

    # Order books (+ Binance per-symbol open interest) are fetched only for the
    # top-N most liquid pairs per venue, to stay within exchange rate limits while
    # still listing every pair. 0 = fetch for all (slow / rate-limit risk).
    orderbook_top_n: int = 250

    # HTTP client settings for collectors.
    http_timeout_seconds: float = 30.0

    # Abuse guard for the collection endpoints. The blocking /jobs/collect-once is
    # admin-only (requires this token via X-Admin-Token; unset = endpoint disabled).
    # The public background /jobs/collect (UI "Refresh data") can't be hammered:
    # it no-ops if a collection ran within the cooldown window.
    admin_token: str = ""
    manual_collect_cooldown_seconds: int = 60

    # Live-trading Plan 2: the Robinhood Chain Lighter environment selector.
    # Chooses the venue base URL only; never holds or references a credential.
    # Signing/read-auth live behind the Plan 3 signer ports.
    lighter_environment: str = "testnet"  # testnet | mainnet

    # Live-trading Plan 6A: the private (Railway internal-network) URL of the
    # isolated purp-lighter-signer service and the shared internal token the API
    # presents on every request (header `x-internal-token`). Both default EMPTY
    # so the dispatch client fails CLOSED (returns a DISABLED state, never
    # simulates) until an operator wires the private signer. The token is a
    # `SecretStr` so it never appears in repr, logs, or health output. Env:
    # PURP_SIGNER_BASE_URL / PURP_SIGNER_INTERNAL_TOKEN / PURP_SIGNER_REQUEST_TTL_MS.
    signer_base_url: str = ""
    signer_internal_token: SecretStr = SecretStr("")
    # Short per-request expiry sent as `expires_at_ms = now + ttl`. Kept small so
    # a captured request cannot be replayed after a brief window; the signer also
    # rejects an expired request (400).
    signer_request_ttl_ms: int = 15000

    # ------------------------------------------------------------------
    # Live-trading Plan 7 (mainnet pivot) — PRODUCTION configuration contract.
    #
    # These are NAMES-ONLY additions: every field defaults to an empty/inert
    # value so existing development/staging/testnet flows and the 3000+ tests are
    # completely unaffected. They only become required (and are cross-validated)
    # when `environment == "production"`, which is enforced fail-closed by
    # `validate_production_config` (called from app.main, NOT here, so `Settings()`
    # construction stays lenient for tests — mirroring validate_database_config).
    #
    # No field here ever holds a real secret in the repo; secrets are supplied by
    # the operator at deploy time via the env vars named below. The two Privy
    # secret-bearing values are wrapped in SecretStr so they never appear in
    # repr/logs/health output.
    #   PURP_MAINNET_API_URL / PURP_MAINNET_WS_URL — the verified RH-Lighter
    #     mainnet REST + WS endpoints (https://api.rh.lighter.xyz /
    #     wss://api.rh.lighter.xyz/stream). Blank in non-production.
    #   PURP_MAINNET_ACCOUNT_INDEX / PURP_MAINNET_API_KEY_INDEX — resolved after
    #     mainnet account discovery + api-key slot discovery (Phase 5). -1 == the
    #     honest "unresolved" sentinel; readiness reports UNKNOWN, never guesses.
    mainnet_api_url: str = ""
    mainnet_ws_url: str = ""
    mainnet_account_index: int = -1
    mainnet_api_key_index: int = -1

    # Mainnet API-KEY REGISTRATION arming (owner-signed ChangePubKey). Deliberately
    # SEPARATE from live_submission_enabled: registration must be possible BEFORE
    # submission is enabled (submission requires the resolved api-key index that
    # registration produces). Fail closed by default. The L1 RPC URL for the
    # Robinhood Chain mainnet has no verified in-repo default and MUST be supplied
    # by the operator; blank means the mainnet L1 chain config is unavailable and
    # every owner-signing path refuses.
    #   PURP_MAINNET_REGISTRATION_ENABLED / PURP_MAINNET_L1_RPC_URL
    mainnet_registration_enabled: bool = False
    mainnet_l1_rpc_url: str = ""

    # Production Privy application (separate from the staging app). Public app id
    # is safe; the app secret is a SecretStr. The authorization private key and
    # its key id, plus the server-wallet id/address, live in the signer/privy
    # boundary — named here for the config contract + production validation only.
    #   PURP_PROD_PRIVY_APP_ID / PURP_PROD_PRIVY_APP_SECRET /
    #   PURP_PROD_PRIVY_WALLET_ID / PURP_PROD_PRIVY_WALLET_ADDRESS
    prod_privy_app_id: str = ""
    prod_privy_app_secret: SecretStr = SecretStr("")
    prod_privy_wallet_id: str = ""
    prod_privy_wallet_address: str = ""

    # Global submission + emergency-stop switches. Submission is DISABLED BY
    # DEFAULT (fail closed); Phase 1 keeps it false and the production-readiness
    # command asserts it. The emergency stop, when true, blocks new order
    # submission and stops autonomous evaluation from emitting executable
    # commands while preserving reconciliation + read-only data.
    #   PURP_LIVE_SUBMISSION_ENABLED / PURP_EMERGENCY_STOP_ENABLED
    live_submission_enabled: bool = False
    emergency_stop_enabled: bool = False

    # Wallet-signature sessions. Nonces and opaque session-token hashes live in
    # the database; raw tokens are only returned once. The public mutation rate
    # limit is deliberately conservative and can be raised behind an API gateway.
    auth_domain: str = "purp.win"
    auth_nonce_ttl_seconds: int = 300
    auth_session_ttl_hours: int = 24
    mutation_rate_limit_per_minute: int = 30

    # Privy hybrid login (V1). Disabled by default. When enabled, BOTH the app id
    # and the dashboard-exported verification key are required -- enforced at
    # startup by `validate_privy_config` (fails closed). The verification key is
    # wrapped in `SecretStr` so it never appears in repr, logs, health output, or
    # serialized config; read it intentionally via `.get_secret_value()`. Task 0
    # proved the key is ES256/P-256, so only the verification key is needed for
    # local token verification -- there is deliberately NO app secret / REST
    # fallback in V1. Concrete env vars carry the `PURP_` prefix:
    # PURP_PRIVY_AUTH_ENABLED / PURP_PRIVY_APP_ID / PURP_PRIVY_VERIFICATION_KEY /
    # PURP_PRIVY_IDENTITY_MAX_AGE_SECONDS.
    privy_auth_enabled: bool = False
    privy_app_id: str = ""
    privy_verification_key: SecretStr = SecretStr("")
    privy_identity_max_age_seconds: int = 300

    # Global request body-size cap (memory-exhaustion guard). Applies to every
    # POST/PUT/PATCH across the whole app -- /auth, launchpad, investor, and
    # admin routes included -- so a caller cannot force an uncapped read into
    # memory before validation ever runs. Deliberately looser than the
    # runtime-specific `_MAX_RUNTIME_REQUEST_BYTES` (1 MiB) in main.py, which
    # stays the binding limit for `/v1/runtime/*`.
    max_request_bytes: int = 2 * 1024 * 1024

    # Custom-runtime security and protocol bounds. Runtime credentials are
    # separate from wallet sessions; the pepper is deployment secret material
    # and intentionally has no committed default value.
    agent_key_pepper: str = ""
    agent_key_pepper_version: int = 1
    agent_key_previous_peppers_json: str = "{}"

    # Phase 6 WS2 admin controls. The admin-session pepper is deliberately
    # separate from `agent_key_pepper` -- a human operator's bearer session and
    # a deployed agent's runtime credential must not share hashing material,
    # so rotating one can never silently affect the other. Comma-separated
    # `admin_addresses` is the login allowlist; empty means nobody, so a
    # forgotten config denies rather than admits (see `admin_address_list`).
    admin_addresses: str = ""
    admin_session_pepper: str = ""
    admin_session_pepper_version: int = 1
    admin_session_previous_peppers_json: str = "{}"
    admin_session_ttl_minutes: int = 15

    # Phase 6 WS2 Task 4: loopback admin-login state machine. The callback
    # path is the only path segment `validate_loopback_redirect` will accept
    # on a `http://127.0.0.1:<port>/...` redirect URI -- anything else
    # (wrong path, wrong host, https, fragments, user-info) is rejected.
    admin_callback_path: str = "/purp-admin/callback"
    admin_login_request_ttl_seconds: int = 300
    admin_exchange_code_ttl_seconds: int = 60
    # `create` and `exchange` live at fixed paths, so the global
    # `mutation_rate_limit` middleware (keyed on `ip:path`) already limits
    # them strictly per-IP. `approve` embeds `request_id` in its path, which
    # would otherwise give every distinct request_id its own bucket -- this
    # explicit limit, keyed on IP alone, closes that gap (see
    # `approve_login_request`).
    admin_login_rate_limit_per_minute: int = 10
    runtime_redis_url: str = "redis://localhost:6379/0"
    runtime_require_redis: bool = False
    runtime_protocol_supported: str = "3.0"
    runtime_protocol_deprecated: str = "2.0"
    runtime_sdk_supported: str = "0.3.0"
    runtime_heartbeat_interval_seconds: int = 15
    runtime_heartbeat_persist_seconds: int = 30
    runtime_healthy_sample_seconds: int = 300
    runtime_degraded_seconds: int = 45
    runtime_disconnected_seconds: int = 120
    runtime_monitor_seconds: int = 10
    runtime_last_used_persist_seconds: int = 300
    runtime_decision_max_bytes: int = 32 * 1024
    runtime_log_batch_max_bytes: int = 64 * 1024
    runtime_log_batch_max_items: int = 100
    runtime_market_candle_limit: int = 500
    readiness_market: str = "BTC-PERP"
    readiness_notional: float = 1.0

    # Wallet intelligence loop. By default the 76-account roster is rebuilt from
    # both Hyperliquid and Lighter every six hours. Lighter gets a deliberately
    # smaller slice because its public account API is per-account and rate-limited.
    # Static Hyperliquid seeds remain an opt-in fallback when discovery is disabled.
    wallet_auto_collect: bool = True
    wallet_collect_interval_seconds: int = 1800
    wallet_discovery_enabled: bool = True
    wallet_discovery_interval_seconds: int = 21600
    wallet_discovery_limit: int = 76
    wallet_discovery_candidate_limit: int = 160
    wallet_discovery_min_selected: int = 20
    wallet_discovery_lighter_limit: int = 16
    wallet_discovery_lighter_candidate_limit: int = 50
    wallet_discovery_lighter_market_limit: int = 5
    wallet_discovery_lighter_trade_limit: int = 100
    wallet_discovery_lighter_min_selected: int = 5
    wallet_discovery_lighter_min_equity_usd: float = 25_000.0
    wallet_discovery_lighter_min_notional_usd: float = 25_000.0
    wallet_discovery_lighter_max_positions: int = 40
    wallet_discovery_lighter_incumbent_share: float = 0.75
    # At most two 100-row Explorer pages per account keeps a 16-account pass
    # below Lighter's documented 90-weight rolling-minute Explorer allowance.
    wallet_lighter_log_pages: int = 2
    # Hyperliquid allows only 10 unique users across user-specific WebSocket
    # subscriptions per IP. The stream rotates compliant batches and REST remains
    # the authoritative reconciliation path.
    wallet_event_stream: bool = True
    wallet_event_stream_max_users: int = 10
    wallet_event_stream_rotate_seconds: int = 60
    wallet_event_tick_min_seconds: int = 30
    wallet_seed_addresses: str = ""
    # Newline- or comma-delimited addresses, '#' comments allowed. Relative paths
    # resolve from the repository root. Merged with wallet_seed_addresses.
    wallet_seed_file: str = ""
    wallet_min_observations: int = 24
    # Independent open-to-close/reversal decisions, not repeated snapshots of
    # the same position, are the qualification sample.
    wallet_min_trade_episodes: int = 20
    wallet_min_active_days: int = 14
    wallet_min_assets: int = 3
    wallet_copy_execution_cost_bps: float = 8.0
    wallet_signal_freshness_half_life_hours: float = 24.0
    wallet_cluster_similarity: float = 0.92
    wallet_default_cohort_slug: str = "hl-top-balanced"
    # How many positions a single wallet may vote with, strongest conviction
    # first. Breadth is not conviction: an unbounded wallet running a basis book
    # across 169 coins outvotes a focused trader 169 to 2, at ~1% of equity per
    # leg. Capping the footprint makes a wallet speak with its real views.
    wallet_max_votes: int = 3
    # Marketplace cohort vault slots. Coins are chosen by feed potential among
    # those the cohort covers, and slots fill as coverage appears rather than all
    # at once.
    vault_max_count: int = 10

    # Keep the screener pre-populated without a manual "Refresh data": run the
    # collector once on startup, then (if > 0) refresh every N seconds. With a
    # persistent DB each pass appends to history rather than rebuilding from scratch.
    auto_collect: bool = True
    # Full pass (bulk tickers + per-symbol order books + scoring) cadence.
    collect_interval_seconds: int = 300
    # Fast pass (bulk tickers only: price/funding/OI/volume) cadence — keeps the
    # live ranking tracking fast moves without the heavy order-book calls every
    # cycle. 0 disables the split (every pass is a full pass).
    fast_collect_interval_seconds: int = 30
    # Headline scores (quality/interest) are percentile ranks against the current
    # universe, so a market's score moves whenever *other* markets move. Without
    # smoothing that reads as random flicker and erodes trust. We EMA-smooth the
    # published score across passes: published = alpha*new + (1-alpha)*previous.
    # 1.0 = no smoothing (pure latest); lower = steadier but slower to react.
    score_smoothing_alpha: float = 0.3

    # Look-back window for the "change" signals (OI change, volume change). These
    # MUST be measured over a fixed horizon, NOT the collection cadence — otherwise
    # "OI +40%" silently means "+40% in the last 30s" on a fast pass and becomes
    # noise that pins twitchy markets to the top of the feed. The baseline is the
    # most recent snapshot at least this old; markets without that much history
    # report no change (None) rather than a mislabeled short-window delta.
    # Keep in sync with the frontend CHANGE_WINDOW_LABEL.
    change_window_seconds: int = 3600  # 1h

    # Time-series retention: keep this many days of snapshots per market. 0 = keep
    # forever (never do this in production — see below).
    #
    # Sizing: at the 30s fast cadence each market writes ~2,880 market_snapshots
    # AND ~2,880 metric_scores per day. Across ~1,900 markets that is ~11M rows/day.
    # The old 7-day value implied ~80M rows (tens of GB) and filled the production
    # volume, which froze the feed for ~20h. It bought nothing: every chart endpoint
    # reads at most the last 500 rows per market (~4h at this cadence), so days 1-7
    # of that history were never served to anyone. 2 days is already ~10x the
    # deepest read.
    snapshot_retention_days: int = 2
    # Hard per-market row cap, alongside the age prune. At the 30s cadence this is
    # the control that actually binds (1,500 rows ~= 12.5h), and it keeps a single
    # hyperactive market from crowding out the rest. 3x the deepest chart read.
    # 0 = no cap.
    snapshot_retention_per_market: int = 1500
    # market_alerts is derived, append-only, and re-emitted every pass for every
    # tagged market (~1.7M rows/day here). It was excluded from retention entirely,
    # which is what actually filled the disk. Only the newest ~100 rows are ever
    # read, so hours — not days — is the right unit. 0 = keep forever.
    alert_retention_hours: int = 12
    # Don't re-emit an alert that is already standing. A tag like "Thin Liquidity"
    # persists for hours, but every pass used to insert a fresh row for it — ~100x
    # write amplification, and it broke the feature too: /alerts returns the newest
    # 100 rows, which meant 100 copies of the same pass instead of a history. An
    # alert now fires when it is newly raised, then stays quiet for this long.
    alert_dedupe_seconds: int = 3600
    # Janitor cadence. Runs independently of collection (a failing collector must
    # never stop retention) and once at startup before the first write. 0 disables.
    retention_interval_seconds: int = 900
    # VACUUM after pruning. On Postgres a DELETE only marks tuples dead — without
    # this the volume keeps filling even as rows are pruned. Plain VACUUM, not FULL
    # (FULL needs ~2x the table size free, which is precisely what a full disk
    # lacks).
    vacuum_after_prune: bool = True
    # Trailing window kept for wallet observations (snapshots + positions), which
    # feed scoring. Unbounded before this — one account snapshot and several
    # position rows per wallet every pass, forever. The pruner never drops a wallet
    # below wallet_min_observations, and longevity scoring already saturates at 90
    # days, so a generous window costs almost nothing in signal. 0 = keep forever.
    # (wallet_scores is always pruned to the latest row per wallet regardless — it
    # is recomputed each pass and only the newest is ever read.)
    wallet_history_days: int = 120
    # Agent runtime retention. Runs, decisions, evidence links, activity events
    # and closed positions are written every evaluation cycle and only the newest
    # page is ever read — the same shape as market_alerts, which is what actually
    # filled the volume. Metrics get a longer window because they draw the equity
    # curve a user expects to keep. 0 = keep forever (don't, in production).
    agent_runtime_retention_days: int = 30
    agent_metric_retention_days: int = 120
    # Deactivate a market once its newest snapshot is older than this. Delisted /
    # halted instruments stop receiving snapshots but otherwise linger as active
    # forever; this drops them from the universe. Generous so a venue blip never
    # trips it, and markets reactivate automatically if the venue re-lists them.
    # 0 = never deactivate.
    inactive_market_after_hours: int = 24

    # Agent Launchpad model provider. Unset = no provider: goal interpretation and
    # route generation fall back to deterministic templates rather than failing,
    # so the create -> test flow stays exercisable in dev and CI without a key.
    llm_api_key: str = ""
    llm_model: str = "claude-opus-4-8"
    # Per-agent lifetime model spend cap, in USD. Checked before each call, so an
    # agent stuck in a revision loop costs at most one request past the cap.
    # 0 = uncapped (do not use in production).
    llm_agent_budget_usd: float = 5.0
    # Launchpad is opt-in per deployment; the routes 404 while it is off.
    launchpad_enabled: bool = True
    # V1 product gates are enforced in backend dependencies and services. The
    # two live modes stay off even when the legacy execution adapter is enabled.
    agent_creation_enabled: bool = True
    custom_agents_enabled: bool = True
    template_agents_enabled: bool = True
    developer_fees_enabled: bool = False
    v1_nav_max_mark_age_seconds: int = 300
    v1_nav_snapshot_interval_seconds: int = 3600
    v1_deposit_quote_tolerance_bps: int = 50
    v1_quote_ttl_seconds: int = 30
    v1_fee_period_days: int = 30
    v1_fee_settlement_enabled: bool = False
    v1_max_performance_fee_bps: int = 3000
    # Vault-accounting cycle scheduling. `run_vault_accounting_cycle` is an
    # idempotent upsert (each step re-runs safely against the same `now`, and is
    # safe under a second concurrent worker), so correctness does not depend on
    # exactly-once execution. The gate exists because two API instances share
    # one database: without it every instance would schedule the same cycle,
    # duplicating the write load for no benefit. Default OFF so the loop never
    # silently starts in an environment (or in tests) that did not opt in --
    # exactly one deployment should be configured to run it.
    v1_vault_accounting_enabled: bool = False
    v1_vault_accounting_interval_seconds: int = 300
    restricted_live_enabled: bool = False
    public_live_enabled: bool = False
    # JSON maps from flag name to subject IDs. Allowlists can enable a subject
    # while the global default is false; malformed input fails closed.
    feature_flag_user_allowlists: str = "{}"
    feature_flag_agent_allowlists: str = "{}"
    # Paper agent worker. Each pass claims at most a handful of due deployments
    # and evaluates them in a worker thread. 0 disables the loop entirely, which
    # is what a deployment that only wants the read APIs should set.
    agent_worker_enabled: bool = True
    agent_worker_interval_seconds: int = 60
    # Legacy live-agent gate (System B was removed in Plan 2). Retained only as
    # a safety-audit flag: `v1/recovery/integrity.py` asserts it stays False so a
    # stray live flag is surfaced. No code path enables live trading in Plan 2.
    agent_live_trading_enabled: bool = False
    # Ceiling on concurrently running deployments per owner, so one account
    # cannot saturate the worker.
    agent_max_deployments_per_owner: int = 5
    # Ceiling on sources per agent, so one workspace cannot fill the volume.
    launchpad_max_sources: int = 50

    # Agent-to-agent network. Off by default: it is the one subsystem where an
    # agent's inputs are authored by another user's agent, so it should be an
    # affirmative choice rather than something a deployment inherits.
    # Phase 6 WS7 (release-controls): defaults OFF for V1. Agent-to-agent
    # networking exposes an agent to inputs authored by other users' agents, so
    # it must be an affirmative production opt-in (env override or allowlist),
    # never inherited by default. All four read sites in
    # `services/agent_network.py` already fail closed when this is False.
    agent_network_enabled: bool = False
    # Fallback ceiling for senders with no per-permission limit. A grant may set
    # its own lower `max_messages_per_hour`; the tighter of the two wins.
    agent_network_max_messages_per_hour: int = 60
    # How long an observation stays usable when the sender names no expiry.
    # Deliberately short: a peer's read on a market ages badly, and a signal that
    # outlives its relevance is worse than a missing one because its staleness is
    # invisible at the point of use.
    agent_network_default_ttl_seconds: int = 900
    # Hard ceiling on any sender-supplied expiry, so a peer cannot mint a signal
    # that votes for a week.
    agent_network_max_ttl_seconds: int = 86400
    agent_network_retention_days: int = 30

    # Scheduled re-fetch of URL sources. Without it an attached link is a
    # permanent snapshot: an agent citing a page that has since been rewritten
    # shows the old text with a current retrieval time, which is precisely the
    # kind of quiet staleness the provenance record exists to prevent.
    #
    # A changed page becomes a new source record rather than an edit, because
    # past decisions cite the old one by id. 0 disables the loop.
    agent_source_refresh_enabled: bool = True
    agent_source_refresh_interval_seconds: int = 3600
    # A source is re-fetched once it is older than this.
    agent_source_max_age_seconds: int = 21_600  # 6 hours
    # Ceiling per pass, so a workspace with many links cannot monopolise the
    # loop or hammer one publisher.
    agent_source_refresh_batch: int = 20

    # ---- Phases 7–8: guarded live venue bridge -------------------------------
    #
    # Four independent gates stand between a paper agent and a real order, and
    # every one of them must be opened deliberately. They are separate settings
    # rather than one because they fail differently: a flag can be flipped by
    # mistake, an allowlist cannot silently include everyone, and a shadow record
    # cannot be faked by configuration at all.
    #
    # Comma-separated owner addresses permitted to run live deployments. Empty
    # means nobody — an unset allowlist denies rather than admits, so forgetting
    # to configure it cannot be what puts an agent into production.
    agent_live_beta_addresses: str = ""
    # Shadow mode runs the entire live path except the submission, recording what
    # *would* have been sent. A deployment must accumulate this many shadow
    # decisions before it is eligible for live, so the bridge is exercised
    # against real market data before it is trusted with an order.
    agent_shadow_min_decisions: int = 20
    # Ceiling on a single agent-originated live order, independent of the
    # account's own limit. Deliberately small: the first real orders should be
    # boring, and this is the number to raise once they have been.
    agent_live_max_order_usd: float = 250.0
    # Venues an agent may reach live. Hyperliquid is Phase 7; Lighter is Phase 8
    # and stays out until its reconciliation path is proven.
    agent_live_venues: str = "hyperliquid"
    # A live order requires a venue position comparison no older than this.
    #
    # Without it, "no reconciliation has ever run" is indistinguishable from
    # "the venue agrees with us" — `detect_drift` returns an empty list in both
    # cases, and an agent would trade on an unverified picture forever. Today
    # reconciliation is operator-triggered for Hyperliquid and absent for
    # Lighter, so this gate is what makes that absence fail closed instead of
    # fail silent. 0 disables the check and should not be used in production.
    agent_live_max_reconciliation_age_seconds: int = 900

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

    # Regex for production origins: the purp.win apex + any subdomain (app, www, …)
    # and both Cloudflare Pages projects + their per-deploy preview subdomains —
    # purp-win serves the main site, purp-app serves the agent app at app.purp.win.
    # An origin is allowed if it matches the exact list OR this regex.
    cors_origin_regex: str = (
        r"https://([a-z0-9-]+\.)?(purp\.win|purp-win\.pages\.dev|purp-app\.pages\.dev)"
    )

    # Response security headers (audit item 23). HSTS asserts the browser must
    # only ever speak HTTPS to this host, which is only true once TLS is
    # terminated in front of the API -- local dev and plain-HTTP deployments
    # must not send it, so this defaults off and is an explicit deployment
    # opt-in (set once the host is served exclusively over HTTPS).
    security_hsts_enabled: bool = False

    def model_post_init(self, __context: object) -> None:
        # Fail closed if any deprecated paper-simulation var is set to an
        # ENABLING value (an attempt to select paper/simulation is rejected).
        reject_enabled_simulation_env()
        # Otherwise surface (but never activate) an inert legacy leftover.
        warn_deprecated_simulation_env()

    @model_validator(mode="after")
    def _validate_environment(self) -> "Settings":
        allowed = {"development", "staging", "production"}
        if self.environment not in allowed:
            raise ValueError(
                f"environment must be one of {sorted(allowed)}, got {self.environment!r}"
            )
        return self

    @model_validator(mode="after")
    def _resolve_database_url(self) -> "Settings":
        url = (self.database_url or "").strip()
        # Railway's Postgres plugin injects an unprefixed DATABASE_URL. When the
        # caller hasn't explicitly set PURP_DATABASE_URL, adopt it so the backend
        # uses the persistent DB with no extra wiring.
        if not os.getenv("PURP_DATABASE_URL"):
            injected = (os.getenv("DATABASE_URL") or "").strip()
            if injected:
                url = injected
        # Boot guard: a blank value or an unresolved Railway reference (e.g.
        # "${{Postgres.DATABASE_URL}}" when the service name is wrong) must not
        # crash-loop the app. Fall back to local sqlite and log loudly so the
        # misconfiguration is visible without taking the API down.
        if not url or "${" in url:
            # Lazy import: this validator runs during `Settings()` construction,
            # which happens at import time before `configure_logging` has
            # necessarily run -- `log_event` degrades gracefully either way
            # (stdlib logging's last-resort handler still surfaces it), but the
            # import itself must not create a cycle with the rest of app.config.
            from .v1.observability.logging import get_logger, log_event

            # Never log the raw value -- a Postgres URL commonly embeds
            # `user:password@host`, and that shape doesn't match the
            # field-name-based secret detector (the key here is "url", not
            # "password"/"token"). Only the coarse reason is safe to log.
            log_event(
                get_logger("app.config"), "WARNING", "config.database_url.unresolved",
                "database_url empty/unresolved; falling back to ephemeral sqlite",
                reason="empty" if not url else "unresolved_reference",
            )
            # This lenient fallback keeps dev/CI/tests alive. In staging/
            # production it is fatal and is rejected at startup by
            # `validate_database_config` (called from app.main) -- NOT here, so
            # Settings() construction stays lenient for tests.
            url = "sqlite:///./purp.db"
        # SQLAlchemy requires the modern scheme; some providers still emit the
        # legacy postgres:// prefix.
        if url.startswith("postgres://"):
            url = "postgresql://" + url[len("postgres://") :]
        self.database_url = url
        return self

    @property
    def venue_list(self) -> list[str]:
        return [v.strip() for v in self.enabled_venues.split(",") if v.strip()]

    @property
    def pepper_registry(self):
        """Build the bounded credential-pepper registry from deployment settings."""
        from .v1.credentials import PepperRegistry

        try:
            raw_previous = json.loads(self.agent_key_previous_peppers_json or "{}")
        except (TypeError, ValueError) as exc:
            raise ValueError("agent_key_previous_peppers_json must be a JSON object") from exc
        if not isinstance(raw_previous, dict) or len(raw_previous) > 8:
            raise ValueError("agent key previous peppers must be an object with at most 8 entries")
        secrets = {int(version): str(secret).encode() for version, secret in raw_previous.items()}
        secrets[self.agent_key_pepper_version] = self.agent_key_pepper.encode()
        return PepperRegistry(
            current_version=self.agent_key_pepper_version,
            secrets=secrets,
        )

    @property
    def admin_pepper_registry(self):
        """Build the versioned admin-session pepper registry (never the agent-key one)."""
        from .v1.admin_credentials import AdminPepperRegistry

        try:
            raw_previous = json.loads(self.admin_session_previous_peppers_json or "{}")
        except (TypeError, ValueError) as exc:
            raise ValueError("admin_session_previous_peppers_json must be a JSON object") from exc
        if not isinstance(raw_previous, dict) or len(raw_previous) > 8:
            raise ValueError("admin session previous peppers must be an object with at most 8 entries")
        secrets = {int(version): str(secret).encode() for version, secret in raw_previous.items()}
        secrets[self.admin_session_pepper_version] = self.admin_session_pepper.encode()
        return AdminPepperRegistry(
            current_version=self.admin_session_pepper_version,
            secrets=secrets,
        )

    @property
    def admin_address_list(self) -> list[str]:
        """Normalized (lowercased, deduped) admin login allowlist.

        Fails closed: a malformed entry raises rather than being silently
        dropped, so a typo in the allowlist cannot quietly admit -- or quietly
        exclude -- an address relative to what the operator intended.
        """
        candidates = [a.strip() for a in self.admin_addresses.split(",") if a.strip()]
        normalized: list[str] = []
        seen: set[str] = set()
        for candidate in candidates:
            if not re.fullmatch(r"0x[0-9a-fA-F]{40}", candidate):
                raise ValueError(f"admin_addresses contains a malformed address: {candidate!r}")
            lowered = candidate.lower()
            if lowered not in seen:
                seen.add(lowered)
                normalized.append(lowered)
        return normalized

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def wallet_seed_list(self) -> list[str]:
        """Seed addresses from the env var and the seed file, in that order.

        The file exists because a curated set runs to dozens of addresses, which
        is unreviewable as one env string and loses the provenance of how the set
        was chosen. Both sources stay explicit — neither discovers a wallet on its
        own. Order is preserved and duplicates collapse to the first sighting.
        """
        raw = list(self.wallet_seed_addresses.split(","))
        if self.wallet_seed_file:
            path = resolve_seed_path(self.wallet_seed_file, Path(__file__).resolve())
            try:
                for line in path.read_text(encoding="utf-8").splitlines():
                    line = line.split("#", 1)[0]
                    raw.extend(line.split(","))
            except OSError:
                # A missing or unreadable seed file must not take the API down;
                # the job reports a zero-wallet pass, which is the visible signal.
                pass
        seen: dict[str, None] = {}
        for address in raw:
            address = address.strip().lower()
            if address:
                seen.setdefault(address, None)
        return list(seen)


def validate_metrics_config(settings: "Settings") -> None:
    """Fail startup if a real deployment would expose metrics unauthenticated.

    staging and production MUST set `metrics_token`; a blank token there is
    almost always an operator forgetting to configure it rather than an
    intentional choice, so this fails closed (raises) instead of silently
    running the metrics endpoint open. development has no such requirement --
    the local convenience exemption is `metrics_allow_unauthenticated_loopback`
    (checked at request time in a later task, not here).
    """
    if settings.environment in {"staging", "production"} and not settings.metrics_token:
        raise ValueError(
            f"metrics_token is required when environment={settings.environment!r}; "
            "set PURP_METRICS_TOKEN before starting the API."
        )


def validate_database_config(settings: "Settings") -> None:
    """Fail startup (Phase 6 WS5) if a real deployment would run on a database
    that is not a persistent remote store.

    ``_resolve_database_url`` intentionally falls back to ephemeral SQLite when
    ``database_url`` is blank or an unresolved ``${...}`` reference, so the app
    never crash-loops in development/CI. That fallback is CATASTROPHIC in
    staging/production: accounting state would live in an ephemeral file that
    vanishes on the next deploy. This guard fails closed there, mirroring
    ``validate_metrics_config``. It lives here (called at startup) rather than in
    the ``_resolve_database_url`` model-validator so that ``Settings()``
    construction stays lenient -- several tests legitimately build a
    staging/production ``Settings`` with the default SQLite URL.

    Raised for ``staging``/``production`` when the resolved URL:
      * uses the ``sqlite`` scheme (the ephemeral fallback, or a literal
        misconfiguration), or
      * points at a loopback host (``localhost``/``127.0.0.1``/``::1``) -- a
        production DB on localhost is a misconfiguration.
    ``development`` is unaffected (local SQLite is the intended default).
    """
    if settings.environment not in {"staging", "production"}:
        return
    import ipaddress
    from urllib.parse import urlsplit

    url = settings.database_url or ""
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme.startswith("sqlite"):
        raise RuntimeError(
            f"database_url resolves to SQLite when environment={settings.environment!r}; "
            "a persistent remote PostgreSQL database is required. Set a valid "
            "PURP_DATABASE_URL (this usually means the production DB env var is "
            "absent or an unresolved reference)."
        )
    host = (parts.hostname or "").lower()
    # Reject any loopback / unspecified address, not just the three literal
    # forms: 127.0.0.0/8 (e.g. 127.0.0.2), 0.0.0.0, ::, and expanded IPv6
    # (0:0:...:1) are all misconfigurations for a staging/production DB.
    is_local = host == "localhost"
    if not is_local and host:
        try:
            addr = ipaddress.ip_address(host)
            is_local = addr.is_loopback or addr.is_unspecified
        except ValueError:
            is_local = False
    if is_local:
        raise RuntimeError(
            f"database_url points at loopback/unspecified host {host!r} when "
            f"environment={settings.environment!r}; a real remote database is "
            "required in staging/production."
        )


def validate_privy_config(settings: "Settings") -> None:
    """Fail startup if Privy hybrid login is misconfigured.

    Mirrors ``validate_metrics_config``/``validate_database_config`` (all called
    from the lifespan). The identity-token max age must be positive. Enabling
    Privy (``PURP_PRIVY_AUTH_ENABLED=true``) additionally requires BOTH
    ``PURP_PRIVY_APP_ID`` and ``PURP_PRIVY_VERIFICATION_KEY``; a blank either way
    is almost always an operator forgetting to configure it, so this fails closed
    rather than serving an exchange endpoint that can never verify a token.

    Security: error messages name the missing SETTING NAMES only. The verification
    key value is never read into a message, log, or exception (its emptiness is
    checked via ``.get_secret_value()`` but the value itself is never surfaced).
    """
    if settings.privy_identity_max_age_seconds <= 0:
        raise ValueError(
            "privy_identity_max_age_seconds must be greater than zero; set "
            "PURP_PRIVY_IDENTITY_MAX_AGE_SECONDS to a positive number of seconds."
        )
    if settings.privy_auth_enabled:
        missing = []
        if not settings.privy_app_id:
            missing.append("PURP_PRIVY_APP_ID")
        if not settings.privy_verification_key.get_secret_value():
            missing.append("PURP_PRIVY_VERIFICATION_KEY")
        if missing:
            raise ValueError(
                "privy_auth_enabled=true requires "
                + " and ".join(missing)
                + " to be set (setting names shown; secret values are never logged)."
            )


# Public (non-secret) staging identifiers that must NEVER appear in a production
# deployment. These are IDs/addresses, not credentials — safe to pin so the
# production validator can fail closed if a staging Privy wallet is reused. The
# staging server wallet was created in Plan 6A (see the session log).
_STAGING_PRIVY_WALLET_ID = "vbiny9l26yv62moct73vsxe6"
_STAGING_WALLET_ADDRESS = "0xd32b2aef6c3e61e28f91cc4d75140542607d7b35"  # lowercased
# Substrings that mark a NON-mainnet (testnet/staging) endpoint or confirmation
# phrase. Any of these in a production URL/phrase is a fail-closed misconfig.
_TESTNET_URL_MARKERS = ("rh-testnet", "testnet", "staging")
_TESTNET_PHRASE_MARKERS = ("TESTNET", "STAGING")
# The verified RH-Lighter mainnet signing-domain chain id (Plan 7 facts).
_MAINNET_SIGNING_CHAIN_ID = 466324

# Exact operator acknowledgement phrase required (in addition to
# PURP_LIVE_SUBMISSION_ENABLED=true) before live mainnet order submission is
# permitted. Deliberately explicit about the consequence; contains no
# testnet/staging marker so it cannot trip the confirmation-phrase screen.
_LIVE_SUBMISSION_CONFIRM_PHRASE = "ENABLE-REAL-MONEY-MAINNET-ORDERS"


def validate_production_config(settings: "Settings") -> None:
    """Fail startup (Plan 7) if a PRODUCTION deployment is misconfigured.

    Fail closed on the production/mainnet boundary. This runs only when the
    deployment is production OR the venue is mainnet; development/staging/testnet
    are completely unaffected (returns immediately). It lives here (called from
    app.main) rather than in a model-validator so ``Settings()`` stays lenient
    for tests — mirroring ``validate_database_config`` / ``validate_privy_config``.

    Enforced when ``environment == 'production'`` and/or
    ``lighter_environment == 'mainnet'``:

    * **Binding** — production ⇔ mainnet. A production deployment must select the
      mainnet venue, and the mainnet venue must only run in production. This
      prevents production silently pointing at testnet, or mainnet leaking into
      staging.
    * **No testnet fallback** — the mainnet REST/WS URLs, the signer URL, and the
      lighter base URL must not contain a testnet/staging marker.
    * **No testnet confirmation phrase** — no ``PURP_*CONFIRM*`` env var may carry
      a TESTNET/STAGING phrase in production.
    * **No reused staging identity** — the production Privy wallet id/address must
      not equal the known staging server wallet.
    * **Required production variables present** — the mainnet REST + WS URLs and
      the production Privy app id must be set (submission stays disabled; account
      / api-key indices may still be the ``-1`` unresolved sentinel and are
      reported UNKNOWN by production-readiness rather than blocking startup).
    * **Submission disabled by default** — enabling it requires the explicit
      operator confirmation phrase AND resolved mainnet account/api-key indices;
      a production deployment must not enable order submission implicitly.
    """
    is_production = settings.environment == "production"
    is_mainnet = settings.lighter_environment == "mainnet"
    if not (is_production or is_mainnet):
        return

    errors: list[str] = []

    # Binding: production ⇔ mainnet.
    if is_production and not is_mainnet:
        errors.append(
            "environment='production' requires lighter_environment='mainnet' "
            "(set PURP_LIGHTER_ENVIRONMENT=mainnet)."
        )
    if is_mainnet and not is_production:
        errors.append(
            "lighter_environment='mainnet' is only permitted when "
            "environment='production' (set PURP_ENVIRONMENT=production)."
        )

    # No testnet/staging markers in any live URL.
    def _has_testnet_marker(value: str) -> bool:
        low = (value or "").lower()
        return any(m in low for m in _TESTNET_URL_MARKERS)

    for field_name, url in (
        ("PURP_MAINNET_API_URL", settings.mainnet_api_url),
        ("PURP_MAINNET_WS_URL", settings.mainnet_ws_url),
        ("PURP_SIGNER_BASE_URL", settings.signer_base_url),
    ):
        if url and _has_testnet_marker(url):
            errors.append(
                f"{field_name} contains a testnet/staging marker ({url!r}); a "
                "production deployment must use mainnet endpoints only."
            )

    # No testnet confirmation phrase anywhere in the environment.
    for env_name, env_val in os.environ.items():
        if "CONFIRM" in env_name.upper() and any(
            marker in (env_val or "").upper() for marker in _TESTNET_PHRASE_MARKERS
        ):
            errors.append(
                f"{env_name} carries a TESTNET/STAGING confirmation phrase; "
                "production must not reuse testnet confirmation phrases."
            )

    # No reused staging Privy identity.
    if settings.prod_privy_wallet_id == _STAGING_PRIVY_WALLET_ID:
        errors.append(
            "prod_privy_wallet_id reuses the known STAGING server wallet id; "
            "a distinct production Privy wallet is required."
        )
    if (settings.prod_privy_wallet_address or "").lower() == _STAGING_WALLET_ADDRESS:
        errors.append(
            "prod_privy_wallet_address reuses the known STAGING wallet address; "
            "a distinct production Privy wallet is required."
        )

    # Required production variables (structure, not secret values).
    if not settings.mainnet_api_url:
        errors.append("PURP_MAINNET_API_URL is required in production.")
    if not settings.mainnet_ws_url:
        errors.append("PURP_MAINNET_WS_URL is required in production.")
    if not settings.prod_privy_app_id:
        errors.append("PURP_PROD_PRIVY_APP_ID is required in production.")

    # Submission disabled by default. Enabling live mainnet submission is an
    # explicit, multi-condition production approval (supersedes the Phase 1
    # hard-off invariant): the operator must ALSO set the exact confirmation
    # phrase AND have resolved real (non-sentinel) mainnet indices. Any missing
    # condition fails startup -- submission is never enabled implicitly.
    if settings.live_submission_enabled:
        confirm = os.environ.get("PURP_LIVE_SUBMISSION_CONFIRM", "")
        if confirm != _LIVE_SUBMISSION_CONFIRM_PHRASE:
            errors.append(
                "live_submission_enabled requires PURP_LIVE_SUBMISSION_CONFIRM="
                f"{_LIVE_SUBMISSION_CONFIRM_PHRASE!r} (explicit operator "
                "acknowledgement that real mainnet orders will be placed)."
            )
        if settings.mainnet_account_index < 0:
            errors.append(
                "live_submission_enabled requires a resolved "
                "PURP_MAINNET_ACCOUNT_INDEX (>= 0); the -1 sentinel means "
                "account discovery has not completed."
            )
        if settings.mainnet_api_key_index < 0:
            errors.append(
                "live_submission_enabled requires a resolved "
                "PURP_MAINNET_API_KEY_INDEX (>= 0); the -1 sentinel means "
                "api-key slot discovery has not completed."
            )

    # Mainnet key registration arming: requires an operator-supplied L1 RPC URL
    # (no verified in-repo default exists) that carries no testnet/staging marker.
    if settings.mainnet_registration_enabled:
        if not settings.mainnet_l1_rpc_url:
            errors.append(
                "mainnet_registration_enabled requires PURP_MAINNET_L1_RPC_URL "
                "(the verified Robinhood Chain mainnet L1 RPC endpoint)."
            )
        elif _has_testnet_marker(settings.mainnet_l1_rpc_url):
            errors.append(
                "PURP_MAINNET_L1_RPC_URL contains a testnet/staging marker; "
                "mainnet registration must use the mainnet L1 endpoint only."
            )

    if errors:
        raise RuntimeError(
            "production configuration is invalid (fail closed):\n  - "
            + "\n  - ".join(errors)
        )


def runtime_credential_config_status(settings: "Settings") -> tuple[bool, str]:
    """Report whether the Agent Kit runtime-credential (pepper) configuration is
    usable for credential issuance, without revealing any secret material.

    Validates only configuration invariants:

    * the previous-pepper map parses and is bounded (via ``pepper_registry``);
    * a non-empty *current* pepper exists for the configured version;
    * every configured pepper version carries a non-empty secret.

    Returns ``(ok, reason)`` where ``reason`` is a fixed operator-facing phrase
    that never contains a secret, its length, or hash-derived material. This is
    the invariant behind ``/health/credentials``: it exists so a missing or
    inconsistent pepper config is caught at readiness time rather than only when
    ``POST /v1/agents/{id}/keys`` returns 503 to a developer.
    """
    try:
        registry = settings.pepper_registry
    except ValueError:
        return False, "previous credential pepper map is malformed"
    if settings.agent_key_pepper_version < 1:
        return False, "credential pepper version is invalid"
    if not registry.secrets.get(registry.current_version):
        return False, "current credential pepper is unavailable"
    if any(not secret for secret in registry.secrets.values()):
        return False, "a configured credential pepper version has an empty secret"
    return True, "ok"


settings = Settings()
