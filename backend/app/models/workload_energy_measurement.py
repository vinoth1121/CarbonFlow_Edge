
"""Persistent workload energy measurement model."""

from datetime import datetime, timezone
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


def utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class WorkloadEnergyMeasurement(Base):

    __tablename__ = "workload_energy_measurements"

    __table_args__ = (
        UniqueConstraint(
            "pod_uid",
            name="uq_energy_pod_uid",
        ),
        CheckConstraint(
            "observed_energy_joules >= 0",
            name="ck_energy_joules_nonnegative",
        ),
        CheckConstraint(
            "observed_average_power_watts >= 0",
            name="ck_energy_power_nonnegative",
        ),
        CheckConstraint(
            "sample_count >= 2",
            name="ck_energy_sample_count",
        ),
        CheckConstraint(
            "coverage_percent > 0 AND coverage_percent <= 100",
            name="ck_energy_coverage_valid",
        ),
        CheckConstraint(
            "execution_duration_seconds > 0",
            name="ck_energy_duration_positive",
        ),
        CheckConstraint(
            "observed_duration_seconds > 0 "
            "AND observed_duration_seconds "
            "<= execution_duration_seconds",
            name="ck_energy_observed_duration",
        ),
        CheckConstraint(
            "largest_sample_gap_seconds > 0 "
            "AND largest_sample_gap_seconds "
            "<= observed_duration_seconds",
            name="ck_energy_sample_gap",
        ),
        CheckConstraint(
            "unobserved_start_seconds >= 0 "
            "AND unobserved_end_seconds >= 0",
            name="ck_energy_unobserved_intervals",
        ),
        CheckConstraint(
            "first_counter_joules >= 0 "
            "AND last_counter_joules >= first_counter_joules",
            name="ck_energy_counter_order",
        ),
        CheckConstraint(
            "finished_at > started_at",
            name="ck_energy_timestamp_order",
        ),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid4()),
    )

    workload_run_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey(
            "workload_runs.id",
            ondelete="RESTRICT",
        ),
        nullable=False,
        index=True,
    )

    pod_uid: Mapped[str] = mapped_column(
        String(36),
        nullable=False,
    )

    pod_name: Mapped[str] = mapped_column(
        String(253),
        nullable=False,
    )

    namespace: Mapped[str] = mapped_column(
        String(63),
        nullable=False,
    )

    node_name: Mapped[str] = mapped_column(
        String(253),
        nullable=False,
    )

    source: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
        default="Kepler / Intel RAPL",
    )

    measurement_method: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        default="observed_counter_delta",
    )

    energy_scope: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        default="attributed_cpu_package",
    )

    energy_zone: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="package",
    )

    observed_energy_joules: Mapped[Decimal] = mapped_column(
        Numeric(20, 6),
        nullable=False,
    )

    observed_average_power_watts: Mapped[Decimal] = mapped_column(
        Numeric(20, 6),
        nullable=False,
    )

    first_counter_joules: Mapped[Decimal] = mapped_column(
        Numeric(20, 6),
        nullable=False,
    )

    last_counter_joules: Mapped[Decimal] = mapped_column(
        Numeric(20, 6),
        nullable=False,
    )

    execution_duration_seconds: Mapped[Decimal] = mapped_column(
        Numeric(12, 3),
        nullable=False,
    )

    observed_duration_seconds: Mapped[Decimal] = mapped_column(
        Numeric(12, 3),
        nullable=False,
    )

    sample_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )

    coverage_percent: Mapped[Decimal] = mapped_column(
        Numeric(5, 2),
        nullable=False,
    )

    largest_sample_gap_seconds: Mapped[Decimal] = mapped_column(
        Numeric(12, 3),
        nullable=False,
    )

    unobserved_start_seconds: Mapped[Decimal] = mapped_column(
        Numeric(12, 3),
        nullable=False,
    )

    unobserved_end_seconds: Mapped[Decimal] = mapped_column(
        Numeric(12, 3),
        nullable=False,
    )

    extrapolated: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
    )

    started_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
    )

    finished_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utc_now,
    )
