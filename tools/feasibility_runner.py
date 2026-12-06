
"""
CarbonFlow-Edge Foreground V2 feasibility runner.

Supports two sequential multi-profile feasibility experiments.
Preserves execution and raw energy evidence.
Verifies computation independently.
Never automatically retries a workload submission.

Usage:
    python -m tools.feasibility_runner F02 --preflight
"""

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


def expected_counts(number):

    return {
        key: value + (
            number - 1
            if key != "scheduling_decisions"
            else 0
        )
        for key, value in EXPECTED_INITIAL_COUNTS.items()
    }


def output_directory(number):

    return ROOT / f"v2-feasibility-F{number:02d}-5s"


# ==================================================
# 2. ENVIRONMENT MONITORING
# ==================================================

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


def verify_monitoring():

    targets = get(
        PROM + "/api/v1/targets",
        {"state": "active"},
    )["data"]["activeTargets"]

    matches = [
        target for target in targets
        if target.get("scrapePool")
        == "serviceMonitor/kepler/kepler/0"
    ]

    assert len(matches) == 1

    target = matches[0]

    assert target["health"] == "up"
    assert target["scrapeInterval"] == "5s"
    assert target["scrapeTimeout"] == "4s"
    assert not target["lastError"]

    def query_value(query):

        result = get(
            PROM + "/api/v1/query",
            {"query": query},
        )

        assert result["status"] == "success"

        series = result["data"]["result"]

        assert len(series) == 1

        value = float(series[0]["value"][1])

        assert math.isfinite(value)

        return value

    availability = query_value('up{job="kepler"}')

    age = query_value(
        'time() - timestamp(up{job="kepler"})'
    )

    assert availability == 1
    assert 0 <= age <= 9

    return {
        "health": target["health"],
        "interval": target["scrapeInterval"],
        "timeout": target["scrapeTimeout"],
        "availability": availability,
        "telemetry_age_seconds": age,
    }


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


# ==================================================
# 3. COMPUTATION VERIFICATION
# ==================================================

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


# ==================================================
# 4. V2 REFERENCE VALIDATION
# ==================================================

def reference_evidence():

    result = load(
        REFERENCE / "validation-result.json"
    )

    assert result["runtime_validation_passed"] is True
    assert result["benchmark_version"] == VERSION
    assert result["baseline_measurement"] is False
    assert len(result["checks"]) == 21
    assert all(result["checks"].values())

    definition = load(
        REFERENCE / "job-definition.json"
    )

    pods = load(
        REFERENCE / "pods.json"
    )

    assert len(pods) == 1

    pod = pods[0]

    assert pod["metadata"]["name"] == result["pod_name"]

    assert any(
        owner.get("uid") == result["job_uid"]
        and owner.get("kind") == "Job"
        and owner.get("controller") is True
        for owner in pod["metadata"].get(
            "ownerReferences", []
        )
    )

    assert pod["status"]["phase"] == "Succeeded"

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

    assert status["state"]["terminated"]["exitCode"] == 0

    assert container["image"] == "busybox:1.36.1"

    assert container["resources"] == REFERENCE_RESOURCES

    assert container["args"] == [
        build_foreground_benchmark_script(DURATION)
    ]

    assert definition["metadata"]["labels"][
        "carbonflow-benchmark-version"
    ] == VERSION

    computation = parse_benchmark_logs(
        (REFERENCE / "benchmark.log").read_text()
    )

    assert computation["iterations"] == result["iterations"]

    assert computation["checksum"] == result["checksum"]

    assert status.get("imageID")

    return {
        "benchmark_version": VERSION,
        "job_uid": result["job_uid"],
        "node": pod["spec"]["nodeName"],
        "image": container["image"],
        "image_id": status["imageID"],
        "command": container["command"],
        "args": container["args"],
        "resources": container["resources"],
    }


# ==================================================
# 5. EXPERIMENT PREFLIGHT
# ==================================================



def configure_profile(number):

    global PROFILE
    global EXPECTED_PROFILE
    global EXPECTED_RESOURCES

    PROFILE = FEASIBILITY_PROFILES[number]

    resource = get_benchmark_resource_profile(PROFILE)

    assert resource.duration_seconds == DURATION

    EXPECTED_PROFILE = dict(
        WORKLOAD_PROFILES[PROFILE]
    )

    EXPECTED_RESOURCES = resource.kubernetes_resources()

    if resource.cpu_limit_millicores == 1000:

        EXPECTED_RESOURCES["limits"]["cpu"] = "1"

    assert EXPECTED_PROFILE["cpu"] == (
        resource.cpu_request_millicores
    )

    assert EXPECTED_PROFILE["memory"] == (
        resource.memory_request_mib
    )

    assert EXPECTED_PROFILE["criticality"] == "flexible"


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


def verify_dry_run_evidence():

    files = verify_hash_manifest(DRY_RUN_EVIDENCE)

    assert "dry-run-results.json" in files

    result = load(
        DRY_RUN_EVIDENCE / "dry-run-results.json"
    )

    assert result["controller_version"] == "v0.6.0"

    assert result["actual_experiments_performed"] == 0

    assert result["model_qualified"] is False

    assert result["automatic_execution_authorized"] is False

    assert len(result["results"]) == 3

    assert {
        item["profile"] for item in result["results"]
    } == {
        CPU250_ENERGY_PROFILE,
        BASELINE_ENERGY_PROFILE,
        CPU1000_ENERGY_PROFILE,
    }

    for item in result["results"]:

        assert item["job_admission_passed"] is True
        assert item["pod_template_verified"] is True
        assert item["dry_run"] is True
        assert item["job_persisted"] is False
        assert item["real_pod_executed"] is False

    selected = next(
        item for item in result["results"]
        if item["profile"] == PROFILE
    )

    assert selected["cpu_limit"] == (
        EXPECTED_RESOURCES["limits"]["cpu"]
    )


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


def runtime_identity():

    assert (
        CONTROLLER_EVIDENCE / "runtime-verification-passed"
    ).is_file()

    verified = load(
        CONTROLLER_EVIDENCE
        / "post-reboot-controller-state.json"
    )

    pod = json.loads(
        kubectl(
            "get", "pod", verified["pod"],
            "-n", NS, "-o", "json",
        )
    )

    assert pod["metadata"]["uid"] == verified["pod_uid"]

    assert not pod["metadata"].get("deletionTimestamp")

    assert pod["status"]["phase"] == "Running"

    containers = pod["status"]["containerStatuses"]

    assert len(containers) == 1

    container = containers[0]

    assert container["name"] == "controller"
    assert container["ready"] is True

    assert container["containerID"] == verified["container_id"]

    assert container["imageID"] == verified["image_id"]

    assert container["restartCount"] == verified["restart_count"]

    assert container["state"]["running"]["startedAt"] == (
        verified["started_at"]
    )

    boot_id = Path(
        "/proc/sys/kernel/random/boot_id"
    ).read_text().strip()

    assert boot_id == verified["boot_id"], (
        "Host reboot detected. Revalidate the environment."
    )

    nodes = json.loads(
        kubectl("get", "nodes", "-o", "json")
    )["items"]

    assert len(nodes) == 1

    node = nodes[0]

    assert not node["spec"].get("unschedulable", False)

    assert any(
        condition["type"] == "Ready"
        and condition["status"] == "True"
        for condition in node["status"]["conditions"]
    )

    return {
        "boot_id": boot_id,
        "kernel": os.uname().release,
        "node": node["metadata"]["name"],
        "node_uid": node["metadata"]["uid"],
        "node_info": node["status"]["nodeInfo"],
        "controller_pod_uid": pod["metadata"]["uid"],
        "controller_container_id": container["containerID"],
        "controller_image_id": container["imageID"],
        "controller_restart_count": container["restartCount"],
    }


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


def archive_pre_registration(directory):

    # Collect before registration, not retrospectively.

    cutoff = math.floor(time.time())

    end = cutoff - 1

    start = cutoff - 90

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

    return archive_metrics(
        directory,
        "pre-registration-telemetry.json",
        selectors,
        start,
        end,
    )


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



def verified_rejected_f01(prior, current_runtime):
    """Verify the closed F01 attempt and account for its unpersisted measurement."""
    from tools.replay_f01 import replay

    recovery = prior.parent / "v2-feasibility-F01-recovery"
    files = verify_hash_manifest(recovery)
    required = {"original-evidence-sha256.json", "rejection-result.json",
                "execution-evidence.json", "recovery-energy-recalculation.json",
                "recovery-raw-energy.json", "preflight.json"}
    if not required.issubset(files):
        raise ValueError("Incomplete F01 recovery evidence")
    hashes = load(recovery / "original-evidence-sha256.json")
    if not {"experiment-failure.json", "execution-evidence.json", "preflight.json"}.issubset(hashes):
        raise ValueError("Missing original F01 evidence")
    for name, digest in hashes.items():
        if Path(name).name != name or not (prior / name).is_file() or (prior / name).is_symlink():
            raise ValueError("Invalid original evidence file")
        if hashlib.sha256((prior / name).read_bytes()).hexdigest() != digest:
            raise ValueError("Original F01 evidence checksum mismatch")
    decision = load(recovery / "rejection-result.json")
    execution = load(prior / "execution-evidence.json")
    report = replay(recovery)
    counts = dict(EXPECTED_INITIAL_COUNTS)
    counts["workloads"] += 1
    counts["workload_runs"] += 1
    if (prior.name != "v2-feasibility-F01-5s"
            or decision["experiment_id"] != "F01"
            or decision["execution_profile"] != CPU250_ENERGY_PROFILE
            or decision["workload_execution_succeeded"] is not True
            or any(decision[k] is not False for k in ("pilot_accepted", "measurement_persisted",
                   "workload_resubmitted", "accepted_for_ml_training", "execution_authorized"))
            or any(decision[k] != execution[k] for k in ("workload_id", "run_id", "pod_uid", "execution_profile"))
            or decision["required_coverage_percent"] != "95"
            or Decimal(decision["actual_coverage_percent"]) != Decimal(str(report["coverage_percent"]))
            or report["coverage_percent"] >= 95
            or decision["database_counts"] != counts
            or load(prior / "preflight.json")["runtime_identity"] != current_runtime):
        raise ValueError("F01 rejection does not match its execution, runtime or database evidence")
    return counts


def prevent_duplicate_attempt(root, number):
    prefix = f"v2-feasibility-F{number:02d}"
    for item in root.iterdir():
        if item.name == prefix or item.name.startswith(prefix + "-"):
            raise ValueError("Existing experiment evidence must be inspected before any new attempt")


def preflight(number):

    prevent_duplicate_attempt(ROOT, number)

    assert BENCHMARK_VERSION == VERSION

    reference = reference_evidence()

    verify_dry_run_evidence()

    verify_execution_gate()

    current_runtime = runtime_identity()

    expected = expected_counts(number)

    for previous in range(1, number):

        prior = output_directory(previous)

        if (prior / "experiment-failure.json").exists():
            expected = verified_rejected_f01(prior, current_runtime)
            continue

        evidence_files = verify_hash_manifest(prior)

        assert "pilot-quality.json" in evidence_files

        assert "preflight.json" in evidence_files

        quality = load(prior / "pilot-quality.json")

        assert quality["execution_profile"] == (
            FEASIBILITY_PROFILES[previous]
        )

        assert quality["experiment_kind"] == "feasibility"

        assert load(
            prior / "preflight.json"
        )["runtime_identity"] == current_runtime

        assert quality["pilot_accepted"] is True
        assert quality["benchmark_version"] == VERSION

    assert get(BASE + "/health")["status"] == "healthy"

    assert get(
        BASE + "/decisions/modes"
    )["execution_authorized"] is False

    assert WORKLOAD_PROFILES[PROFILE] == EXPECTED_PROFILE

    verify_token_expiration()

    monitoring = verify_monitoring()

    sample = environment()

    assert acceptable(sample), sample

    nodes = json.loads(
        kubectl("get", "nodes", "-o", "json")
    )["items"]

    assert len(nodes) == 1

    node = nodes[0]

    assert node["metadata"]["name"] == reference["node"]

    assert not node["spec"].get("unschedulable", False)

    assert any(
        condition["type"] == "Ready"
        and condition["status"] == "True"
        for condition in node["status"]["conditions"]
    )

    controller = json.loads(
        kubectl(
            "get", "deployment",
            "carbonflow-controller",
            "-n", NS,
            "-o", "json",
        )
    )

    assert controller["spec"]["replicas"] == 1

    assert controller["status"].get("readyReplicas") == 1

    assert controller["status"].get("availableReplicas") == 1

    assert controller["status"].get("updatedReplicas") == 1

    assert controller["status"]["observedGeneration"] == (
        controller["metadata"]["generation"]
    )

    controller_container = next(
        item
        for item in controller[
            "spec"
        ]["template"]["spec"]["containers"]
        if item["name"] == "controller"
    )

    assert controller_container["image"] == CONTROLLER_IMAGE

    jobs = json.loads(
        kubectl(
            "get", "jobs",
            "-n", NS,
            "-o", "json",
        )
    )["items"]

    for job in jobs:

        assert any(
            condition["type"] in ("Complete", "Failed")
            and condition["status"] == "True"
            for condition in job.get(
                "status", {}
            ).get("conditions", [])
        ), "Another unfinished Job exists."

    with SessionLocal() as db:

        pending = db.scalars(
            select(WorkloadRun).where(
                WorkloadRun.status.in_(
                    ("unknown", "queued", "running")
                )
            )
        ).all()

        assert not pending, (
            "Unresolved database executions exist."
        )

    before = database_state()

    assert before == expected, before

    dry = submit_smoke_job(
        str(uuid4()),
        dry_run=True,
        profile=PROFILE,
    )

    assert dry["dry_run"] is True
    assert dry["submitted"] is False

    print("V2 runtime reference: PASSED")
    print("Previous feasibility experiment sequence: PASSED")
    print("API health: PASSED")
    print("Monitoring health:", monitoring)
    print("Environment:", sample)
    print("Node readiness: PASSED")
    print("Controller image:", CONTROLLER_IMAGE)
    print("Database records:", before)
    print("Restricted server dry run: PASSED")

    return {
        "benchmark_version": VERSION,
        "pilot_number": number,
        "timestamp": now(),
        "database": before,
        "environment": sample,
        "monitoring": monitoring,
        "reference": reference,
        "controller_image": CONTROLLER_IMAGE,
        "execution_profile": PROFILE,
        "registration_profile": EXPECTED_PROFILE,
        "expected_resources": EXPECTED_RESOURCES,
        "experiment_kind": "feasibility",
        "experiment_id": f"F{number:02d}",
        "runtime_identity": current_runtime,
    }


# ==================================================
# 6. WORKLOAD EXECUTION
# ==================================================

def run_experiment(number):

    directory = output_directory(number)

    print(f"\nApplying {COOLDOWN}-second cooldown.")

    time.sleep(COOLDOWN)

    initial = preflight(number)

    before = initial["database"]
    reference = initial["reference"]

    samples = [initial["environment"]]

    directory.mkdir(
        mode=0o700,
        exist_ok=False,
    )

    save(directory, "preflight.json", initial)

    save(directory, "environment-samples.json", samples)

    stage = "pre-registration-telemetry"

    try:

        archive_pre_registration(directory)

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
            "experiment_kind": "feasibility",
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


# ==================================================
# 7. EXECUTION AND ENERGY EVIDENCE
# ==================================================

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
        "experiment_kind": "feasibility",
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

    assert series["metric"]["pod_id"] == identity.pod_uid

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


# ==================================================
# 8. SCIENTIFIC QUALITY ASSESSMENT
# ==================================================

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

        "largest_gap_at_most_6_seconds":
            gap <= Decimal("6"),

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
        "experiment_id": f"F{number:02d}",
        "experiment_kind": "feasibility",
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

    print(f"\n===== V2 FEASIBILITY F{number:02d} RESULT =====")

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

    print(f"V2 FEASIBILITY F{number:02d} ACCEPTED")


# ==================================================
# 9. ENTRY POINT
# ==================================================

def main():

    global EXECUTE

    if not __debug__:
        raise RuntimeError("Assertions must remain enabled.")

    os.umask(0o077)

    parser = argparse.ArgumentParser(
        description="CarbonFlow V2 feasibility experiments"
    )

    parser.add_argument(
        "experiment",
        choices=("F01", "F02"),
    )

    mode = parser.add_mutually_exclusive_group(
        required=True
    )

    mode.add_argument(
        "--preflight",
        action="store_true",
    )

    mode.add_argument(
        "--execute",
        action="store_true",
    )

    args = parser.parse_args()

    number = int(args.experiment[1:])

    EXECUTE = args.execute

    configure_profile(number)

    print("Experiment:", args.experiment)
    print("Profile:", PROFILE)
    print("Resources:", EXPECTED_RESOURCES)

    lock_path = ROOT / ".v2-experiment.lock"

    with lock_path.open("a") as lock:

        try:

            fcntl.flock(
                lock.fileno(),
                fcntl.LOCK_EX | fcntl.LOCK_NB,
            )

        except BlockingIOError:

            raise SystemExit(
                "Another experiment is already running."
            )

        if args.preflight:

            preflight(number)

            print("FEASIBILITY PREFLIGHT PASSED")
            print("No workloads or measurements created.")

            return

        run_experiment(number)



if __name__ == "__main__":
    main()
