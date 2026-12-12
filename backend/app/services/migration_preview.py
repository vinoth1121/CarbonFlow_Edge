"""Evaluate migration savings and cooldown from caller-supplied scenario inputs."""
from datetime import datetime
from decimal import Decimal
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class MigrationScenario(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    current_node: str = Field(min_length=1, max_length=253)
    target_node: str = Field(min_length=1, max_length=253)
    remaining_current_gco2e: Decimal = Field(ge=0, max_digits=18, decimal_places=8)
    remaining_target_gco2e: Decimal = Field(ge=0, max_digits=18, decimal_places=8)
    transfer_gco2e: Decimal = Field(ge=0, max_digits=18, decimal_places=8)
    minimum_saving_gco2e: Decimal = Field(gt=0, max_digits=18, decimal_places=8)
    cooldown_seconds: int = Field(gt=0)
    last_migration_at: AwareDatetime | None


def preview(scenario: MigrationScenario, now: datetime):
    saving = scenario.remaining_current_gco2e - scenario.remaining_target_gco2e - scenario.transfer_gco2e
    blockers = []
    if scenario.current_node == scenario.target_node:
        blockers.append("same_node")
    if saving < scenario.minimum_saving_gco2e:
        blockers.append("insufficient_net_saving")
    if scenario.last_migration_at is not None:
        elapsed = (now - scenario.last_migration_at).total_seconds()
        if elapsed < 0:
            blockers.append("invalid_migration_time")
        elif elapsed < scenario.cooldown_seconds:
            blockers.append("cooldown_active")
    return {"net_saving_gco2e": str(saving), "policy_satisfied": not blockers,
            "blockers": blockers, "execution_authorized": False,
            "evidence_origin": "caller_supplied_unverified"}


class RestartMigration(MigrationScenario):
    """Account for measured restart and transfer before recommending a move."""

    critical: bool
    restartable: bool
    target_ready: bool
    checkpoint_bytes: int = Field(ge=0, le=10**15, strict=True)
    available_bytes_per_second: Decimal = Field(gt=0, le=10**12)
    network_joules_per_gib: Decimal = Field(ge=0, le=10**12)
    restart_seconds: Decimal = Field(ge=0, le=86400)
    checkpoint_seconds: Decimal = Field(ge=0, le=86400)
    target_compute_seconds: Decimal = Field(gt=0, le=10**9)
    checkpoint_restart_joules: Decimal = Field(ge=0, le=10**12)
    overhead_intensity: Decimal = Field(ge=0, le=10000)
    deadline: AwareDatetime


def evaluate_restart(scenario: RestartMigration, now: datetime):
    transfer_time = scenario.checkpoint_bytes / scenario.available_bytes_per_second
    transfer_energy = scenario.checkpoint_bytes * scenario.network_joules_per_gib / (2**30)
    overhead_energy = transfer_energy + scenario.checkpoint_restart_joules
    overhead_carbon = overhead_energy * scenario.overhead_intensity / Decimal(3600000)
    result = preview(scenario.model_copy(update={
        "transfer_gco2e": scenario.transfer_gco2e + overhead_carbon,
    }), now)
    required = scenario.checkpoint_seconds + transfer_time + scenario.restart_seconds + scenario.target_compute_seconds
    if scenario.critical or not scenario.restartable:
        result["blockers"].append("protected_or_nonrestartable")
    if not scenario.target_ready:
        result["blockers"].append("target_unavailable")
    if required > Decimal(str((scenario.deadline - now).total_seconds())):
        result["blockers"].append("deadline")
    return {**result, "policy_satisfied": not result["blockers"],
            "transfer_seconds": str(transfer_time), "overhead_joules": str(overhead_energy),
            "overhead_gco2e": str(overhead_carbon), "required_seconds": str(required)}
