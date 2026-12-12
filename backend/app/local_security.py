"""Local security middleware and bounded security event journal."""

import json
import os
import re
import secrets
import stat
import sys

from datetime import datetime, timezone
from pathlib import Path

from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import Request
from starlette.responses import JSONResponse

from backend.app import local_auth as auth


MAX_BODY_BYTES = 65536

MAX_LOG_BYTES = 1024 * 1024

AUDIT_PATH = auth.CREDENTIAL_PATH.with_name(
    "security-audit.jsonl"
)

SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "Permissions-Policy":
        "camera=(), microphone=(), geolocation=(), "
        "payment=(), usb=()",
    "Cross-Origin-Resource-Policy": "same-origin",
}

AUDITED_ROUTES = {
    "/api/v1/research/edge/scheduler-advisory": "scheduler_research_advisory",
    "/auth/login": "authentication",
    "/auth/logout": "logout",
    "/auth/users": "user_management",
    "/auth/users/create": "user_creation",
    "/auth/users/delete": "user_removal",
    "/auth/me": "session_inspection",
    auth.DRAFT: "draft_validation",
    "/api/v1/research/edge/schedule": "edge_schedule_preview",
    "/api/v1/research/edge/eviction": "edge_eviction_preview",
    "/api/v1/research/edge/sla": "edge_sla_analysis",
    "/api/v1/research/edge/cnsi": "experimental_cnsi",
}


class AuditJournal:

    def __init__(self, path=AUDIT_PATH):

        self.path = Path(path)

        auth.private_directory(self.path.parent)

    def open_private(self):

        descriptor = os.open(
            self.path,
            os.O_WRONLY
            | os.O_APPEND
            | os.O_CREAT
            | os.O_NOFOLLOW
            | os.O_NONBLOCK,
            0o600,
        )

        info = os.fstat(descriptor)

        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
        ):

            os.close(descriptor)

            raise PermissionError(
                "Security journal is not private"
            )

        return descriptor

    def append(self, event):

        payload = (
            json.dumps(
                event,
                ensure_ascii=True,
                separators=(",", ":"),
                allow_nan=False,
            ) + "\n"
        ).encode("utf-8")

        if len(payload) > MAX_LOG_BYTES:

            raise ValueError("Audit event too large")

        descriptor = self.open_private()

        try:

            if (
                os.fstat(descriptor).st_size
                + len(payload)
                > MAX_LOG_BYTES
            ):

                os.close(descriptor)
                descriptor = None

                os.replace(
                    self.path,
                    self.path.with_suffix(".jsonl.1"),
                )

                descriptor = self.open_private()

            remaining = memoryview(payload)

            while remaining:

                count = os.write(
                    descriptor, remaining
                )

                if count <= 0:

                    raise OSError(
                        "Security journal write failed"
                    )

                remaining = remaining[count:]

            os.fsync(descriptor)

        finally:

            if descriptor is not None:

                os.close(descriptor)


class HardenedGateway:

    def __init__(self, gateway, audit_path=AUDIT_PATH):

        self.gateway = gateway

        self.journal = AuditJournal(audit_path)

    def record(self, event):

        try:

            self.journal.append(event)

            return True

        except (OSError, ValueError):

            print(
                "CarbonFlow security journal unavailable",
                file=sys.stderr,
            )

            return False

    def actor_role(self, scope):

        request = Request(scope)

        token = request.cookies.get(auth.COOKIE)

        username = self.gateway.sessions.username(token)

        if username is None:

            return "anonymous"

        entry = self.gateway.registry.find(username)

        if entry is None:

            return "anonymous"

        return entry["role"]

    async def __call__(self, scope, receive, send):

        if scope["type"] != "http":

            await self.gateway(scope, receive, send)

            return

        method = scope["method"]
        path = scope["path"]

        headers = Headers(scope=scope)

        request_id = secrets.token_hex(16)

        category = AUDITED_ROUTES.get(
            path, "application"
        )

        actor = self.actor_role(scope)

        started = False

        def audit(event_type, status=None):

            return self.record({
                "timestamp": datetime.now(
                    timezone.utc
                ).isoformat(),
                "request_id": request_id,
                "event": event_type,
                "category": category,
                "method": (
                    method if method in {"GET", "POST"}
                    else "other"
                ),
                "actor_role": actor,
                "status": status,
            })

        async def secured_send(message):

            nonlocal started

            if message["type"] == "http.response.start":

                started = True

                response_headers = MutableHeaders(
                    scope=message
                )

                for key, value in SECURITY_HEADERS.items():

                    response_headers[key] = value

                if "x-frame-options" not in response_headers:

                    response_headers[
                        "X-Frame-Options"
                    ] = "SAMEORIGIN"

                response_headers[
                    "X-Request-ID"
                ] = request_id

                for key in list(response_headers.keys()):

                    if key.lower().startswith(
                        "access-control-"
                    ):

                        del response_headers[key]

                status = message["status"]

                if (
                    method == "POST"
                    or status >= 400
                    or path in AUDITED_ROUTES
                ):

                    audit("request_result", status)

            await send(message)

        async def deny(status, detail):

            response = JSONResponse(
                {
                    "detail": detail,
                    "request_id": request_id,
                },
                status_code=status,
            )

            await response(
                scope, receive, secured_send
            )

        if method not in {"GET", "POST"}:

            await deny(405, "Unsupported request method")

            return

        raw_path = scope.get("raw_path", b"")

        raw_path = raw_path.split(b"?", 1)[0]

        if (
            len(path) > 2048
            or "%" in path
            or b"%" in raw_path
            or "\\" in path
            or "//" in path
            or any(
                part in {".", ".."}
                for part in path.split("/")
            )
            or any(ord(char) < 32 for char in path)
        ):

            await deny(400, "Invalid request path")

            return

        lengths = headers.getlist("content-length")

        transfer = headers.getlist("transfer-encoding")

        if (
            len(lengths) > 1
            or (lengths and transfer)
        ):

            await deny(400, "Ambiguous request framing")

            return

        length = None

        if lengths:

            if not re.fullmatch(
                r"[0-9]{1,12}", lengths[0]
            ):

                await deny(400, "Invalid content length")

                return

            length = int(lengths[0])

            if length > MAX_BODY_BYTES:

                await deny(413, "Request body too large")

                return

        if method == "GET" and (
            (length is not None and length > 0)
            or transfer
        ):

            await deny(400, "GET request body not allowed")

            return

        if method == "GET" and path == "/api/v1/research/edge/scheduler-advisory":
            if not audit("request_attempt"):
                await deny(503, "Security journal unavailable")
                return

        forwarded_receive = receive

        if method == "POST":

            if not audit("request_attempt"):

                await deny(
                    503,
                    "Security journal unavailable",
                )

                return

            body = bytearray()

            while True:

                message = await receive()

                if message["type"] == "http.disconnect":

                    return

                if message["type"] != "http.request":

                    await deny(
                        400, "Invalid request body"
                    )

                    return

                chunk = message.get("body", b"")

                if (
                    len(body) + len(chunk)
                    > MAX_BODY_BYTES
                ):

                    await deny(
                        413, "Request body too large"
                    )

                    return

                body.extend(chunk)

                if not message.get("more_body", False):

                    break

            if length is not None and length != len(body):

                await deny(
                    400, "Content length mismatch"
                )

                return

            delivered = False

            async def buffered_receive():

                nonlocal delivered

                if not delivered:

                    delivered = True

                    return {
                        "type": "http.request",
                        "body": bytes(body),
                        "more_body": False,
                    }

                return await receive()

            forwarded_receive = buffered_receive

        try:

            await self.gateway(
                scope,
                forwarded_receive,
                secured_send,
            )

        except Exception:

            audit("application_error", 500)

            if started:

                raise

            await deny(500, "Internal application error")


def create_gateway(gateway, audit_path=AUDIT_PATH):

    return HardenedGateway(
        gateway, audit_path
    )
