"""Read-only live infrastructure monitoring."""

import json
import math

from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

from fastapi import APIRouter
from fastapi.responses import HTMLResponse


router = APIRouter(
    prefix="/research",
    tags=["Live Operations"],
)

PROMETHEUS = "http://127.0.0.1:9091"

NAMESPACE = "carbonflow-jobs"


def fresh(selector, maximum_age=60):

    return (
        f"{selector} and "
        f"(time() - timestamp({selector}) "
        f"< {maximum_age})"
    )


POD_SELECTOR = (
    'kube_pod_info{namespace="carbonflow-jobs"}'
)

PHASE_SELECTOR = (
    'kube_pod_status_phase{namespace="carbonflow-jobs"}'
)

READY_SELECTOR = (
    'kube_node_status_condition'
    '{condition="Ready",status="true"}'
)

ENERGY_SELECTOR = (
    'kepler_pod_cpu_joules_total'
    '{namespace="kepler",'
    'job="kepler",'
    'pod_namespace="carbonflow-jobs",'
    'zone="package",state="running"}'
)

QUERIES = {
    "nodes": fresh("kube_node_info"),
    "readiness": fresh(READY_SELECTOR),
    "pods": fresh(POD_SELECTOR),
    "phases": f"({fresh(PHASE_SELECTOR)}) == 1",
    "power": (
        f"rate({ENERGY_SELECTOR}[1m]) and "
        f"(time() - timestamp({ENERGY_SELECTOR}) < 15)"
    ),
}


def query(expression):

    url = (
        PROMETHEUS + "/api/v1/query?"
        + urlencode({"query": expression})
    )

    with urlopen(url, timeout=5) as response:

        result = json.load(response)

    if (
        result["status"] != "success"
        or result["data"]["resultType"] != "vector"
    ):

        raise ValueError("Invalid Prometheus response")

    items = []

    for item in result["data"]["result"]:

        value = float(item["value"][1])

        if math.isfinite(value):

            items.append({
                "labels": item["metric"],
                "value": value,
            })

    return items


def live_snapshot():

    results = {}
    errors = []

    for name, expression in QUERIES.items():

        try:

            results[name] = query(expression)

        except Exception:

            results[name] = []
            errors.append(name)

    nodes = {}

    for row in results["nodes"]:

        name = row["labels"].get("node")

        if name:

            nodes[name] = {
                "name": name,
                "ready": None,
                "pod_count": 0,
                "architecture":
                    row["labels"].get("architecture"),
                "kubernetes_version":
                    row["labels"].get("kubelet_version"),
            }

    readiness = {}

    for row in results["readiness"]:

        name = row["labels"].get("node")

        if name and row["value"] in (0, 1):

            readiness.setdefault(name, set()).add(
                row["value"] == 1
            )

    for name, states in readiness.items():

        if name in nodes and len(states) == 1:

            nodes[name]["ready"] = next(iter(states))

    phases = {}

    for row in results["phases"]:

        labels = row["labels"]

        uid = labels.get("uid")

        if uid and row["value"] == 1:

            phases.setdefault(uid, set()).add(
                labels.get("phase", "Unknown")
            )

    power = {}

    for row in results["power"]:

        uid = row["labels"].get("pod_id")

        value = row["value"]

        if uid and value >= 0:

            power.setdefault(uid, []).append({
                "value": value,
                "node": row["labels"].get("node_name"),
                "pod": row["labels"].get("pod_name"),
            })

    pods = {}

    for row in results["pods"]:

        labels = row["labels"]

        uid = labels.get("uid")

        if not uid:

            continue

        name = labels.get("pod", "Unknown")
        node = labels.get("node")

        state = phases.get(uid, set())

        phase = (
            next(iter(state))
            if len(state) == 1
            else "Unknown"
        )

        observations = power.get(uid, [])

        watts = None

        if (
            len(observations) == 1
            and phase == "Running"
            and observations[0]["node"] == node
            and observations[0]["pod"] == name
        ):

            watts = observations[0]["value"]

        pods[uid] = {
            "name": name,
            "node": node,
            "phase": phase,
            "estimated_cpu_package_power_watts": watts,
        }

    for pod in pods.values():

        if pod["node"] in nodes:

            nodes[pod["node"]]["pod_count"] += 1

    if not nodes or errors:

        status = "degraded"

    else:

        status = "available"

    return {
        "status": status,
        "timestamp": datetime.now(
            timezone.utc
        ).isoformat(),
        "namespace": NAMESPACE,
        "nodes": sorted(
            nodes.values(),
            key=lambda x: x["name"],
        ),
        "pods": sorted(
            pods.values(),
            key=lambda x: x["name"],
        ),
        "unavailable_queries": errors,
        "power_scope": "attributed_cpu_package",
        "power_method": "one_minute_counter_rate",
        "whole_device_power_measured": False,
        "execution_authorized": False,
        "live_carbon_data": False,
    }


@router.get("/operations/snapshot")
def operations_snapshot():

    return live_snapshot()


@router.get(
    "/operations",
    response_class=HTMLResponse,
)
def operations_dashboard():

    template = Path(__file__).with_suffix(".html")

    return HTMLResponse(
        template.read_text(encoding="utf-8"),
        headers={"Cache-Control": "no-store"},
    )
