"""Administrator-approved measured DAGs on the controlled execution lane."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import stat
from typing import Literal
import uuid

from pydantic import AwareDatetime, BaseModel, Field

from backend.app.services import dag_schedule, measured_container

class MeasuredTask(dag_schedule.Task):
    profile: Literal["research-k8s-cpu", "research-k8s-cuda"]
    green_cores: bool = False


class MeasuredDAG(BaseModel):
    model_config = dag_schedule.Schedule.model_config
    tasks: list[MeasuredTask] = Field(min_length=1, max_length=16)
    deadline: AwareDatetime


def private_json(path, limit=65536):
    path = Path(path)
    if not path.is_absolute():
        raise ValueError("An absolute policy file path is required")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("Policy must be a private regular file")
        data = source.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Policy exceeds size limit")
    return json.loads(data)


def forecast(region):
    from pydantic import TypeAdapter

    path = os.environ.get("CARBONFLOW_QUALIFIED_DAG_FORECAST")
    if not path:
        return []
    data = private_json(path)
    if data["region"] != region or data["qualification"] != "operator_approved_hourly_consumption":
        return []
    windows = data["windows"]
    if not isinstance(windows, list) or len(windows) > 512:
        raise ValueError("Invalid forecast window count")
    return TypeAdapter(list[dag_schedule.Window]).validate_python(windows)


class ExecutionDAGs:
    def __init__(self, ledger):
        self.ledger = ledger
        with ledger.transaction() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS measured_dags (
                    id TEXT PRIMARY KEY, approved_by TEXT NOT NULL, deadline REAL NOT NULL,
                    tasks TEXT NOT NULL, next_task INTEGER NOT NULL DEFAULT 0,
                    current_job TEXT, state TEXT NOT NULL
                )
            """)
            for row in db.execute("SELECT id FROM measured_dags WHERE state = 'running'").fetchall():
                self.finish(db, row["id"], "revoked_on_restart")

    def finish(self, db, identifier, state):
        db.execute("UPDATE measured_dags SET state = ? WHERE id = ?", (state, identifier))
        self.ledger.event(db, "system", identifier, "dag_" + state)

    def approve(self, actor, request):
        from backend.app.controlled_execution import MAX_REQUESTS, require

        ledger = self.ledger
        require(ledger.enforcement_enabled(), "Scheduled enforcement is disabled", 503)
        now = datetime.fromtimestamp(ledger.clock(), timezone.utc)
        horizon = int((request.deadline - now).total_seconds())
        require(0 < horizon <= 600, "DAG deadline must be within ten minutes", 422)
        selections = {}
        tasks = []
        for task in request.tasks:
            selection = measured_container.recommend(horizon, (task.profile,), now=now, green_cores=task.green_cores)
            require(selection is not None, "No feasible measured placement", 409)
            selections[task.name] = selection
            tasks.append(task.model_copy(update={
                "runtime_seconds": max(task.runtime_seconds, selection["estimated_end_to_end_seconds"]),
            }))
        regions = {item["region"] for item in selections.values()}
        windows = forecast(next(iter(regions))) if len(regions) == 1 else []
        plan = dag_schedule.plan(dag_schedule.Schedule(tasks=tasks, deadline=request.deadline, forecasts=windows), now)
        require(plan["feasible"], "DAG cannot meet deadline")
        duration = {task.name: task.runtime_seconds for task in tasks}
        planned = []
        for row in plan["tasks"]:
            entry = selections[row["name"]]
            entry["deadline"] = row["latest_start"].timestamp() + duration[row["name"]]
            planned.append({
                "name": row["name"], "dependencies": row["dependencies"],
                "release_at": row["planned_start"].timestamp(), "selection": entry,
                "forecast_source": row["forecast_source"],
            })
        identifier = uuid.uuid4().hex
        with ledger.transaction() as db:
            require(not ledger.locked(db), "Execution is locked", 423)
            require(db.execute("SELECT 1 FROM measured_dags WHERE state = 'running'").fetchone() is None,
                    "Another DAG is active")
            require(db.execute(
                "SELECT 1 FROM requests WHERE state IN ('requested','approved','launching','submitted','unknown')"
            ).fetchone() is None, "Another execution request is active")
            require(db.execute("SELECT COUNT(*) FROM requests").fetchone()[0] + len(planned) <= MAX_REQUESTS,
                    "Execution ledger capacity reached")
            require(db.execute("SELECT COUNT(*) FROM measured_dags").fetchone()[0] < MAX_REQUESTS,
                    "DAG ledger capacity reached")
            db.execute("INSERT INTO measured_dags VALUES (?, ?, ?, ?, 0, NULL, 'running')",
                       (identifier, actor, request.deadline.timestamp(), json.dumps(planned)))
            ledger.event(db, actor, identifier, "dag_approved")
        return {"id": identifier, "tasks": planned, "state": "running"}

    def status(self, identifier):
        from backend.app.controlled_execution import require

        with self.ledger.transaction() as db:
            row = db.execute("SELECT * FROM measured_dags WHERE id = ?", (identifier,)).fetchone()
            require(row is not None, "DAG not found", 404)
            return {**dict(row), "tasks": json.loads(row["tasks"])}

    def tick(self):
        ledger = self.ledger
        if not ledger.enforcement_enabled():
            return
        observe = None
        with ledger.transaction() as db:
            workflow = db.execute("SELECT * FROM measured_dags WHERE state = 'running'").fetchone()
            if workflow is None:
                return
            identifier, current = workflow["id"], workflow["current_job"]
            now = ledger.clock()
            tasks = json.loads(workflow["tasks"])
            step = workflow["next_task"]
            if ledger.locked(db) or now >= workflow["deadline"]:
                if current:
                    db.execute("UPDATE requests SET state = 'cancelled' WHERE id = ? AND state = 'approved'", (current,))
                self.finish(db, identifier, "locked" if ledger.locked(db) else "expired")
                return
            if current:
                state = ledger.get(db, current)["state"]
                if state == "completed":
                    step += 1
                    db.execute("UPDATE measured_dags SET next_task = ?, current_job = NULL WHERE id = ?", (step, identifier))
                elif state in ("failed", "cancelled"):
                    self.finish(db, identifier, "failed")
                    return
                elif state in ("submitted", "unknown"):
                    observe = current
                if state != "completed" and observe is None:
                    return
            if observe is None:
                if step == len(tasks):
                    self.finish(db, identifier, "completed")
                    return
                task = tasks[step]
                selection = task["selection"]
                if task["release_at"] > now:
                    return
                if now + selection["estimated_end_to_end_seconds"] > selection["deadline"]:
                    self.finish(db, identifier, "deadline_unreachable")
                    return
                if db.execute(
                    "SELECT 1 FROM requests WHERE state IN ('requested','approved','launching','submitted','unknown')"
                ).fetchone():
                    return
                pending = uuid.uuid4().hex
                db.execute("""
                    INSERT INTO requests (id, requester, mode, state, created, approved_by, expires, selection, release_at)
                    VALUES (?, ?, 'live', 'approved', ?, ?, ?, ?, ?)
                """, (pending, workflow["approved_by"], now, workflow["approved_by"], selection["deadline"],
                      json.dumps(selection), task["release_at"]))
                db.execute("UPDATE measured_dags SET current_job = ? WHERE id = ?", (pending, identifier))
                ledger.event(db, "system", pending, "dag_task_released:" + identifier)
        if observe:
            ledger.refresh("system", observe)
