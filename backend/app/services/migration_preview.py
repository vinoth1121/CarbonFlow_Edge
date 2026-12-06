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
