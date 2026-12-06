
"""
CarbonFlow-Edge persistent workload energy measurements.

Features:
- Verified Kubernetes execution identity.
- Genuine Prometheus energy telemetry.
- Measurement quality validation.
- Decimal-safe response serialization.
- Transaction-protected database persistence.
- Duplicate measurement prevention.
- Backward-compatible collection functions.
- Backward-compatible response fields.
"""

from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from backend.app.core.database import SessionLocal
from backend.app.models.workload_run import WorkloadRun
from backend.app.models.workload_energy_measurement import (
    WorkloadEnergyMeasurement,
)
from backend.app.services.execution_lookup import (
    get_verified_run_pod,
)
from backend.app.services.energy_attribution import (
    get_pod_energy,
)

from backend.app.services.benchmark_resource_profiles import (
    is_benchmark_resource_profile,
)


ENERGY_PROFILE = "energy-benchmark"


class EnergyPersistenceError(ValueError):
    """Invalid or conflicting energy measurement."""


# ==================================================
# 1. TIMESTAMP AND NUMBER NORMALIZATION
# ==================================================

def normalize_utc(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(
            value.replace("Z", "+00:00")
        )

    if (
        not isinstance(value, datetime)
        or value.tzinfo is None
        or value.utcoffset() is None
    ):
        raise EnergyPersistenceError(
            "Timezone-aware timestamp required."
        )

    return value.astimezone(
        timezone.utc
    ).replace(tzinfo=None)


def decimal_value(value):
    result = Decimal(str(value))

    if not result.is_finite():
        raise EnergyPersistenceError(
            "Non-finite energy measurement."
        )

    return result


def decimal_string(value):
    """
    Serialize decimal values without converting them
    into binary floating-point numbers.

    Remove insignificant trailing zeros so newly
    inserted and reused measurements have consistent
    decimal-string representations.
    """

    number = decimal_value(value)

    if number == 0:
        return "0"

    result = format(number, "f")

    if "." in result:
        result = result.rstrip("0").rstrip(".")

    return result


# ==================================================
# 2. EXECUTION VALIDATION
# ==================================================

def validate_run(run):
    if run is None:
        raise LookupError(
            "Workload execution not found."
        )

    if not is_benchmark_resource_profile(run.execution_profile):
        raise EnergyPersistenceError(
            "Execution is not an energy benchmark."
        )

    if run.status != "succeeded":
        raise EnergyPersistenceError(
            "Execution must be successful."
        )

    if not run.kubernetes_uid:
        raise EnergyPersistenceError(
            "Kubernetes Job UID is missing."
        )

    if run.namespace != "carbonflow-jobs":
        raise EnergyPersistenceError(
            "Unexpected workload namespace."
        )


def snapshot_run(run):
    return SimpleNamespace(
        id=run.id,
        workload_id=run.workload_id,
        attempt=run.attempt,
        namespace=run.namespace,
        job_name=run.job_name,
        kubernetes_uid=run.kubernetes_uid,
        execution_profile=run.execution_profile,
        status=run.status,
    )


# ==================================================
# 3. BACKWARD-COMPATIBLE MEASUREMENT RESPONSE
# ==================================================

def measurement_result(measurement, reused):
    return {
        "measurement_id": measurement.id,
        "workload_run_id": measurement.workload_run_id,
        "pod_uid": measurement.pod_uid,
        "pod_name": measurement.pod_name,
        "namespace": measurement.namespace,
        "node_name": measurement.node_name,
        "source": measurement.source,

        "measurement_method": (
            measurement.measurement_method
        ),

        "energy_scope": measurement.energy_scope,
        "energy_zone": measurement.energy_zone,

        "observed_energy_joules": decimal_string(
            measurement.observed_energy_joules
        ),

        "observed_average_power_watts": decimal_string(
            measurement.observed_average_power_watts
        ),

        "coverage_percent": decimal_string(
            measurement.coverage_percent
        ),

        "sample_count": measurement.sample_count,
        "extrapolated": measurement.extrapolated,
        "persisted": True,
        "created": not reused,
        "reused_measurement": reused,
        "reused_existing": reused,
    }


# ==================================================
# 4. ENERGY REPORT VALIDATION
# ==================================================

def validate_energy_report(identity, report):
    expected = {
        "pod_uid": identity.pod_uid,
        "pod_name": identity.pod_name,
        "namespace": identity.namespace,
        "node": identity.node_name,
        "source": "Kepler / Intel RAPL",
        "method": "observed_counter_delta",
        "energy_scope": "attributed_cpu_package",
        "energy_zone": "package",
    }

    for field, value in expected.items():
        if report.get(field) != value:
            raise EnergyPersistenceError(
                f"Energy report mismatch: {field}"
            )

    if identity.container_name != ENERGY_PROFILE:
        raise EnergyPersistenceError(
            "Unexpected benchmark container."
        )

    if (
        identity.phase != "Succeeded"
        or identity.exit_code != 0
    ):
        raise EnergyPersistenceError(
            "Benchmark container did not finish successfully."
        )

    started = normalize_utc(identity.started_at)
    finished = normalize_utc(identity.finished_at)

    if normalize_utc(report["started_at"]) != started:
        raise EnergyPersistenceError(
            "Energy report start timestamp mismatch."
        )

    if normalize_utc(report["finished_at"]) != finished:
        raise EnergyPersistenceError(
            "Energy report finish timestamp mismatch."
        )

    if report.get("extrapolated") is not False:
        raise EnergyPersistenceError(
            "Extrapolated energy is not permitted."
        )

    if report.get("counter_resets") != 0:
        raise EnergyPersistenceError(
            "Energy counter reset detected."
        )

    duration = decimal_value(
        report["execution_duration_seconds"]
    )

    observed = decimal_value(
        report["observed_duration_seconds"]
    )

    coverage = decimal_value(
        report["coverage_percent"]
    )

    gap = decimal_value(
        report["largest_sample_gap_seconds"]
    )

    energy = decimal_value(
        report["observed_energy_joules"]
    )

    power = decimal_value(
        report["observed_average_power_watts"]
    )

    first = decimal_value(
        report["first_counter_joules"]
    )

    last = decimal_value(
        report["last_counter_joules"]
    )

    start_gap = decimal_value(
        report["unobserved_start_seconds"]
    )

    end_gap = decimal_value(
        report["unobserved_end_seconds"]
    )

    samples = report["sample_count"]

    actual_duration = Decimal(
        str((finished - started).total_seconds())
    )

    if not 0 < duration <= 3600:
        raise EnergyPersistenceError(
            "Invalid execution duration."
        )

    if abs(
        duration - actual_duration
    ) > Decimal("0.001"):
        raise EnergyPersistenceError(
            "Execution duration mismatch."
        )

    if not 0 < observed <= duration:
        raise EnergyPersistenceError(
            "Invalid observed duration."
        )

    if not 80 <= coverage <= 100:
        raise EnergyPersistenceError(
            "Insufficient measurement coverage."
        )

    if not 0 < gap <= min(Decimal("30"), observed):
        raise EnergyPersistenceError(
            "Invalid telemetry sample gap."
        )

    if type(samples) is not int or samples < 4:
        raise EnergyPersistenceError(
            "Insufficient telemetry samples."
        )

    if min(
        energy,
        power,
        first,
        start_gap,
        end_gap,
    ) < 0:
        raise EnergyPersistenceError(
            "Negative measurement value."
        )

    if last < first:
        raise EnergyPersistenceError(
            "Energy counters are not monotonic."
        )

    if abs(
        (last - first) - energy
    ) > Decimal("0.000002"):
        raise EnergyPersistenceError(
            "Energy counter delta mismatch."
        )

    if abs(
        (observed / duration * 100) - coverage
    ) > Decimal("0.02"):
        raise EnergyPersistenceError(
            "Energy coverage calculation mismatch."
        )

    if abs(
        (energy / observed) - power
    ) > Decimal("0.00001"):
        raise EnergyPersistenceError(
            "Average power calculation mismatch."
        )

    if abs(
        start_gap + observed + end_gap - duration
    ) > Decimal("0.003"):
        raise EnergyPersistenceError(
            "Measurement time interval mismatch."
        )


# ==================================================
# 5. EXISTING MEASUREMENT LOOKUP
# ==================================================

def find_existing_measurement(db, run_id):
    statement = select(
        WorkloadEnergyMeasurement
    ).where(
        WorkloadEnergyMeasurement.workload_run_id
        == run_id
    )

    measurements = db.scalars(statement).all()

    if len(measurements) > 1:
        raise EnergyPersistenceError(
            "Multiple measurements exist for one benchmark run."
        )

    if measurements:
        return measurements[0]

    return None


# ==================================================
# 6. PRIMARY ENERGY COLLECTION FUNCTION
# ==================================================

def collect_run_energy(workload_run_id: str):
    """
    Collect and persist verified energy measurements.

    Existing measurements are reused without creating
    duplicate database records.
    """

    run_id = str(UUID(workload_run_id))

    # Step 1: Retrieve the trusted execution record.

    with SessionLocal() as db:
        run = db.get(WorkloadRun, run_id)

        validate_run(run)

        existing = find_existing_measurement(
            db,
            run_id,
        )

        if existing is not None:
            return measurement_result(
                existing,
                reused=True,
            )

        snapshot = snapshot_run(run)

    # Step 2: Verify live Kubernetes execution identity.

    try:

        identity = get_verified_run_pod(snapshot)

    except ValueError as error:

        raise EnergyPersistenceError(
            "Kubernetes execution identity verification failed."
        ) from error

    if (
        identity.job_uid != snapshot.kubernetes_uid
        or identity.job_name != snapshot.job_name
        or identity.namespace != snapshot.namespace
    ):
        raise EnergyPersistenceError(
            "Kubernetes execution identity mismatch."
        )

    # Step 3: Retrieve genuine energy telemetry.

    report = get_pod_energy(
        pod_uid=identity.pod_uid,
        started_at=identity.started_at,
        finished_at=identity.finished_at,
    )

    validate_energy_report(identity, report)
    if snapshot.execution_profile != ENERGY_PROFILE:
        observed = decimal_value(report["observed_duration_seconds"])
        duration = decimal_value(report["execution_duration_seconds"])
        if observed * 100 < duration * 95 or decimal_value(report["coverage_percent"]) < 95:
            raise EnergyPersistenceError(
                "Experimental measurements require at least 95 percent coverage."
            )

    # Step 4: Lock and revalidate the execution record.

    with SessionLocal() as db:
        try:
            run = db.get(
                WorkloadRun,
                run_id,
                with_for_update=True,
            )

            validate_run(run)

            if vars(snapshot_run(run)) != vars(snapshot):
                raise EnergyPersistenceError(
                    "Execution changed during energy collection."
                )

            # Step 5: Prevent duplicate measurements.

            existing = find_existing_measurement(
                db,
                run_id,
            )

            if existing is not None:
                if existing.pod_uid != identity.pod_uid:
                    raise EnergyPersistenceError(
                        "Existing measurement Pod UID mismatch."
                    )

                return measurement_result(
                    existing,
                    reused=True,
                )

            other = db.scalars(
                select(
                    WorkloadEnergyMeasurement
                ).where(
                    WorkloadEnergyMeasurement.pod_uid
                    == identity.pod_uid
                )
            ).first()

            if other is not None:
                raise EnergyPersistenceError(
                    "Pod energy belongs to another execution."
                )

            # Step 6: Construct the verified measurement.

            measurement = WorkloadEnergyMeasurement(
                workload_run_id=run_id,
                pod_uid=identity.pod_uid,
                pod_name=identity.pod_name,
                namespace=identity.namespace,
                node_name=identity.node_name,
                source=report["source"],
                measurement_method=report["method"],
                energy_scope=report["energy_scope"],
                energy_zone=report["energy_zone"],

                observed_energy_joules=decimal_value(
                    report["observed_energy_joules"]
                ),

                observed_average_power_watts=decimal_value(
                    report["observed_average_power_watts"]
                ),

                first_counter_joules=decimal_value(
                    report["first_counter_joules"]
                ),

                last_counter_joules=decimal_value(
                    report["last_counter_joules"]
                ),

                execution_duration_seconds=decimal_value(
                    report["execution_duration_seconds"]
                ),

                observed_duration_seconds=decimal_value(
                    report["observed_duration_seconds"]
                ),

                largest_sample_gap_seconds=decimal_value(
                    report["largest_sample_gap_seconds"]
                ),

                unobserved_start_seconds=decimal_value(
                    report["unobserved_start_seconds"]
                ),

                unobserved_end_seconds=decimal_value(
                    report["unobserved_end_seconds"]
                ),

                coverage_percent=decimal_value(
                    report["coverage_percent"]
                ),

                sample_count=report["sample_count"],
                extrapolated=False,

                started_at=normalize_utc(
                    identity.started_at
                ),

                finished_at=normalize_utc(
                    identity.finished_at
                ),
            )

            # Step 7: Persist the measurement atomically.

            db.add(measurement)

            db.flush()

            result = measurement_result(
                measurement,
                reused=False,
            )

            db.commit()

            return result

        except IntegrityError as error:
            db.rollback()

            raise EnergyPersistenceError(
                "Database measurement identity conflict."
            ) from error

        except Exception:
            db.rollback()
            raise


# ==================================================
# 7. BACKWARD-COMPATIBLE COLLECTION FUNCTION
# ==================================================

def collect_and_persist_energy(workload_run_id: str):
    """
    Compatibility wrapper.

    Both public function names use the same
    validated energy collection implementation.
    """

    return collect_run_energy(workload_run_id)
