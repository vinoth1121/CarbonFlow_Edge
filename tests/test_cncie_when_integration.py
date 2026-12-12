from backend.app.services.when_scheduler import cncie_when_readiness


def sample():

    return {
        "available": True,
        "status": "EXPERIMENTAL_FORECAST",
        "region": "IN-TN",
        "unit": "gCO2/kWh",
        "research_only": True,
        "live_forecast_qualified": False,
        "scheduler_eligible": False,
        "execution_authorized": False,
        "latest_forecast": {
            "predicted": 674.3198070964429,
            "target": "2026-12-12T01:15:00+00:00",
            "issued_at": "2026-12-12T00:25:00+00:00",
            "expired": False
        }
    }


def blocked(result):

    assert result["scheduler_eligible"] is False
    assert result["execution_authorized"] is False
    assert result["forecast_optimized"] is False
    assert result["qualified_forecast_count"] == 0
    assert result["recommended_start_at"] is None


def test_experimental_point():

    result = cncie_when_readiness(sample())

    assert result["status"] == "POINT_AVAILABLE_BUT_BLOCKED"

    assert result["experimental_point"][
        "predicted_intensity"
    ] == 674.3198070964429

    blocked(result)


def test_stale():

    data = sample()
    data["status"] = "STALE"

    result = cncie_when_readiness(data)

    assert result["experimental_point"] is None
    blocked(result)


def test_expired():

    data = sample()
    data["latest_forecast"]["expired"] = True

    result = cncie_when_readiness(data)

    assert result["experimental_point"] is None
    blocked(result)


def test_unavailable():

    result = cncie_when_readiness({})

    assert result["experimental_point"] is None
    blocked(result)


def test_unsafe_flags():

    data = sample()
    data["scheduler_eligible"] = True

    result = cncie_when_readiness(data)

    assert result["experimental_point"] is None
    blocked(result)


def test_invalid_number():

    data = sample()
    data["latest_forecast"]["predicted"] = float("nan")

    result = cncie_when_readiness(data)

    assert result["experimental_point"] is None
    blocked(result)


def test_wrong_unit():

    data = sample()
    data["unit"] = "unknown"

    result = cncie_when_readiness(data)

    assert result["experimental_point"] is None
    blocked(result)


def test_wrong_region():

    data = sample()
    data["region"] = "IN-NO"

    result = cncie_when_readiness(data)

    assert result["experimental_point"] is None
    blocked(result)


def test_cncie_status_api(monkeypatch):

    from backend.app import cncie_research_api as api
    from backend.app.services import cncie_live_status

    monkeypatch.setattr(
        api,
        "research_status",
        lambda path: {"region": "IN-TN"}
    )

    monkeypatch.setattr(
        cncie_live_status,
        "live_status",
        sample
    )

    result = api.get_cncie_status()

    blocked(result["when_scheduler_advisory"])


def test_scheduler_api_compatibility(monkeypatch):

    from backend.app.api.routes import research_decision
    from backend.app.services import cncie_live_status

    monkeypatch.setattr(
        research_decision,
        "load_verified_results",
        lambda: {
            "records": [],
            "summary_sha256": "test"
        }
    )

    monkeypatch.setattr(
        research_decision,
        "recommend",
        lambda *args: {
            "execution_authorized": False
        }
    )

    monkeypatch.setattr(
        cncie_live_status,
        "live_status",
        sample
    )

    original = research_decision.decision(
        300, 675, 350, 60, True, False
    )

    assert "cncie_when_readiness" not in original

    extended = research_decision.decision(
        300, 675, 350, 60, True, True
    )

    blocked(extended["cncie_when_readiness"])
