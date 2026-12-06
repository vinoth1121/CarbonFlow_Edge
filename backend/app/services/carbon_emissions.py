
"""
CarbonFlow-Edge carbon emissions calculation engine.

Milestone 5.12.1

Features:
- Joules to kilowatt-hour conversion.
- Decimal-based carbon emissions calculation.
- Finite and non-negative input validation.
- Explicit carbon intensity input.
- No automatic extrapolation.
- No external API or database dependency.
"""

from dataclasses import dataclass
from decimal import (
    Context,
    Decimal,
    InvalidOperation,
    localcontext,
)


JOULES_PER_KWH = Decimal("3600000")

CALCULATION_PRECISION = 40


class CarbonCalculationError(ValueError):
    """Invalid carbon emissions calculation input."""


@dataclass(frozen=True, slots=True)
class CarbonEmissionEstimate:

    observed_energy_joules: Decimal

    observed_energy_kwh: Decimal

    carbon_intensity_gco2e_per_kwh: Decimal

    estimated_emissions_gco2e: Decimal


# ==================================================
# 1. INPUT VALIDATION
# ==================================================

def validate_decimal(value, field_name):

    if isinstance(value, bool):

        raise CarbonCalculationError(
            f"{field_name} must be a valid decimal number."
        )

    if not isinstance(
        value,
        (Decimal, str, int),
    ):

        raise CarbonCalculationError(
            f"{field_name} must be a Decimal, string or integer."
        )

    try:

        number = Decimal(value)

    except (
        InvalidOperation,
        ValueError,
        TypeError,
    ) as exc:

        raise CarbonCalculationError(
            f"{field_name} must be a valid decimal number."
        ) from exc

    if not number.is_finite():

        raise CarbonCalculationError(
            f"{field_name} must be finite."
        )

    if number < 0:

        raise CarbonCalculationError(
            f"{field_name} cannot be negative."
        )

    return number


# ==================================================
# 2. ENERGY CONVERSION
# ==================================================

def joules_to_kwh(
    energy_joules: Decimal | str | int,
) -> Decimal:

    energy = validate_decimal(
        energy_joules,
        "Energy",
    )

    with localcontext(
        Context(prec=CALCULATION_PRECISION)
    ):

        return energy / JOULES_PER_KWH


# ==================================================
# 3. CARBON EMISSIONS ESTIMATION
# ==================================================

def calculate_carbon_emissions(
    observed_energy_joules: Decimal | str | int,
    carbon_intensity_gco2e_per_kwh: Decimal | str | int,
) -> CarbonEmissionEstimate:

    """
    Estimate operational electricity-related emissions.

    The result represents only the energy supplied to
    this function. It does not extrapolate missing
    energy observations or include embodied emissions.

    Carbon intensity is supplied explicitly by the
    caller. No live grid intensity is assumed.
    """

    energy = validate_decimal(
        observed_energy_joules,
        "Observed energy",
    )

    intensity = validate_decimal(
        carbon_intensity_gco2e_per_kwh,
        "Carbon intensity",
    )

    with localcontext(
        Context(prec=CALCULATION_PRECISION)
    ):

        energy_kwh = energy / JOULES_PER_KWH

        emissions = (
            energy * intensity
        ) / JOULES_PER_KWH

    return CarbonEmissionEstimate(
        observed_energy_joules=energy,
        observed_energy_kwh=energy_kwh,
        carbon_intensity_gco2e_per_kwh=intensity,
        estimated_emissions_gco2e=emissions,
    )
