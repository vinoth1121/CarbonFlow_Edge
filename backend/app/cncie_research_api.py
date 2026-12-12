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
        from backend.app.services.cncie_live_status import live_status

        result = research_status(REPORT)
        result["live_worker"] = live_status()

        from backend.app.services.when_scheduler import (
            cncie_when_readiness,
        )

        result["when_scheduler_advisory"] = (
            cncie_when_readiness(result["live_worker"])
        )
        return result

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


from html import escape
from fastapi.responses import HTMLResponse


@router.get("/dashboard", response_class=HTMLResponse)
def cncie_dashboard():

    data = get_cncie_status()
    forecast = data.get("experimental_forecast") or {}

    def safe(value):
        return escape(str(value), quote=True)

    def number(value):
        return (
            "Unavailable"
            if value is None
            else f"{float(value):.2f}"
        )


    live = data["live_worker"]
    latest = live.get("latest_forecast", {})
    advisory = data["when_scheduler_advisory"]

    point = advisory["experimental_point"] or {}

    blockers_html = "".join(
        f"<li>{safe(item.replace('_', ' '))}</li>"
        for item in advisory["blockers"]
    )

    rows = [
        ("Worker status", live["status"]),
        ("Latest prediction", number(latest.get("predicted"))),
        ("Target time (UTC)", latest.get("target")),
        ("Last worker update (UTC)", live.get("updated_at")),
        ("Observation age (minutes)", live.get("observation_age_minutes")),
        ("Total forecasts", live.get("total_forecasts")),
        ("Scored forecasts", live.get("scored_forecasts")),
        ("Prospective MAE", number(live.get("prospective_mae"))),
        ("Prospective baseline MAE", number(live.get("prospective_baseline_mae"))),
        ("Forecast expired", latest.get("expired")),
    ]

    live_html = "".join(
        f"<tr><td>{safe(label)}</td><td>{safe(value if value is not None else 'Unavailable')}</td></tr>"
        for label, value in rows
    )

    return HTMLResponse(f"""
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport"
      content="width=device-width, initial-scale=1">
<title>CNCIE Intelligence Centre</title>
<style>
* {{ box-sizing: border-box; }}
body {{
    margin: 0;
    background: #08111e;
    color: #e5edf7;
    font-family: system-ui, sans-serif;
}}
main {{
    max-width: 1200px;
    margin: auto;
    padding: 32px;
}}
header {{
    border-bottom: 1px solid #26364b;
    padding-bottom: 24px;
    margin-bottom: 24px;
}}
h1 {{ font-size: 30px; }}
h2 {{ font-size: 20px; }}
p {{ line-height: 1.7; }}
.subtitle {{ color: #93a8bf; }}
.grid {{
    display: grid;
    grid-template-columns: repeat(
        auto-fit, minmax(230px, 1fr)
    );
    gap: 18px;
}}
.panel {{
    background: #101e30;
    border: 1px solid #26364b;
    border-radius: 12px;
    padding: 24px;
    margin-bottom: 18px;
}}
.value {{
    font-size: 34px;
    font-weight: 700;
    color: #65e6b1;
    overflow-wrap: anywhere;
}}
.warning {{
    border-left: 4px solid #f3bb67;
    padding: 16px;
    background: #262319;
    border-radius: 8px;
}}
a {{ color: #79baff; }}
table {{
    border-collapse: collapse;
    width: 100%;
}}
td {{
    padding: 14px;
    border-bottom: 1px solid #26364b;
    overflow-wrap: anywhere;
}}
</style>
</head>
<body>
<main>
<header>
<p class="subtitle">CARBONFLOW-EDGE / CNCIE</p>
<h1>Carbon Intelligence Centre</h1>
<p class="subtitle">
CarbonFlow Native Carbon Intelligence Engine
</p>
<a href="/api/v1/research/control-centre">
Return to research control centre
</a>
</header>

<section class="grid">
<div class="panel">
<p>Experimental prediction</p>
<div class="value">{number(forecast.get(
    "estimated_intensity_gco2_kwh"
))}</div>
<p>gCO₂/kWh · {safe(data["region"])}</p>
</div>

<div class="panel">
<p>MAE improvement</p>
<div class="value">{number(
    data["mae_improvement_percent"]
)}%</div>
<p>Against persistence baseline</p>
</div>

<div class="panel">
<p>Forecast horizon</p>
<div class="value">{safe(
    data["forecast_horizon_minutes"]
)} min</div>
</div>

<div class="panel">
<p>Selected model</p>
<div class="value">{safe(
    data["selected_model"].title()
)}</div>
</div>
</section>

<section class="panel">
<h2>Forecast Model Evaluation</h2>
<table>
<tr>
<td>Baseline MAE</td>
<td>{number(data["baseline_mae"])}</td>
</tr>
<tr>
<td>Selected model MAE</td>
<td>{number(data["held_out_mae"])}</td>
</tr>
<tr>
<td>Held-out samples</td>
<td>{safe(data["held_out_samples"])}</td>
</tr>
</table>
</section>

<section class="panel">
<h2>Forecast Provenance</h2>
<table>
<tr>
<td>Forecast issued (UTC)</td>
<td>{safe(forecast.get("issued_at"))}</td>
</tr>
<tr>
<td>Data origin (UTC)</td>
<td>{safe(forecast.get("data_origin"))}</td>
</tr>
<tr>
<td>Target time (UTC)</td>
<td>{safe(forecast.get("target_time"))}</td>
</tr>
<tr>
<td>Forecast state</td>
<td>{safe(data["forecast_state"])}</td>
</tr>
</table>
</section>


<section class="panel">
<h2>Periodic CNCIE Forecast Intelligence</h2>
<p>
Research-only provider estimates in gCO₂/kWh.
Refresh this page to retrieve the latest worker status.
Expired and stale predictions must not be used
for operational scheduling.
</p>
<table>
{live_html}
</table>
</section>

<section class="panel">
<h2>CNCIE-WHEN Scheduler Advisory</h2>

<p>Readiness: {safe(advisory["status"])}</p>

<table>
<tr>
<td>Experimental prediction</td>
<td>{number(point.get("predicted_intensity"))} gCO2/kWh</td>
</tr>
<tr>
<td>Prediction target (UTC)</td>
<td>{safe(point.get("target") or "Unavailable")}</td>
</tr>
<tr>
<td>Qualified scheduling forecasts</td>
<td>{safe(advisory["qualified_forecast_count"])}</td>
</tr>
<tr>
<td>Recommended execution time</td>
<td>Withheld</td>
</tr>
</table>

<h3>Qualification blockers</h3>
<ul>{blockers_html}</ul>

<p>
No point forecast is converted into an hourly
consumption-based lifecycle carbon forecast.
No workload is delayed or submitted.
</p>

<p>
<a href="/api/v1/research/decision?include_cncie_readiness=true">
View scheduler scenario and CNCIE readiness
</a>
</p>

<p>
The existing scheduler scenario uses caller-supplied
intensity assumptions, not CNCIE operational forecasts.
</p>
</section>

<section class="warning">
<h2>Research Governance</h2>
<p>Research only: ENABLED</p>
<p>Operational forecast qualification: NOT QUALIFIED</p>
<p>Scheduler eligibility: DISABLED</p>
<p>Execution authorization: DISABLED</p>
<p>
This interface displays an experimental research
snapshot, not a continuously refreshed live forecast.
</p>
</section>

<p>
<a href="/api/v1/research/cncie/status">
View underlying research API
</a>
</p>

</main>
</body>
</html>
""", headers={"Cache-Control": "no-store"})
