"""Sequential fixed-work research campaign runner."""

import hashlib
import json
import math
import os
import signal
import subprocess
import time

from datetime import datetime, timezone
from pathlib import Path

from tools import campaign_runner as previous
from tools import campaign_controller as cc
from tools import fixed_work_energy as energy
from tools import fixed_work_plan as planner
from backend.app.services import fixed_work_benchmark as fw


ROOT = Path("evidence/fixed-work-v1")
ORIGINAL = Path("evidence/campaign-v1")
NS = "carbonflow-jobs"

PLAN_HASH = (
    "99eebd3d82a52d516de87fe7c7b0a3cf2"
    "ded7faed38e8c8e2aa14a4208c961ae"
)

DATABASE = {
    "workloads": 39,
    "workload_runs": 36,
    "workload_energy_measurements": 23,
    "scheduling_decisions": 3,
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def now():
    return datetime.now(timezone.utc).isoformat()


def load(path):
    return json.loads(path.read_text())


def save(path, value):
    with path.open("x") as output:
        json.dump(
            value, output, indent=2,
            default=str, allow_nan=False,
        )
        output.write("\n")


def digest(path):
    return hashlib.sha256(
        path.read_bytes()
    ).hexdigest()


def kubectl(*args):
    result = subprocess.run(
        ["sudo", "-n", "k3s", "kubectl", *args],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return result.stdout


def kube(*args):
    return json.loads(
        kubectl(*args, "-o", "json")
    )


def verify_environment():
    result = previous.environment()

    require(
        previous.acceptable(result),
        "Environment unacceptable: " + str(result),
    )

    return result


def verify_database():
    require(
        previous.database_state() == DATABASE,
        "Database checkpoint changed",
    )


def runtime_snapshot():
    nodes = kube("get", "nodes")["items"]

    require(len(nodes) == 1, "Unexpected node count")

    node = nodes[0]

    require(
        not node["spec"].get("unschedulable", False),
        "Node unschedulable",
    )

    require(
        any(
            c["type"] == "Ready"
            and c["status"] == "True"
            for c in node["status"]["conditions"]
        ),
        "Node not ready",
    )

    boot = Path(
        "/proc/sys/kernel/random/boot_id"
    ).read_text().strip()

    info = node["status"]["nodeInfo"]

    require(
        info["bootID"] == boot,
        "Boot identity mismatch",
    )

    name = node["metadata"]["name"]

    deployment = kube(
        "-n", NS, "get", "deployment",
        "carbonflow-controller",
    )

    require(
        deployment["spec"]["replicas"] == 1
        and all(
            deployment["status"].get(key) == 1
            for key in (
                "readyReplicas",
                "updatedReplicas",
                "availableReplicas",
            )
        )
        and deployment["status"]["observedGeneration"]
        == deployment["metadata"]["generation"],
        "Controller unavailable",
    )

    def pod_identity(namespace, prefix, container_name):
        pods = kube(
            "-n", namespace, "get", "pods"
        )["items"]

        active = [
            pod for pod in pods
            if pod["metadata"]["name"].startswith(prefix)
            and pod["status"]["phase"] == "Running"
            and not pod["metadata"].get("deletionTimestamp")
        ]

        require(
            len(active) == 1,
            "Unexpected active pod count: " + prefix,
        )

        pod = active[0]

        require(
            pod["spec"]["nodeName"] == name,
            "Unexpected execution node",
        )

        statuses = [
            c for c in pod["status"]["containerStatuses"]
            if c["name"] == container_name
        ]

        require(
            len(statuses) == 1
            and statuses[0]["ready"] is True,
            "Container unavailable: " + container_name,
        )

        c = statuses[0]

        return {
            "pod_uid": pod["metadata"]["uid"],
            "container_id": c["containerID"],
            "image_id": c["imageID"],
            "restart_count": c["restartCount"],
            "started_at": c["state"]["running"]["startedAt"],
        }

    return {
        "boot_id": boot,
        "kernel": os.uname().release,
        "node": name,
        "node_uid": node["metadata"]["uid"],
        "node_info": info,
        "controller": pod_identity(
            NS, "carbonflow-controller-", "controller"
        ),
        "kepler": pod_identity(
            "kepler", "kepler-", "kepler"
        ),
    }


def validate_hardware(current):
    historical = load(
        ORIGINAL / "runtime-baseline.json"
    )["runtime_identity"]

    for key in ("node", "node_uid", "kernel"):
        require(
            current[key] == historical[key],
            "Historical hardware mismatch: " + key,
        )

    for key in (
        "machineID",
        "systemUUID",
        "architecture",
        "containerRuntimeVersion",
        "kubeletVersion",
        "osImage",
    ):
        require(
            current["node_info"][key]
            == historical["node_info"][key],
            "Node configuration changed: " + key,
        )

    require(
        current["controller"]["image_id"]
        == historical["controller_image_id"],
        "Controller image changed",
    )


def monitoring(interval, timeout):
    result = previous.verify_monitoring()

    require(
        result["interval"] == interval
        and result["timeout"] == timeout,
        "Unexpected monitoring cadence",
    )

    return result


def wait_monitoring(interval, timeout):
    deadline = time.monotonic() + 180
    consecutive = 0

    while time.monotonic() < deadline:
        try:
            result = monitoring(interval, timeout)
        except Exception:
            consecutive = 0
        else:
            consecutive += 1
            if consecutive == 3:
                return result

        time.sleep(5)

    raise RuntimeError("Monitoring stabilization failed")


def monitor_patch(uid, before, after):
    patch = [
        {
            "op": "test",
            "path": "/metadata/uid",
            "value": uid,
        }
    ]

    for field, old, new in (
        ("interval", before[0], after[0]),
        ("scrapeTimeout", before[1], after[1]),
    ):
        path = "/spec/endpoints/0/" + field

        patch.extend([
            {"op": "test", "path": path, "value": old},
            {"op": "replace", "path": path, "value": new},
        ])

    kubectl(
        "-n", "kepler", "patch",
        "servicemonitor", "kepler",
        "--type=json", "-p", json.dumps(patch),
    )


def job_complete(job):
    return any(
        c["type"] == "Complete"
        and c["status"] == "True"
        for c in job.get("status", {}).get(
            "conditions", []
        )
    )


def run_slot(experiment_id, authorization):
    require(__debug__, "Python assertions disabled")

    previous.EXECUTE = False
    previous.verify_execution_gate()

    require(
        digest(ROOT / "plan.json") == PLAN_HASH,
        "Plan checksum mismatch",
    )

    require(
        cc.inspect_campaign(ORIGINAL) is None,
        "Original campaign validation failed",
    )

    plan = load(ROOT / "plan.json")

    require(
        plan["execution_authorized"] is False
        and plan["automatic_retries"] is False,
        "Invalid campaign authorization",
    )

    for slot in plan["experiments"]:
        require(
            digest(ROOT / slot["job_manifest"])
            == slot["job_manifest_sha256"],
            "Job manifest checksum mismatch",
        )

    slot = next(
        item for item in plan["experiments"]
        if item["experiment_id"] == experiment_id
    )

    require(
        slot["experiment_id"] == experiment_id
        and slot["cpu_limit_millicores"] in (500, 1000),
        "Incorrect experiment",
    )

    directory = ROOT / "runs" / experiment_id

    require(
        not directory.exists(),
        "Experiment evidence already exists. Do not retry.",
    )

    previous.ensure_idle()
    verify_database()
    environment = verify_environment()

    runtime = runtime_snapshot()
    validate_hardware(runtime)

    require(
        runtime["node"] == plan["node"],
        "Planned node mismatch",
    )

    initial_monitoring = monitoring("5s", "4s")

    baseline = ROOT / "runtime-baseline.json"

    if baseline.exists():
        saved = load(baseline)

        require(
            saved["runtime_identity"] == runtime
            and saved["plan_sha256"] == PLAN_HASH
            and saved["database"] == DATABASE,
            "New runtime baseline changed",
        )
    else:
        save(baseline, {
            "campaign_id": plan["campaign_id"],
            "timestamp": now(),
            "plan_sha256": PLAN_HASH,
            "original_baseline_sha256": digest(
                ORIGINAL / "runtime-baseline.json"
            ),
            "runtime_identity": runtime,
            "environment": environment,
            "monitoring": initial_monitoring,
            "database": DATABASE,
            "execution_authorized": False,
        })

    print("New runtime baseline: VERIFIED")
    print("External power: CONNECTED")
    print("Original campaign: PRESERVED")
    print("Database: VERIFIED")

    manifest = ROOT / slot["job_manifest"]
    definition = load(manifest)
    name = slot["job_name"]

    require(
        not kube("-n", NS, "get", "jobs")["items"],
        "Unexpected existing Jobs",
    )

    kubectl(
        "create", "--dry-run=server",
        "-f", str(manifest),
    )

    require(
        authorization == "EXECUTE-W02-W06",
        "Remaining campaign authorization declined",
    )

    monitor = kube(
        "-n", "kepler", "get",
        "servicemonitor", "kepler",
    )

    require(
        len(monitor["spec"]["endpoints"]) == 1,
        "Unexpected monitoring endpoint count",
    )

    monitor_uid = monitor["metadata"]["uid"]
    changed = False
    job_uid = None

    def verify_runtime():
        require(
            runtime_snapshot() == runtime,
            "Runtime identity changed",
        )

    try:
        verify_environment()
        verify_runtime()

        monitor_patch(
            monitor_uid, ("5s", "4s"), ("2s", "2s")
        )

        changed = True

        wait_monitoring("2s", "2s")

        print("Two-second monitoring: READY")

        idle = []
        start = time.monotonic()

        while time.monotonic() - start < 180:
            idle.append(verify_environment())
            monitoring("2s", "2s")

            print(
                "Idle observation:",
                int(time.monotonic() - start),
                "/ 180 seconds",
                flush=True,
            )

            time.sleep(5)

        verify_runtime()
        verify_environment()
        verify_database()
        previous.ensure_idle()
        previous.verify_execution_gate()

        require(
            not kube("-n", NS, "get", "jobs")["items"],
            "Unexpected Job before submission",
        )

        directory.mkdir(parents=True, mode=0o700)

        save(directory / "idle-observation.json", idle)

        save(directory / "submission-intent.json", {
            "timestamp": now(),
            "experiment_id": experiment_id,
            "manifest_sha256": digest(manifest),
            "runtime_baseline_sha256": digest(baseline),
        })

        job = kube("create", "-f", str(manifest))
        job_uid = job["metadata"]["uid"]

        save(directory / "job-created.json", job)

        print(
            experiment_id,
            "SUBMITTED: CPU",
            slot["cpu_limit_millicores"],
            "200 million iterations",
        )

        observations = []
        deadline = time.monotonic() + 450

        while time.monotonic() < deadline:
            observations.append(verify_environment())

            monitoring("2s", "2s")

            job = kube("-n", NS, "get", "job", name)

            require(
                job["metadata"]["uid"] == job_uid,
                "Job identity changed",
            )

            status = job.get("status", {})

            require(
                status.get("failed", 0) == 0,
                "Experimental Job failed",
            )

            print(
                experiment_id + ":",
                "Active:", status.get("active", 0),
                "Succeeded:", status.get("succeeded", 0),
                "Temperature:",
                observations[-1]["cpu_package_temperature_c"],
                flush=True,
            )

            if job_complete(job):
                break

            time.sleep(5)
        else:
            raise RuntimeError("Experimental Job timed out")

        save(directory / "environment-samples.json", observations)
        save(directory / "kubernetes-job.json", job)

        require(
            job["status"].get("succeeded") == 1,
            "Unexpected successful Job count",
        )

        pods = kube(
            "-n", NS, "get", "pods",
            "-l", f"batch.kubernetes.io/job-name={name}",
        )["items"]

        require(len(pods) == 1, "Unexpected pod count")

        pod = pods[0]

        save(directory / "kubernetes-pod.json", pod)

        require(
            any(
                owner["uid"] == job_uid
                and owner["kind"] == "Job"
                and owner.get("controller") is True
                for owner in pod["metadata"]["ownerReferences"]
            ),
            "Pod ownership mismatch",
        )

        require(
            pod["status"]["phase"] == "Succeeded"
            and pod["spec"]["nodeName"] == plan["node"],
            "Pod execution verification failed",
        )

        containers = pod["spec"]["containers"]
        statuses = pod["status"]["containerStatuses"]

        require(
            len(containers) == len(statuses) == 1,
            "Unexpected container count",
        )

        container = containers[0]
        status = statuses[0]

        require(
            status["name"] == container["name"]
            and status["restartCount"] == 0,
            "Unexpected container restart or identity",
        )

        terminated = status["state"]["terminated"]

        require(
            terminated["exitCode"] == 0,
            "Container exit failure",
        )

        require(
            planner.pinned_image(container, status)
            == plan["image"],
            "Container image mismatch",
        )

        expected = definition[
            "spec"
        ]["template"]["spec"]["containers"][0]

        for key in ("command", "args", "resources"):
            require(
                container[key] == expected[key],
                "Benchmark configuration changed: " + key,
            )

        identity = {
            "job_name": name,
            "job_uid": job_uid,
            "pod_uid": pod["metadata"]["uid"],
            "pod_name": pod["metadata"]["name"],
            "node": pod["spec"]["nodeName"],
            "started_at": terminated["startedAt"],
            "finished_at": terminated["finishedAt"],
        }

        save(directory / "execution-evidence.json", identity)

        logs = kubectl(
            "-n", NS, "logs",
            identity["pod_name"],
            "-c", container["name"],
        )

        with (directory / "benchmark.log").open("x") as out:
            out.write(logs)

        computation = fw.parse_fixed_work_logs(
            logs,
            expected_iterations=plan["target_iterations"],
        )

        save(directory / "computation.json", computation)

        start = energy.timestamp(identity["started_at"])
        end = energy.timestamp(identity["finished_at"])

        require(
            0 < end - start <= 365,
            "Invalid execution duration",
        )

        require(
            abs(
                end - start
                - computation["elapsed_seconds"]
            ) <= 5,
            "Execution duration mismatch",
        )

        time.sleep(8)

        window = math.ceil(end - start) + 1

        selector = (
            'kepler_pod_cpu_joules_total'
            '{zone="package",'
            'namespace="kepler",'
            'job="kepler",'
            'pod_namespace="carbonflow-jobs",'
            f'pod_id="{identity["pod_uid"]}"'
            '}'
        )

        raw = previous.get(
            previous.PROM + "/api/v1/query",
            {
                "query": f"{selector}[{window}s]",
                "time": end,
                "timeout": "8s",
            },
        )

        save(directory / "prometheus-raw-energy.json", raw)

        measurement = energy.calculate_verified_energy(
            raw, identity
        )

        save(directory / "energy-measurement.json", measurement)

        verify_runtime()
        verify_environment()
        verify_database()
        previous.verify_execution_gate()

        result = {
            "experiment_id": experiment_id,
            "cpu_limit_millicores": slot["cpu_limit_millicores"],
            "iterations": computation["iterations"],
            "checksum": computation["checksum"],
            "elapsed_seconds": computation["elapsed_seconds"],
            "iterations_per_second":
                computation["iterations_per_second"],
            "observed_energy_joules":
                measurement["observed_energy_joules"],
            "coverage_percent":
                measurement["coverage_percent"],
            "sample_count":
                measurement["sample_count"],
            "largest_sample_gap_seconds":
                measurement["largest_sample_gap_seconds"],
            "energy_scope": measurement["energy_scope"],
            "extrapolated": False,
            "accepted": True,
            "production_qualified": False,
        }

    except BaseException as error:
        if directory.exists():
            save(directory / "failure.json", {
                "timestamp": now(),
                "error": repr(error),
                "accepted": False,
                "automatic_retry": False,
            })

        if job_uid is not None:
            job = kube("-n", NS, "get", "job", name)

            if (
                job["metadata"]["uid"] == job_uid
                and not job_complete(job)
            ):
                patch = [
                    {
                        "op": "test",
                        "path": "/metadata/uid",
                        "value": job_uid,
                    },
                    {
                        "op": "add",
                        "path": "/spec/suspend",
                        "value": True,
                    },
                ]

                kubectl(
                    "-n", NS, "patch", "job", name,
                    "--type=json", "-p", json.dumps(patch),
                )

        print("Experiment stopped. Preserve evidence.")
        raise

    finally:
        current = kube(
            "-n", "kepler", "get",
            "servicemonitor", "kepler",
        )

        endpoint = current["spec"]["endpoints"][0]

        cadence = (
            endpoint["interval"],
            endpoint["scrapeTimeout"],
        )

        if changed or cadence == ("2s", "2s"):
            if cadence == ("2s", "2s"):
                monitor_patch(
                    monitor_uid,
                    ("2s", "2s"),
                    ("5s", "4s"),
                )

            wait_monitoring("5s", "4s")

        print("Monitoring restored: 5s / 4s")

        previous.EXECUTE = False
        previous.verify_execution_gate()
        verify_database()

        print("Database unchanged.")
        print("Experimental API: PROTECTED")

    save(directory / "result.json", result)

    with (directory / "SHA256SUMS").open("x") as out:
        for path in sorted(directory.iterdir()):
            if path.name != "SHA256SUMS":
                out.write(
                    f"{digest(path)}  {path.name}\n"
                )

    print(f"\n===== {experiment_id} VERIFIED RESULT =====")

    for key, value in result.items():
        print(f"{key}: {value}")

    print(experiment_id, "FIXED-WORK EXPERIMENT ACCEPTED")


def interrupt(signum, frame):
    raise KeyboardInterrupt("Experiment interrupted")





from decimal import Decimal
from statistics import mean
from kubernetes import client, config
from kubernetes.client.exceptions import ApiException


EVIDENCE_FILES = {
    "benchmark.log",
    "computation.json",
    "energy-measurement.json",
    "environment-samples.json",
    "execution-evidence.json",
    "idle-observation.json",
    "job-created.json",
    "kubernetes-job.json",
    "kubernetes-pod.json",
    "prometheus-raw-energy.json",
    "result.json",
    "submission-intent.json",
}


def verify_accepted(slot):

    identifier = slot["experiment_id"]

    directory = ROOT / "runs" / identifier

    require(
        directory.is_dir() and not directory.is_symlink(),
        "Missing accepted experiment: " + identifier,
    )

    expected_files = EVIDENCE_FILES | {"SHA256SUMS"}

    require(
        {p.name for p in directory.iterdir()}
        == expected_files,
        "Unexpected evidence inventory: " + identifier,
    )

    manifest = {}

    for line in (
        directory / "SHA256SUMS"
    ).read_text().splitlines():

        sha, name = line.split("  ", 1)

        require(
            name in EVIDENCE_FILES
            and name not in manifest,
            "Invalid evidence manifest",
        )

        path = directory / name

        require(
            path.is_file()
            and not path.is_symlink()
            and digest(path) == sha,
            "Evidence checksum mismatch: " + name,
        )

        manifest[name] = sha

    require(
        set(manifest) == EVIDENCE_FILES,
        "Incomplete evidence manifest",
    )

    result = load(directory / "result.json")

    require(
        result["experiment_id"] == identifier
        and result["accepted"] is True
        and result["production_qualified"] is False
        and result["iterations"] == 200_000_000
        and result["checksum"] == 16315
        and result["cpu_limit_millicores"]
        == slot["cpu_limit_millicores"]
        and result["extrapolated"] is False,
        "Invalid accepted result: " + identifier,
    )

    intent = load(
        directory / "submission-intent.json"
    )

    require(
        intent["experiment_id"] == identifier
        and intent["manifest_sha256"]
        == slot["job_manifest_sha256"]
        and intent["runtime_baseline_sha256"]
        == digest(ROOT / "runtime-baseline.json"),
        "Experiment provenance mismatch",
    )

    identity = load(
        directory / "execution-evidence.json"
    )

    job = load(directory / "kubernetes-job.json")

    pod = load(directory / "kubernetes-pod.json")

    require(
        identity["job_name"] == slot["job_name"]
        and identity["job_uid"] == job["metadata"]["uid"]
        and identity["pod_uid"] == pod["metadata"]["uid"]
        and job_complete(job)
        and pod["status"]["phase"] == "Succeeded",
        "Execution identity mismatch",
    )

    computation = fw.parse_fixed_work_logs(
        (directory / "benchmark.log").read_text()
    )

    for field in (
        "iterations",
        "checksum",
        "elapsed_seconds",
        "iterations_per_second",
    ):

        require(
            Decimal(str(computation[field]))
            == Decimal(str(result[field])),
            "Computation replay mismatch: " + field,
        )

    raw = load(
        directory / "prometheus-raw-energy.json"
    )

    measurement = energy.calculate_verified_energy(
        raw, identity
    )

    stored = load(
        directory / "energy-measurement.json"
    )

    for field in (
        "observed_energy_joules",
        "coverage_percent",
        "sample_count",
        "largest_sample_gap_seconds",
    ):

        value = Decimal(str(measurement[field]))

        require(
            value == Decimal(str(stored[field]))
            and value == Decimal(str(result[field])),
            "Energy replay mismatch: " + field,
        )

    require(
        result["energy_scope"] == "attributed_cpu_package",
        "Unexpected energy scope",
    )

    print(identifier, ": EVIDENCE VERIFIED")

    return result, identity


def cleanup_accepted(slots):

    accepted = {}

    for slot in slots:

        result, identity = verify_accepted(slot)

        accepted[identity["job_name"]] = identity

    jobs = kube("-n", NS, "get", "jobs")["items"]

    # Never delete unknown or unfinished Jobs.
    for job in jobs:

        name = job["metadata"]["name"]

        require(
            name in accepted,
            "Unexpected Job in namespace: " + name,
        )

        require(
            job["metadata"]["uid"]
            == accepted[name]["job_uid"]
            and job_complete(job)
            and job["status"].get("succeeded") == 1
            and job["status"].get("failed", 0) == 0,
            "Refusing deletion of unverified Job",
        )

    if jobs:

        config.load_kube_config(
            config_file=os.environ.get("KUBECONFIG")
        )

        api = client.BatchV1Api()

        for job in jobs:

            name = job["metadata"]["name"]

            uid = job["metadata"]["uid"]

            options = client.V1DeleteOptions(
                propagation_policy="Foreground",
                preconditions=client.V1Preconditions(
                    uid=uid
                ),
            )

            try:

                api.delete_namespaced_job(
                    name=name,
                    namespace=NS,
                    body=options,
                )

            except ApiException as error:

                if error.status != 404:
                    raise

            print(
                name,
                ": accepted evidence preserved; "
                "Kubernetes cleanup requested",
            )

    accepted_uids = {
        item["job_uid"]
        for item in accepted.values()
    }

    deadline = time.monotonic() + 90

    while time.monotonic() < deadline:

        jobs = kube(
            "-n", NS, "get", "jobs"
        )["items"]

        pods = kube(
            "-n", NS, "get", "pods"
        )["items"]

        old_pods = [
            pod for pod in pods
            if any(
                owner["uid"] in accepted_uids
                for owner in pod["metadata"].get(
                    "ownerReferences", []
                )
            )
        ]

        if not jobs and not old_pods:

            print("Experiment namespace quota cleared.")

            return

        time.sleep(3)

    raise RuntimeError(
        "Accepted Job cleanup did not complete"
    )


def report_results(plan):

    records = []

    identities = []

    for slot in plan["experiments"]:

        result, identity = verify_accepted(slot)

        records.append(result)

        identities.append(identity)

    require(
        len(records) == 6
        and len({
            item["pod_uid"] for item in identities
        }) == 6
        and len({
            item["job_uid"] for item in identities
        }) == 6,
        "Incomplete or duplicate experiment identities",
    )

    groups = {
        cpu: [
            item for item in records
            if item["cpu_limit_millicores"] == cpu
        ]
        for cpu in (500, 1000)
    }

    require(
        all(len(items) == 3 for items in groups.values()),
        "Incorrect experimental distribution",
    )

    means = {
        cpu: mean(
            float(item["observed_energy_joules"])
            for item in items
        )
        for cpu, items in groups.items()
    }

    runtimes = {
        cpu: mean(
            float(item["elapsed_seconds"])
            for item in items
        )
        for cpu, items in groups.items()
    }

    pairs = []

    for index in range(3):

        pair = records[index * 2:index * 2 + 2]

        a = next(
            item for item in pair
            if item["cpu_limit_millicores"] == 500
        )

        b = next(
            item for item in pair
            if item["cpu_limit_millicores"] == 1000
        )

        a_energy = float(a["observed_energy_joules"])
        b_energy = float(b["observed_energy_joules"])

        pairs.append({
            "pair": index + 1,
            "cpu500_energy_joules": a_energy,
            "cpu1000_energy_joules": b_energy,
            "observed_energy_reduction_percent":
                100 * (b_energy - a_energy) / b_energy,
        })

    reduction = (
        100 * (means[1000] - means[500])
        / means[1000]
    )

    report = {
        "campaign_id": plan["campaign_id"],
        "plan_sha256": PLAN_HASH,
        "runtime_baseline_sha256":
            digest(ROOT / "runtime-baseline.json"),
        "accepted_experiments": 6,
        "iterations_per_experiment": 200_000_000,
        "energy_scope": "attributed_cpu_package",
        "cpu500_mean_observed_energy_joules":
            means[500],
        "cpu1000_mean_observed_energy_joules":
            means[1000],
        "cpu500_mean_runtime_seconds":
            runtimes[500],
        "cpu1000_mean_runtime_seconds":
            runtimes[1000],
        "observed_energy_reduction_percent":
            reduction,
        "paired_results": pairs,
        "records": records,
        "actual_equal_work_executed": True,
        "whole_device_energy_measured": False,
        "actual_carbon_savings_measured": False,
        "production_qualified": False,
        "limitations": [
            "Single physical machine",
            "Three paired comparisons",
            "Partial energy coverage",
            "Observed CPU-package energy only",
            "No energy extrapolation",
        ],
    }

    verify_database()

    previous.verify_execution_gate()

    destination = ROOT / "campaign-summary.json"

    require(
        not destination.exists(),
        "Campaign summary already exists",
    )

    save(destination, report)

    with (
        ROOT / "campaign-summary.sha256"
    ).open("x") as output:

        output.write(
            f"{digest(destination)}  {destination.name}\n"
        )

    print("\n===== COMPLETE FIXED-WORK RESULTS =====")

    for item in records:

        print(
            item["experiment_id"],
            "| CPU:", item["cpu_limit_millicores"],
            "| Energy:", item["observed_energy_joules"], "J",
            "| Runtime:", item["elapsed_seconds"], "s",
        )

    print("\nCPU500 mean energy:", means[500], "J")
    print("CPU1000 mean energy:", means[1000], "J")

    print("CPU500 mean runtime:", runtimes[500], "s")
    print("CPU1000 mean runtime:", runtimes[1000], "s")

    print("\nMeasured paired energy comparison:")

    for pair in pairs:
        print(pair)

    print(
        "\nObserved energy reduction percentage:",
        reduction,
    )

    print("Accepted experiments: 6/6")
    print("Database unchanged.")
    print("Actual carbon savings measured: False")
    print("Production qualification: False")
    print("FIXED-WORK CAMPAIGN COMPLETED")


def main():

    previous.EXECUTE = False

    previous.verify_execution_gate()

    verify_database()

    require(
        digest(ROOT / "plan.json") == PLAN_HASH,
        "Plan checksum mismatch",
    )

    require(
        cc.inspect_campaign(ORIGINAL) is None,
        "Original campaign integrity failure",
    )

    plan = load(ROOT / "plan.json")

    baseline = load(ROOT / "runtime-baseline.json")

    require(
        baseline["plan_sha256"] == PLAN_HASH,
        "Invalid runtime baseline provenance",
    )

    require(
        runtime_snapshot()
        == baseline["runtime_identity"],
        "Runtime changed since W01. Do not continue.",
    )

    validate_hardware(baseline["runtime_identity"])

    verify_environment()

    monitoring("5s", "4s")

    slots = plan["experiments"]

    require(
        [slot["cpu_limit_millicores"] for slot in slots]
        == [500, 1000, 1000, 500, 500, 1000],
        "Unexpected experimental sequence",
    )

    for slot in slots:

        require(
            digest(ROOT / slot["job_manifest"])
            == slot["job_manifest_sha256"],
            "Job manifest checksum mismatch",
        )

    accepted = []

    pending = []

    for slot in slots:

        directory = (
            ROOT / "runs" / slot["experiment_id"]
        )

        if directory.exists():

            require(
                not pending,
                "Out-of-order experimental evidence",
            )

            verify_accepted(slot)

            accepted.append(slot)

        else:

            pending.append(slot)

    require(
        bool(accepted)
        and accepted[0]["experiment_id"] == "W01",
        "W01 verification required",
    )

    require(
        not (ROOT / "campaign-summary.json").exists()
        and not (ROOT / "campaign-summary.sha256").exists(),
        "Campaign summary already exists",
    )

    print("\nAccepted:", len(accepted))
    print("Remaining:", len(pending))

    for slot in pending:

        print(
            slot["experiment_id"],
            "| CPU:", slot["cpu_limit_millicores"],
        )

    authorization = input(
        "\nType EXECUTE-W02-W06 to authorize: "
    ).strip()

    require(
        authorization == "EXECUTE-W02-W06",
        "Authorization declined",
    )

    for slot in pending:

        verify_environment()

        verify_database()

        require(
            runtime_snapshot()
            == baseline["runtime_identity"],
            "Runtime changed before next experiment",
        )

        cleanup_accepted(accepted)

        print("\n====================================")
        print("STARTING:", slot["experiment_id"])
        print("====================================")

        run_slot(
            slot["experiment_id"],
            authorization,
        )

        verify_accepted(slot)

        accepted.append(slot)

        print("Campaign progress:", len(accepted), "/ 6")

    report_results(plan)


if __name__ == "__main__":

    signal.signal(signal.SIGTERM, interrupt)

    try:

        main()

    except subprocess.CalledProcessError as error:

        print("Command failed:", error)

        if error.stderr:
            print(error.stderr)

        raise
