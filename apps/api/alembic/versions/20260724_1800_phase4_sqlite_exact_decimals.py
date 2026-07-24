"""phase4 sqlite exact-decimal affinity conversion

Revision ID: c3f1b8d67e22
Revises: b7e2a9c45d10
Create Date: 2026-07-24 18:00:00.000000

SQLite's NUMERIC affinity coerces any well-formed real literal to a 64-bit
float on storage, silently corrupting the 18-decimal ledger this schema
exists to keep exact. The ORM's ``PreciseNumeric`` therefore declares TEXT
affinity on SQLite; this migration brings every *migrated* SQLite database in
line by converting the explicitly enumerated financial columns below to TEXT
affinity. Nothing is scanned or guessed: the list is the exhaustive set of
``PreciseNumeric`` columns in the V1 model metadata at this revision.

On every non-SQLite dialect (PostgreSQL in production) both directions are
no-ops: the native ``NUMERIC(38, 18)`` columns are already exact.

Values are preserved verbatim by SQLite's batch table recreation (INSERT ...
SELECT): a value previously degraded to a float keeps exactly its current
stored value rendered as text; new writes are exact from here on.

**Downgrade policy (forward-fix):** converting TEXT back to NUMERIC affinity
would re-coerce every stored decimal through a 64-bit float, silently
destroying exact values. The downgrade therefore REFUSES to run on a SQLite
database that holds any rows in the converted tables; an empty database
(fresh round-trip testing) downgrades freely. Recover a populated database by
rolling forward, never back. Setting
``PURP_PHASE4_ALLOW_LOSSY_DOWNGRADE=1`` opts in to the documented precision
loss — the same explicit-escape-hatch pattern as Phase 3's legacy purge.
"""
from __future__ import annotations

import os
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


LOSSY_FLAG = "PURP_PHASE4_ALLOW_LOSSY_DOWNGRADE"


revision: str = "c3f1b8d67e22"
down_revision: Union[str, None] = "b7e2a9c45d10"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# The exhaustive, explicit enumeration of exact-decimal columns.
# Generated from the V1 model metadata (columns typed PreciseNumeric); do not
# add columns here by guessing types from the database.
DECIMAL_COLUMNS: dict[str, tuple[str, ...]] = {
    "fee_accruals": ("starting_high_water_mark", "ending_share_price", "eligible_profit", "performance_fee_rate", "gross_performance_fee", "developer_fee", "protocol_fee", "total_shares", "new_high_water_mark"),
    "fills": ("quantity", "price", "notional", "fee"),
    "nav_snapshots": ("cash_balance", "position_value", "receivables", "liabilities", "accrued_trading_fees", "accrued_funding", "accrued_performance_fees", "unrealized_pnl", "realized_pnl", "accrued_fees", "gross_assets", "gross_exposure", "net_assets", "total_shares", "share_price", "high_water_mark", "drawdown_pct"),
    "orders": ("quantity", "filled_quantity", "remaining_quantity", "notional", "limit_price", "average_fill_price", "fees_paid"),
    "paper_balance_entries": ("amount", "balance_after"),
    "paper_balances": ("balance",),
    "position_funding_accruals": ("funding_rate", "position_notional", "amount"),
    "positions": ("quantity", "entry_price", "mark_price", "notional", "leverage", "unrealized_pnl", "realized_pnl", "fees_paid", "funding_paid", "average_exit_price", "exited_quantity", "total_bought", "total_sold", "liquidation_price"),
    "risk_decisions": ("limit_value", "requested_value", "evaluation_ms"),
    "trade_intents": ("requested_notional", "requested_quantity", "limit_price", "stop_price", "confidence"),
    "v1_agent_decisions": ("confidence",),
    "vault_accounts": ("share_balance", "average_entry_share_price", "total_deposited", "total_withdrawn", "realized_pnl", "fees_paid"),
    "vault_risk_limits": ("max_leverage", "max_position_notional", "max_position_pct_nav", "max_total_exposure_pct_nav", "max_market_exposure_pct_nav", "max_daily_loss_pct", "max_drawdown_pct", "max_order_notional", "minimum_liquidity"),
    "vault_risk_state": ("day_start_nav", "peak_nav"),
    "vault_transactions": ("asset_amount", "share_amount", "share_price"),
    "vaults": ("capacity", "minimum_deposit", "maximum_deposit_per_user", "total_shares", "gross_asset_value", "net_asset_value", "cash_balance", "share_price", "high_water_mark"),
}


def _is_sqlite() -> bool:
    return op.get_bind().dialect.name == "sqlite"


def _existing_columns(table: str) -> set[str]:
    inspector = sa.inspect(op.get_bind())
    return {column["name"] for column in inspector.get_columns(table)}


def upgrade() -> None:
    if not _is_sqlite():
        return  # PostgreSQL NUMERIC(38, 18) is already exact: deliberate no-op.
    for table, columns in DECIMAL_COLUMNS.items():
        present = _existing_columns(table)
        with op.batch_alter_table(table, schema=None) as batch_op:
            for column in columns:
                if column not in present:
                    continue
                batch_op.alter_column(
                    column,
                    type_=sa.String(),
                    existing_type=sa.Numeric(38, 18),
                )


def downgrade() -> None:
    if not _is_sqlite():
        return
    bind = op.get_bind()
    populated = [
        table
        for table in DECIMAL_COLUMNS
        if bind.execute(sa.text(f"SELECT 1 FROM {table} LIMIT 1")).first() is not None
    ]
    if populated and os.environ.get(LOSSY_FLAG) != "1":
        raise RuntimeError(
            "Refusing lossy downgrade: converting exact decimal TEXT columns "
            "back to NUMERIC affinity would coerce stored values through "
            "64-bit floats. Policy is forward-fix. Set "
            f"{LOSSY_FLAG}=1 to opt in to the precision loss. "
            "Populated tables: " + ", ".join(sorted(populated))
        )
    for table, columns in DECIMAL_COLUMNS.items():
        present = _existing_columns(table)
        with op.batch_alter_table(table, schema=None) as batch_op:
            for column in columns:
                if column not in present:
                    continue
                batch_op.alter_column(
                    column,
                    type_=sa.Numeric(38, 18),
                    existing_type=sa.String(),
                )
