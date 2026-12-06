
"""
CarbonFlow-Edge WHERE scheduler tests.

All nodes and runtime estimates are synthetic fixtures.

No external API, production database or real
Kubernetes workloads are accessed.
"""

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from backend.app.services.scheduling_constraints import (
    ExecutionCandidate,
    SchedulingConstraintError,
    SchedulingNode,
    WorkloadConstraints,
)

from backend.app.services.where_scheduler import (
    WHERE_POLICY,
    select_where,
)


PROFILE = "energy-benchmark"


# ==================================================
# 1. TEST FIXTURES
# ==================================================

@pytest.fixture
def as_of():

    return datetime(
        2026, 11, 25, 3, 0,
        tzinfo=timezone.utc,
    )


@pytest.fixture
def workload(as_of):

    return WorkloadConstraints(
        workload_id="where-test-workload",
        criticality="flexible",
        cpu_millicores=250,
        memory_mib=64,
        allow_delay=True,
        allowed_execution_profiles={PROFILE},
        deadline_at=as_of + timedelta(minutes=10),
    )


@pytest.fixture
def make_candidate(as_of):

    def create(
        name,
        *,
        cpu=1000,
        memory=1024,
        runtime=120,
        ready=True,
        profiles=None,
    ):

        node = SchedulingNode(
            node_name=name,
            region="IN-SO",
            ready=ready,
            available_cpu_millicores=cpu,
            available_memory_mib=memory,
            supported_execution_profiles=(
                {PROFILE}
                if profiles is None
                else profiles
            ),
        )

        return ExecutionCandidate(
            candidate_id=f"candidate-{name}",
            node=node,
            execution_profile=PROFILE,
            planned_start_at=as_of,
            estimated_runtime_seconds=runtime,
        )

    return create


def resolve(workload, candidates, as_of):

    return select_where(
        workload,
        candidates,
        as_of,
        execution_profile=PROFILE,
    )


# ==================================================
# 2. FASTEST ELIGIBLE NODE
# ==================================================

def test_fastest_eligible_node(
    workload, make_candidate, as_of
):

    slow = make_candidate(
        "node-a",
        cpu=4000,
        runtime=150,
    )

    fast = make_candidate(
        "node-b",
        cpu=1000,
        runtime=90,
    )

    result = resolve(
        workload,
        [slow, fast],
        as_of,
    )

    assert result.available is True

    assert result.recommended_node.node_name == "node-b"

    assert result.recommended_node.estimated_runtime_seconds == 90

    assert result.recommended_node.remaining_cpu_millicores == 750

    assert result.recommended_node.remaining_memory_mib == 960

    assert result.eligible_count == 2

    assert result.rejected_count == 0

    assert result.total_candidates == 2

    assert result.policy == WHERE_POLICY

    assert result.carbon_optimized is False

    assert result.execution_authorized is False


# ==================================================
# 3. CPU HEADROOM TIE-BREAKER
# ==================================================

def test_cpu_headroom_tie_breaker(
    workload, make_candidate, as_of
):

    first = make_candidate(
        "node-a",
        cpu=1000,
    )

    second = make_candidate(
        "node-b",
        cpu=2000,
    )

    result = resolve(
        workload,
        [first, second],
        as_of,
    )

    assert result.recommended_node.node_name == "node-b"


# ==================================================
# 4. MEMORY HEADROOM TIE-BREAKER
# ==================================================

def test_memory_headroom_tie_breaker(
    workload, make_candidate, as_of
):

    first = make_candidate(
        "node-a",
        memory=512,
    )

    second = make_candidate(
        "node-b",
        memory=2048,
    )

    result = resolve(
        workload,
        [first, second],
        as_of,
    )

    assert result.recommended_node.node_name == "node-b"


# ==================================================
# 5. DETERMINISTIC NODE NAME TIE-BREAKER
# ==================================================

def test_node_name_tie_breaker(
    workload, make_candidate, as_of
):

    result = resolve(
        workload,
        [
            make_candidate("node-z"),
            make_candidate("node-a"),
        ],
        as_of,
    )

    assert result.recommended_node.node_name == "node-a"


# ==================================================
# 6. INPUT ORDER INDEPENDENCE
# ==================================================

def test_input_order_independent(
    workload, make_candidate, as_of
):

    candidates = [
        make_candidate("node-c", runtime=180),
        make_candidate("node-a", runtime=60),
        make_candidate("node-b", runtime=120),
        make_candidate("node-d", ready=False),
    ]

    first = resolve(
        workload,
        candidates,
        as_of,
    )

    second = resolve(
        workload,
        list(reversed(candidates)),
        as_of,
    )

    assert first == second

    assert [
        item.node_name
        for item in first.ranked_candidates
    ] == [
        "node-a",
        "node-b",
        "node-c",
    ]


# ==================================================
# 7. INELIGIBLE FAST NODE PROTECTION
# ==================================================

@pytest.mark.parametrize(
    "settings,reason",
    [
        (
            {"cpu": 249},
            "insufficient_cpu",
        ),
        (
            {"memory": 63},
            "insufficient_memory",
        ),
        (
            {"ready": False},
            "node_not_ready",
        ),
    ],
)
def test_ineligible_fast_node_rejected(
    workload,
    make_candidate,
    as_of,
    settings,
    reason,
):

    invalid = make_candidate(
        "fast-invalid-node",
        runtime=30,
        **settings,
    )

    valid = make_candidate(
        "valid-node",
        runtime=120,
    )

    result = resolve(
        workload,
        [invalid, valid],
        as_of,
    )

    assert result.recommended_node.node_name == "valid-node"

    assert result.eligible_count == 1

    assert result.rejected_count == 1

    assert result.rejected_candidates[0].rejection_reasons == (
        reason,
    )


# ==================================================
# 8. EXECUTION PROFILE COMPATIBILITY
# ==================================================

def test_unsupported_profile_rejected(
    workload, make_candidate, as_of
):

    invalid = make_candidate(
        "unsupported-node",
        profiles={"smoke"},
        runtime=30,
    )

    valid = make_candidate("supported-node")

    result = resolve(
        workload,
        [invalid, valid],
        as_of,
    )

    assert result.recommended_node.node_name == "supported-node"

    assert result.rejected_candidates[0].rejection_reasons == (
        "execution_profile_not_supported",
    )


# ==================================================
# 9. DEADLINE PROTECTION
# ==================================================

def test_deadline_violation_rejected(
    workload, make_candidate, as_of
):

    slow = make_candidate(
        "slow-node",
        runtime=601,
    )

    valid = make_candidate(
        "valid-node",
        runtime=600,
    )

    result = resolve(
        workload,
        [slow, valid],
        as_of,
    )

    assert result.recommended_node.node_name == "valid-node"

    assert result.rejected_candidates[0].rejection_reasons == (
        "estimated_completion_exceeds_deadline",
    )


# ==================================================
# 10. NO ELIGIBLE NODES
# ==================================================

def test_all_nodes_rejected(
    workload, make_candidate, as_of
):

    result = resolve(
        workload,
        [
            make_candidate("node-a", ready=False),
            make_candidate("node-b", cpu=0),
        ],
        as_of,
    )

    assert result.available is False

    assert result.recommended_node is None

    assert result.eligible_count == 0

    assert result.rejected_count == 2

    assert result.decision_reason == "no_eligible_nodes"

    assert result.execution_authorized is False


# ==================================================
# 11. EMPTY CANDIDATE COLLECTION
# ==================================================

def test_empty_candidates(workload, as_of):

    result = resolve(
        workload,
        [],
        as_of,
    )

    assert result.available is False

    assert result.recommended_node is None

    assert result.total_candidates == 0

    assert result.decision_reason == (
        "no_execution_candidates"
    )


# ==================================================
# 12. DUPLICATE CANDIDATE ID
# ==================================================

def test_duplicate_candidate_id(
    workload, make_candidate, as_of
):

    first = make_candidate("node-a")

    second = replace(
        make_candidate("node-b"),
        candidate_id=first.candidate_id,
    )

    with pytest.raises(
        SchedulingConstraintError,
        match="Duplicate execution candidate ID",
    ):

        resolve(
            workload,
            [first, second],
            as_of,
        )


# ==================================================
# 13. DUPLICATE NODE NAME
# ==================================================

def test_duplicate_node_name(
    workload, make_candidate, as_of
):

    first = make_candidate("node-a")

    second = replace(
        first,
        candidate_id="different-candidate-id",
    )

    with pytest.raises(
        SchedulingConstraintError,
        match="Duplicate candidate node name",
    ):

        resolve(
            workload,
            [first, second],
            as_of,
        )


# ==================================================
# 14. MIXED PROFILE PROTECTION
# ==================================================

def test_mixed_execution_profiles(
    workload, make_candidate, as_of
):

    invalid = replace(
        make_candidate("node-b"),
        execution_profile="smoke",
    )

    with pytest.raises(
        SchedulingConstraintError,
        match="same execution profile",
    ):

        resolve(
            workload,
            [
                make_candidate("node-a"),
                invalid,
            ],
            as_of,
        )


# ==================================================
# 15. WHERE / WHEN SEPARATION
# ==================================================

@pytest.mark.parametrize(
    "offset_seconds",
    [-1, 3600],
)
def test_non_immediate_candidate_rejected(
    workload,
    make_candidate,
    as_of,
    offset_seconds,
):

    candidate = replace(
        make_candidate("node-a"),
        planned_start_at=(
            as_of + timedelta(
                seconds=offset_seconds
            )
        ),
    )

    with pytest.raises(
        SchedulingConstraintError,
        match="immediate execution time",
    ):

        resolve(
            workload,
            [candidate],
            as_of,
        )


# ==================================================
# 16. INVALID CANDIDATE COLLECTION
# ==================================================

@pytest.mark.parametrize(
    "candidates",
    [
        None,
        [None],
        [{"node": "node-a"}],
    ],
)
def test_invalid_candidates(
    workload, as_of, candidates
):

    with pytest.raises(SchedulingConstraintError):

        resolve(
            workload,
            candidates,
            as_of,
        )


# ==================================================
# 17. INVALID WORKLOAD
# ==================================================

def test_invalid_workload(as_of):

    with pytest.raises(SchedulingConstraintError):

        resolve(
            None,
            [],
            as_of,
        )


# ==================================================
# 18. GENERATOR INPUT SUPPORT
# ==================================================

def test_generator_candidates(
    workload, make_candidate, as_of
):

    candidates = (
        make_candidate(name)
        for name in ["node-b", "node-a"]
    )

    result = resolve(
        workload,
        candidates,
        as_of,
    )

    assert result.total_candidates == 2

    assert result.recommended_node.node_name == "node-a"
