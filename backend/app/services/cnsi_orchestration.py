"""Deterministic execution checks for structured CNSI orchestration advice."""
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from backend.app.services.edge_power import battery_policy
from backend.app.services.green_cores import CoreInventory, score
from backend.app.services.migration_preview import RestartMigration, evaluate_restart
from backend.app.services.qualified_precision import PrecisionRequest, select
from backend.app.services.renewable_inventory import RenewableReading, measured_cores


class Candidate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    node_uid: str = Field(min_length=1, max_length=128)
    ready: bool
    temperature_c: Decimal | None = Field(ge=-40, le=150)
    thermal_limit_c: Decimal = Field(gt=0, le=150)
    soc_percent: float | None = Field(ge=0, le=100)
    battery_state: Literal["normal", "conserve", "unknown"]
    battery_powered: bool
    stable_cores: int = Field(ge=0, le=1024, strict=True)
    used_stable_cores: int = Field(ge=0, le=1024, strict=True)
    renewable_cores: int = Field(ge=0, le=1024, strict=True)
    used_renewable_cores: int = Field(ge=0, le=1024, strict=True)
    renewable: RenewableReading | None = None
    core_power_budget_watts: Decimal = Field(gt=0)
    grid_intensity: Decimal = Field(ge=0, le=10000)
    supported_profiles: list[tuple[str, str]] = Field(max_length=32)


class Orchestration(BaseModel):
    model_config = ConfigDict(extra="forbid")
    precision: PrecisionRequest
    required_cores: int = Field(ge=1, le=1024, strict=True)
    candidates: list[Candidate] = Field(min_length=1, max_length=128)
    migration: RestartMigration | None = None


def advise(data, now):
    results, options = [], []
    critical = data.precision.critical
    if len({node.node_uid for node in data.candidates}) != len(data.candidates):
        raise ValueError("Duplicate node UID")
    for node in data.candidates:
        blockers = []
        if not node.ready:
            blockers.append("node_unavailable")
        if node.temperature_c is None or node.temperature_c >= node.thermal_limit_c:
            blockers.append("thermal_limit_or_unknown")
        if node.battery_powered and not critical and battery_policy(node.soc_percent, node.battery_state) != "normal":
            blockers.append("battery_conservation")

        green = None
        if node.renewable is not None:
            try:
                green = measured_cores(
                    node.renewable, node.node_uid, now, reserve_per_core_watts=node.core_power_budget_watts,
                    renewable_pool=node.renewable_cores, used_renewable=node.used_renewable_cores,
                    stable_pool=node.stable_cores, used_stable=node.used_stable_cores,
                )
            except ValueError:
                blockers.append("renewable_evidence_invalid")
        cores = green or CoreInventory(node.stable_cores, node.used_stable_cores, 0, 0)
        if cores.regular_free + (0 if critical else cores.green_free) < data.required_cores:
            blockers.append("insufficient_eligible_cores")
        profile = select(data.precision, {(node.node_uid, device, precision)
                                         for device, precision in node.supported_profiles})
        if not profile:
            blockers.append("no_qualified_precision_or_runtime")
        row = {"node_uid": node.node_uid, "profile": profile, "blockers": blockers}
        if profile and not blockers:
            rank = score(cores, "critical" if critical else "flexible")
            carbon = (profile.energy_joules * node.grid_intensity / Decimal(3600000)
                      if profile.energy_joules is not None else None)
            row.update(green_score=rank, estimated_carbon_gco2e=carbon)
            options.append(row)
        results.append(row)

    comparable = bool(options) and all(option["estimated_carbon_gco2e"] is not None for option in options)
    selected = min(
        options,
        key=lambda row: (
            0 if critical else -row["green_score"],
            row["estimated_carbon_gco2e"] if comparable and not critical else 0,
            row["profile"].worst_latency_ms,
            row["node_uid"],
        ),
        default=None,
    )
    migration = data.migration
    if migration and critical:
        migration = migration.model_copy(update={"critical": True})
    return {"recommendation": selected, "candidates": results,
            "migration": evaluate_restart(migration, now) if migration else None,
            "provenance": "caller_supplied_scenario", "execution_authorized": False}
