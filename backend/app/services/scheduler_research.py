
"""Research advisory using the verified standalone placement and timing logic."""
from pathlib import Path
import json
import sqlite3
import time
from threading import BoundedSemaphore

from fastapi.responses import JSONResponse

from backend.app.services import scheduler_placement as placement

SLOT = BoundedSemaphore(1)
FLAGS = dict(research_only=True, scheduler_eligible=False,
             execution_authorized=False, submission_performed=False)
STATE = Path.home() / ".local/state/carbonflow-scheduler-advisory"
FORECAST = Path.home() / ".local/state/carbonflow-cncie-hourly"


def unavailable(reason, code=503):
    return JSONResponse(dict(FLAGS, status="BLOCKED", reason=reason,
                             recommendation=None), status_code=code)


def advise():
    if not SLOT.acquire(blocking=False):
        return unavailable("ADVISORY_BUSY", 429)
    try:
        timing = placement.load_when()
        rows = timing.read_latest(FORECAST)
        snapshot = json.loads((STATE / "integration-inventory.json").read_text())
        now = time.time()
        if not 0 <= now - snapshot["collected_at"] <= 120:
            return unavailable("K3S_SNAPSHOT_EXPIRED")
        if not rows:
            return unavailable("NO_ISSUED_FORECASTS")
        issue = timing.validate_group(rows, now)
        if issue:
            return unavailable(issue)
        pods = snapshot["pods"]
        nodes = placement.inventory(snapshot["nodes"], pods)

        def window(duration, deadline):
            return timing.plan(rows, now, duration * 60, deadline)["recommendation"]

        pending, ranked = placement.evaluate(nodes, pods, window, now)
        return dict(
            FLAGS,
            status=("READ_ONLY_ADVISORY_AVAILABLE" if ranked
                    else "NO_OPTED_IN_FEASIBLE_WORKLOAD_ADVICE"),
            inventory_collected_at=timing.iso(snapshot["collected_at"]),
            scope="Basic CPU, memory and pod-count fit at snapshot time",
            pending_pods=[pod for pod in pending if pod["status"] != "NOT_OPTED_IN"],
            ranked_workloads=ranked,
            recommendation=ranked[0] if ranked else None,
        )
    except FileNotFoundError:
        return unavailable("K3S_SNAPSHOT_OR_FORECAST_MISSING")
    except (OSError, KeyError, ValueError, TypeError, ArithmeticError, sqlite3.Error):
        return unavailable("K3S_SNAPSHOT_OR_FORECAST_UNAVAILABLE")
    finally:
        SLOT.release()
