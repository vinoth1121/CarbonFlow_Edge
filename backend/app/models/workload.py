import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, CheckConstraint, DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


def utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Workload(Base):

    __tablename__ = "workloads"

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4())
    )

    name: Mapped[str] = mapped_column(
        String(120),
        nullable=False
    )

    criticality: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="flexible"
    )

    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="submitted"
    )

    cpu_millicores: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=250
    )

    memory_mib: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=256
    )

    allow_delay: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False
    )

    deadline_at: Mapped[datetime | None] = mapped_column(
        DateTime,
        nullable=True
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utc_now
    )

    __table_args__ = (
    CheckConstraint(
        "cpu_millicores > 0",
        name="ck_workloads_cpu_positive",
    ),
    CheckConstraint(
        "memory_mib > 0",
        name="ck_workloads_memory_positive",
    ),
    CheckConstraint(
        "criticality IN ('critical', 'standard', 'flexible')",
        name="ck_workloads_criticality_valid",
    ),
    CheckConstraint(
        "status IN ('submitted', 'queued', 'running', "
        "'succeeded', 'failed', 'cancelled')",
        name="ck_workloads_status_valid",
    ),
)