import importlib.util
import sqlite3

from pathlib import Path
from unittest.mock import Mock, call
from uuid import uuid4

import pytest

from sqlalchemy import CheckConstraint
from sqlalchemy.dialects import sqlite
from sqlalchemy.schema import CreateTable

from backend.app.models.workload import Workload
from backend.app.models.workload_run import WorkloadRun

from backend.app.services.benchmark_resource_profiles import (
    BASELINE_ENERGY_PROFILE,
    CPU250_ENERGY_PROFILE,
    CPU1000_ENERGY_PROFILE,
)


VALID_PROFILES = (
    "smoke",
    BASELINE_ENERGY_PROFILE,
    CPU250_ENERGY_PROFILE,
    CPU1000_ENERGY_PROFILE,
)

OLD_CONSTRAINT = "ck_workload_runs_profile_valid"

NEW_CONSTRAINT = "ck_workload_runs_profile_v2_valid"


@pytest.fixture
def migration():

    path = (
        Path(__file__).resolve().parents[1]
        / "backend"
        / "migrations"
        / "versions"
        / "b6f2d91a4c83_expand_benchmark_execution_profiles.py"
    )

    spec = importlib.util.spec_from_file_location(
        "benchmark_profile_migration",
        path,
    )

    module = importlib.util.module_from_spec(spec)

    spec.loader.exec_module(module)

    return module


@pytest.fixture
def database():

    connection = sqlite3.connect(":memory:")

    try:

        connection.execute(
            "PRAGMA foreign_keys = ON"
        )

        connection.execute(
            "CREATE TABLE workloads ("
            "id VARCHAR(36) PRIMARY KEY"
            ")"
        )

        workload_id = str(uuid4())

        connection.execute(
            "INSERT INTO workloads (id) VALUES (?)",
            (workload_id,),
        )

        ddl = str(
            CreateTable(
                WorkloadRun.__table__
            ).compile(
                dialect=sqlite.dialect()
            )
        )

        connection.execute(ddl)

        yield connection, workload_id

    finally:

        connection.close()


def insert_execution(database, profile):

    connection, workload_id = database

    connection.execute(
        """
        INSERT INTO workload_runs (
            id,
            workload_id,
            attempt,
            execution_profile,
            namespace,
            job_name,
            status,
            submitted_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            str(uuid4()),
            workload_id,
            1,
            profile,
            "carbonflow-jobs",
            f"carbonflow-{workload_id}",
            "unknown",
            "2026-11-28 00:00:00",
        ),
    )


@pytest.mark.parametrize(
    "profile",
    VALID_PROFILES,
)
def test_valid_profile_persistence(database, profile):

    insert_execution(database, profile)

    connection, _ = database

    saved = connection.execute(
        "SELECT execution_profile FROM workload_runs"
    ).fetchone()

    assert saved == (profile,)


@pytest.mark.parametrize(
    "profile",
    (
        "",
        "unknown-profile",
        "energy-benchmark-cpu2000",
        None,
    ),
)
def test_invalid_profile_rejected(database, profile):

    with pytest.raises(sqlite3.IntegrityError):

        insert_execution(database, profile)


def test_profile_constraint_matches_migration(migration):

    constraints = {
        constraint.name: str(constraint.sqltext)
        for constraint in WorkloadRun.__table__.constraints
        if isinstance(constraint, CheckConstraint)
    }

    assert OLD_CONSTRAINT not in constraints

    assert NEW_CONSTRAINT in constraints

    assert constraints[NEW_CONSTRAINT] == (
        migration.NEW_EXPRESSION
    )

    assert (
        WorkloadRun.__table__.c.execution_profile
        .type.length
        == 32
    )

    assert all(
        len(profile) <= 32
        for profile in VALID_PROFILES
    )


def test_upgrade_operation_order(migration, monkeypatch):

    operations = Mock()

    monkeypatch.setattr(
        migration,
        "op",
        operations,
    )

    migration.upgrade()

    assert operations.mock_calls == [
        call.create_check_constraint(
            NEW_CONSTRAINT,
            "workload_runs",
            migration.NEW_EXPRESSION,
        ),
        call.drop_constraint(
            OLD_CONSTRAINT,
            "workload_runs",
            type_="check",
        ),
    ]


def test_downgrade_operation_order(migration, monkeypatch):

    operations = Mock()

    monkeypatch.setattr(
        migration,
        "op",
        operations,
    )

    migration.downgrade()

    assert operations.mock_calls == [
        call.create_check_constraint(
            OLD_CONSTRAINT,
            "workload_runs",
            migration.OLD_EXPRESSION,
        ),
        call.drop_constraint(
            NEW_CONSTRAINT,
            "workload_runs",
            type_="check",
        ),
    ]


def test_upgrade_stops_if_new_constraint_fails(
    migration,
    monkeypatch,
):

    operations = Mock()

    operations.create_check_constraint.side_effect = (
        RuntimeError("Constraint creation failed")
    )

    monkeypatch.setattr(
        migration,
        "op",
        operations,
    )

    with pytest.raises(RuntimeError):

        migration.upgrade()

    operations.drop_constraint.assert_not_called()


def test_downgrade_stops_if_old_constraint_fails(
    migration,
    monkeypatch,
):

    operations = Mock()

    operations.create_check_constraint.side_effect = (
        RuntimeError("Existing new-profile records")
    )

    monkeypatch.setattr(
        migration,
        "op",
        operations,
    )

    with pytest.raises(RuntimeError):

        migration.downgrade()

    operations.drop_constraint.assert_not_called()


def test_revision_identity(migration):

    assert migration.revision == "b6f2d91a4c83"

    assert migration.down_revision == "3529c2fa209b"

    assert migration.branch_labels is None

    assert migration.depends_on is None
