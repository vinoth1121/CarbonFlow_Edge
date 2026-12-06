"""
CarbonFlow-Edge evidence freshness guard.

Milestone 5.14.8.2.1

Reproduces recorded forecast evidence and checks
decision age and forecast freshness.

Does not authenticate external providers,
qualify energy estimates or authorize execution.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from backend.app.services.carbon_intensity import (
    normalize_timestamp,
)

from backend.app.services.carbon_forecast import (
    CarbonIntensityForecast,
    FORECAST_MAX_AGE,
)

from backend.app.services.scheduling_constraints import (
    ExecutionCandidate,
    SchedulingNode,
    SchedulingConstraintError,
    require_timestamp,
)

from backend.app.services.when_scheduler import (
    evaluate_window_forecast,
)

from backend.app.services.decision_serializer import (
    to_json_value,
)

from backend.app.services.decision_persistence import (
    StoredDecision,
    get_decision,
)

from backend.app.services.enforcement_guard import (
    audit_checks_pass,
)


EVIDENCE_POLICY = "unverified_evidence_freshness_v1"

MAX_DECISION_AGE = timedelta(minutes=5)


# ==================================================
# 1. EVIDENCE FRESHNESS REPORT
# ==================================================

@dataclass(frozen=True, slots=True)
class EvidenceFreshnessResult:

    decision_id: str

    workload_id: str

    checked_at: datetime

    policy: str

    audit_consistent: bool

    decision_timestamp_valid: bool

    decision_fresh: bool

    decision_age_seconds: float | None

    candidate_id_for_review: str | None

    planned_start_not_past: bool

    forecast_window_reproduced: bool

    forecast_fresh: bool

    blockers: tuple[str, ...]

    @property
    def blocker_count(self) -> int:
        return len(self.blockers)

    @property
    def provider_authenticated(self) -> bool:
        return False

    @property
    def energy_model_qualified(self) -> bool:
        return False

    @property
    def trusted_evidence_verified(self) -> bool:
        return False

    @property
    def execution_authorized(self) -> bool:
        return False

    @property
    def dry_run(self) -> bool:
        return True

    @property
    def status(self) -> str:
        return "blocked"


# ==================================================
# 2. DATABASE TIMESTAMP NORMALIZATION
# ==================================================

def database_timestamp(value: datetime) -> datetime:

    if not isinstance(value, datetime):
        raise SchedulingConstraintError(
            "Invalid database timestamp."
        )

    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)

    return normalize_timestamp(value)


def recorded_evaluation_time(
    record: StoredDecision,
) -> datetime:

    raw = record.evaluation_snapshot["evaluated_at"]

    if not isinstance(raw, str):
        raise SchedulingConstraintError(
            "Invalid recorded evaluation timestamp."
        )

    evaluated_at = normalize_timestamp(raw)

    stored_at = database_timestamp(
        record.evaluated_at
    )

    # MySQL columns store whole-second timestamps.
    # The snapshot preserves exact microseconds.

    if evaluated_at.replace(microsecond=0) != stored_at:

        raise SchedulingConstraintError(
            "Evaluation timestamp mismatch."
        )

    return evaluated_at


# ==================================================
# 3. RECONSTRUCT THE SELECTED CANDIDATE
# ==================================================

def find_recommended_evaluation(snapshot):

    recommendation = snapshot["recommendation"]

    if recommendation is None:
        raise SchedulingConstraintError(
            "No recommendation available."
        )

    matches = [

        item

        for item in snapshot["candidate_evaluations"]

        if item["summary"]["candidate_id"]
        == recommendation["candidate_id"]
    ]

    if len(matches) != 1:

        raise SchedulingConstraintError(
            "Recommendation must match one candidate."
        )

    selected = matches[0]

    if selected["summary"] != recommendation:

        raise SchedulingConstraintError(
            "Recommendation summary mismatch."
        )

    if selected["eligible"] is not True:

        raise SchedulingConstraintError(
            "Recommended candidate is not eligible."
        )

    return selected


def reconstruct_candidate(selected):

    raw = dict(
        selected["option"]["candidate"]
    )

    raw["node"] = SchedulingNode(
        **raw["node"]
    )

    raw["planned_start_at"] = normalize_timestamp(
        raw["planned_start_at"]
    )

    candidate = ExecutionCandidate(**raw)

    summary = selected["summary"]

    expected = {

        "candidate_id": candidate.candidate_id,

        "node_name": candidate.node.node_name,

        "region": candidate.node.region,

        "execution_profile": (
            candidate.execution_profile
        ),

        "planned_start_at": to_json_value(
            candidate.planned_start_at
        ),

        "estimated_finish_at": to_json_value(
            candidate.estimated_finish_at
        ),

        "estimated_runtime_seconds": (
            candidate.estimated_runtime_seconds
        ),
    }

    for name, value in expected.items():

        if summary.get(name) != value:

            raise SchedulingConstraintError(
                f"Candidate field mismatch: {name}"
            )

    return candidate


# ==================================================
# 4. REPRODUCE THE ORIGINAL FORECAST WINDOW
# ==================================================

def reproduce_forecast_window(
    snapshot,
    selected,
    candidate,
    evaluated_at,
):

    recorded_window = selected["window_forecast"]

    if recorded_window is None:

        raise SchedulingConstraintError(
            "Recorded forecast window unavailable."
        )

    raw_forecasts = snapshot[
        "evaluation_inputs"
    ]["forecasts"]

    if not isinstance(raw_forecasts, list):

        raise SchedulingConstraintError(
            "Invalid recorded forecast collection."
        )

    if len(raw_forecasts) > 512:

        raise SchedulingConstraintError(
            "Recorded forecast collection too large."
        )

    forecasts = tuple(

        CarbonIntensityForecast(**raw)

        for raw in raw_forecasts
    )

    reproduced = evaluate_window_forecast(

        candidate,

        forecasts,

        evaluated_at,
    )

    if to_json_value(reproduced) != recorded_window:

        raise SchedulingConstraintError(
            "Recorded forecast window cannot be reproduced."
        )

    expected_intensity = to_json_value(

        reproduced.weighted_carbon_intensity_gco2e_per_kwh
    )

    recorded_intensity = selected["summary"][
        "weighted_carbon_intensity_gco2e_per_kwh"
    ]

    if recorded_intensity != expected_intensity:

        raise SchedulingConstraintError(
            "Recorded forecast intensity mismatch."
        )

    return reproduced


# ==================================================
# 5. EVIDENCE FRESHNESS ASSESSMENT
# ==================================================

def assess_evidence_freshness(
    record: StoredDecision,
    as_of: datetime,
) -> EvidenceFreshnessResult:

    if not isinstance(record, StoredDecision):

        raise SchedulingConstraintError(
            "Expected a stored scheduling decision."
        )

    as_of = require_timestamp(as_of)

    # These cannot be removed by caller-supplied
    # evidence or matching forecast calculations.

    blockers = [

        "enforcement_globally_disabled",

        "provider_authentication_unverified",

        "energy_model_qualification_unverified",

        "caller_supplied_evidence_not_trusted",
    ]

    consistent = audit_checks_pass(record)

    timestamp_valid = False

    decision_fresh = False

    age_seconds = None

    candidate_id = None

    start_not_past = False

    window_reproduced = False

    forecast_fresh = False

    if not consistent:

        blockers.append(
            "audit_snapshot_inconsistent"
        )

    else:

        snapshot = record.evaluation_snapshot

        evaluated_at = None

        # ------------------------------------------
        # A. Exact decision timestamp validation
        # ------------------------------------------

        try:

            evaluated_at = recorded_evaluation_time(
                record
            )

            created_at = database_timestamp(
                record.created_at
            )

            timestamp_valid = True

            age = as_of - evaluated_at

            age_seconds = age.total_seconds()

            if evaluated_at > as_of:

                blockers.append(
                    "decision_timestamp_in_future"
                )

            elif created_at > as_of:

                blockers.append(
                    "creation_timestamp_in_future"
                )

            elif age > MAX_DECISION_AGE:

                blockers.append(
                    "decision_expired"
                )

            else:

                decision_fresh = True

        except (
            ValueError,
            TypeError,
            KeyError,
            OverflowError,
        ):

            blockers.append(
                "decision_timestamp_invalid"
            )

        # ------------------------------------------
        # B. Selected recommendation
        # ------------------------------------------

        if snapshot["recommendation"] is None:

            blockers.append(
                "no_recommendation_available"
            )

        else:

            try:

                selected = find_recommended_evaluation(
                    snapshot
                )

                candidate = reconstruct_candidate(
                    selected
                )

                candidate_id = candidate.candidate_id

                start_not_past = (
                    candidate.planned_start_at >= as_of
                )

                if not start_not_past:

                    blockers.append(
                        "planned_start_in_past"
                    )

                # ----------------------------------
                # C. Original forecast reproduction
                # ----------------------------------

                if selected["window_forecast"] is None:

                    blockers.append(
                        "forecast_window_missing"
                    )

                elif not timestamp_valid:

                    blockers.append(
                        "forecast_reproduction_blocked"
                    )

                else:

                    try:

                        window = reproduce_forecast_window(

                            snapshot,

                            selected,

                            candidate,

                            evaluated_at,
                        )

                        window_reproduced = True

                        # The original forecast must
                        # still satisfy freshness now.

                        forecast_fresh = (

                            bool(window.forecasts)

                            and all(

                                timedelta(0)
                                <= as_of - forecast.issued_at
                                <= FORECAST_MAX_AGE

                                and forecast.valid_until > as_of

                                for forecast in window.forecasts
                            )
                        )

                        if not forecast_fresh:

                            blockers.append(
                                "forecast_evidence_stale"
                            )

                    except (
                        ValueError,
                        TypeError,
                        LookupError,
                        OverflowError,
                        AttributeError,
                    ):

                        blockers.append(
                            "forecast_window_not_reproducible"
                        )

            except (
                ValueError,
                TypeError,
                LookupError,
                OverflowError,
                AttributeError,
            ):

                blockers.append(
                    "recommendation_evidence_invalid"
                )

    return EvidenceFreshnessResult(

        decision_id=record.id,

        workload_id=record.workload_id,

        checked_at=as_of,

        policy=EVIDENCE_POLICY,

        audit_consistent=consistent,

        decision_timestamp_valid=timestamp_valid,

        decision_fresh=decision_fresh,

        decision_age_seconds=age_seconds,

        candidate_id_for_review=candidate_id,

        planned_start_not_past=start_not_past,

        forecast_window_reproduced=window_reproduced,

        forecast_fresh=forecast_fresh,

        blockers=tuple(blockers),
    )


# ==================================================
# 6. LIVE READ-ONLY VERIFICATION
# ==================================================

def read_evidence_freshness(
    decision_id: str,
) -> EvidenceFreshnessResult:

    record = get_decision(decision_id)

    return assess_evidence_freshness(

        record,

        datetime.now(timezone.utc),
    )
