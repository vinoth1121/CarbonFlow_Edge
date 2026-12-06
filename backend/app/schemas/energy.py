
"""CarbonFlow-Edge energy measurement API schemas."""

from datetime import datetime

from pydantic import BaseModel


class EnergyMeasurementSummary(BaseModel):
    measurement_id: str
    workload_run_id: str

    pod_uid: str
    pod_name: str
    namespace: str
    node_name: str

    source: str
    measurement_method: str
    energy_scope: str
    energy_zone: str

    observed_energy_joules: str
    observed_average_power_watts: str
    coverage_percent: str

    sample_count: int
    extrapolated: bool


class EnergyCollectionResponse(EnergyMeasurementSummary):
    persisted: bool
    created: bool
    reused_measurement: bool
    reused_existing: bool


class EnergyMeasurementResponse(EnergyMeasurementSummary):
    first_counter_joules: str
    last_counter_joules: str

    execution_duration_seconds: str
    observed_duration_seconds: str

    largest_sample_gap_seconds: str
    unobserved_start_seconds: str
    unobserved_end_seconds: str

    started_at: datetime
    finished_at: datetime
    created_at: datetime


class WorkloadEnergyListResponse(BaseModel):
    workload_id: str

    total: int
    limit: int
    offset: int

    measurements: list[EnergyMeasurementResponse]
