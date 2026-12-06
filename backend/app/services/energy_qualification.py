"""
CarbonFlow-Edge energy measurement qualification.

Milestone 5.14.8.2.3.2

Read-only assessment of stored measurement consistency,
observation completeness and recognized provenance.

Does not qualify prediction models or authorize execution.
"""

from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from decimal import Decimal, localcontext

from backend.app.core.database import SessionLocal
from backend.app.models.workload import Workload
from backend.app.models.workload_run import WorkloadRun

from backend.app.models.workload_energy_measurement import (
    WorkloadEnergyMeasurement,
)

from backend.app.services.workload_constraint_adapter import (
    validate_workload_id,
)


QUALIFICATION_POLICY = "energy_measurement_screening_v1"

# Account for persisted database precision.
ENERGY_TOLERANCE = Decimal("0.000002")
DURATION_TOLERANCE = Decimal("0.002")
TIMESTAMP_TOLERANCE = Decimal("1")

ENERGY_FIELDS = (
    "observed_energy_joules",
    "observed_average_power_watts",
    "first_counter_joules",
    "last_counter_joules",
    "execution_duration_seconds",
    "observed_duration_seconds",
    "coverage_percent",
    "largest_sample_gap_seconds",
    "unobserved_start_seconds",
    "unobserved_end_seconds",
)

# Recognized stored metadata, not authenticated provenance.
SUPPORTED_PROVENANCE = (
    "Kepler / Intel RAPL",
    "observed_counter_delta",
    "attributed_cpu_package",
    "package",
)

MODEL_BLOCKERS = (
    "repeatability_not_established",
    "independent_model_validation_not_completed",
    "measurement_uncertainty_not_quantified",
)


class EnergyQualificationNotFound(LookupError):
    """Measurement or required relationship unavailable."""


@dataclass(frozen=True, slots=True)
class EnergyQualificationResult:

    measurement_id: str
    workload_run_id: str
    workload_id: str
    node_name: str
    execution_profile: str
    energy_scope: str

    policy: str

    measurement_consistent: bool
    recognized_provenance: bool
    full_observation_coverage: bool
    run_successful: bool

    observed_energy_joules: Decimal | None
    coverage_percent: Decimal | None
    recalculated_energy_joules: Decimal | None
    recalculated_average_power_watts: Decimal | None
    recalculated_coverage_percent: Decimal | None

    consistency_errors: tuple[str, ...]
    qualification_blockers: tuple[str, ...]

    @property
    def usable_for_observed_cpu_research(self) -> bool:

        return (
            self.measurement_consistent
            and self.recognized_provenance
            and self.run_successful
            and "measurement_contains_extrapolation"
            not in self.qualification_blockers
        )

    @property
    def provenance_authenticated(self) -> bool:
        return False

    @property
    def energy_model_qualified(self) -> bool:
        return False

    @property
    def execution_authorized(self) -> bool:
        return False

    @property
    def blocker_count(self) -> int:
        return len(self.qualification_blockers)


# ==================================================
# 1. SAFE NUMERIC AND TIMESTAMP HANDLING
# ==================================================

def finite_decimal(value) -> Decimal:

    # ORM Numeric columns should return Decimal.
    # Integers are also accepted for isolated tests.
    # Reject booleans, floating-point values and strings.

    if type(value) not in (Decimal, int):
        raise ValueError("Invalid stored numeric type.")

    result = Decimal(value)

    if not result.is_finite():
        raise ValueError("Non-finite stored numeric value.")

    if result < 0:
        raise ValueError("Negative stored numeric value.")

    return result


def utc_timestamp(value) -> datetime:

    if not isinstance(value, datetime):
        raise ValueError("Invalid stored timestamp.")

    if value.tzinfo is None:

        # Existing MySQL timestamps use naive UTC.
        return value.replace(tzinfo=timezone.utc)

    if value.utcoffset() is None:
        raise ValueError("Invalid timezone.")

    return value.astimezone(timezone.utc)


def duration_decimal(delta: timedelta) -> Decimal:

    return (
        Decimal(delta.days * 86400 + delta.seconds)
        + Decimal(delta.microseconds) / Decimal("1000000")
    )


# ==================================================
# 2. MEASUREMENT QUALIFICATION
# ==================================================

def assess_energy_measurement(
    measurement: WorkloadEnergyMeasurement,
    run: WorkloadRun,
    workload: Workload,
) -> EnergyQualificationResult:

    if not isinstance(
        measurement,
        WorkloadEnergyMeasurement,
    ):
        raise ValueError("Expected an energy measurement.")

    if not isinstance(run, WorkloadRun):
        raise ValueError("Expected a workload run.")

    if not isinstance(workload, Workload):
        raise ValueError("Expected a workload.")

    errors = []
    blockers = []

    values = {}

    recalculated_energy = None
    recalculated_power = None
    recalculated_coverage = None

    full_coverage = False

    # ----------------------------------------------
    # A. Stored relationship checks
    # ----------------------------------------------

    if measurement.workload_run_id != run.id:
        errors.append("measurement_run_mismatch")

    if run.workload_id != workload.id:
        errors.append("run_workload_mismatch")

    if measurement.namespace != run.namespace:
        errors.append("namespace_mismatch")

    for field in (
        "id",
        "workload_run_id",
        "pod_uid",
        "pod_name",
        "namespace",
        "node_name",
        "source",
        "measurement_method",
        "energy_scope",
        "energy_zone",
    ):

        value = getattr(measurement, field)

        if not isinstance(value, str) or not value.strip():

            errors.append(
                "invalid_metadata:" + field
            )

    # ----------------------------------------------
    # B. Numeric validation
    # ----------------------------------------------

    for field in ENERGY_FIELDS:

        try:

            values[field] = finite_decimal(
                getattr(measurement, field)
            )

        except ValueError:

            errors.append(
                "invalid_numeric:" + field
            )

    if (
        type(measurement.sample_count) is not int
        or measurement.sample_count < 2
    ):
        errors.append("invalid_sample_count")

    if type(measurement.extrapolated) is not bool:
        errors.append("invalid_extrapolation_flag")

    # ----------------------------------------------
    # C. Arithmetic consistency
    # ----------------------------------------------

    if len(values) == len(ENERGY_FIELDS):

        energy = values["observed_energy_joules"]
        power = values["observed_average_power_watts"]

        first = values["first_counter_joules"]
        last = values["last_counter_joules"]

        execution = values["execution_duration_seconds"]
        observed = values["observed_duration_seconds"]

        coverage = values["coverage_percent"]
        gap = values["largest_sample_gap_seconds"]

        unobserved_start = values["unobserved_start_seconds"]
        unobserved_end = values["unobserved_end_seconds"]

        with localcontext() as context:

            context.prec = 40

            if last < first:

                errors.append("counter_order_invalid")

            else:

                recalculated_energy = last - first

                if abs(
                    energy - recalculated_energy
                ) > ENERGY_TOLERANCE:

                    errors.append("energy_delta_mismatch")

            if (
                execution <= 0
                or observed <= 0
                or observed > execution
            ):

                errors.append("duration_range_invalid")

            else:

                if abs(
                    execution
                    - observed
                    - unobserved_start
                    - unobserved_end
                ) > DURATION_TOLERANCE:

                    errors.append(
                        "observation_duration_balance_mismatch"
                    )

                recalculated_power = energy / observed

                # Numeric durations are rounded to 3 decimals.
                # Propagate their rounding into power tolerance.

                rounding = Decimal("0.0005")

                lower_duration = observed - rounding

                if lower_duration > 0:

                    power_tolerance = (
                        Decimal("0.000001")
                        + ENERGY_TOLERANCE / lower_duration
                        + (
                            energy * rounding
                            / (observed * lower_duration)
                        )
                    )

                    if abs(
                        power - recalculated_power
                    ) > power_tolerance:

                        errors.append("average_power_mismatch")

                recalculated_coverage = (
                    observed / execution * Decimal("100")
                )

                # Coverage is stored to 2 decimal places.
                # Include uncertainty from rounded durations.

                coverage_tolerance = (
                    Decimal("0.005")
                    + Decimal("0.100") / execution
                )

                if abs(
                    coverage - recalculated_coverage
                ) > coverage_tolerance:

                    errors.append("coverage_mismatch")

                if not Decimal("0") < coverage <= Decimal("100"):

                    errors.append("coverage_range_invalid")

                if gap <= 0 or gap > observed:

                    errors.append("sample_gap_invalid")

                elif (
                    type(measurement.sample_count) is int
                    and measurement.sample_count >= 2
                ):

                    average_gap = (
                        observed
                        / Decimal(measurement.sample_count - 1)
                    )

                    if gap + DURATION_TOLERANCE < average_gap:

                        errors.append(
                            "largest_gap_below_average_gap"
                        )

                # A rounded 100% alone is not sufficient.
                full_coverage = (
                    coverage == Decimal("100")
                    and observed == execution
                    and unobserved_start == 0
                    and unobserved_end == 0
                )

    # ----------------------------------------------
    # D. Timestamp consistency
    # ----------------------------------------------

    try:

        started = utc_timestamp(measurement.started_at)

        finished = utc_timestamp(measurement.finished_at)

        created = utc_timestamp(measurement.created_at)

        run_started = utc_timestamp(run.started_at)

        run_finished = utc_timestamp(run.finished_at)

        if finished <= started or created < finished:

            errors.append("measurement_timestamp_order_invalid")

        if run_finished <= run_started:

            errors.append("run_timestamp_order_invalid")

        if started < run_started or finished > run_finished:

            errors.append("measurement_outside_run")

        if "execution_duration_seconds" in values:

            timestamp_duration = duration_decimal(
                finished - started
            )

            if abs(
                timestamp_duration
                - values["execution_duration_seconds"]
            ) > TIMESTAMP_TOLERANCE:

                errors.append("timestamp_duration_mismatch")

    except (ValueError, TypeError, OverflowError):

        errors.append("invalid_timestamp")

    # ----------------------------------------------
    # E. Provenance and completeness screening
    # ----------------------------------------------

    recognized = (
        measurement.source,
        measurement.measurement_method,
        measurement.energy_scope,
        measurement.energy_zone,
    ) == SUPPORTED_PROVENANCE

    if not recognized:

        blockers.append(
            "unsupported_measurement_provenance"
        )

    if measurement.energy_scope != "whole_device":

        blockers.append(
            "whole_device_energy_not_measured"
        )

    else:

        # No whole-device measurement source has yet
        # been implemented or independently validated.

        blockers.append(
            "whole_device_measurement_not_supported"
        )

    if not full_coverage:

        blockers.append(
            "incomplete_observation_coverage"
        )

    if measurement.extrapolated is True:

        blockers.append(
            "measurement_contains_extrapolation"
        )

    run_successful = run.status == "succeeded"

    if not run_successful:

        blockers.append(
            "workload_run_not_successful"
        )

    if errors:

        blockers.append(
            "measurement_consistency_failed"
        )

    blockers.extend(MODEL_BLOCKERS)

    return EnergyQualificationResult(

        measurement_id=measurement.id,

        workload_run_id=run.id,

        workload_id=workload.id,

        node_name=measurement.node_name,

        execution_profile=run.execution_profile,

        energy_scope=measurement.energy_scope,

        policy=QUALIFICATION_POLICY,

        measurement_consistent=not errors,

        recognized_provenance=recognized,

        full_observation_coverage=(
            full_coverage and not errors
        ),

        run_successful=run_successful,

        observed_energy_joules=values.get(
            "observed_energy_joules"
        ),

        coverage_percent=values.get(
            "coverage_percent"
        ),

        recalculated_energy_joules=recalculated_energy,

        recalculated_average_power_watts=recalculated_power,

        recalculated_coverage_percent=recalculated_coverage,

        consistency_errors=tuple(errors),

        qualification_blockers=tuple(blockers),
    )


# ==================================================
# 3. READ-ONLY DATABASE LOOKUP
# ==================================================

def read_energy_qualification(
    measurement_id: str,
) -> EnergyQualificationResult:

    measurement_id = validate_workload_id(
        measurement_id
    )

    with SessionLocal() as db:

        measurement = db.get(
            WorkloadEnergyMeasurement,
            measurement_id,
        )

        if measurement is None:

            raise EnergyQualificationNotFound(
                "Energy measurement not found."
            )

        run = db.get(
            WorkloadRun,
            measurement.workload_run_id,
        )

        if run is None:

            raise EnergyQualificationNotFound(
                "Associated workload run not found."
            )

        workload = db.get(
            Workload,
            run.workload_id,
        )

        if workload is None:

            raise EnergyQualificationNotFound(
                "Associated workload not found."
            )

        return assess_energy_measurement(
            measurement,
            run,
            workload,
        )
