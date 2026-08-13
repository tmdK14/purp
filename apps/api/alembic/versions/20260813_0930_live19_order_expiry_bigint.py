"""Widen live_order_intents.order_expiry_ms to BIGINT.

``order_expiry_ms`` holds epoch MILLISECONDS (~1.79e12), which overflows
PostgreSQL's 32-bit ``integer`` (max ~2.15e9). The column was created as
INTEGER, so every real order submission failed at persistence with
``NumericValueOutOfRange`` -- before anything reached the venue. SQLite (used by
the test suite) has no such limit, which is why it was never caught in tests.

Revision ID: live19_order_expiry_bigint
"""
from alembic import op
import sqlalchemy as sa

revision = "live19_order_expiry_bigint"
down_revision = "961b48883a3a"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column(
        "live_order_intents",
        "order_expiry_ms",
        existing_type=sa.Integer(),
        type_=sa.BigInteger(),
        existing_nullable=False,
    )


def downgrade() -> None:
    # Narrowing back can only succeed while every stored value fits in 32 bits.
    op.alter_column(
        "live_order_intents",
        "order_expiry_ms",
        existing_type=sa.BigInteger(),
        type_=sa.Integer(),
        existing_nullable=False,
    )
