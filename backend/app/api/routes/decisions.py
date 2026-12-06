
"""CarbonFlow-Edge simulation-only scheduling decision API."""

from datetime import datetime, timezone
from typing import Literal
from uuid import UUID

from fastapi import (
    APIRouter,
    HTTPException,
    Query,
    Response,
    status,
)

from sqlalchemy.exc import SQLAlchemyError

from backend.app.schemas.decision import (
    DecisionEvaluateRequest,
    DecisionHistoryResponse,
    DecisionModesResponse,
    DecisionResponse,
    DecisionSummaryResponse,
)

from backend.app.services.migration_preview import MigrationScenario, preview
from backend.app.services.carbon_emissions import CarbonCalculationError
from backend.app.services.carbon_intensity import CarbonIntensityError

from backend.app.services.scheduling_constraints import (
    SchedulingConstraintError,
)

from backend.app.services.decision_engine import (
    EnforcementDisabledError,
    normalize_mode,
)

from backend.app.services.decision_persistence import (
    MAX_CANDIDATES,
    MAX_FORECASTS,
    MAX_PAGE_OFFSET,
    DecisionNotFound,
    DecisionWorkloadNotFound,
    StoredDecision,
    create_decision,
    get_decision,
    list_decisions,
)


router = APIRouter(
    prefix="/decisions",
    tags=["Scheduling Decisions"],
)

# Smaller API history pages limit response and memory costs.
API_MAX_PAGE_SIZE = 20

HistoryMode = Literal["observe", "advise"]


# ==================================================
# 1. RESPONSE SERIALIZATION
# ==================================================

def utc_timestamp(value):

    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)

    return value.astimezone(timezone.utc)


def serialize_record(
    record: StoredDecision,
    *,
    include_snapshot: bool,
):

    model = (
        DecisionResponse
        if include_snapshot
        else DecisionSummaryResponse
    )

    values = {
        name: getattr(record, name)
        for name in model.model_fields
    }

    values["evaluated_at"] = utc_timestamp(
        record.evaluated_at
    )

    values["created_at"] = utc_timestamp(
        record.created_at
    )

    return model.model_validate(values)


def database_unavailable():

    return HTTPException(
        status_code=503,
        detail="Decision database operation unavailable.",
    )


# ==================================================
# 2. OPERATING MODE DISCOVERY
# ==================================================

@router.get(
    "/modes",
    response_model=DecisionModesResponse,
)
def decision_modes(response: Response):

    response.headers["Cache-Control"] = "no-store"

    return DecisionModesResponse(
        default_mode="observe",
        supported_modes=["observe", "advise"],
        disabled_modes=["enforce"],
        simulation_only=True,
        execution_authorized=False,
        automatic_actions_enabled=False,
        evidence_origin="caller_supplied_unverified",
        maximum_candidates=MAX_CANDIDATES,
        maximum_forecasts=MAX_FORECASTS,
        maximum_history_page_size=API_MAX_PAGE_SIZE,
    )


# ==================================================
# 3. EVALUATE AND PERSIST
# ==================================================

@router.post(
    "/evaluate",
    response_model=DecisionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Evaluate and persist a simulated scheduling decision",
)
def evaluate(
    request: DecisionEvaluateRequest,
    response: Response,
):

    try:

        # Reject Enforce before domain conversion
        # or database access.
        mode = normalize_mode(request.mode)

        options = [
            candidate.to_domain()
            for candidate in request.candidates
        ]

        forecasts = [
            forecast.to_domain()
            for forecast in request.forecasts
        ]

        record = create_decision(
            workload_id=str(request.workload_id),
            options=options,
            forecasts=forecasts,
            as_of=request.as_of,
            allowed_execution_profiles=set(
                request.allowed_execution_profiles
            ),
            workload_equivalence_key=(
                request.workload_equivalence_key
            ),
            mode=mode,
            minimum_improvement_percent=(
                request.minimum_improvement_percent
            ),
        )

    except EnforcementDisabledError as exc:

        raise HTTPException(
            status_code=409,
            detail="Enforce mode is disabled.",
        ) from exc

    except DecisionWorkloadNotFound as exc:

        raise HTTPException(
            status_code=404,
            detail="Workload not found.",
        ) from exc

    except (
        SchedulingConstraintError,
        CarbonIntensityError,
        CarbonCalculationError,
    ) as exc:

        raise HTTPException(
            status_code=422,
            detail=str(exc),
        ) from exc

    except SQLAlchemyError as exc:

        raise database_unavailable() from exc

    response.headers["Cache-Control"] = "no-store"

    return serialize_record(
        record,
        include_snapshot=True,
    )


# ==================================================
# 4. SHARED HISTORY RESPONSE
# ==================================================

def read_history(
    *,
    workload_id,
    mode,
    limit,
    offset,
):

    try:

        page = list_decisions(
            workload_id=workload_id,
            mode=mode,
            limit=limit,
            offset=offset,
        )

    except DecisionWorkloadNotFound as exc:

        raise HTTPException(
            status_code=404,
            detail="Workload not found.",
        ) from exc

    except SchedulingConstraintError as exc:

        raise HTTPException(
            status_code=422,
            detail=str(exc),
        ) from exc

    except SQLAlchemyError as exc:

        raise database_unavailable() from exc

    return DecisionHistoryResponse(
        items=[
            serialize_record(
                record,
                include_snapshot=False,
            )
            for record in page.items
        ],
        limit=page.limit,
        offset=page.offset,
        count=page.count,
        has_more=page.has_more,
    )


# ==================================================
# 5. GLOBAL DECISION HISTORY
# ==================================================

@router.get(
    "",
    response_model=DecisionHistoryResponse,
)
def history(
    response: Response,
    workload_id: UUID | None = None,
    mode: HistoryMode | None = None,
    limit: int = Query(
        default=10,
        ge=1,
        le=API_MAX_PAGE_SIZE,
    ),
    offset: int = Query(
        default=0,
        ge=0,
        le=MAX_PAGE_OFFSET,
    ),
):

    response.headers["Cache-Control"] = "no-store"

    return read_history(
        workload_id=(
            str(workload_id)
            if workload_id is not None
            else None
        ),
        mode=mode,
        limit=limit,
        offset=offset,
    )


# ==================================================
# 6. WORKLOAD-SPECIFIC HISTORY
# ==================================================

@router.get(
    "/workloads/{workload_id}",
    response_model=DecisionHistoryResponse,
)
def workload_history(
    workload_id: UUID,
    response: Response,
    mode: HistoryMode | None = None,
    limit: int = Query(
        default=10,
        ge=1,
        le=API_MAX_PAGE_SIZE,
    ),
    offset: int = Query(
        default=0,
        ge=0,
        le=MAX_PAGE_OFFSET,
    ),
):

    response.headers["Cache-Control"] = "no-store"

    return read_history(
        workload_id=str(workload_id),
        mode=mode,
        limit=limit,
        offset=offset,
    )


# ==================================================
# 7. INDIVIDUAL DECISION RETRIEVAL
# ==================================================

@router.get(
    "/{decision_id}",
    response_model=DecisionResponse,
)
def decision_detail(
    decision_id: UUID,
    response: Response,
):

    try:

        record = get_decision(
            str(decision_id)
        )

    except DecisionNotFound as exc:

        raise HTTPException(
            status_code=404,
            detail="Scheduling decision not found.",
        ) from exc

    except SQLAlchemyError as exc:

        raise database_unavailable() from exc

    response.headers["Cache-Control"] = "no-store"

    return serialize_record(
        record,
        include_snapshot=True,
    )


@router.get("/{decision_id}/preflight")
def decision_preflight(decision_id: UUID, response: Response):
    """Inspect the stored decision against the current clock without executing it."""
    from dataclasses import asdict
    from datetime import datetime, timezone
    from backend.app.services.enforcement_guard import assess_enforcement
    from backend.app.services.evidence_freshness import assess_evidence_freshness

    try:
        record = get_decision(str(decision_id))
    except DecisionNotFound as exc:
        raise HTTPException(status_code=404, detail="Scheduling decision not found.") from exc
    except SQLAlchemyError as exc:
        raise database_unavailable() from exc
    guard = assess_enforcement(record)
    freshness = assess_evidence_freshness(record, datetime.now(timezone.utc))
    response.headers["Cache-Control"] = "no-store"
    return {"execution_authorized": guard.execution_authorized, "guard": asdict(guard),
            "freshness": asdict(freshness)}


@router.post("/migration/preview")
def migration_preview(scenario: MigrationScenario):
    """Compare remaining emissions after transfer cost and check migration cooldown."""
    return preview(scenario, datetime.now(timezone.utc))
