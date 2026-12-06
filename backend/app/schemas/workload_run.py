"""
CarbonFlow-Edge Execution History API Schema.
"""

from datetime import datetime, timezone

from pydantic import (
    BaseModel,
    ConfigDict,
    computed_field,
    field_validator,
)


class WorkloadRunRead(BaseModel):

    model_config = ConfigDict(
        from_attributes=True
    )

    id: str
    workload_id: str
    attempt: int
    execution_profile: str

    namespace: str
    job_name: str
    kubernetes_uid: str | None

    status: str

    submitted_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    last_observed_at: datetime | None

    failure_reason: str | None

    @field_validator(
        "submitted_at",
        "started_at",
        "finished_at",
        "last_observed_at",
    )
    @classmethod
    def normalize_utc(cls, value):
        """
        Interpret database timestamps as UTC.
        """

        if value is None:
            return None

        if value.tzinfo is None:
            return value.replace(
                tzinfo=timezone.utc
            )

        return value.astimezone(
            timezone.utc
        )

    @computed_field
    @property
    def duration_seconds(self) -> float | None:
        """
        Calculate execution duration.
        """

        if (
            self.started_at is None
            or self.finished_at is None
        ):
            return None

        duration = (
            self.finished_at
            - self.started_at
        ).total_seconds()

        return round(duration, 3)