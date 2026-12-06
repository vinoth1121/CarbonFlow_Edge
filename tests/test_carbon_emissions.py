
"""
CarbonFlow-Edge carbon emissions calculation tests.

No production database, Kubernetes resources or
external carbon intensity services are accessed.
"""

from decimal import Decimal, localcontext

import pytest

from backend.app.services.carbon_emissions import (
    CarbonCalculationError,
    calculate_carbon_emissions,
    joules_to_kwh,
)


# ==================================================
# 1. STANDARD ENERGY CONVERSION
# ==================================================

def test_joules_to_kwh():

    assert joules_to_kwh(
        "3600000"
    ) == Decimal("1")

    assert joules_to_kwh(
        "1800000"
    ) == Decimal("0.5")

    assert joules_to_kwh(
        "0"
    ) == Decimal("0")


# ==================================================
# 2. STANDARD CARBON CALCULATION
# ==================================================

def test_standard_carbon_calculation():

    result = calculate_carbon_emissions(
        observed_energy_joules="3600000",
        carbon_intensity_gco2e_per_kwh="500",
    )

    assert result.observed_energy_kwh == (
        Decimal("1")
    )

    assert result.estimated_emissions_gco2e == (
        Decimal("500")
    )


# ==================================================
# 3. BENCHMARK CALCULATION
# ==================================================

def test_existing_benchmark_calculation():

    result = calculate_carbon_emissions(
        observed_energy_joules="40.064924",
        carbon_intensity_gco2e_per_kwh="500",
    )

    precision = Decimal("0.000000000001")

    assert result.observed_energy_joules == (
        Decimal("40.064924")
    )

    assert result.observed_energy_kwh.quantize(
        precision
    ) == Decimal("0.000011129146")

    assert result.estimated_emissions_gco2e.quantize(
        precision
    ) == Decimal("0.005564572778")


# ==================================================
# 4. ZERO VALUES
# ==================================================

@pytest.mark.parametrize(
    "energy,intensity",
    [
        ("0", "500"),
        ("3600000", "0"),
    ],
)
def test_zero_emissions(
    energy,
    intensity,
):

    result = calculate_carbon_emissions(
        observed_energy_joules=energy,
        carbon_intensity_gco2e_per_kwh=intensity,
    )

    assert result.estimated_emissions_gco2e == (
        Decimal("0")
    )


# ==================================================
# 5. INVALID ENERGY INPUTS
# ==================================================

@pytest.mark.parametrize(
    "value",
    [
        "-1",
        "NaN",
        "Infinity",
        "",
        None,
        True,
        1.5,
    ],
)
def test_invalid_energy_rejected(value):

    with pytest.raises(
        CarbonCalculationError
    ):

        calculate_carbon_emissions(
            observed_energy_joules=value,
            carbon_intensity_gco2e_per_kwh="500",
        )


# ==================================================
# 6. INVALID CARBON INTENSITY INPUTS
# ==================================================

@pytest.mark.parametrize(
    "value",
    [
        "-1",
        "NaN",
        "Infinity",
        "",
        None,
        True,
        1.5,
    ],
)
def test_invalid_intensity_rejected(value):

    with pytest.raises(
        CarbonCalculationError
    ):

        calculate_carbon_emissions(
            observed_energy_joules="40.064924",
            carbon_intensity_gco2e_per_kwh=value,
        )


# ==================================================
# 7. DECIMAL PRECISION INDEPENDENCE
# ==================================================

def test_calculation_precision_independent():

    expected = calculate_carbon_emissions(
        "40.064924",
        "500",
    )

    with localcontext() as context:

        context.prec = 6

        actual = calculate_carbon_emissions(
            "40.064924",
            "500",
        )

    assert actual == expected
