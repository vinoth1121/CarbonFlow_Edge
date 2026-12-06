
"""
CarbonFlow-Edge carbon intensity cache.

Milestone 5.13.3

Features:
- Thread-safe regional carbon signal storage.
- Six-hour maximum cached signal age.
- Freshness validation before insertion.
- Protection against out-of-order observations.
- Duplicate and conflicting signal detection.
- Preservation of original signal provenance.
- No fabricated carbon intensity values.
- No external services or database writes.
"""

from datetime import datetime
from threading import RLock

from backend.app.services.carbon_intensity import (
    CACHE_MAX_AGE,
    LIVE_MAX_AGE,
    CarbonIntensityError,
    CarbonIntensitySignal,
    CarbonIntensityUnavailable,
    require_fresh_signal,
    normalize_timestamp,
)


class CarbonIntensityCache:
    """Thread-safe, process-local carbon intensity cache."""

    def __init__(self):

        self._signals: dict[
            str,
            CarbonIntensitySignal
        ] = {}

        self._lock = RLock()

    # ==================================================
    # 1. STORE A VALID CARBON SIGNAL
    # ==================================================

    def store(
        self,
        signal: CarbonIntensitySignal,
        as_of: datetime,
    ) -> bool:

        """
        Store a fresh carbon intensity signal.

        Return True when the cached signal changes.

        Return False for identical or older observations.

        Reject invalid, stale or conflicting signals.
        """

        if not isinstance(
            signal,
            CarbonIntensitySignal,
        ):

            raise CarbonIntensityError(
                "Invalid carbon signal object."
            )

        as_of = normalize_timestamp(as_of)

        require_fresh_signal(
            signal=signal,
            expected_region=signal.region,
            as_of=as_of,
            max_age=LIVE_MAX_AGE,
        )

        with self._lock:

            existing = self._signals.get(
                signal.region
            )

            if existing is not None:

                if signal == existing:

                    return False

                if (
                    signal.data_timestamp
                    < existing.data_timestamp
                ):

                    return False

                if (
                    signal.data_timestamp
                    == existing.data_timestamp
                ):

                    if (
                        signal.fetched_at
                        < existing.fetched_at
                    ):

                        return False

                    if (
                        signal.fetched_at
                        == existing.fetched_at
                    ):

                        raise CarbonIntensityError(
                            "Conflicting carbon signals "
                            "with identical timestamps."
                        )

            self._signals[signal.region] = signal

            return True

    # ==================================================
    # 2. RETRIEVE A VALID CACHED SIGNAL
    # ==================================================

    def get(
        self,
        region: str,
        as_of: datetime,
    ) -> CarbonIntensitySignal:

        """
        Retrieve the latest valid signal for a region.

        Cache age is measured from the original
        observation timestamp, not the insertion time.
        """

        if (
            not isinstance(region, str)
            or not region.strip()
        ):

            raise CarbonIntensityError(
                "Carbon signal region is required."
            )

        as_of = normalize_timestamp(as_of)

        with self._lock:

            signal = self._signals.get(region)

            if signal is None:

                raise CarbonIntensityUnavailable(
                    "No cached carbon signal "
                    f"available for {region}."
                )

            return require_fresh_signal(
                signal=signal,
                expected_region=region,
                as_of=as_of,
                max_age=CACHE_MAX_AGE,
            )

    # ==================================================
    # 3. CACHE INSPECTION
    # ==================================================

    def size(self) -> int:

        """Return the number of stored regional entries."""

        with self._lock:

            return len(self._signals)

    # ==================================================
    # 4. CACHE RESET
    # ==================================================

    def clear(self) -> None:

        """Remove all cached signals."""

        with self._lock:

            self._signals.clear()
