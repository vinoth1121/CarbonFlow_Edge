
"""
CarbonFlow-Edge documented static carbon baseline.

Milestone 5.13.5.1

Official source:
Central Electricity Authority, Government of India.
CO2 Baseline Database for the Indian Power Sector.
User Guide, Version 22.0, August 2026.
Table S, printed page 1.

Features:
- Documented national electricity emission factor.
- Decimal-based unit conversion.
- Explicit geographical proxy authorization.
- Publication-time validation.
- Baseline expiration policy.
- Preservation of original emissions methodology.

The CEA baseline is direct CO2, not lifecycle CO2e.
It must not be used for hourly carbon optimization.
"""

from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal

from backend.app.services.carbon_intensity import (
    CarbonIntensityError,
    CarbonIntensityUnavailable,
    normalize_timestamp,
)


CEA_SOURCE_URL = (
    "https://cea.nic.in/api/"
    "cdm-report-version/view-pdf/en/82"
)

NATIONAL_GRID_REGION = "IN"

BASELINE_PROXY_REGIONS = frozenset({
    "IN-SO",
})

BASELINE_UNIT = "gCO2/kWh"

BASELINE_EXPIRATION = datetime(
    2028, 4, 1,
    tzinfo=timezone.utc,
)


# ==================================================
# 1. STATIC BASELINE DATA CONTRACT
# ==================================================

@dataclass(frozen=True, slots=True)
class CarbonBaseline:

    baseline_id: str

    region: str

    source: str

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

    original_unit: str = "tCO2/MWh"

    unit: str = BASELINE_UNIT

    intensity_type: str = "average"

    emission_factor_type: str = (
        "direct_generation_co2"
    )

    accounting_basis: str = (
        "generation_weighted_trade_adjusted"
    )

    temporal_granularity: str = "annual"

    @property
    def carbon_intensity_gco2_per_kwh(
        self,
    ) -> Decimal:

        return (
            self.original_factor_tco2_per_mwh
            * Decimal("1000")
        )

    @property
    def signal_kind(self) -> str:

        return "static_baseline"

    @property
    def data_quality(self) -> str:

        return "documented_annual_baseline"

    @property
    def is_estimated(self) -> bool:

        # This annual factor is a proxy when used
        # for a particular workload or time interval.
        return True

    @property
    def supports_temporal_scheduling(self) -> bool:

        return False

    @property
    def supports_regional_comparison(self) -> bool:

        return False

    @property
    def lifecycle_co2e_compatible(self) -> bool:

        return False


# ==================================================
# 2. DOCUMENTED CEA BASELINE
# ==================================================

CEA_INDIA_FY_2025_26 = CarbonBaseline(

    baseline_id="cea-india-v22-fy2025-26",

    region=NATIONAL_GRID_REGION,

    source="Central Electricity Authority",

    source_url=CEA_SOURCE_URL,

    publication_title=(
        "CO2 Baseline Database for "
        "the Indian Power Sector"
    ),

    publication_version="22.0",

    publication_year=2026,

    publication_month=8,

    source_table="Table S, printed page 1",

    reporting_period_start=date(
        2025, 4, 1
    ),

    reporting_period_end_exclusive=date(
        2026, 4, 1
    ),

    # The publication specifies August 2026.
    # September 1 is a conservative availability
    # boundary because its exact release day
    # has not been established here.
    available_from=datetime(
        2026, 9, 1,
        tzinfo=timezone.utc,
    ),

    expires_at=BASELINE_EXPIRATION,

    original_factor_tco2_per_mwh=(
        Decimal("0.675")
    ),
)


# ==================================================
# 3. BASELINE SELECTION RESULT
# ==================================================

@dataclass(frozen=True, slots=True)
class CarbonBaselineSelection:

    requested_region: str

    baseline: CarbonBaseline

    evaluated_at: datetime

    geographical_match: str

    @property
    def uses_national_proxy(self) -> bool:

        return (
            self.geographical_match
            == "national_proxy"
        )

    @property
    def fallback_tier(self) -> int:

        return 4

    @property
    def scheduling_eligible(self) -> bool:

        # The annual national factor does not
        # provide meaningful hourly or regional
        # scheduling comparisons.
        return False


# ==================================================
# 4. SELECT AN ELIGIBLE BASELINE
# ==================================================

def select_static_baseline(
    region: str,
    as_of: datetime,
    *,
    allow_national_proxy: bool = False,
) -> CarbonBaselineSelection:

    """
    Select the documented baseline for an eligible region.

    National-to-regional substitution must be explicitly
    authorized. Unknown geographical regions are rejected.

    The baseline cannot be used before its publication
    availability boundary or after its policy expiration.

    This function never claims that annual CO2 data is
    equivalent to real-time lifecycle CO2e data.
    """

    if (
        not isinstance(region, str)
        or not region.strip()
    ):

        raise CarbonIntensityError(
            "Baseline region is required."
        )

    if type(allow_national_proxy) is not bool:

        raise CarbonIntensityError(
            "National proxy permission "
            "must be a boolean."
        )

    as_of = normalize_timestamp(as_of)

    baseline = CEA_INDIA_FY_2025_26

    if as_of < baseline.available_from:

        raise CarbonIntensityUnavailable(
            "Baseline was not available "
            "at the evaluation timestamp."
        )

    if as_of >= baseline.expires_at:

        raise CarbonIntensityUnavailable(
            "Static baseline has expired."
        )

    if region == baseline.region:

        geographical_match = "exact"

    elif region in BASELINE_PROXY_REGIONS:

        if not allow_national_proxy:

            raise CarbonIntensityUnavailable(
                "National baseline proxy "
                "has not been authorized."
            )

        geographical_match = "national_proxy"

    else:

        raise CarbonIntensityUnavailable(
            f"No documented baseline for {region}."
        )

    return CarbonBaselineSelection(

        requested_region=region,

        baseline=baseline,

        evaluated_at=as_of,

        geographical_match=geographical_match,
    )
