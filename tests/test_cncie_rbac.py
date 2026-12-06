import pytest

from backend.app.local_rbac import (
    READ_PATHS,
    permission_allowed,
)

ROUTES = (
    "/api/v1/research/cncie/status",
    "/api/v1/research/cncie/dashboard",
)

REFERENCE = "/api/v1/research/energy-advisory"

ROLES = (
    "admin",
    "operator",
    "viewer",
    "researcher",
    "owner",
    "unknown",
)


@pytest.mark.parametrize("path", ROUTES)
def test_cncie_read_path_registered(path):
    assert path in READ_PATHS


@pytest.mark.parametrize("path", ROUTES)
def test_cncie_read_permissions(path):

    allowed = []

    for role in ROLES:

        expected = permission_allowed(
            role, "GET", REFERENCE
        )

        actual = permission_allowed(
            role, "GET", path
        )

        assert actual == expected

        if actual:
            allowed.append(role)

    assert allowed, "No recognized read-capable role"


@pytest.mark.parametrize("path", ROUTES)
def test_cncie_write_methods_denied(path):

    for role in ROLES:

        for method in (
            "POST", "PUT", "PATCH", "DELETE"
        ):

            assert not permission_allowed(
                role, method, path
            )


@pytest.mark.parametrize("path", ROUTES)
def test_unknown_role_denied(path):

    assert not permission_allowed(
        "unregistered_role",
        "GET",
        path
    )
