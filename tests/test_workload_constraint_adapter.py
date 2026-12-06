
"""
CarbonFlow-Edge workload constraint adapter tests.

Uses synthetic SQLAlchemy workload objects.
No production database or Kubernetes access.
"""

from dataclasses import FrozenInstanceError
from datetime import datetime, timedelta, timezone

import pytest

from backend.app.models.workload import Workload

from backend.app.services.scheduling_constraints import (
    SchedulingConstraintError,
)

from backend.app.services.workload_constraint_adapter import (
    ADAPTER_POLICY,
    adapt_workload_constraints,
)


WORKLOAD_ID = "12345678-1234-4234-8234-123456789abc"

PROFILE = "energy-benchmark"


# ==================================================
# 1. TEST FIXTURE
# ==================================================

@pytest.fixture
def make_workload():

    def create(**changes):

        values = {

            "id": WORKLOAD_ID,

            "name": "adapter-test-workload",

            "criticality": "flexible",

            "status": "submitted",

            "cpu_millicores": 250,

            "memory_mib": 256,

            "allow_delay": True,

            "deadline_at": datetime(
                2026, 11, 25, 12, 0,
            ),

            "created_at": datetime(
                2026, 11, 25, 9, 0,
            ),
        }

        values.update(changes)

        return Workload(**values)

    return create


def resolve(workload, profiles=None):

    if profiles is None:

        profiles = {PROFILE}

    return adapt_workload_constraints(

        workload,

        allowed_execution_profiles=profiles,
    )


# ==================================================
# 2. CRITICALITY AND DELAY MAPPING
# ==================================================

@pytest.mark.parametrize(
    "original,permission,effective,expected_delay",
    [

        ("critical", True, "critical", False),

        ("critical", False, "critical", False),

        ("standard", True, "critical", False),

        ("standard", False, "critical", False),

        ("flexible", True, "flexible", True),

        ("flexible", False, "flexible", False),
    ],
)
def test_criticality_and_delay_mapping(
    make_workload,
    original,
    permission,
    effective,
    expected_delay,
):

    workload = make_workload(

        criticality=original,

        allow_delay=permission,
    )

    result = resolve(workload)

    assert result.adapter_policy == ADAPTER_POLICY

    assert result.original_criticality == original

    assert result.original_allow_delay is permission

    assert result.effective_criticality == effective

    assert result.effective_allow_delay is expected_delay

    assert result.criticality_mapped == (
        original != effective
    )

    assert result.delay_permission_restricted == (
        permission and not expected_delay
    )

    assert result.constraints.workload_id == WORKLOAD_ID

    assert result.constraints.cpu_millicores == 250

    assert result.constraints.memory_mib == 256

    assert result.execution_authorized is False

    # Original database object must remain unchanged.

    assert workload.criticality == original

    assert workload.allow_delay is permission


# ==================================================
# 3. UTC DEADLINE NORMALIZATION
# ==================================================

def test_naive_database_deadline_is_utc(
    make_workload,
):

    original = datetime(
        2026, 11, 25, 12, 0,
    )

    workload = make_workload(
        deadline_at=original,
    )

    result = resolve(workload)

    assert result.constraints.deadline_at == (

        original.replace(
            tzinfo=timezone.utc
        )
    )

    assert workload.deadline_at.tzinfo is None


def test_aware_deadline_normalized(
    make_workload,
):

    ist = timezone(
        timedelta(hours=5, minutes=30)
    )

    workload = make_workload(

        deadline_at=datetime(
            2026, 11, 25, 17, 30,
            tzinfo=ist,
        ),
    )

    result = resolve(workload)

    assert result.constraints.deadline_at == datetime(
        2026, 11, 25, 12, 0,
        tzinfo=timezone.utc,
    )


def test_missing_deadline_preserved(
    make_workload,
):

    workload = make_workload(
        deadline_at=None,
    )

    result = resolve(workload)

    assert result.constraints.deadline_at is None


def test_invalid_deadline_rejected(
    make_workload,
):

    workload = make_workload(
        deadline_at="invalid-timestamp",
    )

    with pytest.raises(SchedulingConstraintError):

        resolve(workload)


# ==================================================
# 4. WORKLOAD IDENTITY VALIDATION
# ==================================================

@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "not-a-uuid",
        WORKLOAD_ID.upper(),
        WORKLOAD_ID.replace("-", ""),
    ],
)
def test_invalid_workload_id(
    make_workload,
    value,
):

    workload = make_workload(id=value)

    with pytest.raises(SchedulingConstraintError):

        resolve(workload)


# ==================================================
# 5. EXECUTION PROFILE VALIDATION
# ==================================================

@pytest.mark.parametrize(
    "profiles",
    [
        None,
        [],
        "smoke",
        ["sim-gpu"],
        [1],
        ["smoke", "sim-npu"],
    ],
)
def test_invalid_execution_profiles(
    make_workload,
    profiles,
):

    with pytest.raises(SchedulingConstraintError):

        adapt_workload_constraints(

            make_workload(),

            allowed_execution_profiles=profiles,
        )


@pytest.mark.parametrize(
    "profiles",
    [
        {"smoke"},
        {"smoke", "energy-benchmark"},
    ],
)
def test_supported_execution_profiles(
    make_workload,
    profiles,
):

    result = resolve(
        make_workload(),
        profiles,
    )

    assert result.constraints.allowed_execution_profiles == (
        frozenset(profiles)
    )


# ==================================================
# 6. WORKLOAD STATUS PRESERVATION
# ==================================================

@pytest.mark.parametrize(
    "status",
    [
        "submitted",
        "queued",
        "running",
        "succeeded",
        "failed",
        "cancelled",
    ],
)
def test_workload_status_preserved(
    make_workload,
    status,
):

    workload = make_workload(
        status=status,
    )

    result = resolve(workload)

    assert result.original_status == status

    assert result.execution_authorized is False


@pytest.mark.parametrize(
    "status",
    [None, "unknown"],
)
def test_invalid_workload_status(
    make_workload,
    status,
):

    with pytest.raises(SchedulingConstraintError):

        resolve(
            make_workload(status=status)
        )


# ==================================================
# 7. RESOURCE VALIDATION
# ==================================================

@pytest.mark.parametrize(
    "changes",
    [

        {"cpu_millicores": 0},

        {"cpu_millicores": True},

        {"memory_mib": -1},

        {"memory_mib": 1.5},
    ],
)
def test_invalid_resource_requests(
    make_workload,
    changes,
):

    with pytest.raises(SchedulingConstraintError):

        resolve(
            make_workload(**changes)
        )


# ==================================================
# 8. INVALID DELAY PERMISSION
# ==================================================

@pytest.mark.parametrize(
    "permission",
    [None, 1, "true"],
)
def test_invalid_delay_permission(
    make_workload,
    permission,
):

    with pytest.raises(SchedulingConstraintError):

        resolve(

            make_workload(
                allow_delay=permission,
            )
        )


# ==================================================
# 9. INVALID WORKLOAD OBJECT
# ==================================================

def test_invalid_workload_object():

    with pytest.raises(SchedulingConstraintError):

        resolve(None)


# ==================================================
# 10. SNAPSHOT IMMUTABILITY
# ==================================================

def test_snapshot_is_immutable(
    make_workload,
):

    workload = make_workload()

    snapshot = resolve(workload)

    with pytest.raises(FrozenInstanceError):

        snapshot.original_criticality = "critical"

    with pytest.raises(FrozenInstanceError):

        snapshot.constraints.allow_delay = False

    workload.cpu_millicores = 1000

    assert snapshot.constraints.cpu_millicores == 250


# ==================================================
# 11. INVALID CRITICALITY
# ==================================================

@pytest.mark.parametrize(
    "criticality",
    [None, "", "unknown"],
)
def test_invalid_criticality(
    make_workload,
    criticality,
):

    with pytest.raises(SchedulingConstraintError):

        resolve(

            make_workload(
                criticality=criticality,
            )
        )
