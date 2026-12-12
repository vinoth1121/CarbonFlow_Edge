"""Local multi-user authentication and authorization gateway."""

import json
import os
import re
import secrets
import stat
import tempfile
import time

from html import escape
from pathlib import Path
from urllib.parse import parse_qs

from starlette.concurrency import run_in_threadpool
from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.responses import (
    JSONResponse,
    RedirectResponse,
)

from backend.app import local_auth as auth


USER_FILE = auth.CREDENTIAL_PATH.with_name("users.json")

ROLES = {"administrator", "operator", "viewer"}

SECONDARY_ROLES = {"operator", "viewer"}

MAX_USERS = 32

MAX_REGISTRY_BYTES = 65536

USERNAME_PATTERN = re.compile(r"[A-Za-z0-9_.-]{3,32}")

READ_PATHS = {
    "/api/v1/health",
    "/api/v1/original-proposal/nodes",
    "/api/v1/research/edge",
    "/api/v1/research/edge/host",
    "/api/v1/research/edge/history",
    "/api/v1/workloads",
    "/api/v1/decisions",
    "/api/v1/research/control-centre",
    "/api/v1/research/dashboard",
    "/api/v1/research/operations",
    "/api/v1/research/operations/snapshot",
    "/api/v1/research/scheduler",
    "/api/v1/research/decision",
    "/api/v1/research/workload-centre",
    "/api/v1/research/carbon-centre",
    "/api/v1/research/decision-history",
    "/api/v1/research/fixed-work-results",
    "/api/v1/research/energy-advisory",
    "/api/v1/research/cncie/status",
    "/api/v1/research/cncie/dashboard",
    "/api/v1/research/scheduling-scenario",
}

UUID_PATTERN = (
    r"[0-9a-fA-F]{8}-"
    r"[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{12}"
)

READ_PATTERNS = [
    re.compile(
        rf"/api/v1/workloads/{UUID_PATTERN}(?:/runs)?"
    ),
    re.compile(
        rf"/api/v1/decisions/{UUID_PATTERN}"
    ),
    re.compile(
        rf"/api/v1/energy/runs/{UUID_PATTERN}"
    ),
    re.compile(
        rf"/api/v1/carbon/runs/{UUID_PATTERN}/estimate"
    ),
    re.compile(
        r"/api/v1/carbon/intensity/"
        r"(?:IN|IN-SO)(?:/status)?"
    ),
]

ADMIN_READ_PATHS = {
    "/api/v1/research/edge/which-measured",
    "/api/v1/research/edge/scheduler-advisory",
    "/docs",
    "/docs/oauth2-redirect",
    "/redoc",
    "/openapi.json",
    "/api/docs",
    "/api/redoc",
    "/api/openapi.json",
    "/api/docs/oauth2-redirect",
}


def require(condition, message):

    if not condition:
        raise ValueError(message)


def valid_username(username):

    return (
        isinstance(username, str)
        and USERNAME_PATTERN.fullmatch(username) is not None
    )


from backend.app.controlled_execution import (
    BASE as CONTROLLED_BASE,
    allowed as controlled_allowed,
)


def permission_allowed(role, method, path):

    if (
        path == CONTROLLED_BASE
        or path.startswith(CONTROLLED_BASE + "/")
    ):
        return controlled_allowed(role, method, path)


    if role not in ROLES:
        return False

    if method == "GET":

        if path in ADMIN_READ_PATHS:
            return role == "administrator"

        return (
            path in READ_PATHS
            or any(
                pattern.fullmatch(path)
                for pattern in READ_PATTERNS
            )
        )

    if method == "POST" and path in {
        auth.DRAFT,
        "/api/v1/research/edge/schedule",
        "/api/v1/research/edge/eviction",
        "/api/v1/research/edge/sla",
        "/api/v1/research/edge/cnsi",
        "/api/v1/original-proposal/dag",
        "/api/v1/original-proposal/cnsi",
        "/api/v1/original-proposal/precision",
        "/api/v1/original-proposal/calibration",
        "/api/v1/original-proposal/migration",
    }:

        return role in {
            "administrator",
            "operator",
        }

    return False


class UserRegistry:

    def __init__(
        self,
        administrator_credentials,
        path=USER_FILE,
    ):

        self.path = Path(path)

        auth.private_directory(self.path.parent)

        self.admin_credentials = auth.validate_credentials(
            administrator_credentials
        )

        self.admin_username = self.admin_credentials[
            "username"
        ]

        require(
            valid_username(self.admin_username),
            "Invalid administrator username",
        )

        self.users = self.load()

    def validate(self, document):

        require(
            isinstance(document, dict)
            and set(document) == {"version", "users"}
            and document["version"] == 1
            and isinstance(document["users"], list),
            "Invalid user registry",
        )

        require(
            len(document["users"]) <= MAX_USERS,
            "User registry capacity exceeded",
        )

        users = {}

        for entry in document["users"]:

            require(
                isinstance(entry, dict)
                and set(entry) == {
                    "role",
                    "credentials",
                }
                and entry["role"] in SECONDARY_ROLES,
                "Invalid account role",
            )

            credentials = auth.validate_credentials(
                entry["credentials"]
            )

            username = credentials["username"]

            require(
                valid_username(username)
                and username != self.admin_username
                and username not in users,
                "Invalid or duplicate username",
            )

            users[username] = {
                "role": entry["role"],
                "credentials": credentials,
            }

        return users

    def load(self):

        try:

            descriptor = os.open(
                self.path,
                os.O_RDONLY | os.O_NOFOLLOW,
            )

        except FileNotFoundError:

            return {}

        with os.fdopen(
            descriptor, "r", encoding="utf-8"
        ) as file:

            info = os.fstat(file.fileno())

            require(
                stat.S_ISREG(info.st_mode)
                and info.st_uid == os.getuid()
                and not info.st_mode & 0o077,
                "User registry must be private",
            )

            content = file.read(
                MAX_REGISTRY_BYTES + 1
            )

        require(
            len(content) <= MAX_REGISTRY_BYTES,
            "Unexpected user registry size",
        )

        return self.validate(json.loads(content))

    def save(self, users):

        document = {
            "version": 1,
            "users": list(users.values()),
        }

        validated = self.validate(document)

        content = json.dumps(
            document,
            indent=2,
            allow_nan=False,
        ) + "\n"

        require(
            len(content.encode("utf-8"))
            <= MAX_REGISTRY_BYTES,
            "Registry capacity exceeded",
        )

        descriptor, temporary = tempfile.mkstemp(
            prefix=".users-",
            dir=self.path.parent,
        )

        try:

            with os.fdopen(
                descriptor, "w", encoding="utf-8"
            ) as file:

                file.write(content)
                file.flush()
                os.fsync(file.fileno())

            os.replace(temporary, self.path)

        finally:

            if os.path.exists(temporary):
                os.unlink(temporary)

        self.users = validated

    def find(self, username):

        if username == self.admin_username:

            return {
                "role": "administrator",
                "credentials": self.admin_credentials,
            }

        return self.users.get(username)

    def add(self, role, credentials):

        username = credentials["username"]

        require(
            role in SECONDARY_ROLES,
            "Only Operator and Viewer accounts can be created",
        )

        require(
            valid_username(username),
            "Invalid username",
        )

        require(
            self.find(username) is None,
            "Username already exists",
        )

        require(
            len(self.users) < MAX_USERS,
            "User capacity exceeded",
        )

        self.save({
            **self.users,
            username: {
                "role": role,
                "credentials": credentials,
            },
        })

    def remove(self, username):

        require(
            username in self.users,
            "Account cannot be removed",
        )

        self.save({
            key: value
            for key, value in self.users.items()
            if key != username
        })

    def public_users(self):

        return [
            {
                "username": self.admin_username,
                "role": "administrator",
            },
            *[
                {
                    "username": username,
                    "role": entry["role"],
                }
                for username, entry
                in sorted(self.users.items())
            ],
        ]


class Sessions:

    def __init__(self, clock=time.monotonic):

        self.clock = clock

        self.records = {}

    def prune(self):

        now = self.clock()

        self.records = {
            key: entry
            for key, entry in self.records.items()
            if entry["expires"] > now
        }

    def issue(self, username):

        self.prune()

        if len(self.records) >= auth.MAX_SESSIONS:

            oldest = min(
                self.records,
                key=lambda key:
                    self.records[key]["expires"],
            )

            del self.records[oldest]

        token = secrets.token_urlsafe(32)

        self.records[auth.token_digest(token)] = {
            "username": username,
            "expires":
                self.clock() + auth.SESSION_SECONDS,
        }

        return token

    def username(self, token):

        self.prune()

        entry = self.records.get(
            auth.token_digest(token)
        )

        return entry["username"] if entry else None

    def revoke(self, token):

        self.records.pop(
            auth.token_digest(token),
            None,
        )

    def revoke_user(self, username):

        self.records = {
            key: entry
            for key, entry in self.records.items()
            if entry["username"] != username
        }


def login_page(message="", status_code=200):

    return auth.page(
        "CarbonFlow-Edge | Sign in",
        f"""
        <h2>Welcome to CarbonFlow-Edge</h2>
        <p class='message' role='alert'>
            {escape(message)}
        </p>
        <form action='/auth/login' method='post'>
            <label>Username
                <input name='username'
                       autocomplete='username'
                       maxlength='32' required>
            </label>
            <label>Password or PIN
                <input type='password'
                       name='password'
                       autocomplete='current-password'
                       maxlength='256' required>
            </label>
            <button type='submit'>Sign in</button>
        </form>
        """,
        status_code,
    )


def account_page(username, role):

    management = ""

    if role == "administrator":

        management = """
        <a class='button secondary' href='/auth/users'>
            Manage user accounts
        </a>
        """

    return auth.page(
        "CarbonFlow-Edge | Account",
        f"""
        <h2>Welcome, {escape(username)}</h2>
        <p>Role: <strong>{escape(role.title())}</strong></p>
        <p>Session lifetime: 30 minutes.</p>

        <a class='button' href='{auth.DASHBOARD}'>
            Launch CarbonFlow-Edge
        </a>

        {management}

        <form action='/auth/logout' method='post'>
            <button class='secondary' type='submit'>
                Sign out
            </button>
        </form>
        """,
    )


def users_page(registry, message="", status_code=200):

    entries = []

    for account in registry.public_users():

        username = escape(account["username"])
        role = escape(account["role"])

        remove = ""

        if role != "administrator":

            remove = f"""
            <form action='/auth/users/delete' method='post'>
                <input type='hidden' name='username'
                       value='{username}'>
                <label>
                    <input type='checkbox'
                           name='confirm' value='yes'
                           style='display:inline;width:auto'
                           required>
                    Confirm account removal
                </label>
                <button class='secondary' type='submit'>
                    Remove account
                </button>
            </form>
            """

        entries.append(
            f"<hr><p><strong>{username}</strong> · {role}</p>"
            + remove
        )

    return auth.page(
        "CarbonFlow-Edge | User management",
        f"""
        <h2>User management</h2>

        <p class='message' role='status'>
            {escape(message)}
        </p>

        <h3>Existing accounts</h3>

        {''.join(entries)}

        <hr>

        <h3>Create account</h3>

        <form action='/auth/users/create' method='post'>
            <label>Username
                <input name='username'
                       minlength='3' maxlength='32'
                       autocomplete='off' required>
            </label>

            <label>Role
                <select name='role' required>
                    <option value='operator'>Operator</option>
                    <option value='viewer'>Viewer</option>
                </select>
            </label>

            <label>Password (at least 12 characters)
                <input type='password'
                       name='password'
                       autocomplete='new-password'
                       minlength='12' maxlength='256'
                       required>
            </label>

            <label>Confirm password
                <input type='password'
                       name='confirmation'
                       autocomplete='new-password'
                       minlength='12' maxlength='256'
                       required>
            </label>

            <button type='submit'>Create account</button>
        </form>

        <a class='button secondary' href='/auth/account'>
            Return to account
        </a>
        """,
        status_code,
    )


async def read_form(request, expected):

    content_type = request.headers.get(
        "content-type", ""
    ).split(";")[0].strip().lower()

    require(
        content_type == "application/x-www-form-urlencoded",
        "Unsupported form content type",
    )

    body = bytearray()

    async for chunk in request.stream():

        require(
            len(body) + len(chunk) <= 8192,
            "Form too large",
        )

        body.extend(chunk)

    fields = parse_qs(
        body.decode("utf-8"),
        keep_blank_values=True,
        strict_parsing=True,
        max_num_fields=len(expected),
    )

    require(
        set(fields) == set(expected)
        and all(len(v) == 1 for v in fields.values()),
        "Invalid form fields",
    )

    return {
        key: values[0]
        for key, values in fields.items()
    }


def create_secondary_credentials(username, password):

    require(
        valid_username(username),
        "Invalid username",
    )

    require(
        12 <= len(password) <= 256,
        "New user passwords require 12 to 256 characters",
    )

    credentials = auth.create_credentials(password)

    credentials["username"] = username

    return auth.validate_credentials(credentials)


class RBACGateway:

    def __init__(
        self,
        core,
        administrator_credentials,
        registry_path=USER_FILE,
        clock=time.monotonic,
    ):

        self.core = core

        self.registry = UserRegistry(
            administrator_credentials,
            registry_path,
        )

        self.sessions = Sessions(clock)

        self.login_limiter = auth.SessionStore(clock)

    async def __call__(self, scope, receive, send):

        if scope["type"] == "lifespan":

            await self.core(scope, receive, send)

            return

        if scope["type"] == "websocket":

            await send({
                "type": "websocket.close",
                "code": 1008,
            })

            return

        if scope["type"] != "http":
            return

        request = Request(scope, receive)

        async def protected_send(message):

            if message["type"] == "http.response.start":

                headers = MutableHeaders(scope=message)

                headers["Cache-Control"] = "no-store"

                headers["Referrer-Policy"] = "same-origin"

                headers["X-Content-Type-Options"] = "nosniff"

                if "x-frame-options" not in headers:

                    headers["X-Frame-Options"] = "SAMEORIGIN"

                for key in list(headers.keys()):

                    if key.lower().startswith(
                        "access-control-"
                    ):

                        del headers[key]

            await send(message)

        async def respond(response):

            await response(
                scope,
                receive,
                protected_send,
            )

        async def deny(code, message):

            await respond(
                JSONResponse(
                    {"detail": message},
                    status_code=code,
                )
            )

        if request.headers.getlist("host") != [auth.HOST]:

            await deny(400, "Untrusted host")

            return

        origins = request.headers.getlist("origin")

        if origins and origins != [auth.ORIGIN]:

            await deny(403, "Cross-origin request rejected")

            return

        method = request.method
        path = scope["path"]

        if method not in ("GET", "HEAD"):

            if origins != [auth.ORIGIN]:

                await deny(403, "Trusted origin required")

                return

        token = request.cookies.get(auth.COOKIE)

        username = self.sessions.username(token)

        account = (
            self.registry.find(username)
            if username is not None
            else None
        )

        if path == "/auth/login":

            if method == "GET":

                await respond(
                    RedirectResponse(
                        "/auth/account",
                        status_code=303,
                    )
                    if account
                    else login_page()
                )

                return

            if method != "POST":

                await deny(405, "Method not allowed")

                return

            if not self.login_limiter.reserve_attempt():

                response = login_page(
                    "Too many login attempts. Try again later.",
                    429,
                )

                response.headers["Retry-After"] = str(
                    auth.LOGIN_WINDOW_SECONDS
                )

                await respond(response)

                return

            try:

                login_name, password = (
                    await auth.read_login_form(request)
                )

            except (ValueError, UnicodeError):

                await respond(
                    login_page("Invalid login request.", 400)
                )

                return

            entry = self.registry.find(login_name)

            credentials = (
                entry["credentials"]
                if entry is not None
                else self.registry.admin_credentials
            )

            valid = await run_in_threadpool(
                auth.verify_password,
                credentials,
                login_name,
                password,
            )

            latest = self.registry.find(login_name)

            if (
                not valid
                or entry is None
                or latest is None
                or latest["credentials"] != credentials
            ):

                await respond(
                    login_page(
                        "Invalid username or password.",
                        401,
                    )
                )

                return

            self.sessions.revoke(token)

            new_token = self.sessions.issue(login_name)

            response = RedirectResponse(
                "/auth/account",
                status_code=303,
            )

            response.set_cookie(
                auth.COOKIE,
                new_token,
                max_age=auth.SESSION_SECONDS,
                httponly=True,
                samesite="strict",
                secure=True,
                path="/",
            )

            await respond(response)

            return

        if account is None:

            if (
                method == "GET"
                and "text/html" in request.headers.get(
                    "accept", ""
                )
            ):

                await respond(
                    RedirectResponse(
                        "/auth/login",
                        status_code=303,
                    )
                )

            else:

                await deny(401, "Authentication required")

            return

        role = account["role"]

        if path in ("/", "/auth/account"):

            if method != "GET":

                await deny(405, "Method not allowed")

                return

            await respond(account_page(username, role))

            return

        if path == "/auth/me":

            if method != "GET":

                await deny(405, "Method not allowed")

                return

            await respond(JSONResponse({
                "username": username,
                "role": role,
                "execution_authorized": False,
                "permissions": {
                    "read_dashboards": True,
                    "validate_drafts":
                        role in {"administrator", "operator"},
                    "manage_users":
                        role == "administrator",
                    "execute_workloads": False,
                },
            }))

            return

        if path == "/auth/logout":

            if method != "POST":

                await deny(405, "Method not allowed")

                return

            self.sessions.revoke(token)

            response = RedirectResponse(
                "/auth/login",
                status_code=303,
            )

            response.delete_cookie(
                auth.COOKIE,
                path="/",
                secure=True,
                httponly=True,
                samesite="strict",
            )

            await respond(response)

            return

        if path in {
            "/auth/users",
            "/auth/users/create",
            "/auth/users/delete",
        }:

            if role != "administrator":

                await deny(
                    403,
                    "Administrator permission required",
                )

                return

            if path == "/auth/users" and method == "GET":

                await respond(users_page(self.registry))

                return

            if method != "POST" or path == "/auth/users":

                await deny(405, "Method not allowed")

                return

            try:

                if path == "/auth/users/create":

                    fields = await read_form(
                        request,
                        {
                            "username",
                            "role",
                            "password",
                            "confirmation",
                        },
                    )

                    require(
                        fields["password"]
                        == fields["confirmation"],
                        "Passwords do not match",
                    )

                    require(
                        fields["role"] in SECONDARY_ROLES,
                        "Invalid role",
                    )

                    require(
                        self.registry.find(
                            fields["username"]
                        ) is None,
                        "Username already exists",
                    )

                    credentials = await run_in_threadpool(
                        create_secondary_credentials,
                        fields["username"],
                        fields["password"],
                    )

                    require(
                        self.sessions.username(token)
                        == self.registry.admin_username,
                        "Administrator session expired",
                    )

                    self.registry.add(
                        fields["role"],
                        credentials,
                    )

                else:

                    fields = await read_form(
                        request,
                        {"username", "confirm"},
                    )

                    require(
                        fields["confirm"] == "yes",
                        "Account removal requires confirmation",
                    )

                    require(
                        self.sessions.username(token)
                        == self.registry.admin_username,
                        "Administrator session expired",
                    )

                    self.registry.remove(fields["username"])

                    self.sessions.revoke_user(
                        fields["username"]
                    )

            except ValueError as error:

                await respond(
                    users_page(
                        self.registry,
                        str(error),
                        400,
                    )
                )

                return

            except OSError:

                await deny(
                    503,
                    "Unable to update user registry",
                )

                return

            await respond(
                RedirectResponse(
                    "/auth/users",
                    status_code=303,
                )
            )

            return

        if not permission_allowed(role, method, path):

            await deny(
                403,
                "This operation is not permitted for your role",
            )

            return

        forwarded_scope = dict(scope)

        forwarded_scope["state"] = {
            **scope.get("state", {}),
            "carbonflow_identity": {
                "username": username,
                "role": role,
                "session_hash": auth.token_digest(token),
            },
        }

        await self.core(
            forwarded_scope,
            receive,
            protected_send,
        )


def create_gateway(
    core,
    administrator_credentials,
    registry_path=USER_FILE,
    clock=time.monotonic,
):

    return RBACGateway(
        core,
        administrator_credentials,
        registry_path,
        clock,
    )
