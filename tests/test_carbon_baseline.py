
"""
CarbonFlow-Edge documented carbon baseline tests.

Tests the official baseline metadata, unit conversion,
geographical selection, availability and expiration.

No external API, production database or Kubernetes
resources are accessed.
"""

from dataclasses import FrozenInstanceError
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from backend.app.services.carbon_intensity import (
    CarbonIntensityError,
    CarbonIntensityUnavailable,
)

from backend.app.services.carbon_baseline import (
    BASELINE_EXPIRATION,
    CEA_INDIA_FY_2025_26,
    select_static_baseline,
)


@pytest.fixture
def as_of():

    return datetime(
        2026, 11, 25,
        0, 0,
        tzinfo=timezone.utc,
    )


# ==================================================
# 1. OFFICIAL BASELINE VALUE
# ==================================================

def test_official_cea_baseline():

    baseline = CEA_INDIA_FY_2025_26

    assert baseline.original_factor_tco2_per_mwh == (
        Decimal("0.675")
    )

    assert baseline.carbon_intensity_gco2_per_kwh == (
        Decimal("675")
    )

    assert baseline.original_unit == "tCO2/MWh"

    assert baseline.unit == "gCO2/kWh"

    assert baseline.region == "IN"

    assert baseline.publication_version == "22.0"

    assert baseline.publication_year == 2026

    assert baseline.publication_month == 8

    assert baseline.source == (
        "Central Electricity Authority"
    )

    assert baseline.source_table == (
        "Table S, printed page 1"
    )

    assert baseline.source_url.startswith(
        "https://cea.nic.in/"
    )


# ==================================================
# 2. REPORTING PERIOD AND METHODOLOGY
# ==================================================

def test_baseline_methodology():

    baseline = CEA_INDIA_FY_2025_26

    assert baseline.reporting_period_start == (
        date(2025, 4, 1)
    )

    assert baseline.reporting_period_end_exclusive == (
        date(2026, 4, 1)
    )

    assert baseline.intensity_type == "average"

    assert baseline.temporal_granularity == "annual"

    assert baseline.emission_factor_type == (
        "direct_generation_co2"
    )

    assert baseline.accounting_basis == (
        "generation_weighted_trade_adjusted"
    )

    assert baseline.signal_kind == (
        "static_baseline"
    )

    assert baseline.data_quality == (
        "documented_annual_baseline"
    )

    assert baseline.is_estimated is True

    assert baseline.lifecycle_co2e_compatible is False

    assert baseline.supports_temporal_scheduling is False

    assert baseline.supports_regional_comparison is False


# ==================================================
# 3. NATIONAL BASELINE SELECTION
# ==================================================

def test_national_baseline_selection(as_of):

    result = select_static_baseline(

        region="IN",

        as_of=as_of,
    )

    assert result.requested_region == "IN"

    assert result.baseline is CEA_INDIA_FY_2025_26

    assert result.geographical_match == "exact"

    assert result.uses_national_proxy is False

    assert result.fallback_tier == 4

    assert result.scheduling_eligible is False


# ==================================================
# 4. EXPLICIT NATIONAL PROXY
# ==================================================

def test_southern_india_proxy(as_of):

    result = select_static_baseline(

        region="IN-SO",

        as_of=as_of,

        allow_national_proxy=True,
    )

    assert result.requested_region == "IN-SO"

    assert result.baseline.region == "IN"

    assert result.geographical_match == (
        "national_proxy"
    )

    assert result.uses_national_proxy is True

    assert result.scheduling_eligible is False

    assert (
        result.baseline
        .carbon_intensity_gco2_per_kwh
    ) == Decimal("675")


# ==================================================
# 5. UNAUTHORIZED PROXY
# ==================================================

def test_national_proxy_requires_permission(as_of):

    with pytest.raises(
        CarbonIntensityUnavailable
    ):

        select_static_baseline(

            region="IN-SO",

            as_of=as_of,
        )


# ==================================================
# 6. UNSUPPORTED GEOGRAPHICAL REGIONS
# ==================================================

@pytest.mark.parametrize(
    "region",
    [
        "US-CAL-CISO",
        "GB",
        "IN-UNKNOWN",
    ],
)
def test_unsupported_region(as_of, region):

    with pytest.raises(
        CarbonIntensityUnavailable
    ):

        select_static_baseline(

            region=region,

            as_of=as_of,

            allow_national_proxy=True,
        )


# ==================================================
# 7. PUBLICATION LEAKAGE PROTECTION
# ==================================================

def test_baseline_publication_boundary():

    boundary = (
        CEA_INDIA_FY_2025_26.available_from
    )

    with pytest.raises(
        CarbonIntensityUnavailable
    ):

        select_static_baseline(

            region="IN",

            as_of=(
                boundary - timedelta(seconds=1)
            ),
        )

    result = select_static_baseline(

        region="IN",

        as_of=boundary,
    )

    assert result.baseline is CEA_INDIA_FY_2025_26


# ==================================================
# 8. EXPIRATION BOUNDARY
# ==================================================

def test_baseline_expiration():

    result = select_static_baseline(

        region="IN",

        as_of=(
            BASELINE_EXPIRATION
            - timedelta(seconds=1)
        ),
    )

    assert result.baseline is CEA_INDIA_FY_2025_26

    with pytest.raises(
        CarbonIntensityUnavailable
    ):

        select_static_baseline(

            region="IN",

            as_of=BASELINE_EXPIRATION,
        )


# ==================================================
# 9. INVALID TIMESTAMP
# ==================================================

def test_naive_timestamp_rejected():

    with pytest.raises(CarbonIntensityError):

        select_static_baseline(

            region="IN",

            as_of=datetime(
                2026, 11, 25
            ),
        )


# ==================================================
# 10. INVALID PROXY PERMISSION
# ==================================================

def test_invalid_proxy_permission(as_of):

    with pytest.raises(CarbonIntensityError):

        select_static_baseline(

            region="IN-SO",

            as_of=as_of,

            allow_national_proxy="true",
        )


# ==================================================
# 11. IMMUTABLE BASELINE
# ==================================================

def test_baseline_is_immutable():

    with pytest.raises(FrozenInstanceError):

        CEA_INDIA_FY_2025_26.region = "IN-SO"


# ==================================================
# 12. INVALID REGION
# ==================================================

def test_empty_region_rejected(as_of):

    with pytest.raises(CarbonIntensityError):

        select_static_baseline(

            region="",

            as_of=as_of,
        )
