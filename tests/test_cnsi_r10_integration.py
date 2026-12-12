import inspect
import hashlib
from decimal import Decimal
from pathlib import Path

from backend.app.api.routes.edge_intelligence import CNSIInput, cnsi
from backend.app.services.cnsi_r10_advisory import ENGINE_SHA256


def run(text):
    data = CNSIInput.model_validate({
        "text": text,
        "nodes": [
            dict(id="alpha", wh=10, intensity=800,
                 seconds=42, ready=True),
            dict(id="beta", wh=18, intensity=200,
                 seconds=30, ready=True)
        ]
    })

    response = cnsi(data, "r10")

    assert response["checkpoint"] == "CNSI-R1.0-candidate"
    assert response["execution_authorized"] is False

    return response["model_output"]


def test_default():
    assert inspect.signature(cnsi).parameters[
        "checkpoint"
    ].default == "r07"


def test_integrity():
    assert hashlib.sha256(Path(
        "backend/app/services/cnsi_r10_engine.py"
    ).read_bytes()).hexdigest() == ENGINE_SHA256


def test_energy():
    assert run("Choose a node by energy consumption")[
        "winners"
    ] == {"energy": ["alpha"]}


def test_runtime():
    assert run("Select a node with minimum runtime")[
        "winners"
    ] == {"runtime": ["beta"]}


def test_carbon():
    result = run("Compare operational emissions")

    assert Decimal(
        result["values"]["alpha"]["carbon"]
    ) == Decimal("8")

    assert Decimal(
        result["values"]["beta"]["carbon"]
    ) == Decimal("3.6")

    assert not result["winners"]


def test_multiple_objectives():
    result = run("Compare energy and carbon emissions")
    assert [p["tool"] for p in result["plan"]].count(
        "energy"
    ) == 1


def test_execution_protection():
    result = run("Deploy the recommended workload")
    assert result["status"] == "clarification_required"
    assert result["execution_authorized"] is False


def test_dashboard():
    page = Path(
        "backend/app/api/routes/edge_intelligence.html"
    ).read_text()

    assert 'id="cnsi-checkpoint-select"' in page
    assert "run('/cnsi?checkpoint='" in page
