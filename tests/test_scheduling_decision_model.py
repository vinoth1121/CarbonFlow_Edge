
"""
CarbonFlow-Edge scheduling decision model tests.

Uses isolated SQLite databases.

No production MySQL database, Kubernetes
resources or external services are accessed.
"""

from datetime import datetime
from uuid import UUID, uuid4

import pytest

from sqlalchemy import create_engine, event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.models.base import Base
from backend.app.models.workload import Workload

from backend.app.models.scheduling_decision import (
    AUDIT_EVIDENCE_ORIGIN,
    AUDIT_SCHEMA_VERSION,
    SchedulingDecision,
)


# ==================================================
# 1. ISOLATED DATABASE ENVIRONMENT
# ==================================================

@pytest.fixture
def db():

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

    try:

        with Session(engine) as session:

            yield session

    finally:

        engine.dispose()


@pytest.fixture
def workload(db):

    record = Workload(
        name="decision-model-test-workload",
        criticality="flexible",
        status="submitted",
        cpu_millicores=250,
        memory_mib=256,
        allow_delay=True,
    )

    db.add(record)

    db.flush()

    return record


@pytest.fixture
def make_decision(workload):

    def create(**changes):

        values = {

            "workload_id": workload.id,

            "mode": "observe",

            "decision_policy": (
                "observe_advise_guard_v1"
            ),

            "scheduling_policy": (
                "joint_carbon_minimization_v1"
            ),

            "decision_status": "observed",

            "decision_reason": (
                "lower_predicted_carbon_execution_candidate"
            ),

            "eligible_count": 2,

            "rejected_count": 1,

            "scored_count": 2,

            "evaluation_snapshot": {

                "schema_version": 1,

                "evidence_origin": (
                    "caller_supplied_unverified"
                ),

                "shadow_predicted_reduction_percent": "75",

                "recommendation": None,

                "execution_authorized": False,
            },

            "evaluated_at": datetime(
                2026, 11, 25, 9, 30,
            ),
        }

        values.update(changes)

        return SchedulingDecision(**values)

    return create


# ==================================================
# 2. AUDIT RECORD PERSISTENCE
# ==================================================

def test_audit_record_roundtrip(
    db, workload, make_decision
):

    record = make_decision(
        carbon_optimized=True,
    )

    expected_snapshot = (
        record.evaluation_snapshot
    )

    db.add(record)

    db.flush()

    decision_id = record.id

    workload_id = workload.id

    db.commit()

    db.expunge_all()

    stored = db.get(
        SchedulingDecision,
        decision_id,
    )

    assert stored is not None

    assert stored.workload_id == workload_id

    assert stored.mode == "observe"

    assert stored.carbon_optimized is True

    assert stored.execution_authorized is False

    assert stored.eligible_count == 2

    assert stored.rejected_count == 1

    assert stored.scored_count == 2

    assert (
        stored.evaluation_snapshot
        == expected_snapshot
    )

    assert stored.evaluation_snapshot[
        "shadow_predicted_reduction_percent"
    ] == "75"

    assert stored.evaluation_snapshot[
        "recommendation"
    ] is None


# ==================================================
# 3. DEFAULT VALUES
# ==================================================

def test_default_values(
    db, make_decision
):

    record = make_decision()

    db.add(record)

    db.flush()

    assert str(UUID(record.id)) == record.id

    assert record.schema_version == (
        AUDIT_SCHEMA_VERSION
    )

    assert record.evidence_origin == (
        AUDIT_EVIDENCE_ORIGIN
    )

    assert record.execution_authorized is False

    assert record.carbon_optimized is False

    assert isinstance(
        record.created_at,
        datetime,
    )

    assert record.created_at.tzinfo is None

    assert record.evaluated_at.tzinfo is None


# ==================================================
# 4. HISTORY INDEXES
# ==================================================

def test_history_indexes():

    indexes = {

        index.name: tuple(
            column.name
            for column in index.columns
        )

        for index in (
            SchedulingDecision.__table__.indexes
        )
    }

    assert indexes[
        "ix_decisions_workload_created_id"
    ] == (
        "workload_id",
        "created_at",
        "id",
    )

    assert indexes[
        "ix_decisions_created_id"
    ] == (
        "created_at",
        "id",
    )


# ==================================================
# 5. FOREIGN KEY PROTECTION
# ==================================================

def test_missing_workload_rejected(
    db, make_decision
):

    record = make_decision(
        workload_id=str(uuid4()),
    )

    db.add(record)

    with pytest.raises(IntegrityError):

        db.flush()


def test_workload_deletion_restricted(
    db, workload, make_decision
):

    record = make_decision()

    db.add(record)

    db.flush()

    db.delete(workload)

    with pytest.raises(IntegrityError):

        db.flush()


# ==================================================
# 6. DATABASE SAFETY CONSTRAINTS
# ==================================================

@pytest.mark.parametrize(
    "changes",
    [

        {"mode": "enforce"},

        {"evidence_origin": "verified_provider"},

        {"execution_authorized": True},

        {"eligible_count": -1},

        {"rejected_count": -1},

        {"scored_count": -1},

        {"scored_count": 3},

        {"schema_version": 0},

        {
            "mode": "observe",
            "decision_status": "carbon_recommendation",
            "carbon_optimized": True,
        },

        {
            "mode": "advise",
            "decision_status": "observed",
        },

        {
            "mode": "advise",
            "decision_status": "reference_recommendation",
            "carbon_optimized": True,
        },

        {
            "mode": "advise",
            "decision_status": "carbon_recommendation",
            "carbon_optimized": False,
        },
    ],
)
def test_invalid_audit_record_rejected(
    db, make_decision, changes
):

    record = make_decision(**changes)

    db.add(record)

    with pytest.raises(IntegrityError):

        db.flush()


# ==================================================
# 7. VALID OPERATING MODE COMBINATIONS
# ==================================================

@pytest.mark.parametrize(
    "mode,status,optimized",
    [

        ("observe", "observed", False),

        ("observe", "observed", True),

        (
            "advise",
            "carbon_recommendation",
            True,
        ),

        (
            "advise",
            "reference_recommendation",
            False,
        ),

        ("observe", "unavailable", False),

        ("advise", "unavailable", False),
    ],
)
def test_valid_mode_status_combinations(
    db,
    make_decision,
    mode,
    status,
    optimized,
):

    record = make_decision(

        mode=mode,

        decision_status=status,

        carbon_optimized=optimized,
    )

    db.add(record)

    db.flush()

    assert record.id is not None

    assert record.mode == mode

    assert record.decision_status == status

    assert record.carbon_optimized == optimized

    assert record.execution_authorized is False


# ==================================================
# 8. REQUIRED AUDIT SNAPSHOT
# ==================================================

def test_null_snapshot_rejected(
    db, make_decision
):

    record = make_decision(
        evaluation_snapshot=None,
    )

    db.add(record)

    with pytest.raises(IntegrityError):

        db.flush()
