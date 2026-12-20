"""Upload completed bilingual lessons to the Danish Listening Studio API.

Protocol (every step is idempotent on the server, so any step can be retried)::

    GET  /api/v1/health                       authentication and environment check
    PUT  /api/v1/lessons/<lesson_id>          register metadata and the expected SHA-256s
    PUT  /api/v1/lessons/<lesson_id>/audio    audio bytes (the server's R2 write verifies the hash)
    PUT  /api/v1/lessons/<lesson_id>/transcript  bilingual transcript (validated by the server)
    PUT  /api/v1/lessons/<lesson_id>/transcript/verified  optional: the version corrected against
                                              the official text (scripts/corrections, ADR 0013)
    POST /api/v1/lessons/<lesson_id>/complete the server verifies the objects, then publishes

Only lessons completed by ``batch`` for the selected processing profile, with English
translations, and whose local files still match their manifest are uploaded. Network
errors, 429 and 5xx responses are retried with exponential backoff; other errors fail
the file and the run continues. With ``require_verification``, a lesson whose official-text
check is still pending is kept back (``pending_verification``) unless ``publish_unverified``.
Credentials come from the environment and never appear
in reports or messages. A local development API on a loopback address (``npm start``)
needs no credentials: it authenticates its own local user.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from audio_processor import __version__
from audio_processor.batch import (
    FINAL_FILE,
    LESSONS_DIR,
    MANIFEST_FILE,
    REPORTS_DIR,
    LessonManifest,
    ProcessingProfile,
    check_completed_lesson,
    lesson_identity,
    sha256_of,
)
from audio_processor.errors import AudioProcessingError, OutputFileError
from audio_processor.safe_output import write_new_file

API_PREFIX = "/api/v1"
CLIENT_ID_ENV = "DLS_ACCESS_CLIENT_ID"
CLIENT_SECRET_ENV = "DLS_ACCESS_CLIENT_SECRET"  # noqa: S105 - variable name, not a secret
API_URL_ENV = "DLS_API_URL"
MAX_ATTEMPTS = 4
#: The API's per-file audio limit (MAX_AUDIO_BYTES in apps/api/wrangler.jsonc), 95 MiB.
MAX_AUDIO_BYTES = 99_614_720
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
RETRY_STATUSES = frozenset({408, 425, 429, 500, 502, 503, 504})
CONTENT_TYPES: Mapping[str, str] = {
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".wav": "audio/wav",
    ".flac": "audio/flac",
}

UploadStatus = Literal["uploaded", "skipped", "failed", "not_processed", "pending_verification"]
#: Written next to the lesson by scripts/corrections/prepare.mjs (private, no transcript text).
VERIFICATION_FILE = "verification.json"
VERIFIED_FILE = "transcript.verified.json"
UNCHECKED = "not checked against the official transcript"


class UploadError(AudioProcessingError):
    """The API rejected a request or could not be reached."""

    def __init__(self, message: str, *, code: str | None = None, status: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


@dataclass(frozen=True)
class Credentials:
    """A Cloudflare Access service token. ``repr`` never shows the secret."""

    client_id: str
    client_secret: str = field(repr=False)

    @classmethod
    def from_environment(cls, environ: Mapping[str, str]) -> Credentials:
        client_id = environ.get(CLIENT_ID_ENV, "").strip()
        client_secret = environ.get(CLIENT_SECRET_ENV, "").strip()
        if not client_id or not client_secret:
            raise UploadError(
                f"Set {CLIENT_ID_ENV} and {CLIENT_SECRET_ENV} to the uploader's Cloudflare "
                "Access service token (see the upload runbook)."
            )
        return cls(client_id, client_secret)


def is_loopback(url: str) -> bool:
    """Whether ``url`` points at this machine (a local development or test server)."""
    return urllib.parse.urlsplit(url.strip()).hostname in LOOPBACK_HOSTS


def credentials_for(url: str, environ: Mapping[str, str]) -> Credentials | None:
    """The service token for ``url``; None for a loopback API when no token is configured.

    Raises:
        UploadError: A non-loopback API without (complete) credentials.
    """
    configured = any(environ.get(name, "").strip() for name in (CLIENT_ID_ENV, CLIENT_SECRET_ENV))
    if not configured and is_loopback(url):
        return None
    return Credentials.from_environment(environ)


def validate_api_url(url: str) -> str:
    """The API origin. HTTPS is required except for a local test server."""
    parsed = urllib.parse.urlsplit(url.strip())
    local = parsed.hostname in LOOPBACK_HOSTS
    if parsed.scheme not in {"https", "http"} or (parsed.scheme == "http" and not local):
        raise UploadError("The API URL must use https:// (http:// only for localhost).")
    if not parsed.hostname or parsed.path not in {"", "/"} or parsed.query or parsed.username:
        raise UploadError("The API URL must be an origin such as https://dls.example.com.")
    return f"{parsed.scheme}://{parsed.netloc}"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow redirects: Access answers a rejected token with a redirect to its login
    page, which must surface as an error instead of an HTML "success"."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


@dataclass(frozen=True)
class Response:
    status: int
    body: dict[str, Any]


Body = bytes | Callable[[], IO[bytes]] | None


@dataclass
class ApiClient:
    """Minimal JSON/HTTP client (standard library only) with retries for transient failures."""

    base_url: str
    #: None only for a loopback development API (no Access headers are sent).
    credentials: Credentials | None
    timeout_seconds: float = 120.0
    max_attempts: int = MAX_ATTEMPTS
    sleep: Callable[[float], None] = time.sleep
    opener: Callable[..., Any] = _OPENER.open

    def request(
        self,
        method: str,
        path: str,
        *,
        json_body: object | None = None,
        body: Body = None,
        content_type: str | None = None,
        content_length: int | None = None,
    ) -> Response:
        """Sends a request; retries network errors and transient statuses with backoff.

        Raises:
            UploadError: A non-retryable error response, or retries were exhausted.
        """
        attempt = 1
        while True:
            try:
                return self._send(method, path, json_body, body, content_type, content_length)
            except UploadError as error:
                retryable = error.status is None or error.status in RETRY_STATUSES
                if not retryable or attempt >= self.max_attempts:
                    raise
            self.sleep(min(2.0 ** (attempt - 1), 30.0))
            attempt += 1

    def _send(
        self,
        method: str,
        path: str,
        json_body: object | None,
        body: Body,
        content_type: str | None,
        content_length: int | None,
    ) -> Response:
        headers = {
            "X-DLS-Client": f"audio-processor/{__version__}",
            # A descriptive agent: workers.dev's Browser Integrity Check rejects library defaults.
            "User-Agent": f"DanishListeningStudio-AudioProcessor/{__version__}",
            "Accept": "application/json",
        }
        if self.credentials is not None:
            headers["CF-Access-Client-Id"] = self.credentials.client_id
            headers["CF-Access-Client-Secret"] = self.credentials.client_secret
        data: bytes | IO[bytes] | None
        with contextlib.ExitStack() as stack:
            if json_body is not None:
                data = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
                headers["Content-Type"] = "application/json"
            elif callable(body):
                data = stack.enter_context(body())
            else:
                data = body
            if content_type is not None:
                headers["Content-Type"] = content_type
            if data is not None:
                length = content_length if content_length is not None else len(data)  # type: ignore[arg-type]
                headers["Content-Length"] = str(length)
            request = urllib.request.Request(  # noqa: S310 - scheme validated by validate_api_url
                f"{self.base_url}{API_PREFIX}{path}", data=data, method=method, headers=headers
            )
            return self._open(request)

    def _open(self, request: urllib.request.Request) -> Response:
        try:
            with self.opener(request, timeout=self.timeout_seconds) as reply:
                raw = reply.read()
                content_type = reply.headers.get("Content-Type") or ""
                if raw and not content_type.startswith("application/json"):
                    raise UploadError(
                        "Unexpected non-JSON response: check the API URL and Access policy.",
                        status=reply.status,
                    )
                return Response(reply.status, _json(raw))
        except urllib.error.HTTPError as error:
            payload = _json(error.read())
            raw_detail = payload.get("error")
            detail: dict[str, Any] = raw_detail if isinstance(raw_detail, dict) else {}
            code = detail.get("code") if isinstance(detail.get("code"), str) else None
            message = detail.get("message") if isinstance(detail.get("message"), str) else ""
            if error.code in {301, 302, 303, 307, 308} or _looks_like_login(error):
                message = "redirected to a login page: check the service token and Access policy"
            raise UploadError(
                f"HTTP {error.code}{f' {code}' if code else ''}: {message or error.reason}",
                code=code,
                status=error.code,
            ) from None
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as error:
            raise UploadError(f"Network error: {type(error).__name__}") from None


def _looks_like_login(error: urllib.error.HTTPError) -> bool:
    return "cloudflareaccess.com" in (error.headers.get("Location") or "")


def _json(raw: bytes) -> dict[str, Any]:
    try:
        value = json.loads(raw) if raw else {}
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


# --- Models -------------------------------------------------------------------------------


class UploadStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    step: Literal["register", "audio", "transcript", "verified", "complete"]
    status: Literal["done", "skipped"]


class UploadFileResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    input_name: str
    status: UploadStatus
    lesson_id: str | None = None
    reason: str | None = None
    steps: list[UploadStep] = Field(default_factory=list)


class UploadReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    report_version: Literal[1] = 1
    upload_id: str
    started_at: str
    finished_at: str | None = None
    processor_version: str = __version__
    environment: str | None = None
    profile_fingerprint: str
    status: Literal["running", "completed", "completed_with_failures"] = "running"
    files: list[UploadFileResult] = Field(default_factory=list)

    def counts(self) -> dict[str, int]:
        counts = dict.fromkeys(
            ("uploaded", "skipped", "failed", "not_processed", "pending_verification"), 0
        )
        for item in self.files:
            counts[item.status] += 1
        return counts


class VerificationRecord(BaseModel):
    """Result of the official-transcript check of one processed lesson."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    record_version: Literal[1] = 1
    status: Literal["verified", "pending"]
    reason: str | None = None
    checked_at: str
    #: SHA-256 of the processed transcript the check started from.
    transcript_sha256: str
    #: SHA-256 of the verified transcript (status "verified").
    verified_sha256: str | None = None


@dataclass(frozen=True)
class LocalLesson:
    lesson_id: str
    transcript_id: str
    audio: Path
    audio_sha256: str
    audio_size: int
    content_type: str
    duration_ms: int
    transcript: bytes
    transcript_sha256: str
    #: The transcript corrected against the official text, when the check verified it.
    verified: bytes | None = None
    #: Why there is no verified transcript (None when there is one).
    unverified_reason: str | None = UNCHECKED


def _verification(directory: Path, transcript_sha256: str) -> tuple[bytes | None, str | None]:
    """The verified transcript, or None and the reason it is not verified.

    Raises:
        OutputFileError: The verified transcript does not match its record.
    """
    path = directory / VERIFICATION_FILE
    if not path.is_file():
        return None, UNCHECKED
    record = VerificationRecord.model_validate_json(path.read_bytes())
    if record.transcript_sha256 != transcript_sha256:
        return None, "the check belongs to an earlier transcript; run it again"
    if record.status == "pending":
        return None, record.reason or UNCHECKED
    verified = (directory / VERIFIED_FILE).read_bytes()
    if hashlib.sha256(verified).hexdigest() != record.verified_sha256:
        raise OutputFileError("The verified transcript does not match its record; check again.")
    return verified, None


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class NotProcessedError(Exception):
    """The recording has no completed lesson for this profile."""


def local_lesson(audio: Path, output_dir: Path, profile: ProcessingProfile) -> LocalLesson:
    """The completed, locally verified lesson for ``audio``.

    Raises:
        NotProcessedError: No completed lesson for this processing profile.
        OutputFileError: The lesson exists but is inconsistent or untranslated.
        UploadError: Unsupported audio format, or the file exceeds the upload limit.
    """
    content_type = CONTENT_TYPES.get(audio.suffix.lower())
    if content_type is None:
        raise UploadError(f"Unsupported audio format for upload: {audio.suffix or 'none'}.")
    size = audio.stat().st_size
    if size > MAX_AUDIO_BYTES:
        raise UploadError(
            f"The file exceeds the upload limit ({size} bytes; at most {MAX_AUDIO_BYTES} bytes, "
            "95 MiB). Convert the source audio to MP3 or M4A before running batch: the lesson "
            "identity and transcript timestamps belong to the exact audio file, so it must not "
            "be re-encoded after processing."
        )
    audio_sha256 = sha256_of(audio)
    lesson_id, transcript_id = lesson_identity(audio_sha256)
    directory = output_dir / LESSONS_DIR / lesson_id / profile.fingerprint
    manifest_path = directory / MANIFEST_FILE
    if not manifest_path.is_file():
        raise NotProcessedError
    manifest = LessonManifest.model_validate_json(manifest_path.read_bytes())
    check_completed_lesson(manifest, directory, lesson_id, profile)
    if manifest.translation is None or "en" not in manifest.target_languages:
        raise OutputFileError(f"Lesson {lesson_id} has no English translation; run batch first.")
    if manifest.audio.sha256 != audio_sha256:
        raise OutputFileError(f"Lesson {lesson_id}: the manifest belongs to other audio.")
    transcript = (directory / FINAL_FILE).read_bytes()
    verified, unverified_reason = _verification(directory, manifest.transcript_sha256)
    return LocalLesson(
        lesson_id=lesson_id,
        transcript_id=transcript_id,
        audio=audio,
        audio_sha256=audio_sha256,
        audio_size=size,
        content_type=content_type,
        duration_ms=max(1, round(manifest.audio.duration_seconds * 1000)),
        transcript=transcript,
        transcript_sha256=manifest.transcript_sha256,
        verified=verified,
        unverified_reason=unverified_reason,
    )


@dataclass
class Uploader:
    client: ApiClient
    output_dir: Path
    profile: ProcessingProfile
    podcast: str | None = None
    progress: Callable[[str], None] = lambda message: None
    #: Keep back lessons without a verified transcript (podcasts with an official text).
    require_verification: bool = False
    #: With ``require_verification``: publish unverified lessons anyway (the owner's choice).
    publish_unverified: bool = False

    def run(self, inputs: Sequence[Path]) -> tuple[UploadReport, Path]:
        """Uploads every input's lesson and writes a report. Returns the report and its path.

        Raises:
            UploadError: The API is unreachable or rejects the credentials (nothing uploaded).
        """
        if not (self.output_dir / LESSONS_DIR).is_dir():
            raise OutputFileError(f"{self.output_dir.name}/ contains no lessons; run batch first.")
        health = self.client.request("GET", "/health").body
        report = UploadReport(
            upload_id=secrets.token_hex(4),
            started_at=_now(),
            environment=str(health.get("environment")) if health.get("environment") else None,
            profile_fingerprint=self.profile.fingerprint,
        )
        seen: set[str] = set()
        for index, path in enumerate(inputs):
            self.progress(f"[{index + 1}/{len(inputs)}] {path.name}")
            result = UploadFileResult(input_name=path.name, status="failed")
            report.files.append(result)
            try:
                lesson = local_lesson(path, self.output_dir, self.profile)
                result.lesson_id = lesson.lesson_id
                if lesson.lesson_id in seen:
                    result.status, result.reason = "skipped", "same audio as an earlier input"
                    continue
                seen.add(lesson.lesson_id)
                held = self.require_verification and not self.publish_unverified
                if lesson.verified is None and held:
                    if self._published(lesson.lesson_id):
                        result.status, result.reason = "skipped", "already uploaded"
                    else:
                        result.status = "pending_verification"
                        result.reason = lesson.unverified_reason
                    continue
                self._upload(lesson, path, result)
            except NotProcessedError:
                result.status = "not_processed"
                result.reason = "no completed lesson for this processing profile"
            except AudioProcessingError as error:
                result.reason = str(error)[:500]
            self.progress(f"  {result.status}{f': {result.reason}' if result.reason else ''}")
        report.finished_at = _now()
        failed = any(item.status == "failed" for item in report.files)
        report.status = "completed_with_failures" if failed else "completed"
        return report, self._write_report(report)

    def _published(self, lesson_id: str) -> bool:
        """Whether the lesson is already in the library (so it is not pending verification)."""
        try:
            state = self.client.request("GET", f"/lessons/{lesson_id}").body
        except UploadError as error:
            if error.status == 404:
                return False
            raise
        return state.get("status") == "ready"

    def _upload(self, lesson: LocalLesson, path: Path, result: UploadFileResult) -> None:
        base = f"/lessons/{lesson.lesson_id}"
        registration = {
            "transcript_id": lesson.transcript_id,
            "title": path.stem[:200] or lesson.lesson_id,
            "podcast": self.podcast,
            "episode": None,
            "profile_fingerprint": self.profile.fingerprint,
            "audio": {
                "sha256": lesson.audio_sha256,
                "size_bytes": lesson.audio_size,
                "content_type": lesson.content_type,
                "duration_ms": lesson.duration_ms,
            },
            "transcript": {
                "sha256": lesson.transcript_sha256,
                "size_bytes": len(lesson.transcript),
            },
        }
        state = self.client.request("PUT", base, json_body=registration).body
        result.steps.append(UploadStep(step="register", status="done"))
        if state.get("status") == "ready":
            result.status, result.reason = "skipped", "already uploaded"
            return
        uploaded = _uploaded(state)
        if uploaded["audio"]:
            result.steps.append(UploadStep(step="audio", status="skipped"))
        else:
            self.client.request(
                "PUT",
                f"{base}/audio",
                body=lambda: lesson.audio.open("rb"),
                content_type=lesson.content_type,
                content_length=lesson.audio_size,
            )
            result.steps.append(UploadStep(step="audio", status="done"))
        if uploaded["transcript"]:
            result.steps.append(UploadStep(step="transcript", status="skipped"))
        else:
            self.client.request(
                "PUT", f"{base}/transcript", body=lesson.transcript, content_type="application/json"
            )
            result.steps.append(UploadStep(step="transcript", status="done"))
        if lesson.verified is not None:
            self.client.request(
                "PUT",
                f"{base}/transcript/verified",
                body=lesson.verified,
                content_type="application/json",
            )
            result.steps.append(UploadStep(step="verified", status="done"))
        final = self.client.request("POST", f"{base}/complete").body
        if final.get("status") != "ready":
            raise UploadError("The server did not publish the lesson.")
        result.steps.append(UploadStep(step="complete", status="done"))
        result.status = "uploaded"

    def _write_report(self, report: UploadReport) -> Path:
        (self.output_dir / REPORTS_DIR).mkdir(exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        path = self.output_dir / REPORTS_DIR / f"upload-{stamp}-{report.upload_id}.json"
        document = {**report.model_dump(mode="json"), "counts": report.counts()}
        write_new_file(path, json.dumps(document, indent=2, ensure_ascii=False).encode("utf-8"))
        return path


def _uploaded(state: Mapping[str, Any]) -> dict[str, bool]:
    def flag(part: str) -> bool:
        value = state.get(part)
        return isinstance(value, dict) and value.get("uploaded") is True

    return {"audio": flag("audio"), "transcript": flag("transcript")}
