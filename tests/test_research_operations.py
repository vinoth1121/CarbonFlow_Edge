from fastapi.testclient import TestClient

from backend.app.main import app

from backend.app.api.routes import research_operations as ops


def test_operations_page():

    response = TestClient(app).get(
        "/api/v1/research/operations"
    )

    assert response.status_code == 200
    assert "Infrastructure Command Centre" in response.text
    assert "15000" in response.text


def test_missing_metrics(monkeypatch):

    monkeypatch.setattr(ops, "query", lambda expression: [])

    result = ops.live_snapshot()

    assert result["status"] == "degraded"
    assert result["nodes"] == []
    assert result["execution_authorized"] is False


def test_monitoring_failure(monkeypatch):

    def fail(expression):
        raise OSError("Monitoring unavailable")

    monkeypatch.setattr(ops, "query", fail)

    result = ops.live_snapshot()

    assert len(result["unavailable_queries"]) == 5
    assert result["status"] == "degraded"


def test_valid_pod_power(monkeypatch):

    def row(labels, value):
        return {"labels": labels, "value": value}

    responses = {
        "nodes": [
            row({"node": "node1"}, 1)
        ],
        "readiness": [
            row({"node": "node1"}, 1)
        ],
        "pods": [
            row({
                "node": "node1",
                "pod": "pod1",
                "uid": "uid1",
            }, 1)
        ],
        "phases": [
            row({"uid": "uid1", "phase": "Running"}, 1)
        ],
        "power": [
            row({
                "pod_id": "uid1",
                "node_name": "node1",
                "pod_name": "pod1",
            }, 0.5)
        ],
    }

    def query(expression):

        name = next(
            key for key, value in ops.QUERIES.items()
            if expression == value
        )

        return responses[name]

    monkeypatch.setattr(ops, "query", query)

    result = ops.live_snapshot()

    assert result["nodes"][0]["ready"] is True

    assert result["pods"][0][
        "estimated_cpu_package_power_watts"
    ] == 0.5

    responses["power"] = []

    result = ops.live_snapshot()

    assert result["pods"][0][
        "estimated_cpu_package_power_watts"
    ] is None


def test_operations_read_only():

    response = TestClient(app).post(
        "/api/v1/research/operations/snapshot"
    )

    assert response.status_code == 405
