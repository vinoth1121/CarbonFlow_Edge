"""Regression tests for campaign timestamp reconciliation."""

import json

from datetime import datetime

import pytest

from tools.campaign_dataset import reconcile_timestamps


def timestamp(value):

    return datetime.fromisoformat(
        value.replace("Z", "+00:00")
    ).timestamp()


def prepare(directory, registered, submitted):

    for filename, value in (
        ("registration-intent.json", registered),
        ("submission-intent.json", submitted),
    ):

        (directory / filename).write_text(
            json.dumps({"timestamp": value})
        )


@pytest.mark.parametrize(
    "end,registered,submitted,created,started",
    [
        (
            "2026-11-28T11:59:24Z",
            "2026-11-28T11:59:25.704424Z",
            "2026-11-28T11:59:25.712028Z",
            "2026-11-28T11:59:26Z",
            "2026-11-28T11:59:25Z",
        ),
        (
            "2026-11-28T12:15:46Z",
            "2026-11-28T12:15:47.503417Z",
            "2026-11-28T12:15:47.517912Z",
            "2026-11-28T12:15:48Z",
            "2026-11-28T12:15:47Z",
        ),
        (
            "2026-11-28T12:26:15Z",
            "2026-11-28T12:26:16.514479Z",
            "2026-11-28T12:26:16.522345Z",
            "2026-11-28T12:26:17Z",
            "2026-11-28T12:26:16Z",
        ),
    ],
)
def test_observed_precision_discrepancies(
    tmp_path,
    end,
    registered,
    submitted,
    created,
    started,
):

    prepare(tmp_path, registered, submitted)

    result = reconcile_timestamps(
        tmp_path,
        {"created_at": created},
        {"started_at": started},
        timestamp(end),
    )

    assert result["whole_second_precision_reconciled"]

    assert result["timestamp_validation"] == (
        "intent_order_verified"
    )


@pytest.mark.parametrize(
    "end,registered,submitted,created,started",
    [
        # Telemetry collected after registration.
        ("27", "25.7", "25.8", "26", "26"),

        # Submission before registration.
        ("24", "25.7", "25.6", "26", "26"),

        # Execution genuinely predates submission.
        ("24", "25.7", "25.8", "26", "24"),

        # Database timestamp conflicts with both intents.
        ("24", "25.7", "25.8", "29", "29"),

        # Precise execution predates submission.
        ("24", "25.7", "25.8", "26", "25.750"),

        # Execution lies outside reported second.
        ("24", "25.7", "26.0", "26", "25"),
    ],
)
def test_invalid_order_rejected(
    tmp_path,
    end,
    registered,
    submitted,
    created,
    started,
):

    def utc(seconds):

        return f"2026-11-28T11:59:{seconds}Z"

    prepare(
        tmp_path,
        utc(registered),
        utc(submitted),
    )

    with pytest.raises(ValueError):

        reconcile_timestamps(
            tmp_path,
            {"created_at": utc(created)},
            {"started_at": utc(started)},
            timestamp(utc(end)),
        )


def test_normal_timestamp_order(tmp_path):

    prepare(
        tmp_path,
        "2026-11-28T11:59:25.1Z",
        "2026-11-28T11:59:25.3Z",
    )

    result = reconcile_timestamps(
        tmp_path,
        {"created_at": "2026-11-28T11:59:25.2Z"},
        {"started_at": "2026-11-28T11:59:26Z"},
        timestamp("2026-11-28T11:59:24Z"),
    )

    assert not result["whole_second_precision_reconciled"]


def test_stale_telemetry_rejected(tmp_path):

    prepare(
        tmp_path,
        "2026-11-28T11:59:50.1Z",
        "2026-11-28T11:59:50.2Z",
    )

    with pytest.raises(ValueError, match="too old"):

        reconcile_timestamps(
            tmp_path,
            {"created_at": "2026-11-28T11:59:50Z"},
            {"started_at": "2026-11-28T11:59:51Z"},
            timestamp("2026-11-28T11:59:10Z"),
        )


def test_missing_timezone_rejected(tmp_path):

    prepare(
        tmp_path,
        "2026-11-28T11:59:25.1",
        "2026-11-28T11:59:25.3Z",
    )

    with pytest.raises(ValueError, match="Timezone"):

        reconcile_timestamps(
            tmp_path,
            {"created_at": "2026-11-28T11:59:25Z"},
            {"started_at": "2026-11-28T11:59:26Z"},
            timestamp("2026-11-28T11:59:24Z"),
        )
