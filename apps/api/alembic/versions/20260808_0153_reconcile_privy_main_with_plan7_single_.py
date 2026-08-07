"""reconcile privy main with plan7 (single head, no schema op)

Revision ID: 961b48883a3a
Revises: privy0001, live18allocprefs01
Create Date: 2026-08-08 01:53:09.845536
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = '961b48883a3a'
down_revision: Union[str, None] = ('privy0001', 'live18allocprefs01')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
