
"""Request and response contracts for the simulation-only decision API."""

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StringConstraints,
)

from backend.app.services.carbon_forecast import CarbonIntensityForecast
from backend.app.services.scheduling_constraints import (
    ExecutionCandidate,
    SchedulingNode,
)
from backend.app.services.which_scheduler import (
    ProfileEnergyEstimate,
    WhichProfileOption,
)


# ==================================================
# 1. SHARED VALIDATION TYPES
# ==================================================

ExecutionProfile = Literal["smoke", "energy-benchmark"]

ShortText = Annotated[
    str,
    StringConstraints(min_length=1, max_length=120),
]

NodeName = Annotated[
    str,
    StringConstraints(min_length=1, max_length=253),
]

Region = Annotated[
    str,
    StringConstraints(
        min_length=2,
        max_length=32,
        pattern=r"^[A-Z]{2}(-[A-Z0-9]+)*$",
    ),
]

DecimalText = Annotated[
    str,
    StringConstraints(
        strict=True,
        max_length=31,
        pattern=r"^[0-9]{1,18}(\.[0-9]{1,12})?$",
    ),
]

PositiveResource = Annotated[
    StrictInt,
    Field(ge=1, le=2_147_483_647),
]

AvailableResource = Annotated[
    StrictInt,
    Field(ge=0, le=2_147_483_647),
]


def require_timestamp_input(value):

    if not isinstance(value, (str, datetime)):
        raise ValueError("Expected an ISO 8601 timestamp.")

    return value


ApiTimestamp = Annotated[
    AwareDatetime,
    BeforeValidator(require_timestamp_input),
]


class StrictRequest(BaseModel):

    model_config = ConfigDict(
        extra="forbid",
    )


# ==================================================
# 2. NODE SNAPSHOT
# ==================================================

class DecisionNodeRequest(StrictRequest):

    node_name: NodeName

    region: Region

    ready: StrictBool

    available_cpu_millicores: AvailableResource

    available_memory_mib: AvailableResource

    supported_execution_profiles: list[ExecutionProfile] = Field(
        max_length=2,
    )

    def to_domain(self) -> SchedulingNode:

        return SchedulingNode(
            node_name=self.node_name,
            region=self.region,
            ready=self.ready,
            available_cpu_millicores=self.available_cpu_millicores,
            available_memory_mib=self.available_memory_mib,
            supported_execution_profiles=frozenset(
                self.supported_execution_profiles
            ),
        )


# ==================================================
# 3. ENERGY ESTIMATE
# ==================================================

class DecisionEnergyRequest(StrictRequest):

    estimated_energy_joules: DecimalText

    energy_scope: Literal[
        "whole_device",
        "attributed_cpu_package",
    ]

    source: ShortText

    method: ShortText

    def to_domain(self) -> ProfileEnergyEstimate:

        return ProfileEnergyEstimate(
            estimated_energy_joules=self.estimated_energy_joules,
            energy_scope=self.energy_scope,
            source=self.source,
            method=self.method,
        )


# ==================================================
# 4. JOINT EXECUTION CANDIDATE
# ==================================================

class DecisionCandidateRequest(StrictRequest):

    candidate_id: ShortText

    node: DecisionNodeRequest

    execution_profile: ExecutionProfile

    planned_start_at: ApiTimestamp

    estimated_runtime_seconds: Annotated[
        StrictInt,
        Field(ge=1, le=86400),
    ]

    equivalence_key: ShortText | None = None

    energy_estimate: DecisionEnergyRequest | None = None

    def to_domain(self) -> WhichProfileOption:

        candidate = ExecutionCandidate(
            candidate_id=self.candidate_id,
            node=self.node.to_domain(),
            execution_profile=self.execution_profile,
            planned_start_at=self.planned_start_at,
            estimated_runtime_seconds=self.estimated_runtime_seconds,
        )

        estimate = (
            self.energy_estimate.to_domain()
            if self.energy_estimate is not None
            else None
        )

        return WhichProfileOption(
            candidate=candidate,
            equivalence_key=self.equivalence_key,
            energy_estimate=estimate,
        )


# ==================================================
# 5. CARBON FORECAST INPUT
# ==================================================

class DecisionForecastRequest(StrictRequest):

    region: Region

    source: ShortText

    carbon_intensity_gco2e_per_kwh: DecimalText

    issued_at: ApiTimestamp

    valid_from: ApiTimestamp

    valid_until: ApiTimestamp

    forecast_method: Literal[
        "provider_forecast",
        "ml_forecast",
    ]

    temporal_granularity: Literal["hourly"] = "hourly"

    intensity_type: Literal["average"] = "average"

    emission_factor_type: Literal["lifecycle"] = "lifecycle"

    accounting_basis: Literal["consumption"] = "consumption"

    unit: Literal["gCO2e/kWh"] = "gCO2e/kWh"

    def to_domain(self) -> CarbonIntensityForecast:

        return CarbonIntensityForecast(
            **self.model_dump()
        )


# ==================================================
# 6. EVALUATION REQUEST
# ==================================================

class DecisionEvaluateRequest(StrictRequest):

    workload_id: UUID

    # Explicitly supplied simulation evaluation time.
    as_of: ApiTimestamp

    mode: Literal[
        "observe",
        "advise",
        "enforce",
    ] = "observe"

    allowed_execution_profiles: list[ExecutionProfile] = Field(
        min_length=1,
        max_length=2,
    )

    workload_equivalence_key: ShortText

    minimum_improvement_percent: DecimalText = "5"

    candidates: list[DecisionCandidateRequest] = Field(
        max_length=128,
    )

    forecasts: list[DecisionForecastRequest] = Field(
        default_factory=list,
        max_length=512,
    )


# ==================================================
# 7. STORED DECISION RESPONSES
# ==================================================

class DecisionSummaryResponse(BaseModel):

    id: UUID

    workload_id: UUID

    mode: Literal["observe", "advise"]

    decision_policy: str

    scheduling_policy: str

    decision_status: str

    decision_reason: str

    evidence_origin: Literal["caller_supplied_unverified"]

    eligible_count: int

    rejected_count: int

    scored_count: int

    carbon_optimized: bool

    execution_authorized: Literal[False]

    schema_version: int

    evaluated_at: AwareDatetime

    created_at: AwareDatetime


class DecisionResponse(DecisionSummaryResponse):

    evaluation_snapshot: dict[str, Any]


class DecisionHistoryResponse(BaseModel):

    items: list[DecisionSummaryResponse]

    limit: int

    offset: int

    count: int

    has_more: bool


class DecisionModesResponse(BaseModel):

    default_mode: Literal["observe"]

    supported_modes: list[str]

    disabled_modes: list[str]

    simulation_only: Literal[True]

    execution_authorized: Literal[False]

    automatic_actions_enabled: Literal[False]

    evidence_origin: Literal["caller_supplied_unverified"]

    maximum_candidates: int

    maximum_forecasts: int

    maximum_history_page_size: int
