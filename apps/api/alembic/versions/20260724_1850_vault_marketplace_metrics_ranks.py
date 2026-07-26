"""vault marketplace metrics rank columns

Revision ID: 2f6c8a1d9e40
Revises: 14ba17f09785
Create Date: 2026-07-24 18:50:00.000000

Adds six nullable ``BigInteger`` columns to ``vault_marketplace_metrics``:
``trending_rank``, ``risk_adjusted_rank``, ``return_7d_rank``,
``return_30d_rank``, ``aum_rank``, ``drawdown_rank``. Each is an int64 SQL
``ORDER BY``/``WHERE`` key paired with an existing ``PreciseNumeric`` metric
column (``trending_score``, ``risk_adjusted_score``, ``return_7d``,
``return_30d``, ``aum``, ``max_drawdown`` respectively) -- see
``app/v1/money.py::decimal_to_rank`` for the scale-by-1e9-and-saturate
definition and ``app/v1/public_routes.py`` for why the public explore
endpoint needs them: ``PreciseNumeric`` stores decimals as TEXT on SQLite, so
a SQL ``ORDER BY``/``WHERE`` on those columns directly would sort
lexicographically there. Plain ``BigInteger`` (not the dialect-aware money
type) is correct here -- these are ordering keys, not money.

``refresh_marketplace_metrics`` is the sole writer and backfills every row's
ranks the next time it runs; existing rows simply have NULL ranks (sorting
last) until then, which self-heals on the next refresh cycle and is no worse
than any other metric being briefly stale between refreshes.

Reversible: the columns are dropped on downgrade. No data-preservation
concern -- this table is a derived cache the next accounting-job cycle
rebuilds from scratch, same as the table's own migration documents.
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "2f6c8a1d9e40"
down_revision: Union[str, None] = "14ba17f09785"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_RANK_COLUMNS = (
    "trending_rank",
    "risk_adjusted_rank",
    "return_7d_rank",
    "return_30d_rank",
    "aum_rank",
    "drawdown_rank",
)


def upgrade() -> None:
    with op.batch_alter_table("vault_marketplace_metrics", schema=None) as batch_op:
        for name in _RANK_COLUMNS:
            batch_op.add_column(sa.Column(name, sa.BigInteger(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("vault_marketplace_metrics", schema=None) as batch_op:
        for name in reversed(_RANK_COLUMNS):
            batch_op.drop_column(name)
