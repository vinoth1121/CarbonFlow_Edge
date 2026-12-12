"""Approval-based execution with a persistent local safety ledger."""

import asyncio
import hashlib
import hmac
import json
import os
import re
from typing import Literal
import secrets
import sqlite3
import stat
import threading
import time
import uuid

from contextlib import contextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictBool

from backend.app import local_auth as auth
from backend.app.services import dag_execution


BASE = "/api/v1/controlled-execution"

LEDGER_PATH = auth.CREDENTIAL_PATH.with_name(
    "controlled-execution.sqlite3"
)

NAMESPACE = "carbonflow-controlled"
MEASURED_NAMESPACE = "carbonflow-measured"

IMAGE = (
    "docker.io/library/busybox@sha256:"
    "73aaf090f3d85aa34ee199857f03fa3a95"
    "c8ede2ffd4cc2cdb5b94e566b11662"
)

PROFILE = "controlled-demo-v1"

TOKEN_SECONDS = 120

MAX_REQUESTS = 500

ACTIVE_STATES = (
    "requested",
    "approved",
    "launching",
    "submitted",
    "unknown",
)

ROLES = {"administrator", "operator", "viewer"}

READ_PATHS = {
    BASE,
    BASE + "/state",
}

ADMIN_PATHS = {
    BASE + "/approve",
    BASE + "/schedule-release",
    BASE + "/dag/approve",
    BASE + "/dag/status",
    BASE + "/launch",
    BASE + "/lock",
    BASE + "/cancel",
    BASE + "/refresh",
}


def allowed(role, method, path):

    if role not in ROLES:
        return False

    if method == "GET":
        return path in READ_PATHS

    if method != "POST":
        return False

    if path in {BASE + "/request", BASE + "/request-measured"}:
        return role in {"administrator", "operator"}

    return role == "administrator" and path in ADMIN_PATHS


def require(condition, detail, status=409):

    if not condition:
        raise HTTPException(
            status_code=status,
            detail=detail,
        )


def digest(value):

    return hashlib.sha256(
        value.encode("ascii")
    ).hexdigest()


def job_name(identifier):

    require(
        re.fullmatch(r"[0-9a-f]{32}", identifier)
        is not None,
        "Invalid execution identifier",
        400,
    )

    return "cf-demo-" + identifier


def job_manifest(identifier, selection=None, now=None):

    name = job_name(identifier)

    labels = {
        "app.kubernetes.io/name": "carbonflow-controlled",
        "carbonflow-request-id": identifier,
    }

    resources = {
        "cpu": "100m",
        "memory": "64Mi",
    }

    manifest = {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {
            "name": name,
            "namespace": NAMESPACE,
            "labels": labels,
        },
        "spec": {
            "parallelism": 1,
            "completions": 1,
            "backoffLimit": 0,
            "activeDeadlineSeconds": 30,
            "ttlSecondsAfterFinished": 600,
            "template": {
                "metadata": {"labels": labels},
                "spec": {
                    "restartPolicy": "Never",
                    "serviceAccountName": "default",
                    "automountServiceAccountToken": False,
                    "enableServiceLinks": False,
                    "hostNetwork": False,
                    "hostPID": False,
                    "hostIPC": False,
                    "terminationGracePeriodSeconds": 1,
                    "securityContext": {
                        "runAsNonRoot": True,
                        "runAsUser": 65534,
                        "runAsGroup": 65534,
                        "seccompProfile": {
                            "type": "RuntimeDefault",
                        },
                    },
                    "containers": [{
                        "name": "controlled-demo",
                        "image": IMAGE,
                        "imagePullPolicy": "IfNotPresent",
                        "command": [
                            "/bin/sh",
                            "-c",
                            "sleep 5; echo controlled-demo-complete",
                        ],
                        "resources": {
                            "requests": dict(resources),
                            "limits": dict(resources),
                        },
                        "securityContext": {
                            "privileged": False,
                            "allowPrivilegeEscalation": False,
                            "readOnlyRootFilesystem": True,
                            "capabilities": {
                                "drop": ["ALL"],
                            },
                        },
                    }],
                },
            },
        },
    }

    if selection is not None:
        from backend.app.services.measured_container import configure_job

        return configure_job(manifest, selection, now)
    return manifest


class PreviewAdapter:

    mode = "preview"

    def submit(self, identifier):

        job_manifest(identifier)

        return "previewed", None

    def submit_measured(self, identifier, selection, now):
        job_manifest(identifier, selection, now)
        return "previewed", None

    def observe(self, identifier, uid):

        raise RuntimeError(
            "Preview requests have no Kubernetes Jobs"
        )


class KubernetesAdapter:
    """Live adapter; inactive in Phase 9.4.1."""

    mode = "live"

    def __init__(self, batch_api, *, measured_enabled=False, namespace=NAMESPACE):

        self.batch_api = batch_api
        self.namespace = namespace
        self.measured_enabled = measured_enabled

    def submit(self, identifier):
        return self.create(identifier, job_manifest(identifier))

    def submit_measured(self, identifier, selection, now):
        require(self.measured_enabled, "Measured live execution is disabled", 503)
        manifest = job_manifest(identifier, selection, now)
        admitted = self.batch_api.create_namespaced_job(
            namespace=self.namespace, body=manifest, dry_run="All", _request_timeout=(3, 8),
        )
        require(admitted.metadata.name == job_name(identifier), "Unexpected admission response", 502)
        return self.create(identifier, manifest)

    def create(self, identifier, manifest):
        result = self.batch_api.create_namespaced_job(
            namespace=self.namespace,
            body=manifest,
            _request_timeout=(3, 8),
        )

        require(
            result.metadata.name == job_name(identifier)
            and result.metadata.namespace == self.namespace
            and result.metadata.uid,
            "Unexpected Kubernetes response",
            502,
        )

        return "submitted", str(result.metadata.uid)

    def observe(self, identifier, uid):

        result = self.batch_api.read_namespaced_job(
            name=job_name(identifier),
            namespace=self.namespace,
            _request_timeout=(3, 8),
        )

        require(
            result.metadata.name == job_name(identifier)
            and result.metadata.namespace == self.namespace
            and result.metadata.uid
            and (result.metadata.labels or {}).get(
                "carbonflow-request-id"
            ) == identifier,
            "Kubernetes identity mismatch",
        )

        actual_uid = str(result.metadata.uid)

        require(
            uid is None or uid == actual_uid,
            "Kubernetes Job UID changed",
        )

        for condition in result.status.conditions or []:

            if condition.status == "True":

                if condition.type == "Complete":
                    return "completed", actual_uid

                if condition.type == "Failed":
                    return "failed", actual_uid

        return "submitted", actual_uid


class Ledger:

    def __init__(self, path, adapter=None, clock=time.time):

        self.path = Path(path)
        self.adapter = adapter or PreviewAdapter()
        self.clock = clock
        self.mutex = threading.RLock()

        auth.private_directory(self.path.parent)

        fd = os.open(
            self.path,
            os.O_CREAT | os.O_RDWR
            | os.O_NOFOLLOW | os.O_NONBLOCK,
            0o600,
        )

        try:

            info = os.fstat(fd)

            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or info.st_mode & 0o077
            ):
                raise PermissionError(
                    "Execution ledger must be private"
                )

        finally:
            os.close(fd)

        with self.transaction() as db:

            db.execute("""
                CREATE TABLE IF NOT EXISTS control (
                    id INTEGER PRIMARY KEY CHECK(id = 1),
                    locked INTEGER NOT NULL
                )
            """)

            db.execute("""
                INSERT OR IGNORE INTO control
                VALUES (1, 1)
            """)

            db.execute("""
                CREATE TABLE IF NOT EXISTS requests (
                    id TEXT PRIMARY KEY,
                    requester TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    state TEXT NOT NULL,
                    created REAL NOT NULL,
                    approved_by TEXT,
                    expires REAL,
                    token_hash TEXT,
                    session_hash TEXT,
                    job_uid TEXT,
                    selection TEXT
                )
            """)

            columns = {row["name"] for row in db.execute("PRAGMA table_info(requests)")}
            if "selection" not in columns:
                db.execute("ALTER TABLE requests ADD COLUMN selection TEXT")
            if "release_at" not in columns:
                db.execute("ALTER TABLE requests ADD COLUMN release_at REAL")

            db.execute("""
                CREATE TABLE IF NOT EXISTS events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    at REAL NOT NULL,
                    actor TEXT NOT NULL,
                    request_id TEXT,
                    action TEXT NOT NULL
                )
            """)

            rows = db.execute("""
                SELECT id FROM requests
                WHERE state = 'launching'
            """).fetchall()

            for row in rows:

                db.execute("""
                    UPDATE requests SET state = 'unknown'
                    WHERE id = ?
                """, (row["id"],))

                self.event(
                    db, "system", row["id"],
                    "interrupted_submission",
                )

            # Always return to a locked state on restart.
            db.execute("""
                UPDATE control SET locked = 1
                WHERE id = 1
            """)

            rows = db.execute("""
                SELECT id FROM requests
                WHERE state = 'approved'
            """).fetchall()

            for row in rows:

                db.execute("""
                    UPDATE requests
                    SET state = 'cancelled',
                        token_hash = NULL,
                        session_hash = NULL
                    WHERE id = ?
                """, (row["id"],))

                self.event(
                    db, "system", row["id"],
                    "approval_revoked_on_restart",
                )

        self.dags = dag_execution.ExecutionDAGs(self)

    @contextmanager
    def transaction(self):

        with self.mutex:

            db = sqlite3.connect(self.path, timeout=5)
            db.row_factory = sqlite3.Row

            try:

                db.execute("BEGIN IMMEDIATE")
                yield db
                db.commit()

            except BaseException:

                db.rollback()
                raise

            finally:
                db.close()

    def event(self, db, actor, identifier, action):

        db.execute("""
            INSERT INTO events (
                at, actor, request_id, action
            )
            VALUES (?, ?, ?, ?)
        """, (
            self.clock(), actor, identifier, action
        ))

    def get(self, db, identifier):

        row = db.execute("""
            SELECT * FROM requests WHERE id = ?
        """, (identifier,)).fetchone()

        require(
            row is not None,
            "Execution request not found",
            404,
        )

        return row

    def locked(self, db):

        return bool(db.execute("""
            SELECT locked FROM control WHERE id = 1
        """).fetchone()[0])

    def snapshot(self):

        with self.transaction() as db:

            rows = db.execute("""
                SELECT id, requester, mode, state,
                       created, approved_by, expires,
                       job_uid, selection, release_at
                FROM requests
                ORDER BY created DESC, id DESC
                LIMIT 100
            """).fetchall()

            events = db.execute("""
                SELECT seq, at, actor, request_id, action
                FROM events
                ORDER BY seq DESC LIMIT 100
            """).fetchall()

            return {
                "locked": self.locked(db),
                "mode": self.adapter.mode,
                "profile": PROFILE,
                "live_execution_enabled":
                    self.adapter.mode == "live",
                "automatic_execution": self.enforcement_enabled(),
                "measured_requests_enabled": (self.adapter.mode == "preview"
                                              or getattr(self.adapter, "measured_enabled", False)),
                "scientific_evidence": False,
                "requests": [
                    {**dict(row), "selection": json.loads(row["selection"]) if row["selection"] else None}
                    for row in rows
                ],
                "events": [dict(row) for row in events],
            }

    def set_lock(self, actor, locked):

        with self.transaction() as db:

            if self.locked(db) != locked:

                db.execute("""
                    UPDATE control SET locked = ?
                    WHERE id = 1
                """, (int(locked),))

                self.event(
                    db, actor, None,
                    "locked" if locked else "unlocked",
                )

            if locked:
                for workflow in db.execute("SELECT id FROM measured_dags WHERE state = 'running'").fetchall():
                    self.dags.finish(db, workflow["id"], "locked")

                rows = db.execute("""
                    SELECT id FROM requests
                    WHERE state = 'approved'
                """).fetchall()

                for row in rows:

                    db.execute("""
                        UPDATE requests
                        SET state = 'cancelled',
                            token_hash = NULL,
                            session_hash = NULL
                        WHERE id = ?
                    """, (row["id"],))

                    self.event(
                        db, actor, row["id"],
                        "approval_revoked_by_lock",
                    )

        return {
            "locked": locked,
            "running_jobs_terminated": False,
        }

    def request(self, actor, *, selection=None):
        if selection is None:
            require(getattr(self.adapter, "demo_enabled", True), "Demo execution is disabled", 503)

        with self.transaction() as db:

            require(db.execute("SELECT 1 FROM measured_dags WHERE state = 'running'").fetchone() is None,
                    "An approved DAG reserves the execution lane")
            placeholders = ",".join(
                "?" for _ in ACTIVE_STATES
            )

            active = db.execute(
                "SELECT COUNT(*) FROM requests "
                f"WHERE state IN ({placeholders})",
                ACTIVE_STATES,
            ).fetchone()[0]

            require(
                active == 0,
                "Another execution request is active",
            )

            count = db.execute("""
                SELECT COUNT(*) FROM requests
            """).fetchone()[0]

            require(
                count < MAX_REQUESTS,
                "Execution ledger capacity reached",
            )

            identifier = uuid.uuid4().hex

            db.execute("""
                INSERT INTO requests (
                    id, requester, mode, state, created, selection
                )
                VALUES (?, ?, ?, 'requested', ?, ?)
            """, (
                identifier, actor,
                self.adapter.mode, self.clock(),
                json.dumps(selection, sort_keys=True) if selection else None,
            ))

            self.event(
                db, actor, identifier,
                "request_created",
            )

        return {
            "id": identifier,
            "state": "requested",
            **({"selection": selection} if selection else {}),
            "mode": self.adapter.mode,
            "job_submitted": False,
        }

    def approve(self, actor, session, identifier):

        with self.transaction() as db:

            require(
                not self.locked(db),
                "Execution is locked",
                423,
            )

            row = self.get(db, identifier)

            require(
                row["state"] == "requested",
                "Request is not awaiting approval",
            )

            require(
                row["mode"] == self.adapter.mode,
                "Execution mode changed; cancel request",
            )

            selection = json.loads(row["selection"]) if row["selection"] else None
            now = self.clock()
            expires = min(now + TOKEN_SECONDS, selection["deadline"]) if selection else now + TOKEN_SECONDS
            require(expires > now, "Workload deadline expired; cancel request")
            token = secrets.token_urlsafe(32)

            db.execute("""
                UPDATE requests
                SET state = 'approved',
                    approved_by = ?,
                    expires = ?,
                    token_hash = ?,
                    session_hash = ?
                WHERE id = ?
            """, (
                actor, expires, digest(token),
                session, identifier,
            ))

            self.event(
                db, actor, identifier, "approved"
            )

        return {
            "id": identifier,
            "state": "approved",
            "token": token,
            "expires_in_seconds": int(expires - now),
            **({"selection": selection} if selection else {}),
            "job_submitted": False,
        }

    def enforcement_enabled(self):
        return (
            os.environ.get("CARBONFLOW_SCHEDULED_ENFORCEMENT") == "1"
            and self.adapter.mode == "live"
            and getattr(self.adapter, "measured_enabled", False)
        )

    def schedule_release(self, actor, identifier, release_at):
        require(self.enforcement_enabled(), "Scheduled enforcement is disabled", 503)
        with self.transaction() as db:
            require(not self.locked(db), "Execution is locked", 423)
            row = self.get(db, identifier)
            require(row["state"] == "requested" and row["mode"] == "live" and row["selection"],
                    "Measured live request required")
            selection = json.loads(row["selection"])
            now = self.clock()
            require(
                now <= release_at <= now + 600
                and release_at + selection["estimated_end_to_end_seconds"] <= selection["deadline"],
                "Release time exceeds the feasible approval window",
            )
            db.execute("""
                UPDATE requests
                SET state = 'approved', approved_by = ?, expires = ?, release_at = ?
                WHERE id = ?
            """, (actor, selection["deadline"], release_at, identifier))
            self.event(db, actor, identifier, "scheduled_release_approved")
        return {"id": identifier, "release_at": release_at, "job_submitted": False}

    def dispatch_scheduled(self):
        if not self.enforcement_enabled():
            return None
        with self.transaction() as db:
            row = db.execute("""
                SELECT id, expires FROM requests
                WHERE state = 'approved' AND release_at IS NOT NULL AND release_at <= ?
                ORDER BY release_at LIMIT 1
            """, (self.clock(),)).fetchone()
            if row is None:
                return None
            if row["expires"] <= self.clock():
                db.execute("UPDATE requests SET state = 'cancelled' WHERE id = ?", (row["id"],))
                self.event(db, "system", row["id"], "scheduled_release_expired")
                return None
        try:
            return self.launch("system", None, row["id"], None, scheduled=True)
        except HTTPException:
            # An infeasible placement may recover before the deadline. No Job was submitted.
            return None

    def launch(self, actor, session, identifier, token, *, scheduled=False):

        with self.mutex:

            with self.transaction() as db:

                require(
                    not self.locked(db),
                    "Execution is locked",
                    423,
                )

                row = self.get(db, identifier)

                require(
                    row["state"] == "approved",
                    "No unused approval",
                )

                require(
                    row["mode"] == self.adapter.mode,
                    "Execution mode changed",
                )

                require(row["expires"] > self.clock(), "Approval expired; cancel request")
                if scheduled:
                    require(
                        self.enforcement_enabled() and row["selection"] and row["release_at"] is not None
                        and row["release_at"] <= self.clock(),
                        "Scheduled release authorization unavailable",
                    )
                else:
                    require(row["release_at"] is None, "Scheduled approval can only be released by policy")
                    require(
                        row["approved_by"] == actor and row["session_hash"] == session,
                        "Approval belongs to another session", 403,
                    )
                    require(hmac.compare_digest(row["token_hash"], digest(token)),
                            "Invalid approval token", 403)

                selection = json.loads(row["selection"]) if row["selection"] else None
                if selection:
                    from backend.app.services.measured_container import recommend

                    remaining = int(selection["deadline"] - self.clock())
                    require(remaining > 0, "Workload deadline expired")
                    try:
                        current = recommend(
                            remaining, (selection["profile"],), green_cores=selection["green_cores"],
                        )
                    except (OSError, ValueError, KeyError, TypeError, ArithmeticError):
                        current = None
                    require(
                        current and current["node"] == selection["node"],
                        "Approved placement is no longer feasible",
                    )

                db.execute("""
                    UPDATE requests
                    SET state = 'launching',
                        token_hash = NULL,
                        session_hash = NULL
                    WHERE id = ?
                """, (identifier,))

                self.event(
                    db, actor, identifier,
                    "authorization_consumed",
                )

            # Authorization is committed before dispatch.
            try:

                if selection:
                    state, uid = self.adapter.submit_measured(identifier, selection, self.clock())
                else:
                    state, uid = self.adapter.submit(identifier)

                valid_result = (
                    self.adapter.mode == "preview"
                    and state == "previewed"
                    and uid is None
                ) or (
                    self.adapter.mode == "live"
                    and state == "submitted"
                    and isinstance(uid, str)
                    and bool(uid)
                )

                if not valid_result:
                    raise RuntimeError(
                        "Unexpected execution result"
                    )

            except Exception:
                state, uid = "unknown", None

            with self.transaction() as db:

                db.execute("""
                    UPDATE requests
                    SET state = ?, job_uid = ?
                    WHERE id = ?
                """, (state, uid, identifier))

                self.event(
                    db, actor, identifier, state
                )

        return {
            "id": identifier,
            "state": state,
            "mode": self.adapter.mode,
            "job_submitted": (
                False if self.adapter.mode == "preview"
                else True if state == "submitted"
                else None
            ),
            "scientific_evidence": False,
            "automatic_retry": False,
        }

    def cancel(self, actor, identifier):

        with self.transaction() as db:

            row = self.get(db, identifier)

            require(
                row["state"] in {"requested", "approved"},
                "Only pending requests may be cancelled",
            )

            db.execute("""
                UPDATE requests
                SET state = 'cancelled',
                    token_hash = NULL,
                    session_hash = NULL
                WHERE id = ?
            """, (identifier,))

            self.event(
                db, actor, identifier, "cancelled"
            )

        return {"state": "cancelled"}

    def refresh(self, actor, identifier):

        with self.mutex:

            with self.transaction() as db:

                row = self.get(db, identifier)

                require(
                    row["mode"] == "live"
                    and self.adapter.mode == "live"
                    and row["state"] in {
                        "submitted", "unknown"
                    },
                    "No live Job available for reconciliation",
                )

                measured = row["selection"] is not None
                previous = row["state"]
                uid = row["job_uid"]

            try:

                observe = self.adapter.observe_measured if measured else self.adapter.observe
                state, observed_uid = observe(identifier, uid)

                require(
                    state in {
                        "submitted", "completed", "failed"
                    }
                    and bool(observed_uid),
                    "Unexpected observed status",
                )

            except Exception:

                return {
                    "state": previous,
                    "status_verified": False,
                    "automatic_retry": False,
                }

            with self.transaction() as db:

                db.execute("""
                    UPDATE requests
                    SET state = ?, job_uid = ?
                    WHERE id = ?
                """, (
                    state, observed_uid, identifier
                ))

                if state != previous:

                    self.event(
                        db, actor, identifier,
                        "observed_" + state,
                    )

            return {
                "state": state,
                "status_verified": True,
            }


class EmptyBody(BaseModel):

    model_config = ConfigDict(extra="forbid")


class MeasuredBody(EmptyBody):
    profile: Literal["auto", "research-k8s-cpu", "research-k8s-cuda"] = "auto"
    deadline_seconds: int = Field(default=120, strict=True, ge=1, le=600)
    green_cores: StrictBool = False


class RequestBody(EmptyBody):

    id: str = Field(pattern=r"^[0-9a-f]{32}$")


class ScheduledBody(RequestBody):
    release_at: AwareDatetime


class LaunchBody(RequestBody):

    token: str = Field(
        pattern=r"^[A-Za-z0-9_-]{43}$"
    )


class LockBody(EmptyBody):

    locked: StrictBool


def identity(request, roles=ROLES):

    actor = getattr(
        request.state, "carbonflow_identity", None
    )

    require(
        isinstance(actor, dict)
        and actor.get("role") in roles
        and isinstance(actor.get("username"), str)
        and isinstance(actor.get("session_hash"), str),
        "Authorized session required",
        403,
    )

    return actor


def create_execution_app(ledger):

    app = FastAPI(
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    admin = {"administrator"}

    @app.get(BASE, response_class=HTMLResponse)
    def page(request: Request):

        identity(request)

        return HTMLResponse(
            Path(__file__).with_name(
                "controlled_execution.html"
            ).read_text(),
            headers={
                "Cache-Control": "no-store",
                "Content-Security-Policy":
                    "default-src 'none'; "
                    "script-src 'unsafe-inline'; "
                    "style-src 'unsafe-inline'; "
                    "connect-src 'self'; "
                    "frame-ancestors 'self'; "
                    "base-uri 'none'; "
                    "form-action 'none'",
            },
        )

    @app.get(BASE + "/state")
    def state(request: Request):

        identity(request)
        return ledger.snapshot()

    @app.post(BASE + "/request")
    def create(request: Request, body: EmptyBody):

        actor = identity(
            request, {"administrator", "operator"}
        )

        return ledger.request(actor["username"])

    @app.post(BASE + "/request-measured")
    def create_measured(request: Request, body: MeasuredBody):
        from backend.app.services.measured_container import PROFILES, recommend

        actor = identity(request, {"administrator", "operator"})
        if ledger.adapter.mode == "live":
            require(
                getattr(ledger.adapter, "measured_enabled", False),
                "Measured live execution is disabled", 503,
            )
        profiles = tuple(PROFILES) if body.profile == "auto" else (body.profile,)
        try:
            selection = recommend(body.deadline_seconds, profiles, green_cores=body.green_cores)
        except (OSError, ValueError, KeyError, TypeError, ArithmeticError) as exc:
            raise HTTPException(503, "Measured placement evidence unavailable") from exc
        require(selection is not None, "No feasible measured placement")
        return ledger.request(actor["username"], selection=selection)

    @app.post(BASE + "/lock")
    def lock(request: Request, body: LockBody):

        actor = identity(request, admin)

        return ledger.set_lock(
            actor["username"], body.locked
        )

    @app.post(BASE + "/approve")
    def approve(request: Request, body: RequestBody):

        actor = identity(request, admin)

        return ledger.approve(
            actor["username"],
            actor["session_hash"],
            body.id,
        )

    @app.post(BASE + "/dag/approve")
    def approve_dag(request: Request, body: dag_execution.MeasuredDAG):
        actor = identity(request, admin)
        try:
            return ledger.dags.approve(actor["username"], body)
        except (OSError, ValueError, KeyError, TypeError, ArithmeticError) as exc:
            raise HTTPException(422, "DAG or qualified scheduling evidence is invalid") from exc

    @app.post(BASE + "/dag/status")
    def dag_status(request: Request, body: RequestBody):
        identity(request, admin)
        return ledger.dags.status(body.id)

    @app.post(BASE + "/schedule-release")
    def schedule_release(request: Request, body: ScheduledBody):
        actor = identity(request, admin)
        return ledger.schedule_release(actor["username"], body.id, body.release_at.timestamp())

    @app.post(BASE + "/launch")
    def launch(request: Request, body: LaunchBody):

        actor = identity(request, admin)

        return ledger.launch(
            actor["username"],
            actor["session_hash"],
            body.id,
            body.token,
        )

    @app.post(BASE + "/cancel")
    def cancel(request: Request, body: RequestBody):

        actor = identity(request, admin)

        return ledger.cancel(
            actor["username"], body.id
        )

    @app.post(BASE + "/refresh")
    def refresh(request: Request, body: RequestBody):

        actor = identity(request, admin)

        return ledger.refresh(
            actor["username"], body.id
        )

    return app


class ControlledCore:

    def __init__(self, core, ledger):

        self.core = core
        self.execution = create_execution_app(ledger)
        self.ledger = ledger

    async def release_loop(self):
        while True:
            await asyncio.to_thread(self.ledger.dags.tick)
            await asyncio.to_thread(self.ledger.dispatch_scheduled)
            await asyncio.sleep(1)

    async def __call__(self, scope, receive, send):

        if scope["type"] == "lifespan" and self.ledger.enforcement_enabled():
            task = asyncio.create_task(self.release_loop())
            try:
                await self.core(scope, receive, send)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            return

        path = scope.get("path", "")

        if (
            scope["type"] == "http"
            and (
                path == BASE
                or path.startswith(BASE + "/")
            )
        ):
            await self.execution(scope, receive, send)
            return

        await self.core(scope, receive, send)
