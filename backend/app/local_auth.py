"""Single-administrator loopback authentication gateway."""

import hashlib
import hmac
import json
import os
import re
import secrets
import stat
import time

from collections import deque
from getpass import getpass
from html import escape
from pathlib import Path
from urllib.parse import parse_qs

from starlette.concurrency import run_in_threadpool
from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.responses import (
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
)


CREDENTIAL_PATH = (
    Path.home()
    / ".config"
    / "carbonflow-edge"
    / "admin.json"
)

USERNAME = "admin"

ITERATIONS = 600_000

SESSION_SECONDS = 1800

LOGIN_WINDOW_SECONDS = 300

MAX_LOGIN_ATTEMPTS = 5

MAX_SESSIONS = 32

COOKIE = "carbonflow_local_session"

ORIGIN = "https://localhost:8004"

HOST = "localhost:8004"

DASHBOARD = "/api/v1/research/control-centre"

DRAFT = "/api/v1/research/workload-draft/validate"


def require(condition, message):

    if not condition:
        raise ValueError(message)


def derive_password(password, salt):

    return hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt,
        ITERATIONS,
        dklen=32,
    )


def create_credentials(password):

    require(
        (len(password) == 4 and password.isascii() and password.isdigit()) or 12 <= len(password) <= 256,
        "Enter a four-digit PIN or a password of 12 to 256 characters.",
    )

    salt = secrets.token_bytes(16)

    return {
        "username": USERNAME,
        "algorithm": "pbkdf2_sha256",
        "iterations": ITERATIONS,
        "salt": salt.hex(),
        "password_hash": derive_password(
            password, salt
        ).hex(),
    }


def validate_credentials(data):

    require(
        set(data) == {
            "username",
            "algorithm",
            "iterations",
            "salt",
            "password_hash",
        },
        "Invalid credential structure",
    )

    require(
        (isinstance(data["username"], str) and re.fullmatch(r"[A-Za-z0-9_.-]{3,32}", data["username"]))
        and data["algorithm"] == "pbkdf2_sha256"
        and data["iterations"] == ITERATIONS,
        "Invalid credential configuration",
    )

    require(
        len(bytes.fromhex(data["salt"])) == 16
        and len(bytes.fromhex(data["password_hash"])) == 32,
        "Invalid credential hash or salt",
    )

    return data


def verify_password(credentials, username, password):

    if not (
        isinstance(username, str)
        and isinstance(password, str)
        and len(username) <= 128
        and 1 <= len(password) <= 256
    ):
        return False

    calculated = derive_password(
        password,
        bytes.fromhex(credentials["salt"]),
    )

    password_matches = hmac.compare_digest(
        calculated,
        bytes.fromhex(credentials["password_hash"]),
    )

    username_matches = hmac.compare_digest(
        username.encode("utf-8"),
        credentials["username"].encode("utf-8"),
    )

    return password_matches and username_matches


def private_directory(path):

    info = path.lstat()

    require(
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.getuid()
        and not info.st_mode & 0o077,
        "Credential directory must be private and user-owned",
    )


def load_credentials(path=CREDENTIAL_PATH):

    private_directory(path.parent)

    descriptor = os.open(
        path,
        os.O_RDONLY | os.O_NOFOLLOW,
    )

    with os.fdopen(descriptor, "r", encoding="utf-8") as file:

        info = os.fstat(file.fileno())

        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.getuid()
            and not info.st_mode & 0o077,
            "Credential file must be private and user-owned",
        )

        content = file.read(4097)

    require(
        len(content) <= 4096,
        "Unexpected credential file size",
    )

    return validate_credentials(json.loads(content))


def bootstrap():

    path = CREDENTIAL_PATH

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
        mode=0o700,
    )

    private_directory(path.parent)

    require(
        not path.exists(),
        "Administrator already initialized; refusing overwrite",
    )

    password = getpass(
        "Create administrator password: "
    )

    confirmation = getpass(
        "Confirm administrator password: "
    )

    require(
        password == confirmation,
        "Passwords do not match",
    )

    credentials = create_credentials(password)

    descriptor = os.open(
        path,
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | os.O_NOFOLLOW,
        0o600,
    )

    with os.fdopen(
        descriptor, "w", encoding="utf-8"
    ) as file:

        json.dump(credentials, file, indent=2)

        file.write("\n")

        file.flush()
        os.fsync(file.fileno())

    print("Administrator account initialized.")
    print("Username: admin")
    print("Password stored as a salted hash.")
    print("Credential file permissions: private")


def token_digest(token):

    if not isinstance(token, str):

        return None

    if not re.fullmatch(
        r"[A-Za-z0-9_-]{43}", token
    ):

        return None

    return hashlib.sha256(
        token.encode("ascii")
    ).hexdigest()


class SessionStore:

    def __init__(self, clock=time.monotonic):

        self.clock = clock

        self.sessions = {}

        self.attempts = deque()

    def prune(self):

        current = self.clock()

        for key, expiry in list(
            self.sessions.items()
        ):

            if expiry <= current:

                del self.sessions[key]

    def valid(self, token):

        self.prune()

        key = token_digest(token)

        return key in self.sessions

    def revoke(self, token):

        key = token_digest(token)

        if key is not None:

            self.sessions.pop(key, None)

    def issue(self):

        self.prune()

        if len(self.sessions) >= MAX_SESSIONS:

            oldest = min(
                self.sessions,
                key=self.sessions.get,
            )

            del self.sessions[oldest]

        token = secrets.token_urlsafe(32)

        self.sessions[token_digest(token)] = (
            self.clock() + SESSION_SECONDS
        )

        return token

    def reserve_attempt(self):

        current = self.clock()

        while (
            self.attempts
            and self.attempts[0]
            <= current - LOGIN_WINDOW_SECONDS
        ):

            self.attempts.popleft()

        if len(self.attempts) >= MAX_LOGIN_ATTEMPTS:

            return False

        self.attempts.append(current)

        return True


STYLE = """
:root{color-scheme:dark}
*{box-sizing:border-box}
body{
 margin:0;min-height:100vh;display:grid;place-items:center;
 background:radial-gradient(ellipse at top,#17364a,#080e1c 60%);
 color:#e5edf8;font:15px/1.6 system-ui,sans-serif;padding:20px
}
main{
 width:min(100%,430px);padding:32px;
 background:#142137;border:1px solid #30445d;
 border-radius:20px;box-shadow:0 20px 80px #0005
}
.logo{
 display:grid;place-items:center;margin:0 auto 20px;
 width:64px;height:64px;color:#34d399;
 border:2px solid #34d399;border-radius:17px;
 font-weight:bold;font-size:30px
}
h1{text-align:center;font-size:24px;margin-bottom:4px}
.subtitle{text-align:center;color:#94a3b8;margin-bottom:25px}
label{display:block;margin:16px 0}
input{
 display:block;width:100%;margin-top:7px;padding:12px;
 border:1px solid #30445d;border-radius:9px;
 background:#091525;color:#e5edf8;font:inherit
}
button,.button{
 display:block;width:100%;padding:12px;
 border:0;border-radius:9px;background:#34d399;
 color:#052e16;font-weight:bold;text-align:center;
 cursor:pointer;font:inherit;text-decoration:none
}
.secondary{margin-top:12px;background:#263b54;color:#e5edf8}
.message{color:#fbbf24;overflow-wrap:anywhere}
small{display:block;text-align:center;color:#94a3b8;margin-top:20px}
"""


def page(title, content, status_code=200):

    html = (
        "<!DOCTYPE html><html lang='en'><head>"
        "<meta charset='UTF-8'>"
        "<meta name='viewport' "
        "content='width=device-width,initial-scale=1'>"
        f"<title>{escape(title)}</title>"
        f"<style>{STYLE}</style></head><body><main>"
        "<div class='logo'>C</div>"
        "<h1>CARBONFLOW-EDGE</h1>"
        "<p class='subtitle'>Protected local application</p>"
        f"{content}"
        "<small>Research mode · Execution disabled</small>"
        "</main></body></html>"
    )

    return HTMLResponse(
        html,
        status_code=status_code,
        headers={
            "Content-Security-Policy":
                "default-src 'none'; "
                "style-src 'unsafe-inline'; "
                "form-action 'self'; "
                "frame-ancestors 'none'; "
                "base-uri 'none'",
        },
    )


def login_page(message="", status_code=200):

    return page(
        "CarbonFlow-Edge | Sign in",
        f"""
        <h2>Administrator login</h2>
        <p class='message' role='alert'>{escape(message)}</p>
        <form action='/auth/login' method='post'>
          <label>Username
            <input name='username' autocomplete='username'
                   maxlength='128' required>
          </label>
          <label>Password
            <input type='password' name='password'
                   autocomplete='current-password'
                   maxlength='256' required>
          </label>
          <button type='submit'>Sign in securely</button>
        </form>
        """,
        status_code,
    )


def account_page(username):

    return page(
        "CarbonFlow-Edge | Account",
        f"""
        <h2>Administrator session</h2>
        <p>You are signed in as {escape(username)}.</p>
        <p>Session lifetime: 30 minutes.</p>
        <a class='button' href='{DASHBOARD}'>
            Launch CarbonFlow-Edge
        </a>
        <form action='/auth/logout' method='post'>
            <button class='secondary' type='submit'>
                Sign out
            </button>
        </form>
        """,
    )


async def read_login_form(request):

    content_type = request.headers.get(
        "content-type", ""
    ).split(";")[0].strip().lower()

    require(
        content_type == "application/x-www-form-urlencoded",
        "Unsupported login content type",
    )

    body = bytearray()

    async for chunk in request.stream():

        require(
            len(body) + len(chunk) <= 4096,
            "Login request too large",
        )

        body.extend(chunk)

    fields = parse_qs(
        body.decode("utf-8"),
        keep_blank_values=True,
        strict_parsing=True,
        max_num_fields=2,
    )

    require(
        set(fields) == {"username", "password"}
        and all(
            len(value) == 1
            for value in fields.values()
        ),
        "Invalid login form",
    )

    return (
        fields["username"][0],
        fields["password"][0],
    )


class AuthenticationGateway:

    def __init__(
        self,
        core,
        credentials,
        clock=time.monotonic,
    ):

        self.core = core

        self.credentials = validate_credentials(
            credentials
        )

        self.store = SessionStore(clock)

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

                headers["X-Content-Type-Options"] = "nosniff"

                headers["Referrer-Policy"] = "same-origin"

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
                scope, receive, protected_send
            )

        async def deny(code, message):

            await respond(
                JSONResponse(
                    {"detail": message},
                    status_code=code,
                )
            )

        if request.headers.getlist("host") != [HOST]:

            await deny(400, "Untrusted host")

            return

        origins = request.headers.getlist("origin")

        if origins and origins != [ORIGIN]:

            await deny(403, "Cross-origin request rejected")

            return

        method = request.method

        path = scope["path"]

        if (
            method not in ("GET", "HEAD")
            and origins != [ORIGIN]
        ):

            await deny(403, "Trusted origin required")

            return

        token = request.cookies.get(COOKIE)

        authenticated = self.store.valid(token)

        if path == "/auth/login":

            if method == "GET":

                if authenticated:

                    await respond(
                        RedirectResponse(
                            "/auth/account", status_code=303
                        )
                    )

                else:

                    await respond(login_page())

                return

            if method != "POST":

                await deny(405, "Method not allowed")

                return

            if not self.store.reserve_attempt():

                response = login_page(
                    "Too many login attempts. Try again later.",
                    429,
                )

                response.headers["Retry-After"] = str(
                    LOGIN_WINDOW_SECONDS
                )

                await respond(response)

                return

            try:

                username, password = await read_login_form(
                    request
                )

            except (ValueError, UnicodeError):

                await respond(
                    login_page("Invalid login request.", 400)
                )

                return

            valid = await run_in_threadpool(
                verify_password,
                self.credentials,
                username,
                password,
            )

            if not valid:

                await respond(
                    login_page(
                        "Invalid username or password.", 401
                    )
                )

                return

            self.store.attempts.clear()

            self.store.revoke(token)

            new_token = self.store.issue()

            response = RedirectResponse(
                "/auth/account",
                status_code=303,
            )

            response.set_cookie(
                COOKIE,
                new_token,
                max_age=SESSION_SECONDS,
                httponly=True,
                samesite="strict",
                secure=True,
                path="/",
            )

            await respond(response)

            return

        if not authenticated:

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

        if path == "/auth/account":

            if method != "GET":

                await deny(405, "Method not allowed")

                return

            await respond(account_page(self.credentials["username"]))

            return

        if path == "/auth/logout":

            if method != "POST":

                await deny(405, "Method not allowed")

                return

            self.store.revoke(token)

            response = RedirectResponse(
                "/auth/login",
                status_code=303,
            )

            response.delete_cookie(
                COOKIE,
                path="/",
                secure=True,
                httponly=True,
                samesite="strict",
            )

            await respond(response)

            return

        if (
            method not in ("GET", "HEAD")
            and not (
                method == "POST"
                and path == DRAFT
            )
        ):

            await deny(
                403,
                "Workload-changing operations are disabled",
            )

            return

        await self.core(
            scope,
            receive,
            protected_send,
        )


def create_gateway(core, credentials, clock=time.monotonic):

    return AuthenticationGateway(
        core,
        credentials,
        clock,
    )


if __name__ == "__main__":

    bootstrap()
