
"""
CarbonFlow-Edge decision persistence tests.

Uses isolated SQLite databases.
No production MySQL or Kubernetes access.
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest

from sqlalchemy import create_engine, event, select, func
from sqlalchemy.orm import Session, sessionmaker

from backend.app.models.base import Base
from backend.app.models.workload import Workload
from backend.app.models.scheduling_decision import SchedulingDecision

from backend.app.services.scheduling_constraints import (
    SchedulingNode,
    ExecutionCandidate,
    SchedulingConstraintError,
)

from backend.app.services.which_scheduler import (
    ProfileEnergyEstimate,
    WhichProfileOption,
)

from backend.app.services.carbon_forecast import (
    CarbonIntensityForecast,
)

from backend.app.services.decision_engine import (
    EnforcementDisabledError,
)

from backend.app.services import decision_persistence as service

from backend.app.services.decision_persistence import (
    DecisionPersistenceError,
    DecisionNotFound,
    DecisionWorkloadNotFound,
    StoredDecision,
    create_decision,
    get_decision,
    list_decisions,
)


PROFILE = "energy-benchmark"

KEY = "synthetic-persistence-workload"


# ==================================================
# 1. ISOLATED TEST ENVIRONMENT
# ==================================================

@pytest.fixture
def env():

    engine = create_engine(
        "sqlite:///:memory:"
    )

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _):

        cursor = connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(

        engine,

        tables=[
            Workload.__table__,
            SchedulingDecision.__table__,
        ],
    )

    factory = sessionmaker(bind=engine)

    now = datetime(
        2026, 11, 25, 9, 30, 0, 123456,
        tzinfo=timezone.utc,
    )

    def new_workload(name):

        return Workload(

            id=str(uuid4()),

            name=name,

            criticality="flexible",

            status="submitted",

            cpu_millicores=250,

            memory_mib=256,

            allow_delay=True,

            deadline_at=(
                now + timedelta(hours=3)
            ).replace(tzinfo=None),
        )

    with factory.begin() as db:

        first = new_workload("persistence-workload-one")

        second = new_workload("persistence-workload-two")

        workload_id = first.id

        second_id = second.id

        db.add_all([first, second])

    node = SchedulingNode(

        node_name="synthetic-node",

        region="IN-SO",

        ready=True,

        available_cpu_millicores=2000,

        available_memory_mib=4096,

        supported_execution_profiles={PROFILE},
    )

    energy = ProfileEnergyEstimate(

        estimated_energy_joules=Decimal("120"),

        energy_scope="whole_device",

        source="synthetic_energy_model",

        method="synthetic_estimate",
    )

    options = [

        WhichProfileOption(

            candidate=ExecutionCandidate(

                candidate_id=identifier,

                node=node,

                execution_profile=PROFILE,

                planned_start_at=(
                    now + timedelta(hours=delay)
                ),

                estimated_runtime_seconds=60,
            ),

            equivalence_key=KEY,

            energy_estimate=energy,
        )

        for identifier, delay in [
            ("immediate", 0),
            ("delayed", 1),
        ]
    ]

    forecasts = []

    for hour, intensity in [
        (9, 600),
        (10, 300),
    ]:

        start = now.replace(

            hour=hour,

            minute=0,

            second=0,

            microsecond=0,
        )

        forecasts.append(

            CarbonIntensityForecast(

                region="IN-SO",

                source="synthetic_forecast",

                carbon_intensity_gco2e_per_kwh=(
                    Decimal(str(intensity))
                ),

                issued_at=now.replace(

                    hour=8,

                    minute=0,

                    second=0,

                    microsecond=0,
                ),

                valid_from=start,

                valid_until=(
                    start + timedelta(hours=1)
                ),

                forecast_method="provider_forecast",
            )
        )

    try:

        yield SimpleNamespace(

            engine=engine,

            factory=factory,

            now=now,

            workload_id=workload_id,

            second_id=second_id,

            options=options,

            forecasts=forecasts,
        )

    finally:

        engine.dispose()


def create(env, **changes):

    arguments = {

        "workload_id": env.workload_id,

        "options": env.options,

        "forecasts": env.forecasts,

        "as_of": env.now,

        "allowed_execution_profiles": {PROFILE},

        "workload_equivalence_key": KEY,

        "session_factory": env.factory,
    }

    arguments.update(changes)

    return create_decision(**arguments)


def history(env, **kwargs):

    return list_decisions(

        session_factory=env.factory,

        **kwargs,
    )


def record_count(env):

    with env.factory() as db:

        return db.scalar(

            select(func.count())

            .select_from(SchedulingDecision)
        )


# ==================================================
# 2. SUCCESSFUL PERSISTENCE
# ==================================================

def test_observe_persisted(env):

    record = create(env)

    assert isinstance(record, StoredDecision)

    assert record.mode == "observe"

    assert record.decision_status == "observed"

    assert record.carbon_optimized is True

    assert record.evaluation_snapshot[
        "recommendation"
    ] is None

    assert record.evaluation_snapshot[
        "shadow_candidate"
    ]["candidate_id"] == "delayed"

    assert record.execution_authorized is False

    assert record_count(env) == 1


def test_advise_persisted(env):

    record = create(env, mode="advise")

    snapshot = record.evaluation_snapshot

    assert record.mode == "advise"

    assert record.decision_status == (
        "carbon_recommendation"
    )

    assert snapshot["recommendation"][
        "candidate_id"
    ] == "delayed"

    assert Decimal(
        snapshot["recommendation_predicted_reduction_percent"]
    ) == Decimal("50")

    assert snapshot["review_required"] is True

    assert record.execution_authorized is False

    assert record_count(env) == 1


def test_independent_audit_records(env):

    first = create(env)

    second = create(env)

    assert first.id != second.id

    assert record_count(env) == 2

    assert first.evaluation_snapshot == (
        second.evaluation_snapshot
    )


# ==================================================
# 3. DECISION LOOKUP
# ==================================================

def test_get_decision(env):

    created = create(env)

    retrieved = get_decision(

        created.id,

        session_factory=env.factory,
    )

    assert created == retrieved


def test_missing_decision(env):

    with pytest.raises(DecisionNotFound):

        get_decision(

            str(uuid4()),

            session_factory=env.factory,
        )


# ==================================================
# 4. DECISION HISTORY
# ==================================================

def test_empty_history(env):

    page = history(env)

    assert page.items == ()

    assert page.count == 0

    assert page.has_more is False


def test_history_order_and_pagination(env):

    records = [
        create(env)
        for _ in range(3)
    ]

    expected = sorted(

        records,

        key=lambda item: (
            item.created_at,
            item.id,
        ),

        reverse=True,
    )

    first = history(
        env,
        limit=2,
    )

    second = history(
        env,
        limit=2,
        offset=2,
    )

    assert first.items == tuple(expected[:2])

    assert first.count == 2

    assert first.has_more is True

    assert second.items == tuple(expected[2:])

    assert second.count == 1

    assert second.has_more is False

    assert second.offset == 2


def test_history_mode_filter(env):

    create(env, mode="observe")

    advise = create(env, mode="advise")

    result = history(env, mode="advise")

    assert result.items == (advise,)


def test_history_workload_filter(env):

    first = create(env)

    create(

        env,

        workload_id=env.second_id,
    )

    page = history(

        env,

        workload_id=env.workload_id,
    )

    assert page.items == (first,)


# ==================================================
# 5. EXISTING WORKLOAD PROTECTION
# ==================================================

def test_missing_workload_creation(env):

    with pytest.raises(DecisionWorkloadNotFound):

        create(

            env,

            workload_id=str(uuid4()),
        )

    assert record_count(env) == 0


def test_missing_workload_history(env):

    with pytest.raises(DecisionWorkloadNotFound):

        history(

            env,

            workload_id=str(uuid4()),
        )


# ==================================================
# 6. UUID AND PAGINATION VALIDATION
# ==================================================

@pytest.mark.parametrize(
    "identifier",
    [None, "", "not-a-uuid"],
)
def test_invalid_decision_id(env, identifier):

    with pytest.raises(DecisionPersistenceError):

        get_decision(

            identifier,

            session_factory=env.factory,
        )


@pytest.mark.parametrize(
    "arguments",
    [

        {"limit": 0},

        {"limit": 101},

        {"limit": True},

        {"offset": -1},

        {"offset": 100001},

        {"offset": 1.5},
    ],
)
def test_invalid_pagination(env, arguments):

    with pytest.raises(SchedulingConstraintError):

        history(env, **arguments)


# ==================================================
# 7. ENFORCEMENT SAFETY
# ==================================================

def test_enforce_rejected_before_database_access(env):

    def forbidden_session():

        pytest.fail(
            "Enforce must not access the database."
        )

    with pytest.raises(EnforcementDisabledError):

        create(

            env,

            mode="enforce",

            session_factory=forbidden_session,
        )

    assert record_count(env) == 0


# ==================================================
# 8. FAILED TRANSACTION PROTECTION
# ==================================================

def test_invalid_threshold_rollback(env):

    with pytest.raises(SchedulingConstraintError):

        create(

            env,

            minimum_improvement_percent="-1",
        )

    assert record_count(env) == 0


def test_invalid_profiles_rollback(env):

    with pytest.raises(SchedulingConstraintError):

        create(

            env,

            allowed_execution_profiles={"sim-gpu"},
        )

    assert record_count(env) == 0


def test_commit_failure_rolls_back(env):

    class FailingSession(Session):

        pass

    @event.listens_for(
        FailingSession,
        "before_commit",
    )
    def fail_commit(session):

        raise RuntimeError(
            "Simulated commit failure"
        )

    failing_factory = sessionmaker(

        bind=env.engine,

        class_=FailingSession,
    )

    with pytest.raises(
        RuntimeError,
        match="Simulated commit failure",
    ):

        create(

            env,

            session_factory=failing_factory,
        )

    assert record_count(env) == 0


# ==================================================
# 9. SNAPSHOT COPY ISOLATION
# ==================================================

def test_returned_snapshot_cannot_change_database(env):

    record = create(env)

    record.evaluation_snapshot["counts"][
        "eligible_candidates"
    ] = 999

    retrieved = get_decision(

        record.id,

        session_factory=env.factory,
    )

    assert retrieved.evaluation_snapshot[
        "counts"
    ]["eligible_candidates"] == 2


# ==================================================
# 10. TIMESTAMP PRECISION
# ==================================================

def test_timestamp_precision(env):

    record = create(env)

    assert record.evaluated_at.tzinfo is None

    assert record.evaluated_at.microsecond == 0

    assert record.created_at.tzinfo is None

    assert record.created_at.microsecond == 0

    assert record.evaluation_snapshot[
        "evaluated_at"
    ] == "2026-11-25T09:30:00.123456Z"


# ==================================================
# 11. INPUT SIZE PROTECTION
# ==================================================

def test_candidate_limit(env):

    with pytest.raises(
        DecisionPersistenceError,
        match="Execution candidates cannot exceed",
    ):

        create(

            env,

            options=iter(
                [env.options[0]]
                * (service.MAX_CANDIDATES + 1)
            ),
        )

    assert record_count(env) == 0


def test_forecast_limit(env):

    with pytest.raises(
        DecisionPersistenceError,
        match="Carbon forecasts cannot exceed",
    ):

        create(

            env,

            forecasts=iter(
                [env.forecasts[0]]
                * (service.MAX_FORECASTS + 1)
            ),
        )

    assert record_count(env) == 0


def test_snapshot_size_limit(env, monkeypatch):

    monkeypatch.setattr(

        service,

        "MAX_SNAPSHOT_BYTES",

        1,
    )

    with pytest.raises(
        DecisionPersistenceError,
        match="snapshot exceeds size limit",
    ):

        create(env)

    assert record_count(env) == 0


# ==================================================
# 12. INVALID HISTORY MODE
# ==================================================

def test_invalid_history_mode(env):

    with pytest.raises(SchedulingConstraintError):

        history(env, mode="invalid")


# ==================================================
# 13. WORKLOAD MUTATION PROTECTION
# ==================================================

def test_original_workload_unchanged(env):

    def read_workload():

        with env.factory() as db:

            workload = db.get(

                Workload,

                env.workload_id,
            )

            return {

                column.name: getattr(
                    workload,
                    column.name,
                )

                for column in Workload.__table__.columns
            }

    before = read_workload()

    create(env, mode="advise")

    after = read_workload()

    assert before == after
