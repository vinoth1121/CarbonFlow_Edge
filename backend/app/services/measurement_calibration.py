"""Whole-system calibration with separate fit and validation runs."""
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from backend.app.services.qualified_precision import DIGEST


class Pair(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run_uid: str = Field(min_length=1, max_length=128)
    component_joules: Decimal = Field(gt=0)
    wall_joules: Decimal = Field(gt=0)
    wall_uncertainty_joules: Decimal = Field(ge=0)
    trace_sha256: str = Field(pattern=DIGEST)


class Calibration(BaseModel):
    model_config = ConfigDict(extra="forbid")
    meter_id: str = Field(min_length=1, max_length=128)
    calibration_sha256: str = Field(pattern=DIGEST)
    fit: list[Pair] = Field(min_length=2, max_length=256)
    validation: list[Pair] = Field(min_length=2, max_length=256)


def qualify(data: Calibration):
    all_runs = data.fit + data.validation
    if len({row.run_uid for row in all_runs}) != len(all_runs) or len({
        row.trace_sha256 for row in all_runs
    }) != len(all_runs):
        raise ValueError("Calibration requires distinct fit and holdout runs and traces")
    if any(row.wall_uncertainty_joules >= row.wall_joules for row in all_runs):
        raise ValueError("Wall measurement uncertainty includes zero")
    factor = sum(row.wall_joules for row in data.fit) / sum(row.component_joules for row in data.fit)
    errors, conservative_errors = [], []
    for row in data.validation:
        predicted = factor * row.component_joules
        errors.append(abs(predicted - row.wall_joules) / row.wall_joules)
        lower = row.wall_joules - row.wall_uncertainty_joules
        upper = row.wall_joules + row.wall_uncertainty_joules
        conservative_errors.append(max(abs(predicted - endpoint) / endpoint for endpoint in (lower, upper)))
    mape = sum(errors) / len(errors) * 100
    bound = sum(conservative_errors) / len(errors) * 100
    return {"factor": str(factor), "mape_percent": str(mape), "worst_case_mape_percent": str(bound),
            "target_met_with_reference_uncertainty": bound <= 10, "validation_runs": len(errors),
            "meter_id": data.meter_id, "calibration_sha256": data.calibration_sha256}
