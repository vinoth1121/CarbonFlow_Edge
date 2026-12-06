from datetime import datetime, timezone
from typing import Literal
from pydantic import ConfigDict, field_validator

from pydantic import (
    AwareDatetime,
    BaseModel,
    Field,
    model_validator,
)


class WorkloadCreate(BaseModel):
    """Validate a new workload submission."""

    name: str = Field(
        min_length=1,
        max_length=120,
    )

    criticality: Literal[
        "critical",
        "standard",
        "flexible",
    ] = "flexible"

    cpu_millicores: int = Field(
        default=250,
        gt=0,
    )

    memory_mib: int = Field(
        default=256,
        gt=0,
    )

    allow_delay: bool = False

    deadline_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def validate_scheduling(self):
        """Validate basic scheduling safety rules."""

        if self.criticality == "critical" and self.allow_delay:
            raise ValueError(
                "Critical workloads cannot be delayed."
            )

        if self.allow_delay and self.deadline_at is None:
            raise ValueError(
                "Delayed workloads require a deadline."
            )

        if self.deadline_at is not None:
            if self.deadline_at <= datetime.now(timezone.utc):
                raise ValueError(
                    "The deadline must be in the future."
                )

        return self

class WorkloadRead(BaseModel):
    """Information returned for a saved workload."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str

    criticality: Literal[
        "critical",
        "standard",
        "flexible",
    ]

    status: Literal[
        "submitted",
        "queued",
        "running",
        "succeeded",
        "failed",
        "cancelled",
    ]

    cpu_millicores: int
    memory_mib: int
    allow_delay: bool

    deadline_at: datetime | None
    created_at: datetime

    @field_validator("deadline_at", "created_at")
    @classmethod
    def normalize_utc(cls, value):
        """Represent stored UTC timestamps with timezone information."""
        if value is not None and value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)

        return value