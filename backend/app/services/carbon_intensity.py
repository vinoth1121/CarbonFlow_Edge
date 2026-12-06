
"""
CarbonFlow-Edge carbon intensity data contract.

Milestone 5.13.1

Provider-independent validation of actual-period
average electricity carbon intensity signals.

No external API calls, database writes, fabricated
carbon values or scheduling actions are performed.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation


CARBON_INTENSITY_UNIT = "gCO2e/kWh"

SOUTHERN_INDIA_ZONE = "IN-SO"

LIVE_MAX_AGE = timedelta(hours=2)

CACHE_MAX_AGE = timedelta(hours=6)

MAX_CARBON_INTENSITY = Decimal("10000")


class CarbonIntensityError(ValueError):
    """Invalid carbon intensity signal."""


class CarbonIntensityUnavailable(LookupError):
    """No eligible carbon intensity signal available."""


# ==================================================
# 1. NUMERIC VALIDATION
# ==================================================

def normalize_intensity(value) -> Decimal:

    if isinstance(value, bool):

        raise CarbonIntensityError(
            "Boolean carbon intensity is invalid."
        )

    if not isinstance(
        value,
        (Decimal, str, int),
    ):

        raise CarbonIntensityError(
            "Carbon intensity must be a decimal, "
            "string or integer."
        )

    try:

        number = Decimal(value)

    except (
        InvalidOperation,
        ValueError,
        TypeError,
    ) as exc:

        raise CarbonIntensityError(
            "Invalid carbon intensity value."
        ) from exc

    if not number.is_finite():

        raise CarbonIntensityError(
            "Carbon intensity must be finite."
        )

    if not (
        Decimal("0")
        <= number
        <= MAX_CARBON_INTENSITY
    ):

        raise CarbonIntensityError(
            "Carbon intensity is outside the "
            "accepted application range."
        )

    return number


# ==================================================
# 2. TIMESTAMP VALIDATION
# ==================================================

def normalize_timestamp(value) -> datetime:

    if isinstance(value, str):

        try:

            value = datetime.fromisoformat(
                value.replace("Z", "+00:00")
            )

        except ValueError as exc:

            raise CarbonIntensityError(
                "Invalid carbon signal timestamp."
            ) from exc

    if (
        not isinstance(value, datetime)

        or value.tzinfo is None

        or value.utcoffset() is None
    ):

        raise CarbonIntensityError(
            "Timezone-aware timestamp required."
        )

    return value.astimezone(
        timezone.utc
    )


# ==================================================
# 3. CARBON SIGNAL DATA CONTRACT
# ==================================================

@dataclass(frozen=True, slots=True)
class CarbonIntensitySignal:

    region: str

    source: str

    carbon_intensity_gco2e_per_kwh: Decimal

    data_timestamp: datetime

    fetched_at: datetime

    is_estimated: bool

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
                "Carbon signal region is required."
            )

        if (
            not isinstance(self.source, str)

            or not self.source.strip()
        ):

            raise CarbonIntensityError(
                "Carbon signal source is required."
            )

        if type(self.is_estimated) is not bool:

            raise CarbonIntensityError(
                "Explicit estimation status required."
            )

        if self.unit != CARBON_INTENSITY_UNIT:

            raise CarbonIntensityError(
                "Unsupported carbon intensity unit."
            )

        if self.intensity_type != "average":

            raise CarbonIntensityError(
                "Only average carbon intensity "
                "is supported by this contract."
            )

        if self.emission_factor_type != "lifecycle":

            raise CarbonIntensityError(
                "Unsupported emission factor type."
            )

        if self.accounting_basis != "consumption":

            raise CarbonIntensityError(
                "Unsupported carbon accounting basis."
            )

        if self.temporal_granularity not in (
            "5_minutes",
            "15_minutes",
            "hourly",
        ):

            raise CarbonIntensityError(
                "Unsupported temporal granularity."
            )

        intensity = normalize_intensity(
            self.carbon_intensity_gco2e_per_kwh
        )

        data_timestamp = normalize_timestamp(
            self.data_timestamp
        )

        fetched_at = normalize_timestamp(
            self.fetched_at
        )

        if data_timestamp > fetched_at:

            raise CarbonIntensityError(
                "Actual-period carbon data cannot "
                "have a future timestamp."
            )

        object.__setattr__(
            self,
            "carbon_intensity_gco2e_per_kwh",
            intensity,
        )

        object.__setattr__(
            self,
            "data_timestamp",
            data_timestamp,
        )

        object.__setattr__(
            self,
            "fetched_at",
            fetched_at,
        )

    @property
    def data_quality(self) -> str:

        if self.is_estimated:

            return "provider_estimated"

        return "provider_reported"


# ==================================================
# 4. FRESHNESS VALIDATION
# ==================================================

def signal_age(
    signal: CarbonIntensitySignal,
    as_of: datetime,
) -> timedelta:

    as_of = normalize_timestamp(as_of)

    if signal.fetched_at > as_of:

        raise CarbonIntensityError(
            "Signal was fetched after the "
            "evaluation timestamp."
        )

    return as_of - signal.data_timestamp


def require_fresh_signal(
    signal: CarbonIntensitySignal,
    expected_region: str,
    as_of: datetime,
    max_age: timedelta = LIVE_MAX_AGE,
) -> CarbonIntensitySignal:

    """
    Return the signal only if its region and age
    satisfy the requested selection policy.

    Age is evaluated from the provider data timestamp,
    not the time at which the HTTP request completed.
    """

    if signal.region != expected_region:

        raise CarbonIntensityError(
            "Carbon signal region mismatch."
        )

    if (
        not isinstance(max_age, timedelta)

        or max_age <= timedelta(0)
    ):

        raise CarbonIntensityError(
            "Invalid freshness policy."
        )

    age = signal_age(
        signal,
        as_of,
    )

    if age > max_age:

        raise CarbonIntensityUnavailable(
            "Carbon intensity signal is stale."
        )

    return signal
