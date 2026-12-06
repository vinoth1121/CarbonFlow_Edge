
"""
CarbonFlow-Edge carbon intensity forecast service.

Milestone 5.13.4.1

Features:
- Provider-independent forecast data contract.
- Hourly forecast validity windows.
- Decimal-based carbon intensity validation.
- Forecast issue time and horizon validation.
- Regional forecast selection.
- Protection against future-information leakage.
- Stale forecast rejection.
- Forecast provenance preservation.

No external API calls, model training, database
writes or fabricated production forecasts.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Iterable

from backend.app.services.carbon_intensity import (
    CARBON_INTENSITY_UNIT,
    CarbonIntensityError,
    CarbonIntensityUnavailable,
    normalize_intensity,
    normalize_timestamp,
)


FORECAST_GRANULARITY = timedelta(hours=1)

FORECAST_MAX_AGE = timedelta(hours=6)

FORECAST_MAX_HORIZON = timedelta(hours=24)


# ==================================================
# 1. FORECAST DATA CONTRACT
# ==================================================

@dataclass(frozen=True, slots=True)
class CarbonIntensityForecast:

    region: str

    source: str

    carbon_intensity_gco2e_per_kwh: Decimal

    issued_at: datetime

    valid_from: datetime

    valid_until: datetime

    forecast_method: str

    temporal_granularity: str = "hourly"

    intensity_type: str = "average"

    emission_factor_type: str = "lifecycle"

    accounting_basis: str = "consumption"

    unit: str = CARBON_INTENSITY_UNIT

    def __post_init__(self):

        if (
            not isinstance(self.region, str)
            or not self.region.strip()
        ):

            raise CarbonIntensityError(
                "Forecast region is required."
            )

        if (
            not isinstance(self.source, str)
            or not self.source.strip()
        ):

            raise CarbonIntensityError(
                "Forecast source is required."
            )

        if self.forecast_method not in (
            "provider_forecast",
            "ml_forecast",
        ):

            raise CarbonIntensityError(
                "Unsupported forecast method."
            )

        if self.unit != CARBON_INTENSITY_UNIT:

            raise CarbonIntensityError(
                "Unsupported carbon intensity unit."
            )

        if self.intensity_type != "average":

            raise CarbonIntensityError(
                "Only average carbon intensity "
                "forecasts are supported."
            )

        if self.emission_factor_type != "lifecycle":

            raise CarbonIntensityError(
                "Unsupported emission factor type."
            )

        if self.accounting_basis != "consumption":

            raise CarbonIntensityError(
                "Unsupported carbon accounting basis."
            )

        if self.temporal_granularity != "hourly":

            raise CarbonIntensityError(
                "Only hourly forecasts are supported."
            )

        intensity = normalize_intensity(
            self.carbon_intensity_gco2e_per_kwh
        )

        issued_at = normalize_timestamp(
            self.issued_at
        )

        valid_from = normalize_timestamp(
            self.valid_from
        )

        valid_until = normalize_timestamp(
            self.valid_until
        )

        if valid_until <= valid_from:

            raise CarbonIntensityError(
                "Invalid forecast validity interval."
            )

        if (
            valid_until - valid_from
            != FORECAST_GRANULARITY
        ):

            raise CarbonIntensityError(
                "Forecast interval must be one hour."
            )

        if (
            valid_from.minute != 0
            or valid_from.second != 0
            or valid_from.microsecond != 0
        ):

            raise CarbonIntensityError(
                "Forecast interval must begin "
                "on a UTC hourly boundary."
            )

        if issued_at > valid_from:

            raise CarbonIntensityError(
                "Forecast was issued after "
                "its validity interval began."
            )

        if (
            valid_until - issued_at
            > FORECAST_MAX_HORIZON
        ):

            raise CarbonIntensityError(
                "Forecast exceeds maximum horizon."
            )

        object.__setattr__(
            self,
            "carbon_intensity_gco2e_per_kwh",
            intensity,
        )

        object.__setattr__(
            self,
            "issued_at",
            issued_at,
        )

        object.__setattr__(
            self,
            "valid_from",
            valid_from,
        )

        object.__setattr__(
            self,
            "valid_until",
            valid_until,
        )

    # ==================================================
    # 2. FORECAST PROVENANCE
    # ==================================================

    @property
    def is_estimated(self) -> bool:

        return True

    @property
    def signal_kind(self) -> str:

        return "forecast"

    @property
    def data_quality(self) -> str:

        return self.forecast_method

    # ==================================================
    # 3. TARGET TIMESTAMP COVERAGE
    # ==================================================

    def covers(
        self,
        target_at: datetime,
    ) -> bool:

        target_at = normalize_timestamp(
            target_at
        )

        return (
            self.valid_from
            <= target_at
            < self.valid_until
        )


# ==================================================
# 4. FORECAST AGE VALIDATION
# ==================================================

def forecast_age(
    forecast: CarbonIntensityForecast,
    as_of: datetime,
) -> timedelta:

    as_of = normalize_timestamp(as_of)

    if forecast.issued_at > as_of:

        raise CarbonIntensityError(
            "Forecast was issued after "
            "the evaluation timestamp."
        )

    return as_of - forecast.issued_at


# ==================================================
# 5. SELECT AN ELIGIBLE REGIONAL FORECAST
# ==================================================

def select_forecast(
    forecasts: Iterable[CarbonIntensityForecast],
    region: str,
    target_at: datetime,
    as_of: datetime,
) -> CarbonIntensityForecast:

    """
    Select the most recently issued eligible forecast.

    A forecast is eligible only when:

    - Its region matches the requested region.
    - Its validity interval covers the target time.
    - Its issue timestamp is not in the future.
    - Its issue age is within six hours.
    - Its prediction horizon has already been validated.

    Conflicting equally recent forecasts are rejected
    instead of silently selecting an arbitrary value.
    """

    if (
        not isinstance(region, str)
        or not region.strip()
    ):

        raise CarbonIntensityError(
            "Forecast region is required."
        )

    target_at = normalize_timestamp(
        target_at
    )

    as_of = normalize_timestamp(
        as_of
    )

    if target_at < as_of:

        raise CarbonIntensityError(
            "Forecast selection cannot target "
            "a past execution time."
        )

    candidates = []

    for forecast in forecasts:

        if not isinstance(
            forecast,
            CarbonIntensityForecast,
        ):

            raise CarbonIntensityError(
                "Invalid forecast object."
            )

        if forecast.region != region:

            continue

        if forecast.issued_at > as_of:

            continue

        if not forecast.covers(target_at):

            continue

        if (
            forecast_age(forecast, as_of)
            > FORECAST_MAX_AGE
        ):

            continue

        candidates.append(forecast)

    if not candidates:

        raise CarbonIntensityUnavailable(
            f"No eligible carbon forecast for {region}."
        )

    latest_issue = max(
        forecast.issued_at
        for forecast in candidates
    )

    latest = [
        forecast
        for forecast in candidates
        if forecast.issued_at == latest_issue
    ]

    selected = latest[0]

    if any(
        forecast != selected
        for forecast in latest[1:]
    ):

        raise CarbonIntensityError(
            "Conflicting forecasts with "
            "identical issue timestamps."
        )

    return selected

