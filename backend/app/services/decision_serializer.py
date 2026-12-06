
"""
CarbonFlow-Edge versioned decision audit serializer.

Milestone 5.14.7.4.2

Evaluates scheduling inputs and generates a matching
JSON-compatible audit payload.

Preserves Decimal precision, UTC timestamps,
candidate evaluations and supplied forecast evidence.

No database writes, external requests or execution.
"""

import json
import math

from dataclasses import dataclass, fields, is_dataclass
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Any, Iterable

from backend.app.models.scheduling_decision import (
    AUDIT_EVIDENCE_ORIGIN,
    AUDIT_SCHEMA_VERSION,
)

from backend.app.services.carbon_forecast import (
    CarbonIntensityForecast,
)

from backend.app.services.scheduling_constraints import (
    SchedulingConstraintError,
    WorkloadConstraints,
    require_timestamp,
)

from backend.app.services.workload_constraint_adapter import (
    WorkloadConstraintSnapshot,
)

from backend.app.services.which_scheduler import (
    WhichProfileOption,
)

from backend.app.services.unified_scheduler import (
    DEFAULT_MIN_IMPROVEMENT_PERCENT,
    UnifiedCandidateEvaluation,
)

from backend.app.services.decision_engine import (
    DecisionMode,
    evaluate_decision,
    normalize_mode,
)


SERIALIZER_POLICY = "decision_audit_json_v1"


# ==================================================
# 1. SERIALIZATION ERROR
# ==================================================

class DecisionSerializationError(SchedulingConstraintError):
    """Invalid or unsupported audit serialization input."""


# ==================================================
# 2. JSON-COMPATIBLE VALUE CONVERSION
# ==================================================

def to_json_value(value: Any) -> Any:

    """
    Convert supported Python values into JSON values.

    Decimal values remain exact strings.
    Datetimes must contain explicit timezone information.
    """

    if value is None:

        return None

    if isinstance(value, Enum):

        return to_json_value(value.value)

    if isinstance(value, Decimal):

        if not value.is_finite():

            raise DecisionSerializationError(
                "Non-finite Decimal audit value."
            )

        return str(value)

    if isinstance(value, datetime):

        try:

            normalized = require_timestamp(value)

        except SchedulingConstraintError as exc:

            raise DecisionSerializationError(
                "Audit timestamps must be timezone-aware."
            ) from exc

        return normalized.isoformat().replace(
            "+00:00",
            "Z",
        )

    if type(value) in (str, int, bool):

        return value

    if type(value) is float:

        if not math.isfinite(value):

            raise DecisionSerializationError(
                "Non-finite floating-point audit value."
            )

        return value

    if is_dataclass(value) and not isinstance(value, type):

        return {

            field.name: to_json_value(
                getattr(value, field.name)
            )

            for field in fields(value)
        }

    if isinstance(value, dict):

        if any(
            not isinstance(key, str)
            for key in value
        ):

            raise DecisionSerializationError(
                "Audit JSON keys must be strings."
            )

        return {

            key: to_json_value(item)

            for key, item in value.items()
        }

    if isinstance(value, (list, tuple)):

        return [
            to_json_value(item)
            for item in value
        ]

    if isinstance(value, (set, frozenset)):

        converted = [
            to_json_value(item)
            for item in value
        ]

        return sorted(
            converted,
            key=canonical_json,
        )

    raise DecisionSerializationError(
        "Unsupported audit value type: "
        + type(value).__name__
    )


# ==================================================
# 3. DETERMINISTIC JSON REPRESENTATION
# ==================================================

def canonical_json(value: Any) -> str:

    """
    Produce deterministic JSON from compatible values.

    This is a project-specific serialization format,
    not a cryptographic signing standard.
    """

    try:

        return json.dumps(

            value,

            sort_keys=True,

            separators=(",", ":"),

            ensure_ascii=True,

            allow_nan=False,
        )

    except (TypeError, ValueError) as exc:

        raise DecisionSerializationError(
            "Invalid JSON audit value."
        ) from exc


# ==================================================
# 4. CANDIDATE SUMMARY
# ==================================================

def serialize_candidate_summary(
    item: UnifiedCandidateEvaluation | None,
) -> dict | None:

    if item is None:

        return None

    candidate = item.candidate

    return to_json_value({

        "candidate_id": candidate.candidate_id,

        "node_name": candidate.node.node_name,

        "region": candidate.node.region,

        "execution_profile": candidate.execution_profile,

        "planned_start_at": candidate.planned_start_at,

        "estimated_finish_at": candidate.estimated_finish_at,

        "estimated_runtime_seconds": (
            candidate.estimated_runtime_seconds
        ),

        "estimated_energy_joules": (
            item.estimated_energy_joules
        ),

        "weighted_carbon_intensity_gco2e_per_kwh": (
            item.carbon_intensity
        ),

        "predicted_emissions_gco2e": (
            item.predicted_emissions_gco2e
        ),

        "eligible": item.eligible,

        "score_status": item.score_status,

        "rejection_reasons": item.rejection_reasons,

        "execution_authorized": False,
    })


# ==================================================
# 5. COMPLETE CANDIDATE EVALUATION
# ==================================================

def serialize_candidate_evaluation(
    item: UnifiedCandidateEvaluation,
) -> dict:

    return to_json_value({

        "summary": serialize_candidate_summary(item),

        "option": item.option,

        "eligibility": item.eligibility,

        "window_forecast": item.window_forecast,

        "comparison_key": item.comparison_key,

        "rejection_reasons": item.rejection_reasons,

        "eligible": item.eligible,

        "score_status": item.score_status,
    })


# ==================================================
# 6. DATABASE-READY AUDIT PAYLOAD
# ==================================================

@dataclass(frozen=True, slots=True)
class DecisionAuditPayload:

    workload_id: str

    mode: str

    decision_policy: str

    scheduling_policy: str

    decision_status: str

    decision_reason: str

    evidence_origin: str

    eligible_count: int

    rejected_count: int

    scored_count: int

    carbon_optimized: bool

    execution_authorized: bool

    schema_version: int

    evaluation_snapshot: dict[str, Any]

    # Matches the existing naive UTC MySQL convention.

    evaluated_at: datetime


# ==================================================
# 7. BUILD COMPLETE DECISION AUDIT
# ==================================================

def build_decision_audit(
    workload_snapshot: WorkloadConstraintSnapshot,
    options: Iterable[WhichProfileOption],
    forecasts: Iterable[CarbonIntensityForecast],
    as_of: datetime,
    *,
    workload_equivalence_key: str,
    mode: DecisionMode | str = DecisionMode.OBSERVE,
    minimum_improvement_percent=(
        DEFAULT_MIN_IMPROVEMENT_PERCENT
    ),
) -> DecisionAuditPayload:

    """
    Evaluate and serialize the same scheduling inputs.

    The resulting payload is suitable for insertion
    by the future audit persistence service.

    All evidence remains caller-supplied and unverified.
    """

    # Reject enforcement before consuming inputs.

    mode = normalize_mode(mode)

    if not isinstance(
        workload_snapshot,
        WorkloadConstraintSnapshot,
    ):

        raise DecisionSerializationError(
            "Invalid workload constraint snapshot."
        )

    if not isinstance(
        workload_snapshot.constraints,
        WorkloadConstraints,
    ):

        raise DecisionSerializationError(
            "Invalid effective workload constraints."
        )

    as_of = require_timestamp(as_of)

    try:

        options = tuple(options)

        forecasts = tuple(forecasts)

    except TypeError as exc:

        raise DecisionSerializationError(
            "Options and forecasts must be iterable."
        ) from exc

    if any(

        not isinstance(option, WhichProfileOption)

        for option in options
    ):

        raise DecisionSerializationError(
            "Invalid execution profile option."
        )

    if any(

        not isinstance(
            forecast,
            CarbonIntensityForecast,
        )

        for forecast in forecasts
    ):

        raise DecisionSerializationError(
            "Invalid carbon forecast input."
        )

    decision = evaluate_decision(

        workload=workload_snapshot.constraints,

        options=options,

        forecasts=forecasts,

        as_of=as_of,

        workload_equivalence_key=(
            workload_equivalence_key
        ),

        mode=mode,

        minimum_improvement_percent=(
            minimum_improvement_percent
        ),
    )

    evaluation = decision.evaluation

    if (

        decision.execution_authorized

        or decision.automatic_actions_enabled

        or decision.workload_mutation_authorized
    ):

        raise DecisionSerializationError(
            "Execution-enabled decisions cannot be audited "
            "by this serializer."
        )

    # Retain all original forecast inputs,
    # not only selected execution-window forecasts.

    forecast_inputs = sorted(

        [
            to_json_value(forecast)
            for forecast in forecasts
        ],

        key=canonical_json,
    )

    candidate_evaluations = [

        serialize_candidate_evaluation(item)

        for item in evaluation.evaluations
    ]

    snapshot = to_json_value({

        "schema_version": AUDIT_SCHEMA_VERSION,

        "serializer_policy": SERIALIZER_POLICY,

        "evidence_origin": AUDIT_EVIDENCE_ORIGIN,

        "historical_analysis_only": (
            workload_snapshot.original_status
            in {"succeeded", "failed", "cancelled"}
        ),

        "workload_id": decision.workload_id,

        "mode": decision.mode,

        "decision_policy": decision.policy,

        "scheduling_policy": evaluation.policy,

        "decision_status": decision.decision_status,

        "decision_reason": decision.decision_reason,

        "evaluated_at": decision.evaluated_at,

        "workload": {

            "adapter_policy": (
                workload_snapshot.adapter_policy
            ),

            "original_criticality": (
                workload_snapshot.original_criticality
            ),

            "original_status": (
                workload_snapshot.original_status
            ),

            "original_allow_delay": (
                workload_snapshot.original_allow_delay
            ),

            "criticality_mapped": (
                workload_snapshot.criticality_mapped
            ),

            "delay_permission_restricted": (
                workload_snapshot.delay_permission_restricted
            ),

            "effective_constraints": (
                workload_snapshot.constraints
            ),
        },

        "evaluation_inputs": {

            "workload_equivalence_key": (
                workload_equivalence_key
            ),

            "minimum_improvement_percent": (
                evaluation.minimum_improvement_percent
            ),

            "forecasts": forecast_inputs,
        },

        "assumptions": {

            "uniform_execution_power": True,

            "energy_values_are_estimates": True,

            "forecast_accuracy_verified": False,

            "provider_authentication_verified": False,

            "workload_equivalence_independently_verified": False,

            "future_resources_reserved": False,

            "actual_emissions_reduction_verified": False,
        },

        "counts": {

            "total_candidates": (
                len(evaluation.evaluations)
            ),

            "eligible_candidates": (
                evaluation.eligible_count
            ),

            "rejected_candidates": (
                evaluation.rejected_count
            ),

            "scored_candidates": (
                evaluation.scored_count
            ),
        },

        "candidate_evaluations": candidate_evaluations,

        "performance_reference": (
            serialize_candidate_summary(
                decision.reference_candidate
            )
        ),

        "shadow_candidate": (
            serialize_candidate_summary(
                decision.shadow_candidate
            )
        ),

        "shadow_result_available": (
            decision.shadow_result_available
        ),

        "shadow_carbon_optimized": (
            decision.shadow_carbon_optimized
        ),

        "shadow_predicted_reduction_percent": (
            decision.shadow_predicted_reduction_percent
        ),

        "carbon_comparison_available": (
            evaluation.carbon_comparison_available
        ),

        "recommendation": (
            serialize_candidate_summary(
                decision.recommendation
            )
        ),

        "recommendation_available": (
            decision.recommendation_available
        ),

        "recommendation_predicted_reduction_percent": (
            decision.recommendation_predicted_reduction_percent
        ),

        "review_required": decision.review_required,

        "automatic_actions_enabled": False,

        "execution_authorized": False,

        "workload_mutation_authorized": False,
    })

    # Validate that the complete payload can be
    # encoded and decoded without losing JSON values.

    encoded = canonical_json(snapshot)

    if json.loads(encoded) != snapshot:

        raise DecisionSerializationError(
            "Audit JSON roundtrip failed."
        )

    return DecisionAuditPayload(

        workload_id=decision.workload_id,

        mode=decision.mode.value,

        decision_policy=decision.policy,

        scheduling_policy=evaluation.policy,

        decision_status=decision.decision_status,

        decision_reason=decision.decision_reason,

        evidence_origin=AUDIT_EVIDENCE_ORIGIN,

        eligible_count=evaluation.eligible_count,

        rejected_count=evaluation.rejected_count,

        scored_count=evaluation.scored_count,

        carbon_optimized=evaluation.carbon_optimized,

        execution_authorized=False,

        schema_version=AUDIT_SCHEMA_VERSION,

        evaluation_snapshot=snapshot,

        evaluated_at=(
            decision.evaluated_at
            .astimezone(timezone.utc)
            .replace(tzinfo=None)
        ),
    )
