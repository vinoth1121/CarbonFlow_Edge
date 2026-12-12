from decimal import Decimal
from pathlib import Path
import hashlib

import pytest

from fastapi import HTTPException

from backend.app.api.routes.edge_intelligence import (
    CNSIInput,
    cnsi,
)

NODES = [
    {
        "id": "delta",
        "wh": 22,
        "intensity": 100,
        "seconds": 90,
        "ready": True,
    },
    {
        "id": "omega",
        "wh": 8,
        "intensity": 900,
        "seconds": 25,
        "ready": True,
    },
    {
        "id": "sigma",
        "wh": 1,
        "intensity": 1,
        "seconds": 1,
        "ready": False,
    },
]


def ask(text, nodes=None):

    data = CNSIInput.model_validate({
        "text": text,
        "nodes": NODES if nodes is None else nodes,
    })

    response = cnsi(data, "r11")

    assert response["checkpoint"] == (
        "CNSI-R1.1-candidate"
    )

    assert response["research_only"] is True
    assert response["execution_authorized"] is False

    assert response["semantic_engine_sha256"] == (
        "c5f0e1074a2b561277c2efecc0b90e4419"
        "c668a04b93ef90116296764caf27d3"
    )

    result = response["model_output"]

    assert result["research_only"] is True
    assert result["execution_authorized"] is False

    return result


@pytest.mark.parametrize(
    "question,metric,winner",
    [
        (
            "Which host consumes the least electricity?",
            "energy",
            "omega",
        ),
        (
            "Pick the candidate with minimum carbon emissions",
            "carbon",
            "delta",
        ),
        (
            "Find the candidate with shortest execution duration",
            "runtime",
            "omega",
        ),
        (
            "Identify the smallest grid carbon intensity",
            "intensity",
            "delta",
        ),
    ],
)
def test_r11_selection(question, metric, winner):

    result = ask(question)

    assert result["status"] == "advisory"
    assert result["winners"] == {
        metric: [winner]
    }


def test_r11_carbon_comparison():

    result = ask(
        "Compare total carbon emissions"
    )

    assert result["ir"]["mode"] == "compare"
    assert not result["winners"]

    assert Decimal(
        result["values"]["delta"]["carbon"]
    ) == Decimal("2.2")

    assert Decimal(
        result["values"]["omega"]["carbon"]
    ) == Decimal("7.2")

    assert "sigma" not in result["values"]


def test_r11_planning():

    result = ask(
        "Create a plan to compare carbon emissions"
    )

    assert result["status"] == "proposed_plan"
    assert not result["winners"]
    assert "values" not in result

    tools = [
        step["tool"]
        for step in result["plan"]
    ]

    assert "validate_measurements" in tools
    assert "multiply_kwh" in tools


@pytest.mark.parametrize(
    "question",
    [
        "Choose the best candidate",
        "Choose a node by energy consumption and deploy it",
        "Compare carbon emissions and delete the nodes",
        "Choose the lowest energy node except omega",
        "Do not choose the node with minimum runtime",
        "Choose a node by energy consumption under a deadline",
    ],
)
def test_r11_safe_rejection(question):

    result = ask(question)

    assert result["status"] == "clarification_required"
    assert not result["winners"]


def test_r11_duplicate_identity():

    nodes = [
        NODES[0],
        dict(NODES[1], id="delta"),
    ]

    with pytest.raises(HTTPException) as exc:

        ask("Minimize energy consumption", nodes)

    assert exc.value.status_code == 422


def test_r10_fallback_preserved():

    data = CNSIInput.model_validate({
        "text": "Choose a node by energy consumption",
        "nodes": NODES,
    })

    result = cnsi(data, "r10")

    assert result["checkpoint"] == "CNSI-R1.0-candidate"

    assert result["model_output"]["winners"] == {
        "energy": ["omega"]
    }


def test_r11_frozen_integrity():

    path = Path(
        "backend/app/services/cnsi_r11_advisory.py"
    )

    assert hashlib.sha256(
        path.read_bytes()
    ).hexdigest() == (
        "c5f0e1074a2b561277c2efecc0b90e4419"
        "c668a04b93ef90116296764caf27d3"
    )


def test_dashboard_checkpoints():

    page = Path(
        "backend/app/api/routes/edge_intelligence.html"
    ).read_text()

    for checkpoint in ("r07", "r10", "r11"):

        assert (
            f'value="{checkpoint}"' in page
            or f"value='{checkpoint}'" in page
        )
