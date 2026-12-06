
"""
CarbonFlow-Edge persistent scheduling decision model.

Milestone 5.14.7.2

Stores Observe and Advise decision audit snapshots.

No automatic execution or workload mutation is
authorized by this model.
"""

from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    false,
)

from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


AUDIT_SCHEMA_VERSION = 1

AUDIT_EVIDENCE_ORIGIN = "caller_supplied_unverified"


def utc_now():

    return datetime.now(
        timezone.utc
    ).replace(tzinfo=None)


class SchedulingDecision(Base):

    __tablename__ = "scheduling_decisions"

    # ==============================================
    # 1. DATABASE CONSTRAINTS AND INDEXES
    # ==============================================

    __table_args__ = (

        CheckConstraint(
            "mode IN ('observe', 'advise')",
            name="ck_decisions_mode_valid",
        ),

        CheckConstraint(
            "("
            "mode = 'observe' AND "
            "decision_status IN ('observed', 'unavailable')"
            ") OR ("
            "mode = 'advise' AND "
            "decision_status IN ("
            "'carbon_recommendation', "
            "'reference_recommendation', "
            "'unavailable'"
            "))",
            name="ck_decisions_mode_status",
        ),

        CheckConstraint(
            "evidence_origin = "
            "'caller_supplied_unverified'",
            name="ck_decisions_evidence_origin",
        ),

        CheckConstraint(
            "eligible_count >= 0",
            name="ck_decisions_eligible_count",
        ),

        CheckConstraint(
            "rejected_count >= 0",
            name="ck_decisions_rejected_count",
        ),

        CheckConstraint(
            "scored_count >= 0 "
            "AND scored_count <= eligible_count",
            name="ck_decisions_scored_count",
        ),

        CheckConstraint(
            "execution_authorized = 0",
            name="ck_decisions_execution_disabled",
        ),

        CheckConstraint(
            "schema_version > 0",
            name="ck_decisions_schema_version",
        ),

        CheckConstraint(
            "("
            "decision_status = 'observed'"
            ") OR ("
            "decision_status = 'carbon_recommendation' "
            "AND carbon_optimized = 1"
            ") OR ("
            "decision_status IN ("
            "'reference_recommendation', 'unavailable'"
            ") AND carbon_optimized = 0"
            ")",
            name="ck_decisions_optimization_status",
        ),

        Index(
            "ix_decisions_workload_created_id",
            "workload_id",
            "created_at",
            "id",
        ),

        Index(
            "ix_decisions_created_id",
            "created_at",
            "id",
        ),
    )

    # ==============================================
    # 2. DECISION IDENTITY
    # ==============================================

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid4()),
    )

    workload_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey(
            "workloads.id",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )

    # ==============================================
    # 3. OPERATING MODE AND POLICY
    # ==============================================

    mode: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
    )

    decision_policy: Mapped[str] = mapped_column(
        String(80),
        nullable=False,
    )

    scheduling_policy: Mapped[str] = mapped_column(
        String(80),
        nullable=False,
    )

    decision_status: Mapped[str] = mapped_column(
        String(40),
        nullable=False,
    )

    decision_reason: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )

    evidence_origin: Mapped[str] = mapped_column(
        String(40),
        nullable=False,
        default=AUDIT_EVIDENCE_ORIGIN,
    )

    # ==============================================
    # 4. CANDIDATE EVALUATION SUMMARY
    # ==============================================

    eligible_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )

    rejected_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )

    scored_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )

    # Includes shadow optimization in Observe mode.
    # This does not imply execution or actual savings.

    carbon_optimized: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
    )

    # ==============================================
    # 5. EXECUTION SAFETY
    # ==============================================

    execution_authorized: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
    )

    # ==============================================
    # 6. VERSIONED AUDIT SNAPSHOT
    # ==============================================

    schema_version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=AUDIT_SCHEMA_VERSION,
    )

    evaluation_snapshot: Mapped[dict[str, Any]] = (
        mapped_column(
            JSON(none_as_null=True),
            nullable=False,
        )
    )

    # ==============================================
    # 7. UTC AUDIT TIMESTAMPS
    # ==============================================

    evaluated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utc_now,
    )
