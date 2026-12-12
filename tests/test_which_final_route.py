from backend.app.local_rbac import permission_allowed

from backend.app.api.routes.edge_intelligence import (
    router,
    measured_which_advisory,
)

PATH = "/api/v1/research/edge/which-measured"


def test_route_registered():

    assert any(
        route.path.endswith("/which-measured")
        and "GET" in (route.methods or set())
        for route in router.routes
    )


def test_admin_read_allowed():

    assert permission_allowed(
        "administrator", "GET", PATH
    )


def test_viewer_read_denied():

    assert not permission_allowed(
        "viewer", "GET", PATH
    )


def test_operator_read_denied():

    assert not permission_allowed(
        "operator", "GET", PATH
    )


def test_post_denied():

    assert not permission_allowed(
        "administrator", "POST", PATH
    )


def test_cpu_advisory():

    result = measured_which_advisory(
        deadline_seconds=30,
        gpu_available=False,
    )

    assert result["recommended_profile"] == "research-fp32-cpu"
    assert result["execution_authorized"] is False
    assert result["automatic_execution"] is False


def test_gpu_advisory():

    result = measured_which_advisory(
        deadline_seconds=30,
        gpu_available=True,
    )

    assert result["recommended_profile"] == "research-fp32-cuda"
    assert result["energy_optimized"] is False
    assert result["carbon_optimized"] is False
    assert result["execution_authorized"] is False
    assert result["live_capacity_verified"] is False
