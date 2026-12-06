
"""
CarbonFlow-Edge decision persistence service.

Milestone 5.14.7.4.3

Provides transactional decision creation, UUID lookup,
filtered history and bounded pagination.

Only internally evaluated audit payloads are inserted.
No workload updates or Kubernetes execution actions.
"""

from copy import deepcopy
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timezone
from itertools import islice

from sqlalchemy import select

from backend.app.core.database import SessionLocal
from backend.app.models.workload import Workload

from backend.app.models.scheduling_decision import (
    SchedulingDecision,
)

from backend.app.services.scheduling_constraints import (
    SchedulingConstraintError,
    require_integer,
    require_timestamp,
)

from backend.app.services.workload_constraint_adapter import (
    adapt_workload_constraints,
    validate_workload_id,
)

from backend.app.services.decision_engine import (
    DecisionMode,
    normalize_mode,
)

from backend.app.services.decision_serializer import (
    DecisionAuditPayload,
    build_decision_audit,
    canonical_json,
)

from backend.app.services.unified_scheduler import (
    DEFAULT_MIN_IMPROVEMENT_PERCENT,
)


PERSISTENCE_POLICY = "transactional_decision_audit_v1"

MAX_CANDIDATES = 128

MAX_FORECASTS = 512

MAX_SNAPSHOT_BYTES = 1024 * 1024

MAX_PAGE_SIZE = 100

MAX_PAGE_OFFSET = 100_000


# ==================================================
# 1. SERVICE ERRORS
# ==================================================

class DecisionPersistenceError(SchedulingConstraintError):
    """Invalid persistence or history request."""


class DecisionNotFound(LookupError):
    """Requested decision does not exist."""


class DecisionWorkloadNotFound(LookupError):
    """Requested database workload does not exist."""


# ==================================================
# 2. RETURNED DATA CONTRACTS
# ==================================================

@dataclass(frozen=True, slots=True)
class StoredDecision(DecisionAuditPayload):

    id: str

    created_at: datetime


@dataclass(frozen=True, slots=True)
class DecisionHistoryPage:

    items: tuple[StoredDecision, ...]

    limit: int

    offset: int

    has_more: bool

    @property
    def count(self) -> int:

        return len(self.items)


# ==================================================
# 3. TIMESTAMP AND ID VALIDATION
# ==================================================

def utc_now():

    return datetime.now(
        timezone.utc
    ).replace(
        tzinfo=None,
        microsecond=0,
    )


def validate_decision_id(value: str) -> str:

    try:

        return validate_workload_id(value)

    except SchedulingConstraintError as exc:

        raise DecisionPersistenceError(
            "Invalid decision UUID."
        ) from exc


# ==================================================
# 4. BOUNDED INPUT COLLECTIONS
# ==================================================

def bounded_collection(
    values,
    maximum: int,
    field_name: str,
) -> tuple:

    try:

        items = tuple(
            islice(iter(values), maximum + 1)
        )

    except TypeError as exc:

        raise DecisionPersistenceError(
            f"{field_name} must be iterable."
        ) from exc

    if len(items) > maximum:

        raise DecisionPersistenceError(
            f"{field_name} cannot exceed {maximum} items."
        )

    return items


# ==================================================
# 5. SAFE DATABASE RECORD CONVERSION
# ==================================================

def record_to_result(
    record: SchedulingDecision,
) -> StoredDecision:

    values = {

        field.name: deepcopy(
            getattr(record, field.name)
        )

        for field in fields(DecisionAuditPayload)
    }

    return StoredDecision(

        **values,

        id=record.id,

        created_at=record.created_at,
    )


# ==================================================
# 6. TRANSACTIONAL DECISION CREATION
# ==================================================

def create_decision(
    workload_id: str,
    options,
    forecasts,
    as_of: datetime,
    *,
    allowed_execution_profiles,
    workload_equivalence_key: str,
    mode: DecisionMode | str = DecisionMode.OBSERVE,
    minimum_improvement_percent=(
        DEFAULT_MIN_IMPROVEMENT_PERCENT
    ),
    session_factory=SessionLocal,
) -> StoredDecision:

    """
    Evaluate and persist a new decision.

    Each call owns its database session and transaction.

    The existing workload is locked while its
    constraints are read and the decision is recorded.

    Only a successfully committed record is returned.

    Repeated requests intentionally create independent
    audit records. Request idempotency is not implemented.
    """

    # Reject enforcement before consuming inputs
    # or connecting to the database.

    mode = normalize_mode(mode)

    workload_id = validate_workload_id(
        workload_id
    )

    as_of = require_timestamp(as_of)

    options = bounded_collection(

        options,

        MAX_CANDIDATES,

        "Execution candidates",
    )

    forecasts = bounded_collection(

        forecasts,

        MAX_FORECASTS,

        "Carbon forecasts",
    )

    with session_factory() as db:

        with db.begin():

            workload = db.get(

                Workload,

                workload_id,

                with_for_update=True,
            )

            if workload is None:

                raise DecisionWorkloadNotFound(
                    "Workload not found."
                )

            workload_snapshot = (
                adapt_workload_constraints(

                    workload,

                    allowed_execution_profiles=(
                        allowed_execution_profiles
                    ),
                )
            )

            payload = build_decision_audit(

                workload_snapshot=workload_snapshot,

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

            if payload.execution_authorized:

                raise DecisionPersistenceError(
                    "Execution-authorized audit records "
                    "are not permitted."
                )

            snapshot_bytes = len(

                canonical_json(
                    payload.evaluation_snapshot
                ).encode("utf-8")
            )

            if snapshot_bytes > MAX_SNAPSHOT_BYTES:

                raise DecisionPersistenceError(
                    "Decision audit snapshot exceeds size limit."
                )

            values = asdict(payload)

            # Existing MySQL DATETIME columns store
            # timestamps with whole-second precision.
            # Exact evaluation time remains in JSON.

            values["evaluated_at"] = (
                payload.evaluated_at.replace(
                    microsecond=0
                )
            )

            values["created_at"] = utc_now()

            record = SchedulingDecision(
                **values
            )

            db.add(record)

            db.flush()

            db.refresh(record)

            result = record_to_result(record)

        # db.begin() commits successfully before
        # execution reaches this return statement.

        return result


# ==================================================
# 7. DECISION RETRIEVAL
# ==================================================

def get_decision(
    decision_id: str,
    *,
    session_factory=SessionLocal,
) -> StoredDecision:

    decision_id = validate_decision_id(
        decision_id
    )

    with session_factory() as db:

        record = db.get(

            SchedulingDecision,

            decision_id,
        )

        if record is None:

            raise DecisionNotFound(
                "Scheduling decision not found."
            )

        return record_to_result(record)


# ==================================================
# 8. FILTERED DECISION HISTORY
# ==================================================

def list_decisions(
    *,
    workload_id: str | None = None,
    mode: DecisionMode | str | None = None,
    limit: int = 50,
    offset: int = 0,
    session_factory=SessionLocal,
) -> DecisionHistoryPage:

    """
    Retrieve newest decision records first.

    UUID ordering provides a deterministic tie-breaker
    when records share the same creation timestamp.
    """

    limit = require_integer(

        limit,

        "History limit",

        minimum=1,
    )

    offset = require_integer(

        offset,

        "History offset",
    )

    if limit > MAX_PAGE_SIZE:

        raise DecisionPersistenceError(
            "History limit cannot exceed 100."
        )

    if offset > MAX_PAGE_OFFSET:

        raise DecisionPersistenceError(
            "History offset exceeds supported maximum."
        )

    if workload_id is not None:

        workload_id = validate_workload_id(
            workload_id
        )

    if mode is not None:

        mode = normalize_mode(mode)

    with session_factory() as db:

        query = select(
            SchedulingDecision
        )

        if workload_id is not None:

            workload = db.get(
                Workload,
                workload_id,
            )

            if workload is None:

                raise DecisionWorkloadNotFound(
                    "Workload not found."
                )

            query = query.where(

                SchedulingDecision.workload_id
                == workload_id
            )

        if mode is not None:

            query = query.where(

                SchedulingDecision.mode
                == mode.value
            )

        query = (

            query.order_by(

                SchedulingDecision.created_at.desc(),

                SchedulingDecision.id.desc(),
            )

            .offset(offset)

            .limit(limit + 1)
        )

        records = db.scalars(query).all()

        has_more = len(records) > limit

        return DecisionHistoryPage(

            items=tuple(

                record_to_result(record)

                for record in records[:limit]
            ),

            limit=limit,

            offset=offset,

            has_more=has_more,
        )
