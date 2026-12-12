"""Authenticated evaluation entry points for original-proposal policies."""
from datetime import datetime, timezone
import json

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from backend.app.services import cnsi_orchestration, dag_schedule, measurement_calibration, node_capabilities, qualified_precision
from backend.app.services.migration_preview import RestartMigration, evaluate_restart
from backend.app.services.scheduler_research import STATE

router = APIRouter(prefix="/original-proposal", tags=["CarbonFlow original proposal"])


class PrecisionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request: qualified_precision.PrecisionRequest
    scenario_capabilities: list[tuple[str, str, str]] = Field(max_length=512)


@router.post("/dag")
def dag(data: dag_schedule.Schedule):
    try:
        return dag_schedule.plan(data, datetime.now(timezone.utc))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/nodes")
def nodes():
    try:
        snapshot = json.loads((STATE / "measured-inventory.json").read_bytes())
        return {"nodes": node_capabilities.discover(
                    snapshot, datetime.now(timezone.utc), npu_resources=node_capabilities.configured_npu_resources(),
                ),
                "capacity_reserved": False}
    except (OSError, ValueError, KeyError, ArithmeticError, TypeError) as exc:
        raise HTTPException(503, "Current cluster inventory unavailable") from exc


@router.post("/precision")
def precision(data: PrecisionInput):
    try:
        selected = qualified_precision.select(data.request, set(data.scenario_capabilities))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"recommendation": selected, "provenance": "caller_supplied_scenario",
            "execution_authorized": False}


@router.post("/calibration")
def calibration(data: measurement_calibration.Calibration):
    try:
        result = measurement_calibration.qualify(data)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {**result, "provenance": "caller_supplied_scenario"}


@router.post("/migration")
def migration(data: RestartMigration):
    return evaluate_restart(data, datetime.now(timezone.utc))


@router.post("/cnsi")
def cnsi(data: cnsi_orchestration.Orchestration):
    try:
        return cnsi_orchestration.advise(data, datetime.now(timezone.utc))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
