"""Metered renewable inventory and conservative Green Cores capacity calculation."""
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_FLOOR

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from backend.app.services.green_cores import CoreInventory
from backend.app.services.qualified_precision import DIGEST


class RenewableReading(BaseModel):
    model_config = ConfigDict(extra="forbid")
    node_uid: str = Field(min_length=1, max_length=128)
    meter_id: str = Field(min_length=1, max_length=128)
    observed_at: AwareDatetime
    source_sha256: str = Field(pattern=DIGEST)
    renewable_watts: Decimal = Field(ge=0)
    committed_watts: Decimal = Field(ge=0)
    uncertainty_watts: Decimal = Field(ge=0)


def measured_cores(reading, node_uid, now: datetime, *, reserve_per_core_watts,
                   renewable_pool, used_renewable, stable_pool, used_stable):
    if reading.node_uid != node_uid or not timedelta(0) <= now - reading.observed_at <= timedelta(seconds=120):
        raise ValueError("Meter evidence is stale or belongs to another node")
    if reserve_per_core_watts <= 0:
        raise ValueError("A positive calibrated core power budget is required")
    available = max(Decimal(0), reading.renewable_watts - reading.committed_watts - reading.uncertainty_watts)
    capacity = int((available / reserve_per_core_watts).to_integral_value(rounding=ROUND_FLOOR))
    # Existing used renewable cores are backed by committed watts, which were
    # already subtracted above. A new workload can use only the remaining pool.
    active = min(renewable_pool, used_renewable + capacity)
    return CoreInventory(stable_pool, used_stable, active, used_renewable)
