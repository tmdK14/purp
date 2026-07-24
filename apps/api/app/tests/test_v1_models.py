from decimal import Decimal

import pytest
from sqlalchemy import Numeric, create_engine, inspect
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, SQLModel

from app.models import StrategyAgent
from app.v1.models import (
    AgentApiKey,
    AgentVersion,
    FeeAccrual,
    Fill,
    NavSnapshot,
    Order,
    Position,
    TradeIntent,
    Vault,
    VaultAccount,
    VaultRiskLimits,
    VaultTransaction,
)


FINANCIAL_FIELDS = {
    Vault: {
        "capacity", "minimum_deposit", "maximum_deposit_per_user", "total_shares",
        "gross_asset_value", "net_asset_value", "share_price", "high_water_mark",
    },
    VaultRiskLimits: {
        "max_leverage", "max_position_notional", "max_position_pct_nav",
        "max_total_exposure_pct_nav", "max_market_exposure_pct_nav", "max_daily_loss_pct",
        "max_drawdown_pct", "max_order_notional", "minimum_liquidity",
    },
    VaultAccount: {
        "share_balance", "average_entry_share_price", "total_deposited", "total_withdrawn",
        "realized_pnl", "fees_paid",
    },
    VaultTransaction: {"asset_amount", "share_amount", "share_price"},
    TradeIntent: {"requested_notional", "requested_quantity", "limit_price", "stop_price", "confidence"},
    Order: {"quantity", "notional", "limit_price", "average_fill_price"},
    Fill: {"quantity", "price", "notional", "fee"},
    Position: {
        "quantity", "entry_price", "mark_price", "notional", "leverage", "unrealized_pnl",
        "realized_pnl", "liquidation_price",
    },
    NavSnapshot: {
        "cash_balance", "position_value", "unrealized_pnl", "realized_pnl", "accrued_fees",
        "gross_assets", "net_assets", "total_shares", "share_price", "high_water_mark", "drawdown_pct",
    },
    FeeAccrual: {
        "starting_high_water_mark", "ending_share_price", "eligible_profit", "performance_fee_rate",
        "gross_performance_fee", "developer_fee", "protocol_fee",
    },
}


@pytest.mark.parametrize(
    ("model", "fields"),
    list(FINANCIAL_FIELDS.items()),
)
def test_financial_fields_use_fixed_precision_numeric(model, fields):
    from app.v1.models import PreciseNumeric

    table = model.__table__
    for field in fields:
        column_type = table.c[field].type
        assert isinstance(
            column_type, (Numeric, PreciseNumeric)
        ), f"{table.name}.{field} must use NUMERIC"
        if isinstance(column_type, PreciseNumeric):
            # The decorator must still carry the canonical fixed precision.
            assert column_type.impl.precision == 38, f"{table.name}.{field}"
            assert column_type.impl.scale == 18, f"{table.name}.{field}"


def test_agent_identity_is_extended_with_v1_publication_fields():
    columns = set(StrategyAgent.__table__.c.keys())
    assert {
        "owner_user_id", "owner_wallet_address", "slug", "ticker", "description", "avatar_url",
        "visibility", "current_version_id", "vault_id", "published_at",
    } <= columns


def test_api_keys_have_hash_and_prefix_but_no_plaintext_column():
    columns = set(AgentApiKey.__table__.c.keys())
    assert {"key_prefix", "key_hash", "scopes"} <= columns
    assert not any("plain" in name or name in {"key", "secret"} for name in columns)


def test_required_unique_constraints_and_indexes_exist():
    assert any(
        index.unique and tuple(column.name for column in index.columns) == ("agent_id", "version_number")
        for index in AgentVersion.__table__.indexes
    )
    assert any(
        index.unique and tuple(column.name for column in index.columns) == ("agent_id",)
        for index in Vault.__table__.indexes
    )
    assert any(
        index.unique and tuple(column.name for column in index.columns) == ("deployment_id", "idempotency_key")
        for index in TradeIntent.__table__.indexes
    )


def test_nonnegative_vault_constraints_are_enforced():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        agent = StrategyAgent(owner_address="0x" + "1" * 40, name="x")
        session.add(agent)
        session.commit()
        session.refresh(agent)
        session.add(
            Vault(
                agent_id=agent.id,
                name="bad",
                capacity=Decimal("-1"),
                total_shares=Decimal("0"),
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()


def test_schema_contains_all_v1_foundation_tables():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    tables = set(inspect(engine).get_table_names())
    assert {
        "users", "agent_versions", "agent_runtimes", "agent_api_keys", "vaults",
        "vault_risk_limits", "vault_accounts", "vault_transactions", "trade_intents",
        "risk_decisions", "orders", "fills", "positions", "nav_snapshots", "fee_accruals",
        "v1_agent_decisions", "runtime_events", "feature_flag_overrides",
    } <= tables
