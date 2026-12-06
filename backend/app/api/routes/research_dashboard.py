"""Read-only CarbonFlow-Edge research dashboard."""

from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import HTMLResponse


router = APIRouter(
    prefix="/research",
    tags=["Research Dashboard"],
)


@router.get(
    "/dashboard",
    response_class=HTMLResponse,
    include_in_schema=True,
)
def research_dashboard():

    template = Path(__file__).with_suffix(".html")

    return HTMLResponse(
        content=template.read_text(encoding="utf-8"),
        headers={"Cache-Control": "no-store"},
    )
