from unittest.mock import Mock
from uuid import uuid4

import pytest

from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker

from backend.app.models.workload import Workload
from backend.app.models.workload_run import WorkloadRun

from backend.app.services import submission_intent
from backend.app.services import submission_recovery

from backend.app.services.submission_intent import (
    WORKLOAD_PROFILES,
    SubmissionIntentConflict,
    reserve_smoke_intent,
    finalize_smoke_intent,
)

from backend.app.services.kubernetes_jobs import (
    NAMESPACE,
    build_job_name,
    build_profile_job,
)

from backend.app.services.benchmark_resource_profiles import (
    CPU250_ENERGY_PROFILE,
    BASELINE_ENERGY_PROFILE,
    CPU1000_ENERGY_PROFILE,
)


ALL_PROFILES = (
    "smoke",
    CPU250_ENERGY_PROFILE,
    BASELINE_ENERGY_PROFILE,
    CPU1000_ENERGY_PROFILE,
)


NEW_PROFILES = (
    CPU250_ENERGY_PROFILE,
    CPU1000_ENERGY_PROFILE,
)


@pytest.fixture
def sessions():

    engine = create_engine("sqlite:///:memory:")

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, record):

        connection.execute(
            "PRAGMA foreign_keys = ON"
        )

    Workload.__table__.create(engine)

    WorkloadRun.__table__.create(engine)

    factory = sessionmaker(bind=engine)

    try:

        yield factory

    finally:

        engine.dispose()


def create_workload(db, profile, **changes):

    expected = WORKLOAD_PROFILES[profile]

    values = {
        "id": str(uuid4()),
        "name": expected["name"],
        "cpu_millicores": expected["cpu"],
        "memory_mib": expected["memory"],
        "criticality": expected["criticality"],
        "allow_delay": False,
        "status": "submitted",
        "deadline_at": None,
    }

    values.update(changes)

    workload = Workload(**values)

    db.add(workload)

    db.commit()

    return workload.id


def job_result(workload_id):

    return {
        "job_name": build_job_name(workload_id),
        "namespace": NAMESPACE,
        "kubernetes_uid": str(uuid4()),
        "submitted": True,
        "dry_run": False,
        "recovered_existing": False,
    }


def read_run(db, workload_id):

    return db.scalars(
        select(WorkloadRun).where(
            WorkloadRun.workload_id == workload_id
        )
    ).one()


@pytest.mark.parametrize(
    "profile",
    ALL_PROFILES,
)
def test_durable_profile_round_trip(
    sessions,
    profile,
):

    with sessions() as db:

        workload_id = create_workload(
            db,
            profile,
        )

        result = reserve_smoke_intent(
            db,
            workload_id,
            profile=profile,
        )

        assert result["reused_intent"] is False

        run = read_run(db, workload_id)

        assert run.execution_profile == profile

        assert run.status == "unknown"

        assert run.attempt == 1

        assert run.kubernetes_uid is None

        assert run.job_name == build_profile_job(
            workload_id,
            profile=profile,
        )["metadata"]["name"]

        original_run_id = run.id

    # Simulate a new application database session.

    with sessions() as db:

        repeated = reserve_smoke_intent(
            db,
            workload_id,
            profile=profile,
        )

        assert repeated["reused_intent"] is True

        assert read_run(
            db,
            workload_id,
        ).id == original_run_id

        result = job_result(workload_id)

        finalized = finalize_smoke_intent(
            db,
            workload_id,
            result,
            profile=profile,
        )

        assert finalized["status"] == "queued"

        assert finalized["already_finalized"] is False

    with sessions() as db:

        run = read_run(db, workload_id)

        assert run.id == original_run_id

        assert run.execution_profile == profile

        assert run.kubernetes_uid == (
            result["kubernetes_uid"]
        )

        assert run.status == "queued"

        workload = db.get(
            Workload,
            workload_id,
        )

        assert workload.status == "queued"

        repeated = finalize_smoke_intent(
            db,
            workload_id,
            result,
            profile=profile,
        )

        assert repeated["already_finalized"] is True


@pytest.mark.parametrize(
    "profile",
    NEW_PROFILES,
)
def test_baseline_registration_cannot_select_new_profile(
    sessions,
    profile,
):

    with sessions() as db:

        workload_id = create_workload(
            db,
            BASELINE_ENERGY_PROFILE,
        )

        with pytest.raises(SubmissionIntentConflict):

            reserve_smoke_intent(
                db,
                workload_id,
                profile=profile,
            )

        assert db.scalars(
            select(WorkloadRun)
        ).all() == []


@pytest.mark.parametrize(
    "profile",
    NEW_PROFILES,
)
def test_mismatched_finalization_rejected(
    sessions,
    profile,
):

    with sessions() as db:

        workload_id = create_workload(
            db,
            profile,
        )

        reserve_smoke_intent(
            db,
            workload_id,
            profile=profile,
        )

        with pytest.raises(SubmissionIntentConflict):

            finalize_smoke_intent(
                db,
                workload_id,
                job_result(workload_id),
                profile=BASELINE_ENERGY_PROFILE,
            )

        run = read_run(db, workload_id)

        assert run.execution_profile == profile

        assert run.status == "unknown"

        assert run.kubernetes_uid is None


@pytest.mark.parametrize(
    "profile",
    NEW_PROFILES,
)
def test_conflicting_existing_reservation_rejected(
    sessions,
    profile,
):

    with sessions() as db:

        workload_id = create_workload(
            db,
            profile,
        )

        reserve_smoke_intent(
            db,
            workload_id,
            profile=profile,
        )

        # Simulate inconsistent stored profile data
        # inside the isolated test database only.

        run = read_run(db, workload_id)

        run.execution_profile = BASELINE_ENERGY_PROFILE

        db.commit()

        with pytest.raises(SubmissionIntentConflict):

            reserve_smoke_intent(
                db,
                workload_id,
                profile=profile,
            )

        assert read_run(
            db,
            workload_id,
        ).execution_profile == BASELINE_ENERGY_PROFILE


@pytest.mark.parametrize(
    "profile",
    NEW_PROFILES,
)
def test_controller_recovers_persisted_profile(
    sessions,
    monkeypatch,
    profile,
):

    with sessions() as db:

        workload_id = create_workload(
            db,
            profile,
        )

        reserve_smoke_intent(
            db,
            workload_id,
            profile=profile,
        )

        run_id = read_run(
            db,
            workload_id,
        ).id

    observed = job_result(workload_id)

    observed["recovered_existing"] = True

    reader = Mock(return_value=observed)

    monkeypatch.setattr(
        submission_recovery,
        "SessionLocal",
        sessions,
    )

    monkeypatch.setattr(
        submission_recovery,
        "read_existing_smoke_job",
        reader,
    )

    recovered = (
        submission_recovery.recover_reserved_workload(
            workload_id
        )
    )

    reader.assert_called_once_with(
        workload_id,
        attempt=1,
        profile=profile,
    )

    assert recovered["recovered"] is True

    assert recovered["status"] == "queued"

    with sessions() as db:

        run = read_run(db, workload_id)

        assert run.id == run_id

        assert run.execution_profile == profile

        assert run.kubernetes_uid == (
            observed["kubernetes_uid"]
        )


@pytest.mark.parametrize(
    "profile",
    [
        None,
        True,
        [],
        {},
        "",
        "energy-benchmark-cpu2000",
    ],
)
def test_unsupported_profile_rejected_before_job_build(
    sessions,
    monkeypatch,
    profile,
):

    builder = Mock()

    monkeypatch.setattr(
        submission_intent,
        "build_profile_job",
        builder,
    )

    with sessions() as db:

        workload_id = create_workload(
            db,
            BASELINE_ENERGY_PROFILE,
        )

        with pytest.raises(SubmissionIntentConflict):

            reserve_smoke_intent(
                db,
                workload_id,
                profile=profile,
            )

        builder.assert_not_called()

        assert db.scalars(
            select(WorkloadRun)
        ).all() == []


@pytest.mark.parametrize(
    "profile",
    NEW_PROFILES,
)
def test_registration_resource_mismatch_rejected(
    sessions,
    profile,
):

    with sessions() as db:

        workload_id = create_workload(
            db,
            profile,
            cpu_millicores=1000,
        )

        with pytest.raises(SubmissionIntentConflict):

            reserve_smoke_intent(
                db,
                workload_id,
                profile=profile,
            )

        assert db.scalars(
            select(WorkloadRun)
        ).all() == []


def test_registration_names_are_distinct():

    assert set(WORKLOAD_PROFILES) == set(ALL_PROFILES)

    names = {
        definition["name"]
        for definition in WORKLOAD_PROFILES.values()
    }

    assert len(names) == 4

    assert WORKLOAD_PROFILES[
        BASELINE_ENERGY_PROFILE
    ]["name"] == "CarbonFlow Energy Benchmark"
