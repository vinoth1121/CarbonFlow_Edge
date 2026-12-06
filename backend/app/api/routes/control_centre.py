"""Unified read-only CarbonFlow-Edge application shell."""

from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import HTMLResponse


router = APIRouter(
    prefix="/research",
    tags=["CarbonFlow Control Centre"],
)


@router.get(
    "/control-centre",
    response_class=HTMLResponse,
)
def control_centre():

    path = Path(__file__).with_suffix(".html")

    return HTMLResponse(
        content=path.read_text(encoding="utf-8"),
        headers={"Cache-Control": "no-store"},
    )
