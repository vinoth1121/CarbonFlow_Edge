
"""
CarbonFlow-Edge four-tier carbon intensity fallback.

Milestone 5.13.6

Priority:
    1. Fresh actual-period provider signal.
    2. Cached actual-period provider signal.
    3. Eligible carbon intensity forecast.
    4. Documented static carbon baseline.

Preserves provenance, original units and failure history.

This service does not perform network requests,
database writes or workload scheduling actions.
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Iterable

from backend.app.services.carbon_intensity import (
    CarbonIntensityError,
    CarbonIntensityUnavailable,
    CarbonIntensitySignal,
    LIVE_MAX_AGE,
    normalize_timestamp,
    require_fresh_signal,
)

from backend.app.services.carbon_cache import (
    CarbonIntensityCache,
)

from backend.app.services.carbon_forecast import (
    CarbonIntensityForecast,
    select_forecast,
)

from backend.app.services.carbon_baseline import (
    CarbonBaselineSelection,
    select_static_baseline,
)


# ==================================================
# 1. FALLBACK DATA TYPES
# ==================================================

CarbonSignal = (
    CarbonIntensitySignal
    | CarbonIntensityForecast
    | CarbonBaselineSelection
)


@dataclass(frozen=True, slots=True)
class FallbackAttempt:

    tier: int
    status: str
    reason: str


@dataclass(frozen=True, slots=True)
class CarbonFallbackResult:

    requested_region: str

    evaluated_at: datetime

    tier: int | None

    signal: CarbonSignal | None

    attempts: tuple[FallbackAttempt, ...]

    @property
    def available(self) -> bool:

        return self.signal is not None

    @property
    def selection_kind(self) -> str:

        return {
            1: "live",
            2: "cache",
            3: "forecast",
            4: "static_baseline",
            None: "unavailable",
        }[self.tier]

    @property
    def source(self) -> str | None:

        if self.signal is None:
            return None

        if isinstance(
            self.signal,
            CarbonBaselineSelection,
        ):
            return self.signal.baseline.source

        return self.signal.source

    @property
    def source_region(self) -> str | None:

        if self.signal is None:
            return None

        if isinstance(
            self.signal,
            CarbonBaselineSelection,
        ):
            return self.signal.baseline.region

        return self.signal.region

    @property
    def carbon_intensity(self) -> Decimal | None:

        if self.signal is None:
            return None

        if isinstance(
            self.signal,
            CarbonBaselineSelection,
        ):
            return (
                self.signal.baseline
                .carbon_intensity_gco2_per_kwh
            )

        return (
            self.signal
            .carbon_intensity_gco2e_per_kwh
        )

    @property
    def unit(self) -> str | None:

        if self.signal is None:
            return None

        if isinstance(
            self.signal,
            CarbonBaselineSelection,
        ):
            return self.signal.baseline.unit

        return self.signal.unit

    @property
    def data_quality(self) -> str | None:

        if self.signal is None:
            return None

        if isinstance(
            self.signal,
            CarbonBaselineSelection,
        ):
            return self.signal.baseline.data_quality

        return self.signal.data_quality

    @property
    def is_estimated(self) -> bool | None:

        if self.signal is None:
            return None

        if isinstance(
            self.signal,
            CarbonBaselineSelection,
        ):
            return self.signal.baseline.is_estimated

        return self.signal.is_estimated

    @property
    def lifecycle_co2e_compatible(self) -> bool:

        return self.tier in (1, 2, 3)

    @property
    def advisory_eligible(self) -> bool:

        return self.tier in (1, 2, 3)

    @property
    def scheduling_eligible(self) -> bool:

        # Conservative initial policy:
        # only fresh provider-reported actuals pass
        # this preliminary signal eligibility check.
        #
        # This is not authorization to execute,
        # migrate or delay any workload.

        return (
            self.tier == 1
            and self.is_estimated is False
        )


# ==================================================
# 2. FOUR-TIER FALLBACK ENGINE
# ==================================================

class CarbonFallbackEngine:

    def __init__(
        self,
        cache: CarbonIntensityCache | None = None,
    ):

        if (
            cache is not None
            and not isinstance(
                cache,
                CarbonIntensityCache,
            )
        ):
            raise CarbonIntensityError(
                "Invalid carbon cache object."
            )

        self.cache = (
            cache
            if cache is not None
            else CarbonIntensityCache()
        )

    def resolve(
        self,
        region: str,
        as_of: datetime,
        *,
        live_signal: CarbonIntensitySignal | None = None,
        forecasts: Iterable[
            CarbonIntensityForecast
        ] = (),
        allow_national_proxy: bool = False,
    ) -> CarbonFallbackResult:

        """
        Resolve the best available current carbon signal.

        Provider retrieval happens outside this service.

        The caller must supply an evaluation timestamp
        after the live signal has been retrieved.

        Only expected data-validation and availability
        failures are handled as fallback conditions.
        Unexpected programming errors are not swallowed.
        """

        if (
            not isinstance(region, str)
            or not region.strip()
        ):
            raise CarbonIntensityError(
                "Carbon fallback region is required."
            )

        if type(allow_national_proxy) is not bool:
            raise CarbonIntensityError(
                "National proxy permission "
                "must be a boolean."
            )

        as_of = normalize_timestamp(as_of)

        attempts: list[FallbackAttempt] = []

        def record(tier, status, reason):

            attempts.append(
                FallbackAttempt(
                    tier=tier,
                    status=status,
                    reason=reason,
                )
            )

        def selected(tier, signal, reason):

            record(tier, "selected", reason)

            return CarbonFallbackResult(
                requested_region=region,
                evaluated_at=as_of,
                tier=tier,
                signal=signal,
                attempts=tuple(attempts),
            )

        # ==============================================
        # TIER 1: FRESH LIVE CARBON SIGNAL
        # ==============================================

        if live_signal is None:

            record(
                1,
                "unavailable",
                "live_signal_not_supplied",
            )

        else:

            try:

                if not isinstance(
                    live_signal,
                    CarbonIntensitySignal,
                ):
                    raise CarbonIntensityError(
                        "Invalid live signal object."
                    )

                require_fresh_signal(
                    signal=live_signal,
                    expected_region=region,
                    as_of=as_of,
                    max_age=LIVE_MAX_AGE,
                )

                # Preserve valid actual-period data.
                self.cache.store(
                    live_signal,
                    as_of,
                )

                cached = self.cache.get(
                    region,
                    as_of,
                )

                # Do not select an older provider
                # observation over newer cached data.
                if cached == live_signal:

                    return selected(
                        1,
                        live_signal,
                        "fresh_live_signal",
                    )

                record(
                    1,
                    "rejected",
                    "live_signal_superseded_by_cache",
                )

            except CarbonIntensityUnavailable:

                record(
                    1,
                    "unavailable",
                    "live_signal_stale_or_unavailable",
                )

            except CarbonIntensityError:

                record(
                    1,
                    "rejected",
                    "live_signal_invalid_or_conflicting",
                )

        # ==============================================
        # TIER 2: CACHED CARBON SIGNAL
        # ==============================================

        try:

            cached = self.cache.get(
                region,
                as_of,
            )

            return selected(
                2,
                cached,
                "valid_cached_signal",
            )

        except CarbonIntensityUnavailable:

            record(
                2,
                "unavailable",
                "cache_empty_or_expired",
            )

        except CarbonIntensityError:

            record(
                2,
                "rejected",
                "cached_signal_invalid",
            )

        # ==============================================
        # TIER 3: FORECAST CARBON SIGNAL
        # ==============================================

        try:

            forecast = select_forecast(
                forecasts=forecasts,
                region=region,
                target_at=as_of,
                as_of=as_of,
            )

            return selected(
                3,
                forecast,
                "eligible_current_interval_forecast",
            )

        except CarbonIntensityUnavailable:

            record(
                3,
                "unavailable",
                "no_eligible_forecast",
            )

        except CarbonIntensityError:

            record(
                3,
                "rejected",
                "forecast_invalid_or_conflicting",
            )

        # ==============================================
        # TIER 4: DOCUMENTED STATIC BASELINE
        # ==============================================

        try:

            baseline = select_static_baseline(
                region=region,
                as_of=as_of,
                allow_national_proxy=(
                    allow_national_proxy
                ),
            )

            return selected(
                4,
                baseline,
                "documented_static_baseline",
            )

        except CarbonIntensityUnavailable:

            record(
                4,
                "unavailable",
                "baseline_unavailable_or_unauthorized",
            )

        except CarbonIntensityError:

            record(
                4,
                "rejected",
                "baseline_invalid",
            )

        # ==============================================
        # ALL TIERS UNAVAILABLE
        # ==============================================

        return CarbonFallbackResult(
            requested_region=region,
            evaluated_at=as_of,
            tier=None,
            signal=None,
            attempts=tuple(attempts),
        )
