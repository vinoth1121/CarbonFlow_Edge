"""add execution profile to workload runs

Revision ID: 51b7c08c5f48
Revises: 8a246e7feb96
Create Date: 2026-11-25 04:29:56.027674

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '51b7c08c5f48'
down_revision: Union[str, Sequence[str], None] = '8a246e7feb96'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
