"""Precision selection with model, dataset and device identity checks."""
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

DIGEST = r"^[a-f0-9]{64}$"


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    node_uid: str = Field(min_length=1, max_length=128)
    device: Literal["cpu", "cuda", "npu"]
    precision: Literal["fp32", "fp16", "int8", "int4"]
    model_sha256: str = Field(pattern=DIGEST)
    dataset_sha256: str = Field(pattern=DIGEST)
    evidence_sha256: str = Field(pattern=DIGEST)
    validation_samples: int = Field(gt=0, strict=True)
    correct: int = Field(ge=0, strict=True)
    worst_latency_ms: Decimal = Field(gt=0)
    energy_joules: Decimal | None = Field(default=None, gt=0)


class PrecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model_sha256: str = Field(pattern=DIGEST)
    dataset_sha256: str = Field(pattern=DIGEST)
    accuracy_floor: Decimal = Field(gt=0, le=1)
    deadline_ms: Decimal = Field(gt=0)
    critical: bool
    profiles: list[Profile] = Field(max_length=128)


def select(request: PrecisionRequest, capabilities):
    """Use observed accuracy on the matched dataset and latency on the exact device."""
    eligible = []
    for profile in request.profiles:
        if profile.correct > profile.validation_samples:
            raise ValueError("Correct predictions exceed validation sample count")
        if (
            (profile.model_sha256, profile.dataset_sha256) != (request.model_sha256, request.dataset_sha256)
            or (profile.node_uid, profile.device, profile.precision) not in capabilities
            or profile.worst_latency_ms > request.deadline_ms
            or Decimal(profile.correct) < request.accuracy_floor * profile.validation_samples
        ):
            continue
        eligible.append(profile)

    energy_comparable = bool(eligible) and all(profile.energy_joules is not None for profile in eligible)
    return min(
        eligible,
        key=lambda profile: (
            profile.energy_joules if energy_comparable and not request.critical else 0,
            profile.worst_latency_ms, profile.node_uid, profile.device, profile.precision,
        ),
        default=None,
    )
