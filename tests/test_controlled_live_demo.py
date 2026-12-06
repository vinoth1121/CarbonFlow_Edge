"""Restricted live adapter regression tests."""

from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from backend.app.controlled_execution import (
    NAMESPACE,
    job_manifest,
    job_name,
)

from tools.controlled_live_demo import (
    OneShotLedger,
    RestrictedAdapter,
    JOBS_PATH,
)


IDENTIFIER = "a" * 32

UID = "verified-test-job-uid"


def response(status_code, data):

    result = MagicMock()
    result.status_code = status_code
    result.json.return_value = data

    return result


def job_response():

    return {
        "metadata": {
            "name": job_name(IDENTIFIER),
            "namespace": NAMESPACE,
            "uid": UID,
            "labels": {
                "carbonflow-request-id": IDENTIFIER,
            },
        },
        "status": {},
    }


@pytest.fixture
def setup():

    session = MagicMock()

    adapter = RestrictedAdapter(
        session,
        "https://127.0.0.1:6443",
        expires=1000,
        clock=lambda: 100,
    )

    return session, adapter


def test_fixed_manifest_live_submission(setup):

    session, adapter = setup

    session.request.return_value = response(
        201, job_response()
    )

    assert adapter.submit(IDENTIFIER) == (
        "submitted", UID
    )

    args = session.request.call_args.args
    kwargs = session.request.call_args.kwargs

    assert args == (
        "POST",
        "https://127.0.0.1:6443" + JOBS_PATH,
    )

    assert kwargs["json"] == job_manifest(
        IDENTIFIER
    )

    assert kwargs["params"] is None
    assert kwargs["allow_redirects"] is False


def test_second_submission_blocked(setup):

    session, adapter = setup

    session.request.return_value = response(
        201, job_response()
    )

    adapter.submit(IDENTIFIER)

    with pytest.raises(RuntimeError):

        adapter.submit("b" * 32)

    assert session.request.call_count == 1


def test_expired_credential_blocks_submission(setup):

    session, adapter = setup

    adapter.expires = 99

    with pytest.raises(RuntimeError):

        adapter.submit(IDENTIFIER)

    session.request.assert_not_called()


def test_failed_submission_never_retried(setup):

    session, adapter = setup

    session.request.side_effect = TimeoutError()

    with pytest.raises(TimeoutError):

        adapter.submit(IDENTIFIER)

    with pytest.raises(RuntimeError):

        adapter.submit(IDENTIFIER)

    assert session.request.call_count == 1


def test_job_completion_verified(setup):

    session, adapter = setup

    data = job_response()

    data["status"] = {
        "succeeded": 1,
        "conditions": [{
            "type": "Complete",
            "status": "True",
        }],
    }

    session.request.return_value = response(
        200, data
    )

    assert adapter.observe(
        IDENTIFIER, UID
    ) == ("completed", UID)


def test_job_uid_mismatch_rejected(setup):

    session, adapter = setup

    session.request.return_value = response(
        200, job_response()
    )

    with pytest.raises(RuntimeError):

        adapter.observe(
            IDENTIFIER, "unexpected-uid"
        )


def test_one_live_request_per_ledger(
    tmp_path, setup
):

    tmp_path.chmod(0o700)

    _, adapter = setup

    ledger = OneShotLedger(
        tmp_path / "execution.sqlite3",
        adapter,
    )

    identifier = ledger.request(
        "test-admin"
    )["id"]

    ledger.cancel(
        "test-admin", identifier
    )

    with pytest.raises(HTTPException):

        ledger.request("test-admin")
