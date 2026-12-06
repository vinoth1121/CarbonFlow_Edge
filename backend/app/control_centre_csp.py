"""Content Security Policy for the research control centre."""

import base64
import hashlib

from html.parser import HTMLParser
from pathlib import Path


class ScriptCollector(HTMLParser):

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.current = None
        self.scripts = []

    def handle_starttag(self, tag, attrs):
        if tag == "script" and "src" not in dict(attrs):
            self.current = []

    def handle_data(self, data):
        if self.current is not None:
            self.current.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self.current is not None:
            self.scripts.append("".join(self.current))
            self.current = None


def build_policy():

    path = (
        Path(__file__).resolve().parent
        / "api/routes/control_centre.html"
    )

    collector = ScriptCollector()
    collector.feed(path.read_text(encoding="utf-8"))

    hashes = [
        "'sha256-" + base64.b64encode(
            hashlib.sha256(script.encode("utf-8")).digest()
        ).decode("ascii") + "'"
        for script in collector.scripts
    ]

    return "; ".join([
        "default-src 'self'",
        "script-src 'self' " + " ".join(hashes),
        "script-src-attr 'none'",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data: blob:",
        "font-src 'self' data:",
        "connect-src 'self'",
        "object-src 'none'",
        "base-uri 'self'",
        "form-action 'self'",
        "frame-ancestors 'none'"
    ])


class ControlCentreCSP:

    def __init__(self, app):
        self.app = app
        self.policy = build_policy().encode("ascii")

    async def __call__(self, scope, receive, send):

        if (
            scope["type"] != "http"
            or scope.get("path")
            != "/api/v1/research/control-centre"
        ):
            await self.app(scope, receive, send)
            return

        async def secure_send(message):

            if (
                message["type"] == "http.response.start"
                and message["status"] == 200
            ):
                headers = list(message.get("headers", []))
                existing = dict(headers)

                if (
                    b"text/html" in existing.get(
                        b"content-type", b""
                    )
                    and b"content-security-policy"
                    not in existing
                ):
                    headers.append((
                        b"content-security-policy",
                        self.policy
                    ))
                    message = {**message, "headers": headers}

            await send(message)

        await self.app(scope, receive, secure_send)
