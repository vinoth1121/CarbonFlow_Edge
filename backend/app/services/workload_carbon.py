
"""
CarbonFlow-Edge workload carbon emissions service.

Milestone 5.12.2

Features:
- Read-only retrieval of verified energy measurements.
- Workload execution identity validation.
- Decimal-based carbon emissions estimation.
- Explicit carbon intensity provenance.
- Preservation of energy measurement quality.
- No extrapolation.
- No Kubernetes workload creation.
- No database writes.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID

from backend.app.core.database import SessionLocal

from backend.app.models.workload_run import WorkloadRun

from backend.app.services.energy_persistence import (
    EnergyPersistenceError,
    find_existing_measurement,
)

from backend.app.services.carbon_emissions import (
    CarbonEmissionEstimate,
    calculate_carbon_emissions,
)

from backend.app.services.benchmark_resource_profiles import (
    is_benchmark_resource_profile,
)


class WorkloadCarbonError(ValueError):
    """Invalid workload or energy measurement."""


class WorkloadCarbonNotFound(LookupError):
    """Workload run or energy measurement not found."""


# ==================================================
# 1. CARBON ESTIMATE RESULT
# ==================================================

@dataclass(frozen=True, slots=True)
class WorkloadCarbonEstimate:

    measurement_id: str

    workload_id: str
    workload_run_id: str

    pod_uid: str
    pod_name: str

    namespace: str
    node_name: str

    energy_source: str
    measurement_method: str
    energy_scope: str
    energy_zone: str

    coverage_percent: Decimal

    execution_duration_seconds: Decimal
    observed_duration_seconds: Decimal

    sample_count: int
    extrapolated: bool

    started_at: datetime
    finished_at: datetime

    carbon_intensity_source: str
    carbon_intensity_kind: str

    grid_intensity_verified: bool

    emissions_scope: str

    calculation: CarbonEmissionEstimate


# ==================================================
# 2. TIMESTAMP NORMALIZATION
# ==================================================

def utc_timestamp(value):

    if value.tzinfo is None:

        return value.replace(
            tzinfo=timezone.utc
        )

    return value.astimezone(
        timezone.utc
    )


# ==================================================
# 3. EXECUTION VALIDATION
# ==================================================

def validate_execution(run):

    if run is None:

        raise WorkloadCarbonNotFound(
            "Workload run not found."
        )

    if run.status != "succeeded":

        raise WorkloadCarbonError(
            "Workload execution must be successful."
        )

    if not is_benchmark_resource_profile(run.execution_profile):

        raise WorkloadCarbonError(
            "Execution is not an energy benchmark."
        )

    if run.namespace != "carbonflow-jobs":

        raise WorkloadCarbonError(
            "Unexpected workload namespace."
        )

    if not run.kubernetes_uid:

        raise WorkloadCarbonError(
            "Kubernetes Job UID is missing."
        )


# ==================================================
# 4. ENERGY MEASUREMENT VALIDATION
# ==================================================

def validate_measurement(measurement, run):

    if measurement is None:

        raise WorkloadCarbonNotFound(
            "Stored energy measurement not found."
        )

    if measurement.workload_run_id != run.id:

        raise WorkloadCarbonError(
            "Energy measurement execution mismatch."
        )

    if measurement.namespace != run.namespace:

        raise WorkloadCarbonError(
            "Energy measurement namespace mismatch."
        )

    if measurement.source != "Kepler / Intel RAPL":

        raise WorkloadCarbonError(
            "Unsupported energy measurement source."
        )

    if (
        measurement.measurement_method
        != "observed_counter_delta"
    ):

        raise WorkloadCarbonError(
            "Unsupported energy measurement method."
        )

    if (
        measurement.energy_scope
        != "attributed_cpu_package"
    ):

        raise WorkloadCarbonError(
            "Unsupported energy measurement scope."
        )

    if measurement.energy_zone != "package":

        raise WorkloadCarbonError(
            "Unsupported energy measurement zone."
        )

    if measurement.extrapolated is not False:

        raise WorkloadCarbonError(
            "Extrapolated energy is not permitted."
        )

    coverage = Decimal(
        str(measurement.coverage_percent)
    )

    if (
        not coverage.is_finite()
        or not Decimal("80")
        <= coverage
        <= Decimal("100")
    ):

        raise WorkloadCarbonError(
            "Energy measurement coverage is invalid."
        )

    if measurement.sample_count < 4:

        raise WorkloadCarbonError(
            "Insufficient energy telemetry samples."
        )


# ==================================================
# 5. WORKLOAD CARBON ESTIMATION
# ==================================================

def estimate_run_carbon(
    workload_run_id: str,
    carbon_intensity_gco2e_per_kwh: Decimal | str | int,
) -> WorkloadCarbonEstimate:

    """
    Estimate emissions for an existing energy measurement.

    Carbon intensity is supplied by the caller and is
    explicitly classified as a hypothetical scenario.

    This function does not claim to retrieve historical
    or live electricity-grid carbon intensity.

    The stored energy measurement is never modified.
    """

    try:

        run_id = str(
            UUID(workload_run_id)
        )

    except (
        ValueError,
        TypeError,
        AttributeError,
    ) as exc:

        raise WorkloadCarbonError(
            "Invalid workload run identifier."
        ) from exc

    with SessionLocal() as db:

        # Step 1: Retrieve the existing execution.

        run = db.get(
            WorkloadRun,
            run_id,
        )

        validate_execution(run)

        # Step 2: Retrieve its stored energy.

        try:

            measurement = find_existing_measurement(
                db,
                run_id,
            )

        except EnergyPersistenceError as exc:

            raise WorkloadCarbonError(
                "Conflicting stored energy measurements."
            ) from exc

        validate_measurement(
            measurement,
            run,
        )

        # Step 3: Calculate attributed emissions.

        calculation = calculate_carbon_emissions(
            observed_energy_joules=(
                measurement.observed_energy_joules
            ),

            carbon_intensity_gco2e_per_kwh=(
                carbon_intensity_gco2e_per_kwh
            ),
        )

        # Step 4: Preserve measurement provenance.

        return WorkloadCarbonEstimate(

            measurement_id=measurement.id,

            workload_id=run.workload_id,

            workload_run_id=run.id,

            pod_uid=measurement.pod_uid,

            pod_name=measurement.pod_name,

            namespace=measurement.namespace,

            node_name=measurement.node_name,

            energy_source=measurement.source,

            measurement_method=(
                measurement.measurement_method
            ),

            energy_scope=measurement.energy_scope,

            energy_zone=measurement.energy_zone,

            coverage_percent=(
                measurement.coverage_percent
            ),

            execution_duration_seconds=(
                measurement.execution_duration_seconds
            ),

            observed_duration_seconds=(
                measurement.observed_duration_seconds
            ),

            sample_count=measurement.sample_count,

            extrapolated=measurement.extrapolated,

            started_at=utc_timestamp(
                measurement.started_at
            ),

            finished_at=utc_timestamp(
                measurement.finished_at
            ),

            carbon_intensity_source=(
                "caller_supplied"
            ),

            carbon_intensity_kind=(
                "hypothetical_scenario"
            ),

            grid_intensity_verified=False,

            emissions_scope=(
                "observed_attributed_cpu_package"
            ),

            calculation=calculation,
        )
