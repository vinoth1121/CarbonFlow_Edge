"""Read-only carbon intelligence dashboard."""

import html
import json
import logging
from pathlib import Path
from backend.app.services.native_carbon import status

from fastapi import APIRouter
from fastapi.responses import HTMLResponse


router = APIRouter(
    prefix="/research",
    tags=["Carbon Intelligence Centre"],
)


@router.get(
    "/carbon-centre",
    response_class=HTMLResponse,
)
def carbon_centre():

    page = Path(__file__).with_suffix(".html").read_text(encoding="utf-8")
    try:
        data = status()
    except Exception:
        logging.getLogger(__name__).warning("Native carbon history unavailable")
        data = {"status": "unavailable"}
    panel = (
        '<section class="panel"><h2>CNCIE — Native carbon research</h2>'
        '<p>Operator-reviewed estimates; generation data are not live consumption signals.</p>'
        '<pre style="white-space:pre-wrap;overflow-wrap:anywhere">'
        + html.escape(json.dumps(data, indent=2)) + '</pre></section>'
    )
    return HTMLResponse(
        page.replace("</main>", panel + "</main>", 1),
        headers={"Cache-Control": "no-store"},
    )
