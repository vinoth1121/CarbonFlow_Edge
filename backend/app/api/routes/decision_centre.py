"""Read-only historical scheduling decision explorer."""

from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import HTMLResponse


router = APIRouter(
    prefix="/research",
    tags=["Decision Audit Centre"],
)


@router.get(
    "/decision-history",
    response_class=HTMLResponse,
)
def decision_history():

    return HTMLResponse(
        Path(__file__).with_suffix(".html").read_text(
            encoding="utf-8"
        ),
        headers={"Cache-Control": "no-store"},
    )
