"""Expand benchmark execution profiles.

Revision ID: b6f2d91a4c83
Revises: 3529c2fa209b
"""

from typing import Sequence, Union

from alembic import op


revision: str = "b6f2d91a4c83"

down_revision: Union[str, None] = "3529c2fa209b"

branch_labels: Union[str, Sequence[str], None] = None

depends_on: Union[str, Sequence[str], None] = None


TABLE_NAME = "workload_runs"

OLD_CONSTRAINT = "ck_workload_runs_profile_valid"

NEW_CONSTRAINT = "ck_workload_runs_profile_v2_valid"


OLD_EXPRESSION = (
    "execution_profile IN ("
    "'smoke', "
    "'energy-benchmark'"
    ")"
)


NEW_EXPRESSION = (
    "execution_profile IN ("
    "'smoke', "
    "'energy-benchmark', "
    "'energy-benchmark-cpu250', "
    "'energy-benchmark-cpu1000'"
    ")"
)


def upgrade() -> None:
    """Expand allowed execution profiles without rewriting rows."""

    # Install the expanded constraint before removing
    # the previous constraint.
    op.create_check_constraint(
        NEW_CONSTRAINT,
        TABLE_NAME,
        NEW_EXPRESSION,
    )

    op.drop_constraint(
        OLD_CONSTRAINT,
        TABLE_NAME,
        type_="check",
    )


def downgrade() -> None:
    """Restore the original execution profile restriction."""

    # Adding the old constraint must succeed before the
    # expanded constraint can be removed.
    #
    # If new profile records exist, an enforcing database
    # should reject this operation. No historical records
    # are automatically deleted or rewritten.
    op.create_check_constraint(
        OLD_CONSTRAINT,
        TABLE_NAME,
        OLD_EXPRESSION,
    )

    op.drop_constraint(
        NEW_CONSTRAINT,
        TABLE_NAME,
        type_="check",
    )
