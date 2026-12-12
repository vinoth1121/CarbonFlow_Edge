
from pathlib import Path

from fastapi import FastAPI, HTTPException

from kubernetes import client, config
from kubernetes.client.exceptions import ApiException
from kubernetes.config.config_exception import ConfigException

from .services.prometheus import get_cpu_package_power

from backend.app.api.routes.workloads import (
    router as workloads_router,
)

from backend.app.api.routes.energy import (
    router as energy_router,
)

from backend.app.api.routes.carbon import (
    router as carbon_router,
)

from backend.app.api.routes.carbon_intelligence import (
    router as carbon_intelligence_router,
)

from backend.app.api.routes.decisions import (
    router as decisions_router,
)

from backend.app.api.routes.research_energy import (
    router as research_energy_router,
)

from backend.app.api.routes.research_schedule import (
    router as research_schedule_router,
)


app = FastAPI(
    title="CarbonFlow-Edge API",
    description=(
        "Carbon-Aware Workflow Orchestration "
        "for Distributed AI and Edge Computing"
    ),
    version="0.1.0",
)


# ==================================================
# API ROUTER REGISTRATION
# ==================================================

app.include_router(
    workloads_router,
    prefix="/api/v1",
)

app.include_router(
    energy_router,
    prefix="/api/v1",
)

app.include_router(
    carbon_router,
    prefix="/api/v1",
)

app.include_router(
    carbon_intelligence_router,
    prefix="/api/v1",
)

app.include_router(
    decisions_router,
    prefix="/api/v1",
)

app.include_router(
    research_energy_router,
    prefix="/api/v1",
)

app.include_router(
    research_schedule_router,
    prefix="/api/v1",
)

from backend.app.api.routes.research_results import (
    router as research_results_router,
)

app.include_router(
    research_results_router,
    prefix="/api/v1",
)

from backend.app.api.routes.research_dashboard import (
    router as research_dashboard_router,
)

app.include_router(
    research_dashboard_router,
    prefix="/api/v1",
)

from backend.app.api.routes.research_operations import (
    router as research_operations_router,
)

app.include_router(
    research_operations_router,
    prefix="/api/v1",
)

from backend.app.api.routes.research_decision import (
    router as research_decision_router,
)

app.include_router(
    research_decision_router,
    prefix="/api/v1",
)

from backend.app.api.routes.control_centre import (
    router as control_centre_router,
)

app.include_router(
    control_centre_router,
    prefix="/api/v1",
)

from backend.app.api.routes.workload_centre import (
    router as workload_centre_router,
)

app.include_router(
    workload_centre_router,
    prefix="/api/v1",
)

from backend.app.api.routes.carbon_centre import (
    router as carbon_centre_router,
)

app.include_router(
    carbon_centre_router,
    prefix="/api/v1",
)

from backend.app.api.routes.decision_centre import (
    router as decision_centre_router,
)

app.include_router(
    decision_centre_router,
    prefix="/api/v1",
)


from backend.app.api.routes.edge_intelligence import router as edge_intelligence_router

app.include_router(edge_intelligence_router, prefix="/api/v1")


# ==================================================
# API HEALTH CHECK
# ==================================================

@app.get("/api/v1/health")
def health():

    return {
        "project": "CarbonFlow-Edge",
        "version": "0.1.0",
        "status": "healthy",
    }


# ==================================================
# KUBERNETES INFRASTRUCTURE DISCOVERY
# ==================================================

@app.get("/api/v1/nodes")
def get_nodes():

    try:

        kubeconfig_path = (
            Path.home() / ".kube" / "config"
        )

        config.load_kube_config(
            config_file=str(kubeconfig_path)
        )

        api = client.CoreV1Api()

        response = api.list_node()

        nodes = []

        for node in response.items:

            node_name = node.metadata.name

            capacity = node.status.capacity or {}

            allocatable = (
                node.status.allocatable or {}
            )

            conditions = (
                node.status.conditions or []
            )

            ready = any(
                condition.type == "Ready"
                and condition.status == "True"
                for condition in conditions
            )

            nodes.append({
                "name": node_name,
                "ready": ready,
                "cpu_capacity": capacity.get("cpu"),
                "memory_capacity": capacity.get("memory"),
                "cpu_allocatable": allocatable.get("cpu"),
                "memory_allocatable": allocatable.get("memory"),
            })

        return {
            "cluster": "CarbonFlow-Edge",
            "total_nodes": len(nodes),
            "nodes": nodes,
        }

    except (
        ApiException,
        ConfigException,
        OSError,
    ) as exc:

        raise HTTPException(
            status_code=503,
            detail="Unable to retrieve Kubernetes nodes.",
        ) from exc


# ==================================================
# ENERGY MONITORING API
# ==================================================

@app.get("/api/v1/metrics/energy")
def get_energy_metrics():

    return get_cpu_package_power()


@app.get("/", include_in_schema=False)
def dashboard():
    from fastapi.responses import FileResponse
    return FileResponse(Path(__file__).parent / "static" / "dashboard.html")

# Research dashboard browser security.
from backend.app.control_centre_csp import ControlCentreCSP

app.add_middleware(ControlCentreCSP)

# CNCIE read-only experimental research endpoint.
from backend.app.cncie_research_api import (
    router as cncie_research_router,
)

app.include_router(cncie_research_router)


from backend.app.api.routes.original_proposal import router as original_proposal_router

app.include_router(original_proposal_router, prefix="/api/v1")
