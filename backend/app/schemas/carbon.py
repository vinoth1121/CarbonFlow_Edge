
"""CarbonFlow-Edge carbon estimation API schemas."""

from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel


class CarbonCalculationResponse(BaseModel):

    observed_energy_joules: Decimal

    observed_energy_kwh: Decimal

    carbon_intensity_gco2e_per_kwh: Decimal

    estimated_emissions_gco2e: Decimal


class WorkloadCarbonResponse(BaseModel):

    measurement_id: str

    workload_id: str

    workload_run_id: str

    pod_uid: str

    pod_name: str

    namespace: str

    node_name: str

    energy_source: str

    measurement_method: str

    energy_scope: str

    energy_zone: str

    coverage_percent: Decimal

    execution_duration_seconds: Decimal

    observed_duration_seconds: Decimal

    sample_count: int

    extrapolated: Literal[False]

    started_at: datetime

    finished_at: datetime

    carbon_intensity_source: Literal[
        "caller_supplied"
    ]

    carbon_intensity_kind: Literal[
        "hypothetical_scenario"
    ]

    grid_intensity_verified: Literal[False]

    emissions_scope: Literal[
        "observed_attributed_cpu_package"
    ]

    calculation: CarbonCalculationResponse
