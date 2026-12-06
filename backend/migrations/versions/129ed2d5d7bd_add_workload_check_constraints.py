"""add workload check constraints

Revision ID: 129ed2d5d7bd
Revises: 74c6eae91eb7
Create Date: 2026-11-18 05:00:06.563188

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '129ed2d5d7bd'
down_revision: Union[str, Sequence[str], None] = '74c6eae91eb7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add workload validation constraints."""

    op.create_check_constraint(
        "ck_workloads_cpu_positive",
        "workloads",
        "cpu_millicores > 0",
    )

    op.create_check_constraint(
        "ck_workloads_memory_positive",
        "workloads",
        "memory_mib > 0",
    )

    op.create_check_constraint(
        "ck_workloads_criticality_valid",
        "workloads",
        "criticality IN ('critical', 'standard', 'flexible')",
    )

    op.create_check_constraint(
        "ck_workloads_status_valid",
        "workloads",
        "status IN ('submitted', 'queued', 'running', "
        "'succeeded', 'failed', 'cancelled')",
    )


def downgrade() -> None:
    """Remove workload validation constraints."""

    op.drop_constraint(
        "ck_workloads_status_valid",
        "workloads",
        type_="check",
    )

    op.drop_constraint(
        "ck_workloads_criticality_valid",
        "workloads",
        type_="check",
    )

    op.drop_constraint(
        "ck_workloads_memory_positive",
        "workloads",
        type_="check",
    )

    op.drop_constraint(
        "ck_workloads_cpu_positive",
        "workloads",
        type_="check",
    )