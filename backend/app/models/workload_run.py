"""
CarbonFlow-Edge Workload Execution History Model.

Stores Kubernetes execution information
independently of Kubernetes Job retention.
"""

import uuid

from datetime import datetime, timezone

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
)

from sqlalchemy.orm import (
    Mapped,
    mapped_column,
)

from backend.app.models.base import Base


def utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class WorkloadRun(Base):

    __tablename__ = "workload_runs"

    __table_args__ = (
        UniqueConstraint(
            "workload_id",
            "attempt",
            name="uq_workload_runs_attempt",
        ),
        UniqueConstraint(
            "namespace",
            "job_name",
            name="uq_workload_runs_job",
        ),
        CheckConstraint(
            "attempt > 0",
            name="ck_workload_runs_attempt_positive",
        ),
        CheckConstraint(
            "status IN ('queued', 'running', "
            "'succeeded', 'failed', 'cancelled', 'unknown')",
            name="ck_workload_runs_status_valid",
        ),
        CheckConstraint(
            "execution_profile IN ("
            "'smoke', "
            "'energy-benchmark', "
            "'energy-benchmark-cpu250', "
            "'energy-benchmark-cpu1000'"
            ")",
            name="ck_workload_runs_profile_v2_valid",
        ),
    )

    # Unique execution record ID
    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )

    # Associated workload
    workload_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("workloads.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )

    # Execution attempt number
    attempt: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
    )

    # Durable execution profile
    execution_profile: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="smoke",
        server_default="smoke",
    )

    # Kubernetes namespace
    namespace: Mapped[str] = mapped_column(
        String(63),
        nullable=False,
        default="carbonflow-jobs",
    )

    # Kubernetes Job name
    job_name: Mapped[str] = mapped_column(
        String(63),
        nullable=False,
    )

    # Kubernetes Job UID
    kubernetes_uid: Mapped[str | None] = mapped_column(
        String(36),
        nullable=True,
    )

    # Execution status
    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="queued",
    )

    # Job submission timestamp
    submitted_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utc_now,
    )

    # Actual execution start
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime,
        nullable=True,
    )

    # Execution completion timestamp
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime,
        nullable=True,
    )

    # Last Kubernetes observation
    last_observed_at: Mapped[datetime | None] = mapped_column(
        DateTime,
        nullable=True,
    )

    # Failure details
    failure_reason: Mapped[str | None] = mapped_column(
        String(500),
        nullable=True,
    )
