
"""
CarbonFlow-Edge carbon intensity cache tests.

All signals are synthetic test fixtures.

No external API, production database or Kubernetes
resources are accessed.
"""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from backend.app.services.carbon_intensity import (
    CACHE_MAX_AGE,
    LIVE_MAX_AGE,
    CarbonIntensityError,
    CarbonIntensitySignal,
    CarbonIntensityUnavailable,
)

from backend.app.services.carbon_cache import (
    CarbonIntensityCache,
)


@pytest.fixture
def cache():

    return CarbonIntensityCache()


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
            12, 0,
            tzinfo=timezone.utc,
        ),

        fetched_at=datetime(
            2026, 11, 24,
            12, 30,
            tzinfo=timezone.utc,
        ),

        is_estimated=False,
    )


# ==================================================
# 1. VALID CACHE INSERTION
# ==================================================

def test_store_and_retrieve(cache, signal):

    assert cache.store(
        signal,
        signal.fetched_at,
    ) is True

    assert cache.get(
        "IN-SO",
        signal.fetched_at,
    ) == signal

    assert cache.size() == 1


# ==================================================
# 2. EMPTY CACHE
# ==================================================

def test_empty_cache(cache, signal):

    with pytest.raises(
        CarbonIntensityUnavailable
    ):

        cache.get(
            "IN-SO",
            signal.fetched_at,
        )


# ==================================================
# 3. REGION ISOLATION
# ==================================================

def test_region_isolation(cache, signal):

    northern = replace(

        signal,

        region="IN-NO",

        carbon_intensity_gco2e_per_kwh=(
            Decimal("700")
        ),
    )

    cache.store(
        signal,
        signal.fetched_at,
    )

    cache.store(
        northern,
        northern.fetched_at,
    )

    assert cache.size() == 2

    assert cache.get(
        "IN-SO",
        signal.fetched_at,
    ) == signal

    assert cache.get(
        "IN-NO",
        northern.fetched_at,
    ) == northern


# ==================================================
# 4. SIX-HOUR EXPIRATION BOUNDARY
# ==================================================

def test_cache_expiration_boundary(cache, signal):

    cache.store(
        signal,
        signal.fetched_at,
    )

    boundary = (
        signal.data_timestamp + CACHE_MAX_AGE
    )

    assert cache.get(
        "IN-SO",
        boundary,
    ) == signal

    with pytest.raises(
        CarbonIntensityUnavailable
    ):

        cache.get(
            "IN-SO",
            boundary + timedelta(seconds=1),
        )


# ==================================================
# 5. REJECT STALE INSERTION
# ==================================================

def test_stale_signal_not_stored(cache, signal):

    expired = (
        signal.data_timestamp
        + LIVE_MAX_AGE
        + timedelta(seconds=1)
    )

    with pytest.raises(
        CarbonIntensityUnavailable
    ):

        cache.store(
            signal,
            expired,
        )

    assert cache.size() == 0


# ==================================================
# 6. NEWER SIGNAL REPLACES OLDER SIGNAL
# ==================================================

def test_newer_signal_replaces_existing(
    cache,
    signal,
):

    cache.store(
        signal,
        signal.fetched_at,
    )

    newer = replace(

        signal,

        data_timestamp=(
            signal.data_timestamp
            + timedelta(hours=1)
        ),

        fetched_at=(
            signal.fetched_at
            + timedelta(hours=1)
        ),

        carbon_intensity_gco2e_per_kwh=(
            Decimal("400")
        ),
    )

    assert cache.store(
        newer,
        newer.fetched_at,
    ) is True

    assert cache.get(
        "IN-SO",
        newer.fetched_at,
    ) == newer

    assert cache.size() == 1


# ==================================================
# 7. OUT-OF-ORDER SIGNAL PROTECTION
# ==================================================

def test_older_signal_cannot_overwrite(
    cache,
    signal,
):

    cache.store(
        signal,
        signal.fetched_at,
    )

    older = replace(

        signal,

        data_timestamp=(
            signal.data_timestamp
            - timedelta(minutes=30)
        ),

        fetched_at=(
            signal.fetched_at
            + timedelta(minutes=15)
        ),

        carbon_intensity_gco2e_per_kwh=(
            Decimal("900")
        ),
    )

    assert cache.store(
        older,
        older.fetched_at,
    ) is False

    assert cache.get(
        "IN-SO",
        older.fetched_at,
    ) == signal


# ==================================================
# 8. IDENTICAL SIGNAL REUSE
# ==================================================

def test_identical_signal_ignored(cache, signal):

    assert cache.store(
        signal,
        signal.fetched_at,
    ) is True

    assert cache.store(
        signal,
        signal.fetched_at,
    ) is False

    assert cache.size() == 1


# ==================================================
# 9. CONFLICTING SIGNAL DETECTION
# ==================================================

def test_conflicting_signal_rejected(cache, signal):

    cache.store(
        signal,
        signal.fetched_at,
    )

    conflicting = replace(

        signal,

        carbon_intensity_gco2e_per_kwh=(
            Decimal("700")
        ),
    )

    with pytest.raises(
        CarbonIntensityError
    ):

        cache.store(
            conflicting,
            conflicting.fetched_at,
        )

    assert cache.get(
        "IN-SO",
        signal.fetched_at,
    ) == signal


# ==================================================
# 10. PROVIDER CORRECTION WITH LATER FETCH
# ==================================================

def test_later_provider_correction(cache, signal):

    cache.store(
        signal,
        signal.fetched_at,
    )

    corrected = replace(

        signal,

        fetched_at=(
            signal.fetched_at
            + timedelta(minutes=15)
        ),

        carbon_intensity_gco2e_per_kwh=(
            Decimal("480")
        ),
    )

    assert cache.store(
        corrected,
        corrected.fetched_at,
    ) is True

    assert cache.get(
        "IN-SO",
        corrected.fetched_at,
    ) == corrected


# ==================================================
# 11. PRESERVE ESTIMATION PROVENANCE
# ==================================================

def test_estimated_signal_provenance(cache, signal):

    estimated = replace(
        signal,
        is_estimated=True,
    )

    cache.store(
        estimated,
        estimated.fetched_at,
    )

    result = cache.get(
        "IN-SO",
        estimated.fetched_at,
    )

    assert result.is_estimated is True

    assert result.data_quality == (
        "provider_estimated"
    )

    assert result.source == "test_fixture"

    assert result.data_timestamp == (
        estimated.data_timestamp
    )


# ==================================================
# 12. CACHE RESET
# ==================================================

def test_clear_cache(cache, signal):

    cache.store(
        signal,
        signal.fetched_at,
    )

    cache.clear()

    assert cache.size() == 0

    with pytest.raises(
        CarbonIntensityUnavailable
    ):

        cache.get(
            "IN-SO",
            signal.fetched_at,
        )
