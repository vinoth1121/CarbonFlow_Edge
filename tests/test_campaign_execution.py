import json

import pytest

from tools import campaign_runner as runner


def test_execution_requires_authorization(monkeypatch):

    monkeypatch.setattr(runner, "EXECUTE", False)

    with pytest.raises(
        RuntimeError,
        match="not authorized",
    ):
        runner.run_experiment(1)


@pytest.mark.parametrize("failed_stage", [
    "observe_idle",
    "archive_pre_registration",
    "verify_execution_gate",
])
def test_failure_before_registration(
    monkeypatch, tmp_path, failed_stage
):

    directory = tmp_path / "runs" / "C01"

    calls = []

    def fail(*args, **kwargs):
        raise RuntimeError("Simulated safety failure")

    def forbidden_post(*args, **kwargs):
        calls.append(args)
        raise AssertionError("Unexpected live submission")

    monkeypatch.setattr(runner, "EXECUTE", True)

    monkeypatch.setattr(
        runner, "output_directory",
        lambda number: directory,
    )

    monkeypatch.setattr(
        runner, "preflight",
        lambda number: {
            "database": {"workloads": 24},
            "reference": {},
            "environment": {},
            "runtime_identity": {},
        },
    )

    monkeypatch.setattr(
        runner, "observe_idle",
        lambda *args: [],
    )

    monkeypatch.setattr(
        runner, "archive_pre_registration",
        lambda *args: {},
    )

    monkeypatch.setattr(
        runner, "verify_execution_gate",
        lambda: None,
    )

    monkeypatch.setattr(
        runner, "post",
        forbidden_post,
    )

    monkeypatch.setattr(
        runner, failed_stage, fail,
    )

    with pytest.raises(
        RuntimeError,
        match="Simulated safety failure",
    ):
        runner.run_experiment(1)

    assert calls == []

    assert directory.is_dir()

    failure = json.loads(
        (directory / "experiment-failure.json").read_text()
    )

    assert failure["automatic_retry"] is False

    assert failure["pilot_accepted"] is False

    assert not (
        directory / "registration-intent.json"
    ).exists()
