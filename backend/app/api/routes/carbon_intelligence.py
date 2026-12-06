
"""
CarbonFlow-Edge carbon intelligence REST API.

Milestone 5.13.7

Provider-independent API integration.

No synthetic live data, external requests,
database writes or workload scheduling actions.
"""

import os
from backend.app.services.carbon_feed import regional_inputs
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Path, Query, Response
from fastapi.responses import JSONResponse

from backend.app.schemas.carbon_intelligence import (
    ActualSignalProvenance,
    BaselineSignalProvenance,
    CarbonIntelligenceStatusResponse,
    CarbonIntensityResponse,
    FallbackAttemptResponse,
    ForecastSignalProvenance,
)

from backend.app.services.carbon_intensity import (
    CACHE_MAX_AGE,
    LIVE_MAX_AGE,
    CarbonIntensitySignal,
    CarbonIntensityError,
    CarbonIntensityUnavailable,
    signal_age,
)

from backend.app.services.carbon_forecast import (
    FORECAST_MAX_AGE,
    CarbonIntensityForecast,
    forecast_age,
)

from backend.app.services.carbon_baseline import (
    CarbonBaselineSelection,
)

from backend.app.services.carbon_fallback import (
    CarbonFallbackEngine,
    CarbonFallbackResult,
)


router = APIRouter(
    prefix="/carbon/intensity",
    tags=["Carbon Intelligence"],
)


# Process-local shared fallback engine.
engine = CarbonFallbackEngine()


RegionParameter = Annotated[
    str,
    Path(
        min_length=2,
        max_length=32,
        pattern=r"^[A-Z]{2}(-[A-Z0-9]+)*$",
        description=(
            "Electricity region identifier, "
            "for example IN-SO or IN."
        ),
    ),
]


ProxyParameter = Annotated[
    bool,
    Query(
        description=(
            "Explicitly authorize a documented "
            "national baseline as a regional proxy."
        ),
    ),
]


def utc_now() -> datetime:

    return datetime.now(timezone.utc)


# ==================================================
# 1. PROVENANCE SERIALIZATION
# ==================================================

def serialize_provenance(
    result: CarbonFallbackResult,
):

    signal = result.signal

    if signal is None:
        return None

    if isinstance(signal, CarbonIntensitySignal):

        return ActualSignalProvenance(

            data_timestamp=signal.data_timestamp,

            fetched_at=signal.fetched_at,

            data_age_seconds=signal_age(
                signal,
                result.evaluated_at,
            ).total_seconds(),

            temporal_granularity=(
                signal.temporal_granularity
            ),

            intensity_type=signal.intensity_type,

            emission_factor_type=(
                signal.emission_factor_type
            ),

            accounting_basis=signal.accounting_basis,
        )

    if isinstance(signal, CarbonIntensityForecast):

        return ForecastSignalProvenance(

            issued_at=signal.issued_at,

            valid_from=signal.valid_from,

            valid_until=signal.valid_until,

            forecast_age_seconds=forecast_age(
                signal,
                result.evaluated_at,
            ).total_seconds(),

            forecast_method=signal.forecast_method,

            temporal_granularity=(
                signal.temporal_granularity
            ),

            intensity_type=signal.intensity_type,

            emission_factor_type=(
                signal.emission_factor_type
            ),

            accounting_basis=signal.accounting_basis,
        )

    if isinstance(signal, CarbonBaselineSelection):

        baseline = signal.baseline

        return BaselineSignalProvenance(

            baseline_id=baseline.baseline_id,

            source_url=baseline.source_url,

            publication_title=baseline.publication_title,

            publication_version=baseline.publication_version,

            publication_year=baseline.publication_year,

            publication_month=baseline.publication_month,

            source_table=baseline.source_table,

            reporting_period_start=(
                baseline.reporting_period_start
            ),

            reporting_period_end_exclusive=(
                baseline.reporting_period_end_exclusive
            ),

            available_from=baseline.available_from,

            expires_at=baseline.expires_at,

            original_factor_tco2_per_mwh=(
                baseline.original_factor_tco2_per_mwh
            ),

            original_unit=baseline.original_unit,

            geographical_match=signal.geographical_match,

            uses_national_proxy=signal.uses_national_proxy,

            temporal_granularity=(
                baseline.temporal_granularity
            ),

            intensity_type=baseline.intensity_type,

            emission_factor_type=(
                baseline.emission_factor_type
            ),

            accounting_basis=baseline.accounting_basis,
        )

    raise TypeError(
        "Unsupported carbon signal result."
    )


# ==================================================
# 2. FALLBACK RESULT SERIALIZATION
# ==================================================

def serialize_result(
    result: CarbonFallbackResult,
) -> CarbonIntensityResponse:

    return CarbonIntensityResponse(

        requested_region=result.requested_region,

        evaluated_at=result.evaluated_at,

        available=result.available,

        tier=result.tier,

        selection_kind=result.selection_kind,

        source=result.source,

        source_region=result.source_region,

        carbon_intensity=result.carbon_intensity,

        unit=result.unit,

        data_quality=result.data_quality,

        is_estimated=result.is_estimated,

        lifecycle_co2e_compatible=(
            result.lifecycle_co2e_compatible
        ),

        advisory_eligible=result.advisory_eligible,

        scheduling_eligible=result.scheduling_eligible,

        provenance=serialize_provenance(result),

        attempts=[
            FallbackAttemptResponse(
                **asdict(attempt)
            )
            for attempt in result.attempts
        ],
    )


# ==================================================
# 3. SHARED RESOLUTION SERVICE
# ==================================================

def resolve_current(
    region: str,
    allow_national_proxy: bool,
) -> CarbonIntensityResponse:

    live_signal, forecasts = regional_inputs(region)

    now = utc_now()
    # Recover a previously fresh, persisted actual observation after a process restart.
    # Keep the original observation/fetch times; never refresh its age by reading it.
    if live_signal is not None and live_signal.fetched_at <= now:
        if LIVE_MAX_AGE < now - live_signal.data_timestamp <= CACHE_MAX_AGE:
            try:
                engine.cache.store(live_signal, live_signal.fetched_at)
            except (CarbonIntensityError, CarbonIntensityUnavailable):
                pass

    result = engine.resolve(

        region=region,

        as_of=now,

        live_signal=live_signal,

        forecasts=forecasts,

        allow_national_proxy=allow_national_proxy,
    )

    return serialize_result(result)


# ==================================================
# 4. CARBON INTENSITY ENDPOINT
# ==================================================

@router.get(
    "/{region}",
    response_model=CarbonIntensityResponse,
    summary="Retrieve current carbon intelligence",
    responses={
        503: {
            "model": CarbonIntensityResponse,
            "description": (
                "No eligible carbon intensity signal."
            ),
        },
    },
)
def get_carbon_intensity(

    region: RegionParameter,

    response: Response,

    allow_national_proxy: ProxyParameter = False,
):

    result = resolve_current(
        region,
        allow_national_proxy,
    )

    if not result.available:

        return JSONResponse(

            status_code=503,

            content=result.model_dump(
                mode="json"
            ),

            headers={
                "Cache-Control": "no-store"
            },
        )

    response.headers["Cache-Control"] = "no-store"

    return result


# ==================================================
# 5. CARBON INTELLIGENCE STATUS ENDPOINT
# ==================================================

@router.get(
    "/{region}/status",
    response_model=CarbonIntelligenceStatusResponse,
    summary="Inspect carbon intelligence readiness",
)
def get_carbon_intelligence_status(

    region: RegionParameter,

    response: Response,

    allow_national_proxy: ProxyParameter = False,
):

    selection = resolve_current(
        region,
        allow_national_proxy,
    )

    response.headers["Cache-Control"] = "no-store"

    return CarbonIntelligenceStatusResponse(

        live_provider_configured=bool(os.getenv("CARBONFLOW_ACTUAL_FEED")),

        forecast_provider_configured=bool(os.getenv("CARBONFLOW_FORECAST_FEED")),

        cache_scope="process_local",

        live_max_age_seconds=int(
            LIVE_MAX_AGE.total_seconds()
        ),

        cache_max_age_seconds=int(
            CACHE_MAX_AGE.total_seconds()
        ),

        forecast_max_age_seconds=int(
            FORECAST_MAX_AGE.total_seconds()
        ),

        national_proxy_allowed=(
            allow_national_proxy
        ),

        scheduling_actions_enabled=False,

        selection=selection,
    )
