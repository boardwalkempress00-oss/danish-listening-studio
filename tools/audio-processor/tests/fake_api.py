"""In-process fake of the Worker API's ingestion protocol (apps/api), for uploader tests.

It mirrors the server rules that matter to the client: Access service-token headers, the
client header, idempotent registration, SHA-256 verification of uploads, translation
completeness, and verification before completion. Faults can be injected per route.
"""

import hashlib
import http.server
import json
import threading
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

CLIENT_ID = "uploader.access"
CLIENT_SECRET = "s3cret-value-never-logged"  # noqa: S105 - test fixture


@dataclass
class Lesson:
    registration: dict[str, Any]
    status: str = "pending"
    audio: bytes | None = None
    transcript: bytes | None = None
    verified: bytes | None = None


@dataclass
class FakeApi:
    lessons: dict[str, Lesson] = field(default_factory=dict)
    requests: list[tuple[str, str]] = field(default_factory=list)
    faults: dict[str, list[int | str]] = field(default_factory=lambda: defaultdict(list))
    health_status: int = 200
    login_redirect: bool = False
    html_status: int | None = None
    never_ready: bool = False
    #: Local development API: authenticates without Access and rejects Access headers.
    anonymous: bool = False

    def fail(self, route: str, *statuses: int | str) -> None:
        """Answers the next requests to ``route`` (for example ``PUT audio``) with ``statuses``;
        ``"drop"`` closes the connection without a response."""
        self.faults[route].extend(statuses)

    def state(self, lesson_id: str) -> dict[str, Any]:
        lesson = self.lessons[lesson_id]
        return {
            "id": lesson_id,
            "status": lesson.status,
            "audio": {"uploaded": lesson.audio is not None},
            "transcript": {"uploaded": lesson.transcript is not None},
        }


def _error(code: str, status: int) -> tuple[int, dict[str, Any]]:
    return status, {"error": {"code": code, "message": f"fake {code}", "request_id": "fake"}}


def _content(registration: dict[str, Any]) -> tuple[Any, ...]:
    """What the server compares on re-registration (titles and podcasts may differ)."""
    keys = ("transcript_id", "profile_fingerprint", "audio", "transcript")
    return tuple(json.dumps(registration[key], sort_keys=True) for key in keys)


class Handler(http.server.BaseHTTPRequestHandler):
    api: FakeApi

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def do_GET(self) -> None:
        self._handle()

    def do_PUT(self) -> None:
        self._handle()

    def do_POST(self) -> None:
        self._handle()

    def _handle(self) -> None:
        api = self.api
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        parts = self.path.removeprefix("/api/v1/").split("/")
        route = f"{self.command} {parts[2] if len(parts) > 2 else parts[0]}"
        api.requests.append((self.command, self.path))
        if api.faults[route]:
            fault = api.faults[route].pop(0)
            if fault == "drop":
                self.close_connection = True
                self.connection.shutdown(2)
                return
            self._reply(*_error("internal_error", int(fault)))
            return
        if api.html_status is not None:
            data = b"<html>edge page</html>"
            self.send_response(api.html_status)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        agent = self.headers.get("User-Agent") or ""
        if agent == "" or agent.startswith("Python-urllib"):
            # Like Cloudflare's Browser Integrity Check on workers.dev (error 1010), which rejects
            # default library user agents before Access or the Worker see the request.
            data = b"error code: 1010"
            self.send_response(403)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if api.login_redirect:
            self.send_response(302)
            self.send_header("Location", "https://team.cloudflareaccess.com/cdn-cgi/access/login")
            self.end_headers()
            return
        access = (
            self.headers.get("CF-Access-Client-Id"),
            self.headers.get("CF-Access-Client-Secret"),
        )
        expected = (None, None) if api.anonymous else (CLIENT_ID, CLIENT_SECRET)
        if access != expected:
            self._reply(*_error("unauthenticated", 401))
            return
        if self.command != "GET" and not self.headers.get("X-DLS-Client"):
            self._reply(*_error("forbidden", 403))
            return
        self._reply(*self._route(parts, body))

    def _route(self, parts: list[str], body: bytes) -> tuple[int, dict[str, Any]]:
        api = self.api
        if parts == ["health"]:
            if api.health_status != 200:
                return _error("forbidden", api.health_status)
            return 200, {"status": "ok", "environment": "fake"}
        lesson_id = parts[1]
        lesson = api.lessons.get(lesson_id)
        if self.command == "GET":
            return (200, api.state(lesson_id)) if lesson else _error("not_found", 404)
        if len(parts) == 2:
            registration = json.loads(body)
            if registration["audio"]["sha256"][:32] != lesson_id:
                return _error("integrity_mismatch", 422)
            if lesson is None:
                api.lessons[lesson_id] = Lesson(registration)
                return 201, api.state(lesson_id)
            if lesson.status == "ready" and _content(lesson.registration) != _content(registration):
                return _error("conflict", 409)
            lesson.registration = registration
            return 200, api.state(lesson_id)
        if lesson is None:
            return _error("not_found", 404)
        expected = lesson.registration
        if parts[2] == "audio":
            if hashlib.sha256(body).hexdigest() != expected["audio"]["sha256"]:
                return _error("integrity_mismatch", 422)
            if self.headers.get("Content-Type") != expected["audio"]["content_type"]:
                return _error("unsupported_media_type", 415)
            lesson.audio = body
        elif parts[2:] == ["transcript", "verified"]:
            if lesson.status != "pending":
                return _error("conflict", 409)
            if lesson.transcript is None:
                return _error("lesson_incomplete", 409)
            lesson.verified = body
        elif parts[2] == "transcript":
            if hashlib.sha256(body).hexdigest() != expected["transcript"]["sha256"]:
                return _error("integrity_mismatch", 422)
            document = json.loads(body)
            for segment in document["segments"]:
                if (
                    any(c.isalnum() for c in segment["text"])
                    and "en" not in segment["translations"]
                ):
                    return _error("translation_incomplete", 422)
            lesson.transcript = body
        elif parts[2] == "complete":
            if lesson.audio is None or lesson.transcript is None:
                return _error("lesson_incomplete", 409)
            lesson.status = "pending" if api.never_ready else "ready"
        return 200, api.state(lesson_id)

    def _reply(self, status: int, payload: dict[str, Any]) -> None:
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class FakeServer:
    def __init__(self) -> None:
        self.api = FakeApi()
        handler = type("BoundHandler", (Handler,), {"api": self.api})
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def __enter__(self) -> "FakeServer":
        self.thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.server.shutdown()
        self.server.server_close()
