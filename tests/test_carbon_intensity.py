
"""
CarbonFlow-Edge carbon intensity validation tests.

No external network, production database or
Kubernetes resources are accessed.
"""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from backend.app.services.carbon_intensity import (
    CACHE_MAX_AGE,
    LIVE_MAX_AGE,
    CarbonIntensityError,
    CarbonIntensityUnavailable,
    CarbonIntensitySignal,
    normalize_intensity,
    normalize_timestamp,
    require_fresh_signal,
    signal_age,
)


# ==================================================
# 1. TEST FIXTURE
# ==================================================

@pytest.fixture
def signal():

    return CarbonIntensitySignal(

        region="IN-SO",

        source="test_fixture",

        carbon_intensity_gco2e_per_kwh=(
            Decimal("500")
        ),

        data_timestamp=datetime(
            2026, 11, 24,
            12, 0, 0,
            tzinfo=timezone.utc,
        ),

        fetched_at=datetime(
            2026, 11, 24,
            12, 30, 0,
            tzinfo=timezone.utc,
        ),

        is_estimated=False,
    )


# ==================================================
# 2. VALID SIGNAL AND PROVENANCE
# ==================================================

def test_valid_carbon_signal(signal):

    assert signal.region == "IN-SO"

    assert signal.unit == "gCO2e/kWh"

    assert signal.intensity_type == "average"

    assert signal.accounting_basis == "consumption"

    assert signal.emission_factor_type == "lifecycle"

    assert signal.carbon_intensity_gco2e_per_kwh == (
        Decimal("500")
    )

    assert signal.data_quality == (
        "provider_reported"
    )

    assert normalize_intensity("0") == Decimal("0")

    assert normalize_intensity(
        "500.123456"
    ) == Decimal("500.123456")

    assert normalize_timestamp(
        "2026-11-24T17:30:00+05:30"
    ) == signal.data_timestamp


def test_estimated_signal_label(signal):

    estimated = replace(
        signal,
        is_estimated=True,
    )

    assert estimated.data_quality == (
        "provider_estimated"
    )

    assert estimated.is_estimated is True


# ==================================================
# 3. INVALID CARBON INTENSITY
# ==================================================

@pytest.mark.parametrize(
    "value",
    [
        "-1",
        "NaN",
        "Infinity",
        "",
        True,
        1.5,
        None,
        "10001",
    ],
)
def test_invalid_intensity(value):

    with pytest.raises(CarbonIntensityError):

        normalize_intensity(value)


# ==================================================
# 4. INVALID SIGNAL METADATA
# ==================================================

@pytest.mark.parametrize(
    "field,value",
    [
        ("region", ""),
        ("source", ""),
        ("unit", "kgCO2/kWh"),
        ("intensity_type", "marginal"),
        ("emission_factor_type", "unknown"),
        ("accounting_basis", "production"),
        ("temporal_granularity", "yearly"),
        ("is_estimated", "false"),
    ],
)
def test_invalid_metadata(
    signal,
    field,
    value,
):

    with pytest.raises(CarbonIntensityError):

        replace(
            signal,
            **{field: value},
        )


# ==================================================
# 5. INVALID TIMESTAMPS
# ==================================================

@pytest.mark.parametrize(
    "value",
    [
        datetime(2026, 11, 24, 12, 0),
        "not-a-timestamp",
        "2026-11-24T13:00:00Z",
    ],
)
def test_invalid_timestamp(signal, value):

    with pytest.raises(CarbonIntensityError):

        replace(
            signal,
            data_timestamp=value,
        )


# ==================================================
# 6. SIGNAL AGE
# ==================================================

def test_signal_age(signal):

    as_of = signal.data_timestamp + timedelta(
        hours=1
    )

    assert signal_age(
        signal,
        as_of,
    ) == timedelta(hours=1)

    assert signal_age(
        signal,
        as_of,
    ) != as_of - signal.fetched_at


def test_future_fetch_rejected(signal):

    as_of = signal.fetched_at - timedelta(
        seconds=1
    )

    with pytest.raises(CarbonIntensityError):

        signal_age(
            signal,
            as_of,
        )


# ==================================================
# 7. REGION VALIDATION
# ==================================================

def test_region_mismatch(signal):

    with pytest.raises(CarbonIntensityError):

        require_fresh_signal(
            signal=signal,
            expected_region="IN-NO",
            as_of=signal.fetched_at,
        )


# ==================================================
# 8. FRESHNESS BOUNDARIES
# ==================================================

def test_live_and_cache_boundaries(signal):

    live_boundary = (
        signal.data_timestamp + LIVE_MAX_AGE
    )

    assert require_fresh_signal(

        signal=signal,

        expected_region="IN-SO",

        as_of=live_boundary,

        max_age=LIVE_MAX_AGE,

    ) is signal

    cache_boundary = (
        signal.data_timestamp + CACHE_MAX_AGE
    )

    assert require_fresh_signal(

        signal=signal,

        expected_region="IN-SO",

        as_of=cache_boundary,

        max_age=CACHE_MAX_AGE,

    ) is signal


def test_stale_signal_rejected(signal):

    expired_at = (

        signal.data_timestamp

        + CACHE_MAX_AGE

        + timedelta(seconds=1)
    )

    with pytest.raises(
        CarbonIntensityUnavailable
    ):

        require_fresh_signal(

            signal=signal,

            expected_region="IN-SO",

            as_of=expired_at,

            max_age=CACHE_MAX_AGE,
        )


def test_invalid_freshness_policy(signal):

    with pytest.raises(CarbonIntensityError):

        require_fresh_signal(

            signal=signal,

            expected_region="IN-SO",

            as_of=signal.fetched_at,

            max_age=timedelta(0),
        )
