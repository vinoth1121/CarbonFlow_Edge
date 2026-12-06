"""Workload inspection and non-mutating draft validation."""

from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from backend.app.schemas.workload import WorkloadCreate


router = APIRouter(
    prefix="/research",
    tags=["Workload Management"],
)


@router.get(
    "/workload-centre",
    response_class=HTMLResponse,
)
def workload_centre():

    return HTMLResponse(
        Path(__file__).with_suffix(".html").read_text(
            encoding="utf-8"
        ),
        headers={"Cache-Control": "no-store"},
    )


@router.post("/workload-draft/validate")
def validate_workload_draft(payload: WorkloadCreate):

    return {
        "status": "draft_validated",
        "draft": payload.model_dump(mode="json"),
        "registered": False,
        "execution_authorized": False,
        "workload_submitted": False,
        "database_modified": False,
        "cluster_feasibility_verified": False,
    }
