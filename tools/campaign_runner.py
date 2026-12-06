"""CarbonFlow controlled profile campaign runner."""



import argparse
import hashlib
import base64
import fcntl
import json
import math
import os
import re
import subprocess
import time

from pathlib import Path
from uuid import uuid4
from decimal import Decimal
from datetime import datetime, timezone
from dataclasses import asdict

import requests

from sqlalchemy import select, func

from backend.app.core.database import SessionLocal
from backend.app.models.workload import Workload
from backend.app.models.workload_run import WorkloadRun
from backend.app.models.scheduling_decision import SchedulingDecision
from backend.app.models.workload_energy_measurement import (
    WorkloadEnergyMeasurement,
)

from backend.app.services.benchmark_resource_profiles import (
    CPU250_ENERGY_PROFILE,
    BASELINE_ENERGY_PROFILE,
    CPU1000_ENERGY_PROFILE,
    get_benchmark_resource_profile,
)

from backend.app.services.submission_intent import (
    WORKLOAD_PROFILES,
)

from backend.app.services.kubernetes_jobs import (
    submit_smoke_job,
    build_energy_benchmark_job,
    verify_existing_smoke_job,
)

from backend.app.services.foreground_benchmark import (
    BENCHMARK_VERSION,
    build_foreground_benchmark_script,
)

from backend.app.services.energy_persistence import snapshot_run

from backend.app.services.execution_lookup import (
    get_verified_run_pod,
    verify_benchmark_pod_configuration,
)

from backend.app.services.energy_attribution import (
    calculate_pod_energy,
)

from backend.app.services.energy_qualification import (
    read_energy_qualification,
)


# ==================================================
# CONFIGURATION
# ==================================================

BASE = "http://127.0.0.1:8002/api/v1"
PROM = "http://127.0.0.1:9091"

NS = "carbonflow-jobs"
CONTAINER_NAME = "energy-benchmark"

FEASIBILITY_PROFILES = {
    1: CPU250_ENERGY_PROFILE,
    2: CPU1000_ENERGY_PROFILE,
}

PROFILE = None

EXECUTE = False
VERSION = "foreground-v2"

CONTROLLER_IMAGE = (
    "docker.io/library/carbonflow-controller:v0.6.0"
)

DURATION = 120
COOLDOWN = 60

ROOT = Path.home() / "carbonflow-experiments"

REFERENCE = ROOT / "v2-runtime-validation"

BASELINE_REGISTRATION = {
    "name": "CarbonFlow Energy Benchmark",
    "cpu": 250,
    "memory": 64,
    "criticality": "flexible",
}

REFERENCE_RESOURCES = {
    "requests": {
        "cpu": "250m",
        "memory": "64Mi",
    },
    "limits": {
        "cpu": "500m",
        "memory": "128Mi",
    },
}

EXPECTED_INITIAL_COUNTS = {
    "workloads": 22,
    "workload_runs": 19,
    "workload_energy_measurements": 7,
    "scheduling_decisions": 3,
}

EXPECTED_PROFILE = None
EXPECTED_RESOURCES = None

DRY_RUN_EVIDENCE = (
    ROOT / "resource-profile-dry-run-4gPalYxh"
)

CONTROLLER_EVIDENCE = (
    Path.home()
    / "carbonflow-backups"
    / "controller-before-v0.6.0-a43wqL8S"
)


# ==================================================
# 1. GENERAL HELPERS
# ==================================================




from tools import campaign_controller as cc


def now():
    return datetime.now(timezone.utc).isoformat()

def save(directory, name, value):

    path = directory / name

    temporary = path.with_suffix(".tmp")

    temporary.write_text(
        json.dumps(
            value,
            indent=2,
            default=str,
            allow_nan=False,
        ),
        encoding="utf-8",
    )

    temporary.replace(path)

def load(path):
    return json.loads(path.read_text())

def get(url, params=None):

    response = requests.get(
        url,
        params=params,
        timeout=15,
    )

    response.raise_for_status()

    return response.json()

def post(directory, url, expected, evidence, body=None):

    # Deliberately no automatic retry.

    response = requests.post(
        url,
        json=body,
        timeout=30,
    )

    save(directory, evidence, {
        "status": response.status_code,
        "body": response.text,
    })

    assert response.status_code == expected, (
        f"Unexpected HTTP status: {response.status_code}"
    )

    return response.json()

def kubectl(*args):

    return subprocess.check_output(
        ["kubectl", *args],
        text=True,
        timeout=25,
    )

def database_state():

    with SessionLocal() as db:

        return {
            model.__tablename__: db.scalar(
                select(func.count()).select_from(model)
            )
            for model in (
                Workload,
                WorkloadRun,
                WorkloadEnergyMeasurement,
                SchedulingDecision,
            )
        }

def environment():

    temperature = None

    for zone in Path(
        "/sys/class/thermal"
    ).glob("thermal_zone*"):

        if (
            (zone / "type").read_text().strip()
            == "x86_pkg_temp"
        ):

            temperature = (
                float((zone / "temp").read_text())
                / 1000
            )

            break

    return {
        "timestamp": now(),

        "external_power_online": Path(
            "/sys/class/power_supply/ADP0/online"
        ).read_text().strip() == "1",

        "power_profile": subprocess.check_output(
            ["powerprofilesctl", "get"],
            text=True,
            timeout=10,
        ).strip(),

        "cpu_package_temperature_c": temperature,

        "system_load": Path(
            "/proc/loadavg"
        ).read_text().split()[:3],
    }

def acceptable(sample):

    temperature = sample["cpu_package_temperature_c"]

    return (
        sample["external_power_online"] is True
        and sample["power_profile"] == "balanced"
        and temperature is not None
        and math.isfinite(temperature)
        and 0 < temperature < 80
    )

def verify_token_expiration():

    path = (
        Path.home()
        / ".config"
        / "carbonflow-edge"
        / "k8s-controller-token"
    )

    token = path.read_text().strip()

    parts = token.split(".")

    assert len(parts) == 3

    payload = parts[1]
    payload += "=" * (-len(payload) % 4)

    claims = json.loads(
        base64.urlsafe_b64decode(payload)
    )

    remaining = (
        claims["exp"]
        - datetime.now(timezone.utc).timestamp()
    )

    assert remaining > 600, (
        "Kubernetes controller token expires within "
        "ten minutes. Renew it before proceeding."
    )

    print("Token expiration check: PASSED")

def expected_checksum(iterations):

    assert type(iterations) is int
    assert iterations >= 0

    modulus = 65521

    multiplier = pow(
        33,
        iterations,
        modulus,
    )

    geometric_sum = (
        (multiplier - 1)
        * pow(32, -1, modulus)
    ) % modulus

    return (
        multiplier + 17 * geometric_sum
    ) % modulus

def parse_benchmark_logs(logs):

    pattern = (
        r"CarbonFlow Energy Benchmark Started\n"
        r"Duration: (\d+) seconds\n"
        r"Benchmark version: foreground-v2\n"
        r"Iterations: (\d+)\n"
        r"Checksum: (\d+)\n"
        r"Elapsed: ([0-9]+\.[0-9]+) seconds\n"
        r"CarbonFlow Energy Benchmark Completed"
    )

    match = re.fullmatch(
        pattern,
        logs.strip(),
    )

    if match is None:

        raise ValueError(
            "Unexpected foreground benchmark log format."
        )

    duration = int(match.group(1))
    iterations = int(match.group(2))
    checksum = int(match.group(3))
    elapsed = float(match.group(4))

    assert duration == DURATION
    assert iterations > 0
    assert iterations % 1024 == 0
    assert math.isfinite(elapsed)
    assert DURATION <= elapsed <= DURATION + 2

    calculated = expected_checksum(iterations)

    assert checksum == calculated, (
        "Benchmark checksum mismatch."
    )

    return {
        "benchmark_version": VERSION,
        "duration_seconds": duration,
        "elapsed_seconds": elapsed,
        "iterations": iterations,
        "checksum": checksum,
        "expected_checksum": calculated,
        "checksum_verified": True,
        "iterations_per_second": iterations / elapsed,
    }

def verify_execution_gate():

    # Fresh nonexistent IDs only.
    # Never target an existing workload for this probe.

    for profile in FEASIBILITY_PROFILES.values():

        probe_id = str(uuid4())

        with SessionLocal() as db:

            assert db.get(Workload, probe_id) is None

        response = requests.post(
            BASE + "/workloads/"
            + probe_id
            + "/run-" + profile,
            timeout=10,
        )

        if EXECUTE:

            assert response.status_code == 404, (
                "Experimental execution gate is not ready."
            )

        else:

            assert response.status_code == 503

            assert response.json()["detail"] == (
                "Experimental benchmark execution is disabled."
            )

def verify_hash_manifest(directory):

    manifest = directory / "SHA256SUMS"

    entries = manifest.read_text().splitlines()

    assert entries

    seen = set()

    for line in entries:

        digest, filename = line.split("  ", 1)

        assert re.fullmatch("[0-9a-f]{64}", digest)

        assert Path(filename).name == filename

        assert filename not in seen

        seen.add(filename)

        path = directory / filename

        assert path.is_file()
        assert not path.is_symlink()

        actual = hashlib.sha256(
            path.read_bytes()
        ).hexdigest()

        assert actual == digest, filename

    return seen

def write_evidence_manifest(directory):

    files = sorted(
        path for path in directory.iterdir()
        if path.is_file()
        and path.name != "SHA256SUMS"
    )

    lines = []

    for path in files:

        assert not path.is_symlink()

        digest = hashlib.sha256(
            path.read_bytes()
        ).hexdigest()

        lines.append(f"{digest}  {path.name}")

    (directory / "SHA256SUMS").write_text(
        "\n".join(lines) + "\n"
    )

    verify_hash_manifest(directory)

def archive_metrics(directory, name, selectors, start, end):

    assert end > start

    window = math.ceil(end - start) + 1

    archive = {}

    for key, selector in selectors.items():

        response = get(
            PROM + "/api/v1/query",
            {
                "query": f"{selector}[{window}s]",
                "time": end,
                "timeout": "8s",
            },
        )

        assert response["status"] == "success"

        assert response["data"]["resultType"] == "matrix"

        series = response["data"]["result"]

        count = sum(
            sum(
                start <= float(sample[0]) <= end
                for sample in item["values"]
            )
            for item in series
        )

        archive[key] = {
            "selector": selector,
            "window_start": start,
            "window_end": end,
            "samples_inside_window": count,
            "prometheus_response": response,
        }

        save(directory, name, archive)

        print(key, "| samples inside window:", count)

    return archive

def archive_execution_metrics(directory, execution):

    pod = execution["pod_name"]

    assert re.fullmatch("[a-z0-9.-]+", pod)

    labels = (
        '{namespace="carbonflow-jobs",'
        f'pod="{pod}",'
        'container="energy-benchmark"}'
    )

    selectors = {
        "container_cpu_usage":
            "container_cpu_usage_seconds_total" + labels,

        "container_cpu_periods":
            "container_cpu_cfs_periods_total" + labels,

        "container_cpu_throttled_periods":
            "container_cpu_cfs_throttled_periods_total"
            + labels,

        "container_memory_working_set":
            "container_memory_working_set_bytes" + labels,

        "node_cpu_frequency":
            "node_cpu_scaling_frequency_hertz",

        "node_cpu_seconds":
            "node_cpu_seconds_total",

        "node_load1":
            "node_load1",

        "node_available_memory":
            "node_memory_MemAvailable_bytes",
    }

    start = datetime.fromisoformat(
        execution["started_at"]
    ).timestamp()

    end = datetime.fromisoformat(
        execution["finished_at"]
    ).timestamp()

    return archive_metrics(
        directory,
        "execution-telemetry.json",
        selectors,
        start,
        end,
    )

def run_experiment(number):

    if EXECUTE is not True:
        raise RuntimeError(
            "Campaign execution is not authorized."
        )

    directory = output_directory(number)

    print("Starting controlled campaign observation.")

    

    initial = preflight(number)

    before = initial["database"]
    reference = initial["reference"]

    samples = [initial["environment"]]

    directory.parent.mkdir(
        mode=0o700,
        parents=True,
        exist_ok=True,
    )

    assert not directory.parent.is_symlink()

    directory.mkdir(
        mode=0o700,
        exist_ok=False,
    )

    save(directory, "preflight.json", initial)

    save(directory, "environment-samples.json", samples)

    stage = "pre-registration-telemetry"

    try:

        samples.extend(observe_idle(directory, before))
        archive_pre_registration(directory)
        verify_execution_gate()
        assert database_state() == before
        assert acceptable(environment())

        assert runtime_identity() == (
            initial["runtime_identity"]
        )

        stage = "registration"

        payload = {
            "name": EXPECTED_PROFILE["name"],
            "criticality": EXPECTED_PROFILE["criticality"],
            "cpu_millicores": EXPECTED_PROFILE["cpu"],
            "memory_mib": EXPECTED_PROFILE["memory"],
            "allow_delay": False,
            "deadline_at": None,
        }

        save(directory, "registration-intent.json", {
            "timestamp": now(),
            "benchmark_version": VERSION,
            "execution_profile": PROFILE,
            "experiment_kind": "campaign",
            "payload": payload,
        })

        workload = post(
            directory,
            BASE + "/workloads",
            201,
            "registration-http-result.json",
            payload,
        )

        save(directory, "workload.json", workload)

        workload_id = workload["id"]

        assert workload["status"] == "submitted"

        print("Workload ID:", workload_id)

        stage = "submission"

        save(directory, "submission-intent.json", {
            "timestamp": now(),
            "workload_id": workload_id,
            "benchmark_version": VERSION,
            "execution_profile": PROFILE,
        })

        submission = post(
            directory,
            BASE + "/workloads/"
            + workload_id
            + "/run-" + PROFILE,
            202,
            "submission-http-result.json",
        )

        save(directory, "submission.json", submission)

        assert submission["workload_id"] == workload_id
        assert submission["submitted"] is True

        assert submission["namespace"] == NS

        assert submission["reused_intent"] is False

        assert submission["recovered_existing"] is False

        print("Submission: PASSED")

        # The API does not expose the attempt.
        # Retrieve it from the durable database record.

        stage = "execution-monitoring"

        deadline = time.monotonic() + 300

        while time.monotonic() < deadline:

            samples.append(environment())

            save(
                directory,
                "environment-samples.json",
                samples,
            )

            with SessionLocal() as db:

                runs = db.scalars(
                    select(WorkloadRun).where(
                        WorkloadRun.workload_id == workload_id
                    )
                ).all()

                assert len(runs) == 1

                run = runs[0]

                assert run.attempt == 1
                assert run.execution_profile == PROFILE

                assert run.job_name == submission["job_name"]

                run_id = run.id
                state = run.status

            save(directory, "run-latest.json", {
                "run_id": run_id,
                "attempt": 1,
                "status": state,
                "timestamp": now(),
            })

            print(
                "Status:", state,
                "| Temperature:",
                samples[-1]["cpu_package_temperature_c"],
                "C",
            )

            if not acceptable(samples[-1]):

                print("WARNING: Environment criterion violated.")

            if state == "succeeded":
                break

            if state in ("failed", "cancelled"):

                raise RuntimeError(
                    f"Execution ended: {state}"
                )

            time.sleep(5)

        else:

            raise RuntimeError(
                "Execution timeout. Inspect existing run."
            )

        print("Run ID:", run_id)

        stage = "execution-evidence"

        return collect_evidence(
            directory,
            number,
            workload_id,
            run_id,
            before,
            reference,
            samples,
        )

    except BaseException as error:

        save(directory, "experiment-failure.json", {
            "timestamp": now(),
            "benchmark_version": VERSION,
            "stage": stage,
            "error_type": type(error).__name__,
            "message": str(error),
            "automatic_retry": False,
            "pilot_accepted": False,
        })

        print("EXPERIMENT NOT ACCEPTED")
        print("Preserve existing evidence:", directory)
        print("Do not resubmit automatically.")

        raise

def collect_evidence(
    directory,
    number,
    workload_id,
    run_id,
    before,
    reference,
    samples,
):

    with SessionLocal() as db:

        run = db.get(WorkloadRun, run_id)

        assert run is not None

        stored_run = snapshot_run(run)

    identity = get_verified_run_pod(stored_run)

    assert identity.job_uid == stored_run.kubernetes_uid
    assert identity.phase == "Succeeded"
    assert identity.exit_code == 0

    job = json.loads(
        kubectl(
            "get", "job",
            identity.job_name,
            "-n", NS,
            "-o", "json",
        )
    )

    assert job["metadata"]["uid"] == identity.job_uid

    expected_job = build_energy_benchmark_job(
        workload_id,
        attempt=1,
        profile=PROFILE,
    )

    verify_existing_smoke_job(
        job,
        expected_job,
    )

    save(directory, "kubernetes-job.json", job)

    pod = json.loads(
        kubectl(
            "get", "pod",
            identity.pod_name,
            "-n", NS,
            "-o", "json",
        )
    )

    save(directory, "kubernetes-pod.json", pod)

    assert stored_run.execution_profile == PROFILE

    assert pod["metadata"]["uid"] == identity.pod_uid

    verify_benchmark_pod_configuration(
        pod,
        expected_job,
    )

    assert pod["metadata"]["labels"][
        "carbonflow-profile"
    ] == PROFILE

    assert pod["metadata"]["labels"][
        "carbonflow-benchmark-version"
    ] == VERSION

    container = next(
        item
        for item in pod["spec"]["containers"]
        if item["name"] == CONTAINER_NAME
    )

    status = next(
        item
        for item in pod["status"]["containerStatuses"]
        if item["name"] == CONTAINER_NAME
    )

    assert status["restartCount"] == 0

    assert status["state"]["terminated"]["exitCode"] == 0

    security = container["securityContext"]

    assert security["allowPrivilegeEscalation"] is False

    assert security["readOnlyRootFilesystem"] is True

    assert security["capabilities"]["drop"] == ["ALL"]

    assert pod["spec"]["securityContext"]["runAsUser"] == 10001

    assert pod["spec"]["securityContext"]["runAsGroup"] == 10001

    assert pod["spec"]["automountServiceAccountToken"] is False

    execution = {
        "benchmark_version": VERSION,
        "execution_profile": PROFILE,
        "experiment_kind": "campaign",
        "workload_id": workload_id,
        "run_id": run_id,
        "attempt": 1,
        "job_name": identity.job_name,
        "job_uid": identity.job_uid,
        "pod_name": identity.pod_name,
        "pod_uid": identity.pod_uid,
        "node": identity.node_name,
        "started_at": identity.started_at.isoformat(),
        "finished_at": identity.finished_at.isoformat(),
        "image": container["image"],
        "image_id": status["imageID"],
        "resources": container["resources"],
        "command": container.get("command"),
        "args": container.get("args"),
    }

    save(directory, "execution-evidence.json", execution)

    for key in (
        "node",
        "image",
        "image_id",
        "command",
        "args",
    ):

        assert execution[key] == reference[key], (
            f"V2 reference mismatch: {key}"
        )

    assert execution["resources"] == EXPECTED_RESOURCES

    assert runtime_identity() == load(
        directory / "preflight.json"
    )["runtime_identity"]

    logs = kubectl(
        "logs",
        identity.pod_name,
        "-n", NS,
        "-c", CONTAINER_NAME,
    )

    (directory / "benchmark.log").write_text(logs)

    computation = parse_benchmark_logs(logs)

    save(directory, "computation.json", computation)

    print("Independent checksum verification: PASSED")

    start = identity.started_at.timestamp()
    end = identity.finished_at.timestamp()

    window = math.ceil(end - start) + 1

    selector = (
        'kepler_pod_cpu_joules_total'
        '{zone="package",'
        'namespace="kepler",'
        'job="kepler",'
        'pod_namespace="carbonflow-jobs",'
        f'pod_id="{identity.pod_uid}"'
        '}'
    )

    raw = get(
        PROM + "/api/v1/query",
        {
            "query": f"{selector}[{window}s]",
            "time": end,
            "timeout": "8s",
        },
    )

    save(directory, "prometheus-raw-energy.json", raw)

    assert raw["status"] == "success"
    assert raw["data"]["resultType"] == "matrix"
    assert len(raw["data"]["result"]) == 1

    series = raw["data"]["result"][0]

    expected_labels = {
        "pod_id": identity.pod_uid,
        "pod_namespace": NS,
        "namespace": "kepler",
        "job": "kepler",
        "zone": "package",
    }

    assert all(
        series["metric"].get(key) == value
        for key, value in expected_labels.items()
    )

    reproduced = calculate_pod_energy(
        series["values"],
        start,
        end,
    )

    save(
        directory,
        "raw-energy-recalculation.json",
        reproduced,
    )

    if (Decimal(str(reproduced["observed_duration_seconds"])) * 100
            < Decimal(str(reproduced["execution_duration_seconds"])) * 95):
        raise ValueError("Insufficient observed coverage for experimental persistence.")

    cc.validate_energy(reproduced)

    save(directory, "collection-intent.json", {
        "timestamp": now(),
        "run_id": run_id,
        "pod_uid": identity.pod_uid,
    })

    response = requests.post(
        BASE + "/energy/runs/" + run_id + "/collect",
        timeout=30,
    )

    save(directory, "energy-collection-http-result.json", {
        "status": response.status_code,
        "body": response.text,
    })

    response.raise_for_status()

    measurement = response.json()

    save(directory, "energy-measurement.json", measurement)

    assert measurement["persisted"] is True
    assert measurement["workload_run_id"] == run_id
    assert measurement["pod_uid"] == identity.pod_uid

    measurement_id = measurement["measurement_id"]

    qualification = read_energy_qualification(
        measurement_id
    )

    save(
        directory,
        "qualification.json",
        asdict(qualification),
    )

    archive_execution_metrics(
        directory,
        execution,
    )

    return assess_quality(
        directory,
        number,
        before,
        samples,
        execution,
        computation,
        reproduced,
        measurement_id,
        qualification,
    )

def assess_quality(
    directory,
    number,
    before,
    samples,
    execution,
    computation,
    reproduced,
    measurement_id,
    qualification,
):

    with SessionLocal() as db:

        record = db.get(
            WorkloadEnergyMeasurement,
            measurement_id,
        )

        assert record is not None

        energy = record.observed_energy_joules
        power = record.observed_average_power_watts
        coverage = record.coverage_percent
        gap = record.largest_sample_gap_seconds
        count = record.sample_count
        observed = record.observed_duration_seconds
        scope = record.energy_scope
        extrapolated = record.extrapolated

    samples.append(environment())

    save(directory, "environment-samples.json", samples)

    monitoring_after = verify_monitoring()

    runtime_after = runtime_identity()

    save(
        directory,
        "runtime-after.json",
        runtime_after,
    )

    runtime_unchanged = runtime_after == load(
        directory / "preflight.json"
    )["runtime_identity"]

    pre_telemetry = load(
        directory / "pre-registration-telemetry.json"
    )

    execution_telemetry = load(
        directory / "execution-telemetry.json"
    )

    after = database_state()

    save(directory, "database-after.json", after)

    increments = {
        "workloads": 1,
        "workload_runs": 1,
        "workload_energy_measurements": 1,
        "scheduling_decisions": 0,
    }

    checks = {
        "execution_profile_matches":
            execution["execution_profile"] == PROFILE,

        "runtime_unchanged":
            runtime_unchanged,

        "pre_registration_telemetry_available":
            all(
                item["samples_inside_window"] > 0
                for item in pre_telemetry.values()
            ),

        "execution_telemetry_available":
            all(
                item["samples_inside_window"] > 0
                for item in execution_telemetry.values()
            ),

        "measurement_consistent":
            qualification.measurement_consistent,

        "recognized_provenance":
            qualification.recognized_provenance,

        "run_successful":
            qualification.run_successful,

        "coverage_at_least_95_percent":
            coverage >= Decimal("95"),

        "largest_gap_at_most_3_seconds":
            gap <= Decimal("3"),

        "positive_energy":
            energy > 0,

        "positive_power":
            power > 0,

        "correct_resources":
            execution["resources"] == EXPECTED_RESOURCES,

        "correct_image":
            execution["image"] == "busybox:1.36.1",

        "correct_benchmark_version":
            execution["benchmark_version"] == VERSION,

        "correct_benchmark_script":
            execution["args"] == [
                build_foreground_benchmark_script(DURATION)
            ],

        "checksum_verified":
            computation["checksum_verified"] is True,

        "duration_achieved":
            DURATION <= computation["elapsed_seconds"]
            <= DURATION + 2,

        "positive_iteration_count":
            computation["iterations"] > 0,

        "sampled_environment_acceptable":
            all(acceptable(item) for item in samples),

        "correct_energy_scope":
            scope == "attributed_cpu_package",

        "no_extrapolation":
            extrapolated is False,

        "raw_sample_count_matches":
            count == reproduced["sample_count"],

        "raw_energy_matches":
            abs(
                energy - Decimal(
                    str(reproduced["observed_energy_joules"])
                )
            ) <= Decimal("0.000002"),

        "raw_power_matches":
            abs(
                power - Decimal(
                    str(reproduced["observed_average_power_watts"])
                )
            ) <= Decimal("0.000002"),

        "raw_coverage_matches":
            coverage == Decimal(
                str(reproduced["coverage_percent"])
            ),

        "raw_gap_matches":
            gap == Decimal(
                str(reproduced["largest_sample_gap_seconds"])
            ),

        "raw_observed_duration_matches":
            abs(
                observed - Decimal(
                    str(reproduced["observed_duration_seconds"])
                )
            ) <= Decimal("0.002"),

        "energy_model_not_qualified":
            qualification.energy_model_qualified is False,

        "execution_authorization_disabled":
            qualification.execution_authorized is False,

        "database_integrity":
            all(
                after[key] == before[key] + increase
                for key, increase in increments.items()
            ),
    }

    accepted = all(checks.values())

    save(directory, "pilot-quality.json", {
        "benchmark_version": VERSION,
        "pilot_number": number,
        "experiment_id": f"C{number:02d}",
        "experiment_kind": "campaign",
        "execution_profile": PROFILE,
        "workload_id": execution["workload_id"],
        "run_id": execution["run_id"],
        "measurement_id": measurement_id,
        "checks": checks,
        "pilot_accepted": accepted,
        "coverage_percent": coverage,
        "largest_sample_gap_seconds": gap,
        "sample_count": count,
        "observed_energy_joules": energy,
        "observed_average_power_watts": power,
        "observed_duration_seconds": observed,
        "iterations": computation["iterations"],
        "iterations_per_second": (
            computation["iterations_per_second"]
        ),
        "checksum_verified": True,
        "energy_per_iteration": None,
        "monitoring_after": monitoring_after,
        "energy_scope": scope,
        "energy_model_qualified": False,
        "execution_authorized": False,
    })

    for name, passed in checks.items():

        print(
            name,
            ":",
            "PASSED" if passed else "FAILED",
        )

    print(f"\n===== PROFILE CAMPAIGN C{number:02d} RESULT =====")

    print("Workload ID:", execution["workload_id"])
    print("Run ID:", execution["run_id"])
    print("Measurement ID:", measurement_id)

    print("Iterations:", computation["iterations"])

    print(
        "Iterations per second:",
        computation["iterations_per_second"],
    )

    print("Observed duration:", observed)
    print("Energy:", energy, "J")
    print("Average power:", power, "W")
    print("Coverage:", coverage, "%")
    print("Sample count:", count)
    print("Largest gap:", gap, "seconds")

    print(
        "Quality checks:",
        sum(checks.values()),
        "/",
        len(checks),
    )

    print("Database before:", before)
    print("Database after:", after)
    print("Evidence directory:", directory)

    if not accepted:

        raise RuntimeError(
            "V2 pilot not accepted. Preserve evidence."
        )

    write_evidence_manifest(directory)

    cc.validate_completed(
        directory,
        campaign_slot(number),
    )

    print(f"PROFILE CAMPAIGN C{number:02d} ACCEPTED")


# ==================================================
# CAMPAIGN-SPECIFIC IMPLEMENTATION
# ==================================================

CAMPAIGN_ROOT = Path("evidence/campaign-v1")


def campaign_slot(number):

    plan = cc.load(CAMPAIGN_ROOT / "plan.json")

    if not 1 <= number <= 15:
        raise ValueError("Invalid campaign slot")

    return plan["experiments"][number - 1]


def baseline():

    path = CAMPAIGN_ROOT / "runtime-baseline.json"

    assert cc.digest(path) == cc.BASELINE_HASH

    result = cc.load(path)

    assert result["runtime_baseline_validated"] is True
    assert result["plan_sha256"] == cc.PLAN_HASH

    return result


def configure_profile(number):

    global PROFILE
    global EXPECTED_PROFILE
    global EXPECTED_RESOURCES

    slot = campaign_slot(number)

    PROFILE = slot["execution_profile"]

    resource = get_benchmark_resource_profile(PROFILE)

    assert resource.cpu_limit_millicores == (
        slot["cpu_limit_millicores"]
    )

    assert resource.duration_seconds == 120

    EXPECTED_PROFILE = dict(WORKLOAD_PROFILES[PROFILE])

    EXPECTED_RESOURCES = resource.kubernetes_resources()

    if slot["cpu_limit_millicores"] == 1000:
        EXPECTED_RESOURCES["limits"]["cpu"] = "1"


def output_directory(number):

    return (
        CAMPAIGN_ROOT / "runs" / f"C{number:02d}"
    )


def expected_counts(number):

    return {
        key: value + (
            number - 1
            if key != "scheduling_decisions"
            else 0
        )
        for key, value in baseline()["database"].items()
    }


def kube(*args):

    return json.loads(
        kubectl(*args, "-o", "json")
    )


def runtime_identity():

    expected = baseline()["runtime_identity"]

    nodes = kube("get", "nodes")["items"]

    assert len(nodes) == 1

    node = nodes[0]

    assert not node["spec"].get("unschedulable", False)

    assert any(
        c["type"] == "Ready" and c["status"] == "True"
        for c in node["status"]["conditions"]
    )

    deployment = kube(
        "-n", NS, "get", "deployment",
        "carbonflow-controller",
    )

    assert deployment["spec"]["replicas"] == 1

    for key in (
        "readyReplicas",
        "updatedReplicas",
        "availableReplicas",
    ):
        assert deployment["status"].get(key) == 1

    assert deployment["status"]["observedGeneration"] == (
        deployment["metadata"]["generation"]
    )

    pods = kube(
        "-n", NS, "get", "pods",
        "-l", "app=carbonflow-controller",
    )["items"]

    active = [
        p for p in pods
        if p["status"]["phase"] == "Running"
        and not p["metadata"].get("deletionTimestamp")
    ]

    assert len(active) == 1

    pod = active[0]

    assert pod["spec"]["nodeName"] == node["metadata"]["name"]

    owners = [
        owner for owner in pod["metadata"]["ownerReferences"]
        if owner.get("controller") is True
        and owner["kind"] == "ReplicaSet"
    ]

    assert len(owners) == 1

    rs = kube(
        "-n", NS, "get", "replicaset",
        owners[0]["name"],
    )

    assert rs["metadata"]["uid"] == owners[0]["uid"]

    assert any(
        owner.get("controller") is True
        and owner["kind"] == "Deployment"
        and owner["uid"] == deployment["metadata"]["uid"]
        for owner in rs["metadata"]["ownerReferences"]
    )

    statuses = pod["status"]["containerStatuses"]

    assert len(statuses) == 1

    c = statuses[0]

    assert c["name"] == "controller"
    assert c["ready"] is True

    actual = {
        "boot_id": Path(
            "/proc/sys/kernel/random/boot_id"
        ).read_text().strip(),
        "kernel": os.uname().release,
        "node": node["metadata"]["name"],
        "node_uid": node["metadata"]["uid"],
        "node_info": node["status"]["nodeInfo"],
        "controller_pod_uid": pod["metadata"]["uid"],
        "controller_container_id": c["containerID"],
        "controller_image_id": c["imageID"],
        "controller_restart_count": c["restartCount"],
        "controller_started_at":
            c["state"]["running"]["startedAt"],
    }

    assert actual == expected, "Campaign runtime changed"

    return actual


def verify_monitoring():

    targets = get(
        PROM + "/api/v1/targets",
        {"state": "active"},
    )["data"]["activeTargets"]

    matches = [
        item for item in targets
        if item.get("scrapePool")
        == "serviceMonitor/kepler/kepler/0"
    ]

    assert len(matches) == 1

    target = matches[0]

    assert target["health"] == "up"
    assert not target["lastError"]

    cadence = (
        target["scrapeInterval"],
        target["scrapeTimeout"],
    )

    if EXECUTE:
        assert cadence == ("2s", "2s")
    else:
        assert cadence in (
            ("5s", "4s"),
            ("2s", "2s"),
        )

    def query_value(query):

        response = get(
            PROM + "/api/v1/query",
            {"query": query},
        )

        assert response["status"] == "success"

        series = response["data"]["result"]

        assert len(series) == 1

        value = float(series[0]["value"][1])

        assert math.isfinite(value)

        return value

    availability = query_value('up{job="kepler"}')

    age = query_value(
        'time() - timestamp(up{job="kepler"})'
    )

    assert availability == 1

    assert 0 <= age <= (
        5 if cadence == ("2s", "2s") else 9
    )

    return {
        "health": "up",
        "interval": cadence[0],
        "timeout": cadence[1],
        "availability": availability,
        "telemetry_age_seconds": age,
    }


def ensure_idle():

    jobs = kube("-n", NS, "get", "jobs")["items"]

    for job in jobs:

        assert any(
            c["type"] in ("Complete", "Failed")
            and c["status"] == "True"
            for c in job.get(
                "status", {}
            ).get("conditions", [])
        ), "Another unfinished Job exists"

    with SessionLocal() as db:

        pending = db.scalars(
            select(WorkloadRun).where(
                WorkloadRun.status.in_(
                    ("unknown", "queued", "running")
                )
            )
        ).all()

        assert not pending


def observe_idle(directory, before):

    samples = []

    end = time.monotonic() + 180

    ensure_idle()

    while True:

        sample = environment()

        samples.append(sample)

        save(
            directory,
            "idle-observation.json",
            samples,
        )

        assert acceptable(sample), sample

        remaining = end - time.monotonic()

        if remaining <= 0:
            break

        time.sleep(min(5, remaining))

    ensure_idle()

    runtime_identity()
    verify_monitoring()

    assert database_state() == before

    return samples


def archive_pre_registration(directory):

    end = math.floor(time.time()) - 1
    start = end - 180

    selectors = {
        "node_cpu_frequency":
            "node_cpu_scaling_frequency_hertz",
        "node_cpu_seconds":
            "node_cpu_seconds_total",
        "node_load1":
            "node_load1",
        "node_available_memory":
            "node_memory_MemAvailable_bytes",
    }

    archive = archive_metrics(
        directory,
        "pre-registration-telemetry.json",
        selectors,
        start,
        end,
    )

    cc.validate_features(archive)

    return archive


def preflight(number):

    selected = cc.inspect_campaign(CAMPAIGN_ROOT)

    assert selected is not None

    slot = campaign_slot(number)

    assert selected == slot, "Campaign sequence violation"

    assert not output_directory(number).exists()

    assert BENCHMARK_VERSION == VERSION

    runtime = runtime_identity()

    verify_execution_gate()

    assert get(BASE + "/health")["status"] == "healthy"

    assert get(
        BASE + "/decisions/modes"
    )["execution_authorized"] is False

    verify_token_expiration()

    monitoring = verify_monitoring()

    sample = environment()

    assert acceptable(sample), sample

    ensure_idle()

    before = database_state()

    assert before == expected_counts(number)

    dry = submit_smoke_job(
        str(uuid4()),
        dry_run=True,
        profile=PROFILE,
    )

    assert dry["dry_run"] is True
    assert dry["submitted"] is False

    assert database_state() == before

    return {
        "campaign_id": "carbonflow-profile-campaign-v1",
        "experiment_id": slot["experiment_id"],
        "experiment_kind": "campaign",
        "benchmark_version": VERSION,
        "plan_sha256": cc.PLAN_HASH,
        "baseline_sha256": cc.BASELINE_HASH,
        "pilot_number": number,
        "dataset_partition": slot["dataset_partition"],
        "timestamp": now(),
        "database": before,
        "environment": sample,
        "monitoring": monitoring,
        "reference": baseline()["reference"],
        "execution_profile": PROFILE,
        "expected_resources": EXPECTED_RESOURCES,
        "runtime_identity": runtime,
        "execution_authorized": EXECUTE,
        "training_authorized": False,
    }


def main():

    global EXECUTE

    if not __debug__:
        raise RuntimeError("Assertions must remain enabled")

    os.umask(0o077)

    parser = argparse.ArgumentParser(
        description="CarbonFlow controlled campaign"
    )

    parser.add_argument(
        "experiment",
        choices=[
            f"C{number:02d}"
            for number in range(1, 16)
        ],
    )

    parser.add_argument(
        "--preflight",
        action="store_true",
        required=True,
    )

    args = parser.parse_args()

    # Live execution intentionally not exposed yet.
    EXECUTE = False

    number = int(args.experiment[1:])

    configure_profile(number)

    lock_path = ROOT / ".v2-experiment.lock"

    with lock_path.open("a") as lock:

        fcntl.flock(
            lock.fileno(),
            fcntl.LOCK_EX | fcntl.LOCK_NB,
        )

        result = preflight(number)

        print(json.dumps(
            result,
            indent=2,
            default=str,
        ))

        print("CAMPAIGN PREFLIGHT PASSED")
        print("Execution authorized: False")
        print("Workloads submitted: 0")


if __name__ == "__main__":
    main()
