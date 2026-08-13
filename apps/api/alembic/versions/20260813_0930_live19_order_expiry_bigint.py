"""Widen live_order_intents.order_expiry_ms to BIGINT.

``order_expiry_ms`` holds epoch MILLISECONDS (~1.79e12), which overflows
PostgreSQL's 32-bit ``integer`` (max ~2.15e9). The column was created as
INTEGER, so every real order submission failed at persistence with
``NumericValueOutOfRange`` -- before anything reached the venue. SQLite (used by
the test suite) stores integers in up to 8 bytes regardless of the declared
type, which is why no test could catch it.

Uses ``batch_alter_table`` so the change applies on BOTH backends: PostgreSQL
gets a plain ALTER, and SQLite -- which has no ALTER COLUMN ... TYPE -- gets the
table rebuild Alembic generates for batch mode. Skipping SQLite instead would
leave the declared model (BigInteger) permanently drifted from the test schema
(INTEGER), which autogenerate correctly flags.

Revision ID: live19_order_expiry_bigint
"""
from alembic import op
import sqlalchemy as sa

revision = "live19_order_expiry_bigint"
down_revision = "961b48883a3a"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("live_order_intents") as batch:
        batch.alter_column(
            "order_expiry_ms",
            existing_type=sa.Integer(),
            type_=sa.BigInteger(),
            existing_nullable=False,
        )


def downgrade() -> None:
    # Narrowing back can only succeed while every stored value fits in 32 bits.
    with op.batch_alter_table("live_order_intents") as batch:
        batch.alter_column(
            "order_expiry_ms",
            existing_type=sa.BigInteger(),
            type_=sa.Integer(),
            existing_nullable=False,
        )
