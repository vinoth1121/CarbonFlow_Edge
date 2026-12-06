"""Read-only CNCIE research evidence API."""

from pathlib import Path

from fastapi import APIRouter, HTTPException

from backend.app.services.cncie_research import (
    research_status,
)

router = APIRouter(
    prefix="/api/v1/research/cncie",
    tags=["CNCIE Research"],
)

REPORT = (
    Path(__file__).resolve().parents[2]
    / "research"
    / "cncie"
    / "forecast-report.json"
)


@router.get("/status")
def get_cncie_status():

    try:
        return research_status(REPORT)

    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        OverflowError,
    ) as exc:

        raise HTTPException(
            status_code=503,
            detail="CNCIE research evidence unavailable",
        ) from exc
