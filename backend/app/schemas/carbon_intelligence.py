
"""CarbonFlow-Edge carbon intelligence API schemas."""

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, Field


class FallbackAttemptResponse(BaseModel):
    tier: Literal[1, 2, 3, 4]
    status: Literal["selected", "unavailable", "rejected"]
    reason: str


class ActualSignalProvenance(BaseModel):
    kind: Literal["actual"] = "actual"

    data_timestamp: datetime
    fetched_at: datetime
    data_age_seconds: float

    temporal_granularity: str
    intensity_type: str
    emission_factor_type: str
    accounting_basis: str


class ForecastSignalProvenance(BaseModel):
    kind: Literal["forecast"] = "forecast"

    issued_at: datetime
    valid_from: datetime
    valid_until: datetime
    forecast_age_seconds: float

    forecast_method: str
    temporal_granularity: str
    intensity_type: str
    emission_factor_type: str
    accounting_basis: str


class BaselineSignalProvenance(BaseModel):
    kind: Literal["static_baseline"] = "static_baseline"

    baseline_id: str
    source_url: str
    publication_title: str
    publication_version: str
    publication_year: int
    publication_month: int
    source_table: str

    reporting_period_start: date
    reporting_period_end_exclusive: date

    available_from: datetime
    expires_at: datetime

    original_factor_tco2_per_mwh: Decimal
    original_unit: str

    geographical_match: str
    uses_national_proxy: bool

    temporal_granularity: str
    intensity_type: str
    emission_factor_type: str
    accounting_basis: str


SignalProvenance = Annotated[
    ActualSignalProvenance
    | ForecastSignalProvenance
    | BaselineSignalProvenance,
    Field(discriminator="kind"),
]


class CarbonIntensityResponse(BaseModel):

    requested_region: str
    evaluated_at: datetime

    available: bool

    tier: Literal[1, 2, 3, 4] | None

    selection_kind: Literal[
        "live",
        "cache",
        "forecast",
        "static_baseline",
        "unavailable",
    ]

    source: str | None
    source_region: str | None

    carbon_intensity: Decimal | None
    unit: str | None
    data_quality: str | None
    is_estimated: bool | None

    lifecycle_co2e_compatible: bool
    advisory_eligible: bool
    scheduling_eligible: bool

    provenance: SignalProvenance | None

    attempts: list[FallbackAttemptResponse]


class CarbonIntelligenceStatusResponse(BaseModel):

    live_provider_configured: bool
    forecast_provider_configured: bool

    cache_scope: Literal["process_local"]

    live_max_age_seconds: int
    cache_max_age_seconds: int
    forecast_max_age_seconds: int

    national_proxy_allowed: bool

    scheduling_actions_enabled: Literal[False] = False

    selection: CarbonIntensityResponse
