
"""
CarbonFlow-Edge forecast validation and selection tests.

All forecasts are synthetic fixtures.

No external API, production database, Kubernetes
resources or trained ML models are accessed.
"""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from backend.app.services.carbon_intensity import (
    CarbonIntensityError,
    CarbonIntensityUnavailable,
)

from backend.app.services.carbon_forecast import (
    FORECAST_MAX_AGE,
    FORECAST_MAX_HORIZON,
    CarbonIntensityForecast,
    forecast_age,
    select_forecast,
)


# ==================================================
# 1. TEST FIXTURES
# ==================================================

@pytest.fixture
def forecast():

    return CarbonIntensityForecast(

        region="IN-SO",

        source="test_fixture",

        carbon_intensity_gco2e_per_kwh=(
            Decimal("400")
        ),

        issued_at=datetime(
            2026, 11, 24,
            8, 0,
            tzinfo=timezone.utc,
        ),

        valid_from=datetime(
            2026, 11, 24,
            12, 0,
            tzinfo=timezone.utc,
        ),

        valid_until=datetime(
            2026, 11, 24,
            13, 0,
            tzinfo=timezone.utc,
        ),

        forecast_method="provider_forecast",
    )


@pytest.fixture
def as_of(forecast):

    return forecast.issued_at + timedelta(
        hours=1
    )


# ==================================================
# 2. VALID FORECAST AND PROVENANCE
# ==================================================

def test_valid_forecast(forecast, as_of):

    assert forecast.region == "IN-SO"

    assert forecast.unit == "gCO2e/kWh"

    assert forecast.signal_kind == "forecast"

    assert forecast.is_estimated is True

    assert forecast.data_quality == (
        "provider_forecast"
    )

    assert forecast.carbon_intensity_gco2e_per_kwh == (
        Decimal("400")
    )

    assert forecast_age(
        forecast,
        as_of,
    ) == timedelta(hours=1)

    result = select_forecast(

        forecasts=[forecast],

        region="IN-SO",

        target_at=forecast.valid_from,

        as_of=as_of,
    )

    assert result is forecast

    ml_forecast = replace(

        forecast,

        source="test_ml_model",

        forecast_method="ml_forecast",
    )

    assert ml_forecast.data_quality == (
        "ml_forecast"
    )

    assert ml_forecast.is_estimated is True


# ==================================================
# 3. INVALID FORECAST METADATA
# ==================================================

@pytest.mark.parametrize(
    "field,value",
    [
        ("region", ""),
        ("source", ""),
        ("forecast_method", "unknown"),
        ("unit", "kgCO2/kWh"),
        ("intensity_type", "marginal"),
        ("emission_factor_type", "unknown"),
        ("accounting_basis", "production"),
        ("temporal_granularity", "daily"),
    ],
)
def test_invalid_forecast_metadata(
    forecast,
    field,
    value,
):

    with pytest.raises(CarbonIntensityError):

        replace(
            forecast,
            **{field: value},
        )


# ==================================================
# 4. INVALID CARBON INTENSITY
# ==================================================

@pytest.mark.parametrize(
    "value",
    [
        "-1",
        "NaN",
        "Infinity",
        "10001",
    ],
)
def test_invalid_forecast_intensity(
    forecast,
    value,
):

    with pytest.raises(CarbonIntensityError):

        replace(

            forecast,

            carbon_intensity_gco2e_per_kwh=value,
        )


# ==================================================
# 5. INVALID FORECAST TIMESTAMPS
# ==================================================

@pytest.mark.parametrize(
    "field,value",
    [
        (
            "issued_at",
            datetime(2026, 11, 24, 8, 0),
        ),
        (
            "valid_until",
            "2026-11-24T11:00:00Z",
        ),
        (
            "valid_from",
            "2026-11-24T12:30:00Z",
        ),
        (
            "issued_at",
            "2026-11-23T08:00:00Z",
        ),
        (
            "issued_at",
            "2026-11-24T12:01:00Z",
        ),
    ],
)
def test_invalid_forecast_timestamps(
    forecast,
    field,
    value,
):

    with pytest.raises(CarbonIntensityError):

        replace(
            forecast,
            **{field: value},
        )


# ==================================================
# 6. MISSING FORECAST
# ==================================================

def test_missing_forecast(forecast, as_of):

    with pytest.raises(
        CarbonIntensityUnavailable
    ):

        select_forecast(

            forecasts=[],

            region="IN-SO",

            target_at=forecast.valid_from,

            as_of=as_of,
        )


# ==================================================
# 7. REGION ISOLATION
# ==================================================

def test_forecast_region_isolation(
    forecast,
    as_of,
):

    with pytest.raises(
        CarbonIntensityUnavailable
    ):

        select_forecast(

            forecasts=[forecast],

            region="IN-NO",

            target_at=forecast.valid_from,

            as_of=as_of,
        )


# ==================================================
# 8. LATEST ELIGIBLE FORECAST SELECTION
# ==================================================

def test_latest_forecast_selected(
    forecast,
    as_of,
):

    newer = replace(

        forecast,

        issued_at=as_of,

        carbon_intensity_gco2e_per_kwh=(
            Decimal("350")
        ),
    )

    result = select_forecast(

        forecasts=[newer, forecast],

        region="IN-SO",

        target_at=forecast.valid_from,

        as_of=as_of,
    )

    assert result is newer


# ==================================================
# 9. FUTURE-INFORMATION LEAKAGE PROTECTION
# ==================================================

def test_future_forecast_not_selected(
    forecast,
    as_of,
):

    future = replace(

        forecast,

        issued_at=as_of + timedelta(hours=1),

        carbon_intensity_gco2e_per_kwh=(
            Decimal("200")
        ),
    )

    result = select_forecast(

        forecasts=[forecast, future],

        region="IN-SO",

        target_at=forecast.valid_from,

        as_of=as_of,
    )

    assert result is forecast

    with pytest.raises(CarbonIntensityError):

        forecast_age(
            future,
            as_of,
        )

    with pytest.raises(
        CarbonIntensityUnavailable
    ):

        select_forecast(

            forecasts=[future],

            region="IN-SO",

            target_at=future.valid_from,

            as_of=as_of,
        )


# ==================================================
# 10. FORECAST AGE BOUNDARY
# ==================================================

def test_forecast_age_boundary(forecast):

    boundary = (
        forecast.issued_at + FORECAST_MAX_AGE
    )

    later = replace(

        forecast,

        valid_from=boundary,

        valid_until=(
            boundary + timedelta(hours=1)
        ),
    )

    target = boundary + timedelta(minutes=30)

    result = select_forecast(

        forecasts=[later],

        region="IN-SO",

        target_at=target,

        as_of=boundary,
    )

    assert result is later

    with pytest.raises(
        CarbonIntensityUnavailable
    ):

        select_forecast(

            forecasts=[later],

            region="IN-SO",

            target_at=target,

            as_of=(
                boundary + timedelta(seconds=1)
            ),
        )


# ==================================================
# 11. VALIDITY INTERVAL AND HORIZON BOUNDARIES
# ==================================================

def test_forecast_validity_boundaries(
    forecast,
    as_of,
):

    assert forecast.covers(
        forecast.valid_from
    ) is True

    assert forecast.covers(
        forecast.valid_until
        - timedelta(microseconds=1)
    ) is True

    assert forecast.covers(
        forecast.valid_until
    ) is False

    with pytest.raises(
        CarbonIntensityUnavailable
    ):

        select_forecast(

            forecasts=[forecast],

            region="IN-SO",

            target_at=forecast.valid_until,

            as_of=as_of,
        )

    horizon_end = (
        forecast.issued_at
        + FORECAST_MAX_HORIZON
    )

    last_hour = replace(

        forecast,

        valid_from=(
            horizon_end - timedelta(hours=1)
        ),

        valid_until=horizon_end,
    )

    assert last_hour.valid_until == horizon_end


# ==================================================
# 12. CONFLICTING FORECASTS
# ==================================================

def test_conflicting_forecasts_rejected(
    forecast,
    as_of,
):

    conflicting = replace(

        forecast,

        carbon_intensity_gco2e_per_kwh=(
            Decimal("700")
        ),
    )

    with pytest.raises(CarbonIntensityError):

        select_forecast(

            forecasts=[
                forecast,
                conflicting,
            ],

            region="IN-SO",

            target_at=forecast.valid_from,

            as_of=as_of,
        )


# ==================================================
# 13. PAST EXECUTION TARGET REJECTION
# ==================================================

def test_past_execution_target_rejected(
    forecast,
    as_of,
):

    with pytest.raises(CarbonIntensityError):

        select_forecast(

            forecasts=[forecast],

            region="IN-SO",

            target_at=(
                as_of - timedelta(seconds=1)
            ),

            as_of=as_of,
        )


# ==================================================
# 14. IDENTICAL FORECAST DEDUPLICATION
# ==================================================

def test_identical_forecasts_accepted(
    forecast,
    as_of,
):

    duplicate = replace(forecast)

    result = select_forecast(

        forecasts=[forecast, duplicate],

        region="IN-SO",

        target_at=forecast.valid_from,

        as_of=as_of,
    )

    assert result == forecast
