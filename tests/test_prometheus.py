
"""Tests for CarbonFlow-Edge energy telemetry."""

from datetime import datetime, timezone
from unittest.mock import Mock

import pytest
import requests
from fastapi import HTTPException

from backend.app.services import prometheus


LABELS = {
    "node_name": "test-node",
    "namespace": "kepler",
    "job": "kepler",
    "instance": "test:28282",
    "zone": "package",
    "path": "/sys/class/powercap/intel-rapl:0",
}


def vector_response(results):
    response = Mock()

    response.json.return_value = {
        "status": "success",
        "data": {
            "resultType": "vector",
            "result": results,
        },
    }

    return response


def mock_measurement(
    monkeypatch,
    power="4.85",
    age=15,
):
    now = datetime.now(timezone.utc).timestamp()

    power_result = {
        "metric": {
            "__name__": "kepler_node_cpu_watts",
            **LABELS,
        },
        "value": [now, power],
    }

    timestamp_result = {
        "metric": LABELS.copy(),
        "value": [now, str(now - age)],
    }

    mocked_get = Mock(side_effect=[
        vector_response([power_result]),
        vector_response([timestamp_result]),
    ])

    monkeypatch.setattr(
        prometheus.requests,
        "get",
        mocked_get,
    )

    return mocked_get, now - age


def test_valid_measurement(monkeypatch):
    _, timestamp = mock_measurement(monkeypatch)

    result = prometheus.get_cpu_package_power()

    assert result["total_nodes"] == 1
    assert result["unit"] == "W"

    measurement = result["measurements"][0]

    assert measurement["node"] == "test-node"
    assert measurement["cpu_package_power_watts"] == 4.85

    assert measurement["measured_at"] == (
        datetime.fromtimestamp(
            timestamp,
            tz=timezone.utc,
        ).isoformat()
    )

    assert 14 <= measurement["age_seconds"] <= 17


def test_stale_measurement(monkeypatch):
    mock_measurement(monkeypatch, age=180)

    with pytest.raises(HTTPException) as error:
        prometheus.get_cpu_package_power()

    assert error.value.status_code == 503


@pytest.mark.parametrize(
    "power",
    ["NaN", "+Inf", "-Inf", "-5", "invalid"],
)
def test_invalid_power(monkeypatch, power):
    mock_measurement(
        monkeypatch,
        power=power,
    )

    with pytest.raises(HTTPException) as error:
        prometheus.get_cpu_package_power()

    assert error.value.status_code == 503


def test_zero_power_is_valid(monkeypatch):
    mock_measurement(monkeypatch, power="0")

    result = prometheus.get_cpu_package_power()

    assert (
        result["measurements"][0]
        ["cpu_package_power_watts"] == 0
    )


def test_future_timestamp(monkeypatch):
    mock_measurement(monkeypatch, age=-300)

    with pytest.raises(HTTPException) as error:
        prometheus.get_cpu_package_power()

    assert error.value.status_code == 503


def test_no_healthy_exporter(monkeypatch):
    monkeypatch.setattr(
        prometheus.requests,
        "get",
        Mock(return_value=vector_response([])),
    )

    with pytest.raises(HTTPException) as error:
        prometheus.get_cpu_package_power()

    assert error.value.status_code == 503


def test_prometheus_timeout(monkeypatch):
    monkeypatch.setattr(
        prometheus.requests,
        "get",
        Mock(side_effect=requests.Timeout()),
    )

    with pytest.raises(HTTPException) as error:
        prometheus.get_cpu_package_power()

    assert error.value.status_code == 503


def test_invalid_response(monkeypatch):
    response = Mock()
    response.json.return_value = []

    monkeypatch.setattr(
        prometheus.requests,
        "get",
        Mock(return_value=response),
    )

    with pytest.raises(HTTPException) as error:
        prometheus.get_cpu_package_power()

    assert error.value.status_code == 503


def test_same_evaluation_time(monkeypatch):
    mocked_get, _ = mock_measurement(monkeypatch)

    prometheus.get_cpu_package_power()

    first = mocked_get.call_args_list[0].kwargs
    second = mocked_get.call_args_list[1].kwargs

    assert (
        first["params"]["time"]
        == second["params"]["time"]
    )

    assert "timestamp(" in second["params"]["query"]
    assert "up{" in first["params"]["query"]


def test_missing_sample_timestamp(monkeypatch):
    now = datetime.now(timezone.utc).timestamp()

    power_result = {
        "metric": LABELS.copy(),
        "value": [now, "5.0"],
    }

    monkeypatch.setattr(
        prometheus.requests,
        "get",
        Mock(side_effect=[
            vector_response([power_result]),
            vector_response([]),
        ]),
    )

    with pytest.raises(HTTPException) as error:
        prometheus.get_cpu_package_power()

    assert error.value.status_code == 503
