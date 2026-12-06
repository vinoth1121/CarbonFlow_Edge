
"""Add execution profile to workload runs.

Revision ID: 8a246e7feb96
Revises: 6e238bf34a66
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# Alembic revision identifiers
revision: str = "8a246e7feb96"

down_revision: Union[str, Sequence[str], None] = (
    "6e238bf34a66"
)

branch_labels: Union[str, Sequence[str], None] = None

depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add durable execution profiles."""

    op.add_column(
        "workload_runs",
        sa.Column(
            "execution_profile",
            sa.String(length=32),
            server_default="smoke",
            nullable=False,
        ),
    )

    op.create_check_constraint(
        "ck_workload_runs_profile_valid",
        "workload_runs",
        "execution_profile IN ('smoke', 'energy-benchmark')",
    )


def downgrade() -> None:
    """Remove execution profiles."""

    op.drop_constraint(
        "ck_workload_runs_profile_valid",
        "workload_runs",
        type_="check",
    )

    op.drop_column(
        "workload_runs",
        "execution_profile",
    )
