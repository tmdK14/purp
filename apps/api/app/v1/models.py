"""Fixed-precision SQLModel tables for the Purp V1 foundation.

These tables share the existing engine and metadata. Legacy paper-vault and
execution tables remain intact because they represent different concepts.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    Column,
    ForeignKey,
    Index,
    Numeric,
    String,
    text,
)
from sqlalchemy.types import TypeDecorator
from sqlmodel import Field, SQLModel


DECIMAL_PRECISION = 38
DECIMAL_SCALE = 18


class PreciseNumeric(TypeDecorator):
    """``Numeric(38, 18)`` that stays exact on SQLite.

    SQLite's NUMERIC affinity coerces any well-formed real literal to a
    64-bit float on storage, silently corrupting the 18-decimal ledger values
    this schema exists to keep exact. On SQLite this type therefore declares
    TEXT affinity and binds canonical decimal strings; PostgreSQL keeps the
    native ``NUMERIC(38, 18)`` column. No V1 query compares or aggregates
    these columns in SQL -- all financial arithmetic happens in Python through
    ``money`` helpers -- so the SQLite affinity change is invisible above the
    storage layer.
    """

    impl = Numeric(DECIMAL_PRECISION, DECIMAL_SCALE)
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "sqlite":
            return dialect.type_descriptor(String())
        return dialect.type_descriptor(Numeric(DECIMAL_PRECISION, DECIMAL_SCALE))

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if isinstance(value, float):
            raise ValueError("financial values must never be floats")
        if dialect.name == "sqlite":
            # Coerce to storage scale exactly as PostgreSQL's NUMERIC(38, 18)
            # does on insert, so both databases return the same canonical
            # 18-decimal value for the same write.
            from .money import q as _quantize

            return format(_quantize(Decimal(value)), "f")
        return value

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        if isinstance(value, Decimal):
            return value
        return Decimal(str(value))

    def compare_against_backend(self, dialect, conn_type):
        """Alembic type comparison: dialect-aware equivalence, not suppression.

        On SQLite the intended storage is TEXT affinity (String); anywhere
        else it is the native ``NUMERIC(38, 18)``. Anything different is real
        drift and must be flagged.
        """
        from sqlalchemy import String as _String, Text as _Text

        if dialect.name == "sqlite":
            return isinstance(conn_type, (_String, _Text))
        return (
            isinstance(conn_type, Numeric)
            and conn_type.precision == DECIMAL_PRECISION
            and conn_type.scale == DECIMAL_SCALE
        )


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def decimal_field(default: str = "0", *, nullable: bool = False):
    return Field(
        default=None if nullable else Decimal(default),
        sa_column=Column(PreciseNumeric(), nullable=nullable),
    )


def optional_decimal_field():
    return Field(
        default=None,
        sa_column=Column(PreciseNumeric(), nullable=True),
    )


def optional_rank_field():
    """A nullable int64 SQL ``ORDER BY`` key -- see ``money.decimal_to_rank``.

    Plain ``BigInteger`` is correct here (not ``PreciseNumeric``): these
    columns hold an integer scaling of a Decimal metric, not money itself, so
    they need ordinary numeric SQL comparison/ordering on every dialect, not
    exact-decimal storage.
    """
    return Field(
        default=None,
        sa_column=Column(BigInteger(), nullable=True),
    )


class User(SQLModel, table=True):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint(
            "principal_type IN ('HUMAN','SERVICE')", name="ck_users_principal_type"
        ),
        # A SERVICE principal is a non-human operator/service identity that can
        # NEVER authenticate; a HUMAN must never carry the service flag. The two
        # markers are kept coherent so a service principal can never be mistaken
        # for (or inherit the permissions of) an authenticated end user.
        CheckConstraint(
            "(principal_type='HUMAN' AND is_service_principal = false)"
            " OR (principal_type='SERVICE' AND is_service_principal = true)",
            name="ck_users_service_principal_coherent",
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    wallet_address: str = Field(index=True, unique=True)
    display_name: str = ""
    # Principal typing (Plan 6A). HUMAN users authenticate via EIP-191 wallet
    # signatures; a SERVICE principal is a non-human staging operator identity
    # that cannot log in and cannot receive frontend sessions.
    principal_type: str = Field(default="HUMAN")
    is_service_principal: bool = Field(default=False)
    # Non-secret service metadata (only populated for SERVICE principals).
    service_label: str = ""
    service_environment: str = ""
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class UserWalletBinding(SQLModel, table=True):
    """Authoritative user↔wallet binding (Plan 5 multi-wallet identity).

    One user may hold multiple ACTIVE wallet bindings. A wallet is ACTIVE for at
    most one user (a partial-unique index makes silent reassignment impossible).
    Adding a wallet requires an explicit, session-authenticated add-wallet flow
    plus a fresh signature from the wallet being added; the primary wallet never
    changes automatically; the last ACTIVE wallet cannot be removed.
    """

    __tablename__ = "user_wallet_bindings"
    __table_args__ = (
        # A wallet is ACTIVE for at most one user.
        Index(
            "uq_wallet_binding_active",
            "wallet_address",
            unique=True,
            sqlite_where=text("status='ACTIVE'"),
            postgresql_where=text("status='ACTIVE'"),
        ),
        # One primary per user.
        Index(
            "uq_wallet_binding_primary",
            "user_id",
            unique=True,
            sqlite_where=text("status='ACTIVE' AND is_primary=1"),
            postgresql_where=text("status='ACTIVE' AND is_primary"),
        ),
        CheckConstraint("status IN ('ACTIVE','REMOVED')", name="ck_wallet_binding_status"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", index=True)
    wallet_address: str = Field(index=True)
    is_primary: bool = Field(default=False)
    status: str = Field(default="ACTIVE", index=True)
    binding_version: int = Field(default=1)
    verified_at: datetime = Field(default_factory=utcnow)
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class AgentPrivyWallet(SQLModel, table=True):
    """Authoritative agent↔Privy-wallet binding (Plan 6 Privy custody).

    Wallets are resolved by (agent_id, environment) — NEVER by address alone.
    At most one ACTIVE binding per agent per environment (partial-unique index).
    Testnet and mainnet are separate Privy apps/wallets/policies, so `environment`
    is part of every binding and a testnet binding can never satisfy a mainnet
    lookup.
    """

    __tablename__ = "agent_privy_wallets"
    __table_args__ = (
        # One ACTIVE agent-scoped (USER_CONTROLLED) wallet per (agent, env). The
        # ``agent_id IS NOT NULL`` predicate lets APPLICATION_CONTROLLED server
        # wallets (agent_id NULL) coexist without colliding here.
        Index(
            "uq_agent_privy_wallet_active",
            "agent_id",
            "environment",
            unique=True,
            sqlite_where=text("status='ACTIVE' AND agent_id IS NOT NULL"),
            postgresql_where=text("status='ACTIVE' AND agent_id IS NOT NULL"),
        ),
        # A given Privy wallet may be the ACTIVE owner for at most one principal
        # per environment (a wallet cannot be attached to multiple active owners).
        Index(
            "uq_agent_privy_wallet_by_wallet_active",
            "privy_wallet_id",
            "environment",
            unique=True,
            sqlite_where=text("status='ACTIVE'"),
            postgresql_where=text("status='ACTIVE'"),
        ),
        CheckConstraint("status IN ('ACTIVE','DISABLED')", name="ck_agent_privy_wallet_status"),
        CheckConstraint(
            "environment IN ('testnet','mainnet')", name="ck_agent_privy_wallet_env"
        ),
        CheckConstraint(
            "authorization_model IN ('application-controlled','user-delegated')",
            name="ck_agent_privy_wallet_authmodel",
        ),
        CheckConstraint(
            "ownership_type IN ('USER_CONTROLLED','APPLICATION_CONTROLLED')",
            name="ck_agent_privy_wallet_ownership_type",
        ),
        # First-class ownership invariants:
        #  * USER_CONTROLLED  requires a real Privy user id (a delegated end-user
        #    wallet) and is agent-scoped;
        #  * APPLICATION_CONTROLLED (authorization-key-owned server wallet) must
        #    NOT carry a Privy user id (there is no end user) — proving the server
        #    wallet can never impersonate an authenticated human.
        CheckConstraint(
            "(ownership_type='USER_CONTROLLED' AND privy_user_id IS NOT NULL)"
            " OR (ownership_type='APPLICATION_CONTROLLED' AND privy_user_id IS NULL)",
            name="ck_agent_privy_wallet_ownership_coherent",
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", index=True)
    # NULL for an APPLICATION_CONTROLLED server wallet not yet bound to an agent.
    agent_id: Optional[int] = Field(default=None, index=True)
    # NULL for an APPLICATION_CONTROLLED server wallet (no delegated end user).
    privy_user_id: Optional[str] = Field(default=None, index=True)
    privy_wallet_id: str = Field(index=True)
    wallet_address: str = Field(index=True)
    chain_type: str = Field(default="ethereum")
    environment: str = Field(index=True)  # 'testnet' | 'mainnet'
    policy_id: str
    authorization_model: str = Field(default="application-controlled")
    # First-class ownership dimension.
    ownership_type: str = Field(default="USER_CONTROLLED")
    # Non-secret fingerprint of the controlling Privy authorization key (only set
    # for APPLICATION_CONTROLLED). Never a private key or credential value.
    authorization_key_fingerprint: Optional[str] = Field(default=None)
    status: str = Field(default="ACTIVE", index=True)
    created_at: datetime = Field(default_factory=utcnow)
    disabled_at: Optional[datetime] = Field(default=None)


class LighterApiKeyBinding(SQLModel, table=True):
    """Authoritative agent↔Lighter-API-key binding (Plan 6 split custody).

    Corrected custody model: Privy custodies the L1 owner wallet; a SEPARATE
    Lighter-native API key (held ONLY in the isolated signer service) signs
    orders. This table stores **public metadata only** — never a private key or
    an encrypted key blob. Bindings are resolved by (agent_id, environment) and
    (environment, account, api_key_index); NEVER by public key alone. A testnet
    binding can never satisfy a lookup in another environment.
    """

    __tablename__ = "lighter_api_key_bindings"
    __table_args__ = (
        # Exactly one API key per (environment, account, subaccount, key index).
        Index(
            "uq_lighter_apikey_slot",
            "environment",
            "lighter_account_index",
            "lighter_subaccount_index",
            "api_key_index",
            unique=True,
        ),
        # At most one ACTIVE binding per agent per environment (rotation uses the
        # ROTATING state so a new ACTIVE key never collides with an old one).
        Index(
            "uq_lighter_apikey_active_agent",
            "agent_id",
            "environment",
            unique=True,
            sqlite_where=text("status='ACTIVE'"),
            postgresql_where=text("status='ACTIVE'"),
        ),
        CheckConstraint(
            "status IN ('PENDING_REGISTRATION','ACTIVE','DISABLED','ROTATING','REVOKED','ERROR')",
            name="ck_lighter_apikey_status",
        ),
        CheckConstraint(
            "registration_status IN ('UNREGISTERED','PENDING','REGISTERED','FAILED','REVOKED')",
            name="ck_lighter_apikey_regstatus",
        ),
        CheckConstraint(
            "environment IN ('testnet','mainnet')", name="ck_lighter_apikey_env"
        ),
        CheckConstraint("api_key_index >= 0", name="ck_lighter_apikey_index_nonneg"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: Optional[int] = Field(default=None, foreign_key="users.id", index=True)
    agent_id: int = Field(index=True)
    environment: str = Field(index=True)  # 'testnet' | 'mainnet'
    lighter_account_index: int = Field(sa_column=Column(BigInteger, nullable=False, index=True))
    lighter_subaccount_index: int = Field(default=0)
    api_key_index: int = Field()
    # Public metadata only — NO private key, NO encrypted key blob here.
    public_key: str
    public_key_fingerprint: str = Field(index=True)
    signer_service_id: str = Field(index=True)
    registration_status: str = Field(default="UNREGISTERED")
    status: str = Field(default="PENDING_REGISTRATION", index=True)
    registered_at: Optional[datetime] = Field(default=None)
    last_verified_at: Optional[datetime] = Field(default=None)
    rotated_at: Optional[datetime] = Field(default=None)
    revoked_at: Optional[datetime] = Field(default=None)
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class AgentVersion(SQLModel, table=True):
    __tablename__ = "agent_versions"
    __table_args__ = (
        Index("uq_agent_version_number", "agent_id", "version_number", unique=True),
        CheckConstraint("version_number > 0", name="ck_agent_version_positive"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    agent_id: int = Field(foreign_key="strategy_agents.id", index=True)
    version_number: int
    version_label: str = ""
    strategy_type: str = "custom"
    strategy_config: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    runtime_protocol_version: str = "1.0"
    system_prompt: str = ""
    model_provider: str = ""
    model_name: str = ""
    source_commit: str = ""
    source_repository: str = ""
    changelog: str = ""
    created_by: Optional[int] = Field(default=None, foreign_key="users.id")
    # SHA-256 of the canonical strategy content, populated for live agents so
    # a user approval can be bound to the exact version bytes it approved.
    content_hash: str = Field(default="", index=True)
    created_at: datetime = Field(default_factory=utcnow)
    activated_at: Optional[datetime] = None
    retired_at: Optional[datetime] = None


class Runtime(SQLModel, table=True):
    __tablename__ = "agent_runtimes"
    __table_args__ = (Index("ix_runtime_agent_status", "agent_id", "status"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    agent_id: int = Field(foreign_key="strategy_agents.id", index=True)
    name: str
    protocol_version: str = "1.0"
    endpoint_url: str = ""
    environment: str = "restricted_live"
    status: str = "registered"
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class AgentApiKey(SQLModel, table=True):
    __tablename__ = "agent_api_keys"
    __table_args__ = (
        Index("ix_agent_api_key_prefix", "key_prefix", unique=True),
        Index("uq_agent_api_key_replaced_key_id", "replaced_key_id", unique=True),
        # Live-testnet is the only environment an active credential may carry.
        # A legacy paper/shadow key may survive only once it is revoked (frozen).
        CheckConstraint("environment = 'restricted_live' OR revoked_at IS NOT NULL", name="ck_agent_api_key_environment"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    agent_id: int = Field(foreign_key="strategy_agents.id", index=True)
    deployment_id: Optional[int] = Field(default=None, foreign_key="agent_deployments.id", index=True)
    key_prefix: str
    key_hash: str = Field(index=True, unique=True)
    scopes: list[str] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    environment: str = "restricted_live"
    digest_algorithm: str = "sha256_legacy"
    pepper_version: int | None = None
    credential_schema_version: int = 1
    legacy_scope_version: int = 1
    replacement_key_id: int | None = Field(default=None, foreign_key="agent_api_keys.id")
    replaced_key_id: int | None = Field(default=None, foreign_key="agent_api_keys.id")
    last_used_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None
    revoked_at: Optional[datetime] = None
    created_at: datetime = Field(default_factory=utcnow)


class RuntimeHeartbeatRetiredBoot(SQLModel, table=True):
    __tablename__ = "runtime_heartbeat_retired_boots"
    __table_args__ = (
        Index(
            "uq_runtime_heartbeat_retired_boot",
            "deployment_id",
            "runtime_boot_id",
            unique=True,
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    deployment_id: int = Field(foreign_key="agent_deployments.id", index=True)
    runtime_boot_id: str
    retired_at: datetime = Field(default_factory=utcnow)


class IdempotencyRecord(SQLModel, table=True):
    __tablename__ = "idempotency_records"
    __table_args__ = (
        Index("uq_idempotency_principal_endpoint_key", "principal_type", "principal_id", "endpoint", "idempotency_key", unique=True),
        Index("ix_idempotency_expires", "expires_at"),
    )
    id: int | None = Field(default=None, primary_key=True)
    principal_type: str
    principal_id: str
    endpoint: str
    idempotency_key: str
    request_hash: str
    status: str = "processing"
    response_status: int | None = None
    response_body: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    resource_type: str = ""
    resource_id: str = ""
    created_at: datetime = Field(default_factory=utcnow)
    completed_at: datetime | None = None
    expires_at: datetime


class ReadinessRun(SQLModel, table=True):
    __tablename__ = "readiness_runs"
    id: int | None = Field(default=None, primary_key=True)
    agent_id: int = Field(foreign_key="strategy_agents.id", index=True)
    deployment_id: int = Field(foreign_key="agent_deployments.id", index=True)
    agent_version_id: int = Field(foreign_key="agent_versions.id")
    credential_id: int = Field(foreign_key="agent_api_keys.id")
    status: str = "running"
    protocol_version: str
    sdk_version: str
    runtime_version: str
    validity_fingerprint: str
    started_at: datetime = Field(default_factory=utcnow)
    completed_at: datetime | None = None


class ReadinessResult(SQLModel, table=True):
    __tablename__ = "readiness_results"
    __table_args__ = (Index("uq_readiness_run_test", "readiness_run_id", "test_name", unique=True),)
    id: int | None = Field(default=None, primary_key=True)
    readiness_run_id: int = Field(foreign_key="readiness_runs.id", index=True)
    test_name: str
    status: str
    deployment_id: int
    agent_version_id: int
    credential_id: int
    protocol_version: str
    sdk_version: str
    runtime_version: str
    request_id: str = ""
    referenced_resource_type: str = ""
    referenced_resource_id: str = ""
    failure_code: str = ""
    diagnostic_details: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    started_at: datetime = Field(default_factory=utcnow)
    completed_at: datetime


class Vault(SQLModel, table=True):
    __tablename__ = "vaults"
    __table_args__ = (
        Index("uq_vault_agent", "agent_id", unique=True),
        CheckConstraint("capacity >= 0", name="ck_vault_capacity_nonnegative"),
        CheckConstraint("total_shares >= 0", name="ck_vault_total_shares_nonnegative"),
        CheckConstraint("performance_fee_bps >= 0 AND performance_fee_bps <= 10000", name="ck_vault_performance_fee_bps"),
        CheckConstraint("protocol_fee_share_bps >= 0 AND protocol_fee_share_bps <= 10000", name="ck_vault_protocol_fee_share_bps"),
        # Live-testnet is the ONLY mode an active vault may carry. Paper and
        # shadow are removed from the accepted vocabulary: a vault is either the
        # real ``restricted_live`` testnet mode or an ``archived`` legacy row
        # that can never activate (see the ``archived`` marker below and the
        # ``v1_vault_live_mode`` migration). Widening this back to a simulated
        # mode *is* reintroducing paper trading; the name says so.
        CheckConstraint("mode = 'restricted_live' OR archived", name="ck_vault_mode"),
        CheckConstraint("status IN ('draft','active','paused','closing','closed')", name="ck_vault_status"),
        # An archived (legacy paper/shadow) vault is disabled forever: it can
        # carry a legacy mode value but must never be active.
        CheckConstraint("NOT archived OR status <> 'active'", name="ck_vault_archived_never_active"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    agent_id: int = Field(foreign_key="strategy_agents.id")
    name: str
    base_asset: str = "USDC"
    mode: str = "restricted_live"
    status: str = Field(default="draft", index=True)
    # Disabled/archived legacy marker. A True value freezes the row: it may
    # retain a legacy paper/shadow ``mode`` for history but can never activate.
    archived: bool = Field(default=False, index=True)
    capacity: Decimal = decimal_field("0")
    minimum_deposit: Decimal = decimal_field("0")
    maximum_deposit_per_user: Decimal = decimal_field("0")
    total_shares: Decimal = decimal_field("0")
    gross_asset_value: Decimal = decimal_field("0")
    net_asset_value: Decimal = decimal_field("0")
    # Live simulated collateral ledger. NavSnapshot.cash_balance is a periodic
    # observation of this value; execution debits and credits this one.
    cash_balance: Decimal = decimal_field("0")
    share_price: Decimal = decimal_field("1")
    high_water_mark: Decimal = decimal_field("1")
    performance_fee_bps: int = 0
    protocol_fee_share_bps: int = 0
    deposits_enabled: bool = False
    withdrawals_enabled: bool = False
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class VaultRiskLimits(SQLModel, table=True):
    __tablename__ = "vault_risk_limits"

    vault_id: int = Field(foreign_key="vaults.id", primary_key=True)
    max_leverage: Decimal = decimal_field("1")
    max_position_notional: Decimal = decimal_field("0")
    max_position_pct_nav: Decimal = decimal_field("0")
    max_total_exposure_pct_nav: Decimal = decimal_field("0")
    max_market_exposure_pct_nav: Decimal = decimal_field("0")
    max_daily_loss_pct: Decimal = decimal_field("0")
    max_drawdown_pct: Decimal = decimal_field("0")
    max_order_notional: Decimal = decimal_field("0")
    max_orders_per_minute: int = 0
    max_slippage_bps: int = 0
    minimum_liquidity: Decimal = decimal_field("0")
    allowed_markets: list[str] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    allowed_order_types: list[str] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    cooldown_seconds: int = 0
    close_only: bool = False
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class VaultAccount(SQLModel, table=True):
    __tablename__ = "vault_accounts"
    __table_args__ = (
        Index("uq_vault_account_user", "vault_id", "user_id", unique=True),
        Index("ix_vault_account_user", "user_id"),
        CheckConstraint("share_balance >= 0", name="ck_vault_account_shares_nonnegative"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    vault_id: int = Field(foreign_key="vaults.id", index=True)
    user_id: int = Field(foreign_key="users.id")
    share_balance: Decimal = decimal_field("0")
    average_entry_share_price: Decimal = decimal_field("0")
    total_deposited: Decimal = decimal_field("0")
    total_withdrawn: Decimal = decimal_field("0")
    realized_pnl: Decimal = decimal_field("0")
    fees_paid: Decimal = decimal_field("0")
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class VaultTransaction(SQLModel, table=True):
    __tablename__ = "vault_transactions"
    __table_args__ = (
        Index("ix_vault_transaction_created", "vault_id", "created_at"),
        Index("uq_vault_transaction_idempotency", "vault_id", "user_id", "idempotency_key", unique=True),
        CheckConstraint("status IN ('pending','processing','completed','failed','cancelled')", name="ck_vault_transaction_status"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    vault_id: int = Field(foreign_key="vaults.id", index=True)
    user_id: int = Field(foreign_key="users.id", index=True)
    transaction_type: str
    asset: str = "USDC"
    asset_amount: Decimal = decimal_field("0")
    share_amount: Decimal = decimal_field("0")
    share_price: Decimal = decimal_field("0")
    status: str = "pending"
    idempotency_key: str
    external_reference: str = ""
    metadata_: dict = Field(default_factory=dict, sa_column=Column("metadata", JSON, nullable=False))
    created_at: datetime = Field(default_factory=utcnow)
    completed_at: Optional[datetime] = None
    failed_at: Optional[datetime] = None
    failure_reason: str = ""


class TradeIntent(SQLModel, table=True):
    __tablename__ = "trade_intents"
    __table_args__ = (
        Index("ix_trade_intent_deployment_created", "deployment_id", "created_at"),
        Index("uq_trade_intent_client", "deployment_id", "client_intent_id", unique=True),
        Index("uq_trade_intent_idempotency", "deployment_id", "idempotency_key", unique=True),
        CheckConstraint("status IN ('received','validating','approved','rejected','ordered','completed','cancelled','failed','expired')", name="ck_trade_intent_status"),
        CheckConstraint("action IN ('open','increase','reduce','close')", name="ck_trade_intent_action"),
        CheckConstraint("side IN ('long','short')", name="ck_trade_intent_side"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    agent_id: int = Field(foreign_key="strategy_agents.id", index=True)
    agent_version_id: int = Field(foreign_key="agent_versions.id")
    deployment_id: int = Field(foreign_key="agent_deployments.id", index=True)
    vault_id: int = Field(foreign_key="vaults.id", index=True)
    client_intent_id: str
    idempotency_key: str
    market: str
    # Phase 3 vocabulary: an intent declares what it does to the position
    # (action) and which direction that position is (side). The Phase 2
    # buy/sell spelling could not express "reduce a short" unambiguously.
    action: str = "open"
    side: str
    intent_type: str = "trade"
    order_type: str = "market"
    requested_notional: Optional[Decimal] = optional_decimal_field()
    requested_quantity: Optional[Decimal] = optional_decimal_field()
    limit_price: Optional[Decimal] = optional_decimal_field()
    stop_price: Optional[Decimal] = optional_decimal_field()
    time_in_force: str = "gtc"
    reduce_only: bool = False
    reason: str = ""
    confidence: Optional[Decimal] = optional_decimal_field()
    metadata_: dict = Field(default_factory=dict, sa_column=Column("metadata", JSON, nullable=False))
    status: str = Field(default="received", index=True)
    # Deliberately not a database FK: RiskDecision already owns the required
    # one-to-one FK back to this row. A second FK would create a DDL cycle.
    risk_decision_id: Optional[int] = None
    readiness_run_id: int | None = Field(default=None, foreign_key="readiness_runs.id", index=True)
    is_readiness_test: bool = Field(default=False, index=True)
    created_at: datetime = Field(default_factory=utcnow)
    processed_at: Optional[datetime] = None


class RiskDecision(SQLModel, table=True):
    __tablename__ = "risk_decisions"

    id: Optional[int] = Field(default=None, primary_key=True)
    trade_intent_id: int = Field(foreign_key="trade_intents.id", index=True, unique=True)
    decision: str
    reason_code: str
    human_message: str = ""
    rules_evaluated: list[dict] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    market_snapshot_id: Optional[int] = Field(default=None, foreign_key="market_snapshots.id")
    # The named rule that rejected, plus the two numbers a developer needs to
    # understand why. Both are omitted when disclosure would leak other data.
    rejected_rule: str = ""
    limit_value: Optional[Decimal] = optional_decimal_field()
    requested_value: Optional[Decimal] = optional_decimal_field()
    evaluation_ms: Decimal = decimal_field("0")
    created_at: datetime = Field(default_factory=utcnow)


class Order(SQLModel, table=True):
    __tablename__ = "orders"
    __table_args__ = (
        Index("ix_order_vault_status", "vault_id", "status"),
        Index("ix_order_pending_expiry", "status", "expires_at"),
        CheckConstraint("status IN ('pending','submitted','partially_filled','filled','cancelled','rejected','failed','expired')", name="ck_order_status"),
        # Live-testnet is the only accepted execution mode. The simulated
        # ``paper``/``shadow`` modes were removed from the accepted vocabulary;
        # a legacy order row may retain its historical mode only when it is
        # ``archived`` (frozen, inert). Widening this back to a simulated mode
        # *is* reintroducing paper execution; the name says so.
        CheckConstraint("execution_mode = 'restricted_live' OR archived", name="ck_order_execution_mode_simulated"),
        CheckConstraint("side IN ('long','short')", name="ck_order_side"),
        CheckConstraint("action IN ('open','increase','reduce','close')", name="ck_order_action"),
        CheckConstraint("time_in_force IN ('gtc','ioc','fok')", name="ck_order_time_in_force"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    trade_intent_id: int = Field(foreign_key="trade_intents.id", index=True)
    vault_id: int = Field(foreign_key="vaults.id", index=True)
    agent_id: int = Field(foreign_key="strategy_agents.id", index=True)
    # How the order executed. Constrained to the live-testnet mode; this is the
    # sole database-level execution-mode gate.
    execution_mode: str = "restricted_live"
    # Disabled/archived legacy marker for a frozen paper/shadow order row.
    archived: bool = Field(default=False, index=True)
    # Which market's book priced this order. '' when Purp's normalized cache
    # priced it with no single upstream venue. Deliberately unconstrained:
    # adding a market must never require touching the execution-mode constraint
    # above.
    venue: str = ""
    venue_order_id: str = ""
    client_order_id: str = ""
    market: str
    side: str
    action: str = "open"
    order_type: str
    time_in_force: str = "gtc"
    reduce_only: bool = False
    quantity: Decimal = decimal_field("0")
    filled_quantity: Decimal = decimal_field("0")
    remaining_quantity: Decimal = decimal_field("0")
    notional: Decimal = decimal_field("0")
    limit_price: Optional[Decimal] = optional_decimal_field()
    average_fill_price: Optional[Decimal] = optional_decimal_field()
    fees_paid: Decimal = decimal_field("0")
    rejection_code: str = ""
    # High-water mark of applied fill sequences; a lower sequence arriving late
    # updates quantities but must never regress the status.
    sequence: int = 0
    status: str = Field(default="pending", index=True)
    submitted_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None
    updated_at: datetime = Field(default_factory=utcnow)
    completed_at: Optional[datetime] = None


class Fill(SQLModel, table=True):
    __tablename__ = "fills"
    __table_args__ = (Index("uq_fill_venue", "order_id", "venue_fill_id", unique=True),)

    id: Optional[int] = Field(default=None, primary_key=True)
    order_id: int = Field(foreign_key="orders.id", index=True)
    venue_fill_id: str
    quantity: Decimal = decimal_field("0")
    price: Decimal = decimal_field("0")
    notional: Decimal = decimal_field("0")
    fee: Decimal = decimal_field("0")
    fee_asset: str = "USDC"
    liquidity_type: str = "simulated"
    is_maker: bool = False
    sequence: int = 0
    filled_at: datetime
    created_at: datetime = Field(default_factory=utcnow)


class Position(SQLModel, table=True):
    __tablename__ = "positions"
    __table_args__ = (
        Index("ix_position_vault_status", "vault_id", "status"),
        Index("uq_position_vault_market", "vault_id", "market", unique=True),
        CheckConstraint("status IN ('open','closed')", name="ck_position_status"),
        CheckConstraint("side IN ('long','short')", name="ck_position_side"),
    )

    # Two lifetimes live in this row, and a NAV or performance query that
    # confuses them is wrong by a whole position.
    #
    # PER-POSITION -- reset when a flat row is reused or a leg is reversed, so
    # they describe only the currently-open (or last-closed) position:
    #   ``average_exit_price``, ``exited_quantity``, ``closed_at``, ``opened_at``
    #
    # ROW-LIFETIME -- cumulative across every position this (vault, market) row
    # has ever held, and never reset:
    #   ``realized_pnl``, ``fees_paid``, ``funding_paid``
    #
    # The unique index on (vault_id, market) is what makes row reuse the normal
    # path and therefore makes the distinction load-bearing.

    id: Optional[int] = Field(default=None, primary_key=True)
    vault_id: int = Field(foreign_key="vaults.id", index=True)
    agent_id: int = Field(foreign_key="strategy_agents.id", index=True)
    market: str
    side: str
    quantity: Decimal = decimal_field("0")
    entry_price: Decimal = decimal_field("0")
    mark_price: Decimal = decimal_field("0")
    notional: Decimal = decimal_field("0")
    leverage: Decimal = decimal_field("1")
    unrealized_pnl: Decimal = decimal_field("0")
    realized_pnl: Decimal = decimal_field("0")
    fees_paid: Decimal = decimal_field("0")
    funding_paid: Decimal = decimal_field("0")
    average_exit_price: Optional[Decimal] = optional_decimal_field()
    # Cumulative quantity closed at ``average_exit_price``. It is the weight
    # that makes that average maintainable across several closing fills; both
    # reset when a flat row is reused for a new position.
    exited_quantity: Decimal = decimal_field("0")
    # Written by a later task (the order/fill store). Nothing populates them
    # yet, so do not read them as live lifetime volume.
    total_bought: Decimal = decimal_field("0")
    total_sold: Decimal = decimal_field("0")
    liquidation_price: Optional[Decimal] = optional_decimal_field()
    status: str = Field(default="open", index=True)
    opened_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    closed_at: Optional[datetime] = None


class VaultRiskState(SQLModel, table=True):
    """Mutable risk posture for one vault, separate from its static limits.

    Limits are owner configuration; this row is what the engine *did* about
    them. Keeping them apart means a breach cannot be erased by editing config.
    """

    __tablename__ = "vault_risk_state"
    __table_args__ = (
        CheckConstraint(
            "close_only_reason IN ('','daily_loss','drawdown','disconnected','paused','manual')",
            name="ck_vault_risk_state_reason",
        ),
        # A close-only row with no reason, or a reason with close-only off, is
        # a risk posture nobody can explain after the fact.
        CheckConstraint(
            "(close_only = false AND close_only_reason = '')"
            " OR (close_only = true AND close_only_reason <> '')",
            name="ck_vault_risk_state_close_only_coherent",
        ),
    )

    vault_id: int = Field(foreign_key="vaults.id", primary_key=True)
    close_only: bool = False
    close_only_reason: str = ""
    close_only_since: Optional[datetime] = None
    # Drawdown sets this. No scheduled job may clear it; only an explicit
    # owner or risk-admin action can, so a breach cannot silently self-heal.
    requires_manual_reset: bool = False
    day_boundary_date: str = ""
    day_start_nav: Decimal = decimal_field("0")
    peak_nav: Decimal = decimal_field("0")
    last_intent_at: Optional[datetime] = None
    state_version: int = 0
    updated_at: datetime = Field(default_factory=utcnow)
    # Phase 6 WS2: provenance for a close-only flag an admin set by hand
    # (distinct from ``close_only_since``/``close_only_reason``, which the
    # risk engine itself sets for automated breaches). Both null unless an
    # admin, not the engine, put the vault into close-only.
    close_only_manual_set_at: Optional[datetime] = None
    close_only_manual_actor: Optional[str] = None


class PositionFundingAccrual(SQLModel, table=True):
    """One funding charge per position per funding hour.

    ``period_key`` carries the unique index that makes the funding job safe to
    run twice, on two workers, or after a crash mid-cycle.
    """

    __tablename__ = "position_funding_accruals"
    __table_args__ = (
        Index("uq_funding_position_period", "position_id", "period_key", unique=True),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    position_id: int = Field(foreign_key="positions.id", index=True)
    vault_id: int = Field(foreign_key="vaults.id", index=True)
    period_key: str
    funding_rate: Decimal = decimal_field("0")
    position_notional: Decimal = decimal_field("0")
    amount: Decimal = decimal_field("0")
    created_at: datetime = Field(default_factory=utcnow)


class NavSnapshot(SQLModel, table=True):
    __tablename__ = "nav_snapshots"
    __table_args__ = (
        Index("ix_nav_vault_timestamp", "vault_id", "timestamp"),
        # Job-ran-twice safety: periodic snapshots carry a period key and may
        # exist once; event-triggered snapshots carry none and may repeat.
        Index(
            "uq_nav_snapshot_period",
            "vault_id",
            "trigger",
            "period_key",
            unique=True,
            postgresql_where=text("period_key IS NOT NULL"),
            sqlite_where=text("period_key IS NOT NULL"),
        ),
        CheckConstraint(
            "status IN ('complete','unavailable')", name="ck_nav_snapshot_status"
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    vault_id: int = Field(foreign_key="vaults.id", index=True)
    timestamp: datetime = Field(default_factory=utcnow, index=True)
    trigger: str = "manual"
    period_key: Optional[str] = None
    # 'unavailable' records that NAV could not be computed (stale or missing
    # marks) -- the components are zeroed and reconciliation says why. Nothing
    # may price against an unavailable snapshot.
    status: str = "complete"
    calculation_version: int = 1
    cash_balance: Decimal = decimal_field("0")
    position_value: Decimal = decimal_field("0")
    receivables: Decimal = decimal_field("0")
    liabilities: Decimal = decimal_field("0")
    accrued_trading_fees: Decimal = decimal_field("0")
    accrued_funding: Decimal = decimal_field("0")
    accrued_performance_fees: Decimal = decimal_field("0")
    unrealized_pnl: Decimal = decimal_field("0")
    realized_pnl: Decimal = decimal_field("0")
    accrued_fees: Decimal = decimal_field("0")
    gross_assets: Decimal = decimal_field("0")
    gross_exposure: Decimal = decimal_field("0")
    net_assets: Decimal = decimal_field("0")
    total_shares: Decimal = decimal_field("0")
    share_price: Decimal = decimal_field("1")
    high_water_mark: Decimal = decimal_field("1")
    drawdown_pct: Decimal = decimal_field("0")
    reconciliation: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))


class FeeAccrual(SQLModel, table=True):
    __tablename__ = "fee_accruals"
    __table_args__ = (
        Index("ix_fee_accrual_vault_period", "vault_id", "period_start", "period_end"),
        # Two workers racing to settle the same period collide here; the loser
        # replays the winner's row instead of charging the fee twice.
        Index(
            "uq_fee_accrual_period",
            "vault_id",
            "period_key",
            unique=True,
            postgresql_where=text("period_key != ''"),
            sqlite_where=text("period_key != ''"),
        ),
        CheckConstraint(
            "status IN ('pending','settled','cancelled','reversal')",
            name="ck_fee_accrual_status",
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    vault_id: int = Field(foreign_key="vaults.id", index=True)
    agent_id: int = Field(foreign_key="strategy_agents.id", index=True)
    period_key: str = ""
    period_start: datetime
    period_end: datetime
    starting_high_water_mark: Decimal = decimal_field("0")
    ending_share_price: Decimal = decimal_field("0")
    eligible_profit: Decimal = decimal_field("0")
    performance_fee_rate: Decimal = decimal_field("0")
    gross_performance_fee: Decimal = decimal_field("0")
    developer_fee: Decimal = decimal_field("0")
    protocol_fee: Decimal = decimal_field("0")
    total_shares: Decimal = decimal_field("0")
    new_high_water_mark: Optional[Decimal] = optional_decimal_field()
    # A reversal is a compensating row pointing at what it reverses; the
    # settled original is never edited.
    reversal_of_id: Optional[int] = Field(default=None, foreign_key="fee_accruals.id")
    settlement_transaction_id: Optional[int] = Field(
        default=None, foreign_key="vault_transactions.id"
    )
    status: str = "pending"
    created_at: datetime = Field(default_factory=utcnow)
    settled_at: Optional[datetime] = None


# NOTE: the frozen paper-balance investor ORM models were relocated OUT of the
# active application metadata to ``alembic/_legacy_models.py`` when the
# paper-balance investor runtime was removed. Their underlying tables are
# retained (inert, for audit) but no active route/service/job/model references
# them; the definitions live only in the migration-only legacy module.


class ReconciliationAlert(SQLModel, table=True):
    __tablename__ = "reconciliation_alerts"
    __table_args__ = (Index("ix_reconciliation_alert_created", "created_at"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    vault_id: Optional[int] = Field(default=None, foreign_key="vaults.id", index=True)
    check_name: str
    severity: str = "critical"
    message: str
    details: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    created_at: datetime = Field(default_factory=utcnow)
    resolved_at: Optional[datetime] = None


class VaultMarketplaceMetrics(SQLModel, table=True):
    """Precomputed marketplace snapshot for one eligible vault.

    Refreshed by ``vaults/marketplace_metrics.py::refresh_marketplace_metrics``
    at the end of every accounting-job cycle, upserted one row per eligible
    vault (agent not archived, ``published_at`` set, ``visibility='public'``,
    linked vault). Public marketplace endpoints read this table only -- never
    NAV or the price series directly -- so a public list stays a single
    indexed scan regardless of how expensive the underlying computation is.

    Every metric that Purp cannot honestly produce is NULL, never a
    fabricated zero: an unavailable NAV leaves ``share_price``/``aum`` NULL
    with ``nav_status='unavailable'``; a vault younger than 7 days leaves
    ``risk_adjusted_score`` NULL.

    Score definitions (calculation version 1, pinned by
    ``test_v1_marketplace_metrics.py``):

    - ``risk_adjusted_score = return_30d / max(volatility_30d, 0.005)`` when
      both exist and the vault is at least 7 days old; else NULL, which sorts
      last in any ranking that orders NULLs last.
    - ``trending_score = clamp(return_7d, -0.5, 0.5) * ln(1 + aum) * freshness``,
      where ``freshness`` is 1 when the latest ``status='complete'`` NAV
      snapshot is under 2 hours old, else 0.5. NULL whenever ``return_7d`` or
      ``aum`` is unavailable (the formula needs both). Mixing return with
      adoption (AUM) and freshness is deliberate: it keeps the default
      marketplace ranking from being pure raw-return chasing.

    Each sortable Decimal metric also carries a ``*_rank`` int64 column
    (``money.decimal_to_rank``): the metric scaled by 1e9 and saturated into
    signed-64-bit range, NULL exactly when the metric is NULL. These exist
    only so SQL can ``ORDER BY``/``WHERE`` on them directly -- see
    ``money.decimal_to_rank`` and ``app/v1/public_routes.py`` for why.
    """

    __tablename__ = "vault_marketplace_metrics"
    __table_args__ = (
        Index("ix_marketplace_metrics_agent", "agent_id"),
        CheckConstraint(
            "runtime_status IN ('online','stale','offline','none')",
            name="ck_marketplace_metrics_runtime_status",
        ),
        CheckConstraint(
            "nav_status IN ('complete','unavailable')",
            name="ck_marketplace_metrics_nav_status",
        ),
    )

    vault_id: int = Field(foreign_key="vaults.id", primary_key=True)
    agent_id: int = Field(foreign_key="strategy_agents.id")
    mode: str = "restricted_live"
    runtime_status: str = "none"
    share_price: Optional[Decimal] = optional_decimal_field()
    aum: Optional[Decimal] = optional_decimal_field()
    return_7d: Optional[Decimal] = optional_decimal_field()
    return_30d: Optional[Decimal] = optional_decimal_field()
    return_all_time: Optional[Decimal] = optional_decimal_field()
    max_drawdown: Optional[Decimal] = optional_decimal_field()
    current_drawdown: Optional[Decimal] = optional_decimal_field()
    volatility_30d: Optional[Decimal] = optional_decimal_field()
    investor_count: int = 0
    trade_count: int = 0
    vault_age_seconds: int = 0
    deposits_open: bool = False
    strategy_category: str = ""
    markets: list[str] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    nav_status: str = "unavailable"
    risk_adjusted_score: Optional[Decimal] = optional_decimal_field()
    trending_score: Optional[Decimal] = optional_decimal_field()
    computed_at: datetime = Field(default_factory=utcnow)

    # Int64 SQL ORDER BY keys, one per sortable Decimal metric above --
    # `money.decimal_to_rank(<metric>)`, recomputed alongside the metric
    # every refresh cycle. NULL exactly when the metric is NULL. Public
    # explore-endpoint keyset pagination orders/filters on these instead of
    # the PreciseNumeric columns because those store TEXT (not native
    # NUMERIC) on SQLite, so a SQL ORDER BY on them sorts lexicographically
    # there. See `app/v1/public_routes.py`'s module docstring for the
    # ordering-precision and saturation caveats these ranks carry.
    trending_rank: Optional[int] = optional_rank_field()
    risk_adjusted_rank: Optional[int] = optional_rank_field()
    return_7d_rank: Optional[int] = optional_rank_field()
    return_30d_rank: Optional[int] = optional_rank_field()
    aum_rank: Optional[int] = optional_rank_field()
    drawdown_rank: Optional[int] = optional_rank_field()


class V1AgentDecision(SQLModel, table=True):
    __tablename__ = "v1_agent_decisions"
    __table_args__ = (Index("ix_v1_agent_decision_created", "agent_id", "created_at"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    agent_id: int = Field(foreign_key="strategy_agents.id", index=True)
    agent_version_id: int = Field(foreign_key="agent_versions.id")
    deployment_id: int = Field(foreign_key="agent_deployments.id", index=True)
    trade_intent_id: Optional[int] = Field(default=None, foreign_key="trade_intents.id")
    decision_type: str
    summary: str
    reasoning: str = ""
    evidence: list[dict] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    confidence: Optional[Decimal] = optional_decimal_field()
    created_at: datetime = Field(default_factory=utcnow)


class RuntimeEvent(SQLModel, table=True):
    __tablename__ = "runtime_events"
    __table_args__ = (
        Index("ix_runtime_event_deployment_created", "deployment_id", "created_at"),
        Index(
            "uq_runtime_event_log_batch",
            "credential_id",
            "log_batch_id",
            unique=True,
            sqlite_where=text("log_batch_id IS NOT NULL"),
            postgresql_where=text("log_batch_id IS NOT NULL"),
        ),
        Index(
            "uq_runtime_event_transition_version",
            "deployment_id",
            "event_type",
            "state_version",
            unique=True,
            sqlite_where=text("state_version IS NOT NULL"),
            postgresql_where=text("state_version IS NOT NULL"),
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    agent_id: int = Field(foreign_key="strategy_agents.id", index=True)
    deployment_id: int = Field(foreign_key="agent_deployments.id", index=True)
    event_type: str
    credential_id: int | None = Field(default=None, foreign_key="agent_api_keys.id")
    request_id: str = ""
    readiness_run_id: int | None = Field(default=None, foreign_key="readiness_runs.id")
    log_batch_id: str | None = None
    transition_from: str = ""
    transition_to: str = ""
    state_version: int | None = None
    severity: str = "info"
    message: str = ""
    payload: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    created_at: datetime = Field(default_factory=utcnow)


class FeatureFlagOverride(SQLModel, table=True):
    __tablename__ = "feature_flag_overrides"
    __table_args__ = (
        Index("uq_feature_flag_subject", "flag_name", "subject_type", "subject_id", unique=True),
        Index("uq_feature_flag_idempotency", "idempotency_key", unique=True),
        CheckConstraint("subject_type IN ('global','user','agent')", name="ck_feature_flag_subject_type"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    flag_name: str
    subject_type: str = "global"
    subject_id: str = "*"
    enabled: bool
    created_by: str
    idempotency_key: str
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
