"""Uploading completed lessons to the API (against an in-process fake of its protocol)."""

import hashlib
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from audio_processor import cli
from audio_processor.batch import BatchOptions, processing_profile
from audio_processor.errors import OutputFileError
from audio_processor.upload import (
    MAX_AUDIO_BYTES,
    UNCHECKED,
    VERIFICATION_FILE,
    VERIFIED_FILE,
    ApiClient,
    Credentials,
    LocalLesson,
    Uploader,
    UploadError,
    credentials_for,
    is_loopback,
    local_lesson,
    validate_api_url,
)
from tests.fake_api import CLIENT_ID, CLIENT_SECRET, FakeServer
from tests.test_batch import Harness

pytestmark = pytest.mark.usefixtures("loopback_network")

CREDENTIALS = Credentials(CLIENT_ID, CLIENT_SECRET)


@pytest.fixture
def batch_harness(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Harness:
    return Harness(tmp_path, monkeypatch)


@pytest.fixture
def server() -> Iterator[FakeServer]:
    with FakeServer() as running:
        yield running


def uploader(
    server: FakeServer,
    harness: Harness,
    credentials: Credentials | None = CREDENTIALS,
    **changes: Any,
) -> Uploader:
    client = ApiClient(server.url, credentials, sleep=lambda _: None, timeout_seconds=5)
    profile = processing_profile(BatchOptions(output_dir=harness.output, **changes))
    return Uploader(
        client, harness.output, profile, podcast="Synthetic", progress=harness.messages.append
    )


def verified_uploader(server: FakeServer, harness: Harness, **flags: bool) -> Uploader:
    up = uploader(server, harness)
    up.require_verification = True
    up.publish_unverified = flags.get("publish_unverified", False)
    return up


def record_check(
    harness: Harness, audio: Path, status: str, *, reason: str | None = None, stale: bool = False
) -> bytes:
    """Writes what scripts/corrections/prepare.mjs writes; returns the verified transcript."""
    profile = processing_profile(BatchOptions(output_dir=harness.output))
    lesson = local_lesson(audio, harness.output, profile)
    directory = harness.output / "lessons" / lesson.lesson_id / profile.fingerprint
    verified = lesson.transcript + b" "
    record: dict[str, Any] = {
        "status": status,
        "reason": reason,
        "checked_at": "2026-12-20T00:00:00Z",
        "transcript_sha256": "0" * 64 if stale else lesson.transcript_sha256,
    }
    if status == "verified":
        (directory / VERIFIED_FILE).write_bytes(verified)
        record["verified_sha256"] = hashlib.sha256(verified).hexdigest()
    (directory / VERIFICATION_FILE).write_text(json.dumps(record))
    return verified


def processed(harness: Harness, *names: str) -> list[Path]:
    files = [harness.file(name) for name in names]
    harness.run(files)
    return files


def test_completed_lessons_are_uploaded_and_published(
    batch_harness: Harness, server: FakeServer
) -> None:
    [audio] = processed(batch_harness, "episode.mp3")

    report, path = uploader(server, batch_harness).run([audio])

    [result] = report.files
    assert (result.status, report.environment, report.status) == ("uploaded", "fake", "completed")
    assert [s.step for s in result.steps] == ["register", "audio", "transcript", "complete"]
    lesson = server.api.lessons[result.lesson_id or ""]
    assert lesson.status == "ready"
    assert lesson.audio == audio.read_bytes()
    assert lesson.registration["podcast"] == "Synthetic"
    assert lesson.registration["title"] == "episode"
    assert json.loads(path.read_text())["counts"]["uploaded"] == 1


def test_repeating_an_upload_skips_published_lessons(
    batch_harness: Harness, server: FakeServer
) -> None:
    [audio] = processed(batch_harness, "episode.mp3")
    uploader(server, batch_harness).run([audio])
    before = len(server.api.requests)

    report, _ = uploader(server, batch_harness).run([audio, audio])

    assert [(f.status, f.reason) for f in report.files] == [
        ("skipped", "already uploaded"),
        ("skipped", "same audio as an earlier input"),
    ]
    assert [r[0] for r in server.api.requests[before:]] == ["GET", "PUT"]


def test_an_interrupted_upload_resumes_without_resending_audio(
    batch_harness: Harness, server: FakeServer
) -> None:
    [audio] = processed(batch_harness, "episode.mp3")
    server.api.fail("PUT transcript", 400)
    first, _ = uploader(server, batch_harness).run([audio])
    assert first.files[0].status == "failed"

    report, _ = uploader(server, batch_harness).run([audio])

    assert report.files[0].status == "uploaded"
    assert [(s.step, s.status) for s in report.files[0].steps][1] == ("audio", "skipped")


@pytest.mark.parametrize("fault", [503, 429, "drop"])
def test_transient_failures_are_retried(
    batch_harness: Harness, server: FakeServer, fault: int | str
) -> None:
    [audio] = processed(batch_harness, "episode.mp3")
    server.api.fail("PUT audio", fault, fault)

    report, _ = uploader(server, batch_harness).run([audio])

    assert report.files[0].status == "uploaded"


def test_retries_are_bounded(batch_harness: Harness, server: FakeServer) -> None:
    [audio] = processed(batch_harness, "episode.mp3")
    server.api.fail("POST complete", 503, 503, 503, 503)

    report, _ = uploader(server, batch_harness).run([audio])

    assert report.files[0].status == "failed"
    assert "HTTP 503 internal_error" in (report.files[0].reason or "")
    assert report.status == "completed_with_failures"


def test_one_failed_file_does_not_stop_the_others(
    batch_harness: Harness, server: FakeServer
) -> None:
    first, second = processed(batch_harness, "a.mp3", "b.mp3")
    server.api.fail("PUT audio", 415)

    report, _ = uploader(server, batch_harness).run([first, second])

    assert [f.status for f in report.files] == ["failed", "uploaded"]


def test_unprocessed_or_untranslated_audio_is_not_uploaded(
    batch_harness: Harness, server: FakeServer
) -> None:
    unprocessed = batch_harness.file("new.mp3")
    danish_only = batch_harness.file("danish.mp3")
    batch_harness.run([danish_only], translate=False)

    report, _ = uploader(server, batch_harness).run([unprocessed, danish_only])
    danish_report, _ = uploader(server, batch_harness, translate=False).run([danish_only])

    assert [f.status for f in report.files] == ["not_processed", "not_processed"]
    assert danish_report.files[0].status == "failed"
    assert "no English translation" in (danish_report.files[0].reason or "")
    assert server.api.lessons == {}


@pytest.mark.security
def test_modified_local_lessons_are_never_uploaded(
    batch_harness: Harness, server: FakeServer
) -> None:
    [audio] = processed(batch_harness, "episode.mp3")
    final = batch_harness.lesson(audio) / "transcript.json"
    final.write_bytes(final.read_bytes().replace(b"EN(", b"XX("))

    report, _ = uploader(server, batch_harness).run([audio])

    assert report.files[0].status == "failed"
    assert "modified after completion" in (report.files[0].reason or "")
    assert server.api.lessons == {}


@pytest.mark.security
def test_rejected_credentials_stop_before_any_upload(
    batch_harness: Harness, server: FakeServer
) -> None:
    [audio] = processed(batch_harness, "episode.mp3")
    server.api.health_status = 403

    with pytest.raises(UploadError, match="HTTP 403 forbidden") as info:
        uploader(server, batch_harness).run([audio])

    assert CLIENT_SECRET not in str(info.value)
    assert server.api.lessons == {}


def test_access_login_redirects_are_explained(batch_harness: Harness, server: FakeServer) -> None:
    [audio] = processed(batch_harness, "episode.mp3")
    server.api.login_redirect = True

    with pytest.raises(UploadError, match="login page"):
        uploader(server, batch_harness).run([audio])


@pytest.mark.parametrize(("status", "message"), [(200, "non-JSON response"), (502, "HTTP 502")])
def test_html_responses_are_errors(
    batch_harness: Harness, server: FakeServer, status: int, message: str
) -> None:
    [audio] = processed(batch_harness, "episode.mp3")
    server.api.html_status = status

    with pytest.raises(UploadError, match=message):
        uploader(server, batch_harness).run([audio])


def test_transcript_upload_is_not_repeated_on_resume(
    batch_harness: Harness, server: FakeServer
) -> None:
    [audio] = processed(batch_harness, "episode.mp3")
    server.api.fail("POST complete", 400)
    uploader(server, batch_harness).run([audio])

    report, _ = uploader(server, batch_harness).run([audio])

    assert [s.status for s in report.files[0].steps] == ["done", "skipped", "skipped", "done"]


def test_a_lesson_the_server_does_not_publish_fails(
    batch_harness: Harness, server: FakeServer
) -> None:
    [audio] = processed(batch_harness, "episode.mp3")
    server.api.never_ready = True

    report, _ = uploader(server, batch_harness).run([audio])

    assert report.files[0].reason == "The server did not publish the lesson."


@pytest.mark.security
def test_a_manifest_for_other_audio_is_refused(batch_harness: Harness) -> None:
    [audio] = processed(batch_harness, "episode.mp3")
    manifest_path = batch_harness.lesson(audio) / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["audio"]["sha256"] = "0" * 64
    manifest_path.write_text(json.dumps(manifest))
    profile = processing_profile(BatchOptions(output_dir=batch_harness.output))

    with pytest.raises(OutputFileError, match="belongs to other audio"):
        local_lesson(audio, batch_harness.output, profile)


def test_unreachable_api_fails_after_retries(batch_harness: Harness) -> None:
    sleeps: list[float] = []
    client = ApiClient("http://127.0.0.1:9", CREDENTIALS, sleep=sleeps.append, timeout_seconds=2)

    with pytest.raises(UploadError, match="Network error"):
        client.request("GET", "/health")

    assert sleeps == [1.0, 2.0, 4.0]


def test_missing_output_directory_is_reported(tmp_path: Path, server: FakeServer) -> None:
    client = ApiClient(server.url, CREDENTIALS)
    profile = processing_profile(BatchOptions(output_dir=tmp_path))

    with pytest.raises(OutputFileError, match="run batch first"):
        Uploader(client, tmp_path, profile).run([])


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://dls.example.com", "https://dls.example.com"),
        ("https://dls.example.com/", "https://dls.example.com"),
        ("http://localhost:8787", "http://localhost:8787"),
    ],
)
def test_api_url_accepts_origins(url: str, expected: str) -> None:
    assert validate_api_url(url) == expected


@pytest.mark.parametrize(
    "url",
    ["http://dls.example.com", "ftp://x", "", "https://dls.example.com/api", "https://u:p@h.com"],
)
def test_api_url_rejects_insecure_or_non_origin_urls(url: str) -> None:
    with pytest.raises(UploadError):
        validate_api_url(url)


@pytest.mark.security
def test_credentials_come_from_the_environment_and_stay_hidden() -> None:
    credentials = Credentials.from_environment(
        {"DLS_ACCESS_CLIENT_ID": " id ", "DLS_ACCESS_CLIENT_SECRET": "secret"}
    )
    assert credentials.client_id == "id"
    assert "secret" not in repr(credentials)
    with pytest.raises(UploadError, match="DLS_ACCESS_CLIENT_SECRET"):
        Credentials.from_environment({"DLS_ACCESS_CLIENT_ID": "id"})


def test_a_local_api_is_used_without_access_credentials(
    batch_harness: Harness, server: FakeServer
) -> None:
    [audio] = processed(batch_harness, "episode.mp3")
    server.api.anonymous = True

    report, _ = uploader(server, batch_harness, credentials=None).run([audio])

    assert report.files[0].status == "uploaded"
    with pytest.raises(UploadError, match="HTTP 401"):
        uploader(server, batch_harness).run([audio])


@pytest.mark.parametrize(
    ("url", "loopback"),
    [
        ("http://127.0.0.1:8787", True),
        ("http://localhost:8787", True),
        ("http://[::1]:8787", True),
        ("https://dls.example.com", False),
        ("http://192.168.1.20:8787", False),
        ("https://127.0.0.1.example.com", False),
    ],
)
def test_loopback_detection(url: str, loopback: bool) -> None:
    assert is_loopback(url) is loopback


@pytest.mark.security
def test_credentials_are_optional_only_for_loopback_apis() -> None:
    complete = {"DLS_ACCESS_CLIENT_ID": "id", "DLS_ACCESS_CLIENT_SECRET": "secret"}
    assert credentials_for("http://127.0.0.1:8787", {}) is None
    assert credentials_for("http://localhost:8787", {"DLS_ACCESS_CLIENT_ID": " "}) is None
    assert credentials_for("http://127.0.0.1:8787", complete) == Credentials("id", "secret")
    assert credentials_for("https://dls.example.com", complete) == Credentials("id", "secret")
    with pytest.raises(UploadError, match="DLS_ACCESS_CLIENT_ID"):
        credentials_for("https://dls.example.com", {})
    with pytest.raises(UploadError, match="DLS_ACCESS_CLIENT_SECRET"):
        credentials_for("http://127.0.0.1:8787", {"DLS_ACCESS_CLIENT_ID": "id"})


def test_audio_above_the_upload_limit_is_refused_before_registering(
    batch_harness: Harness, server: FakeServer
) -> None:
    [audio] = processed(batch_harness, "episode.mp3")
    big = batch_harness.audio / "long.mp3"
    with big.open("wb") as handle:
        handle.truncate(MAX_AUDIO_BYTES + 1)
    profile = processing_profile(BatchOptions(output_dir=batch_harness.output))

    with pytest.raises(UploadError, match="exceeds the upload limit") as info:
        local_lesson(big, batch_harness.output, profile)
    report, _ = uploader(server, batch_harness).run([big, audio])

    assert "Convert the source audio to MP3 or M4A before running batch" in str(info.value)
    assert [f.status for f in report.files] == ["failed", "uploaded"]
    assert "exceeds the upload limit" in (report.files[0].reason or "")
    first_put = next(path for method, path in server.api.requests if method == "PUT")
    assert first_put.endswith(report.files[1].lesson_id or "")


def test_unsupported_audio_formats_are_rejected(tmp_path: Path) -> None:
    audio = tmp_path / "clip.ogg"
    audio.write_bytes(b"x")
    profile = processing_profile(BatchOptions(output_dir=tmp_path))

    with pytest.raises(UploadError, match="Unsupported audio format"):
        local_lesson(audio, tmp_path, profile)


def test_local_lesson_reads_the_verified_lesson(batch_harness: Harness) -> None:
    [audio] = processed(batch_harness, "episode.wav")
    profile = processing_profile(BatchOptions(output_dir=batch_harness.output))

    lesson = local_lesson(audio, batch_harness.output, profile)

    assert isinstance(lesson, LocalLesson)
    assert (lesson.content_type, lesson.duration_ms) == ("audio/wav", 60000)


# --- Official-transcript verification ---------------------------------------------------------


def test_a_verified_transcript_is_published_as_the_corrected_version(
    batch_harness: Harness, server: FakeServer
) -> None:
    [audio] = processed(batch_harness, "episode.mp3")
    verified = record_check(batch_harness, audio, "verified")

    report, _ = verified_uploader(server, batch_harness).run([audio])

    [result] = report.files
    assert result.status == "uploaded"
    assert [s.step for s in result.steps] == [
        "register",
        "audio",
        "transcript",
        "verified",
        "complete",
    ]
    lesson = server.api.lessons[result.lesson_id or ""]
    assert (lesson.verified, lesson.status) == (verified, "ready")


def test_unverified_lessons_are_kept_back_when_verification_is_required(
    batch_harness: Harness, server: FakeServer
) -> None:
    unchecked, pending, described, stale = processed(
        batch_harness, "a.mp3", "b.mp3", "c.mp3", "d.mp3"
    )
    record_check(batch_harness, pending, "pending")
    record_check(batch_harness, described, "pending", reason="no official episode page yet")
    record_check(batch_harness, stale, "verified", stale=True)

    report, path = verified_uploader(server, batch_harness).run(
        [unchecked, pending, described, stale]
    )

    assert [(f.status, f.reason) for f in report.files] == [
        ("pending_verification", UNCHECKED),
        ("pending_verification", UNCHECKED),
        ("pending_verification", "no official episode page yet"),
        ("pending_verification", "the check belongs to an earlier transcript; run it again"),
    ]
    assert report.status == "completed"
    assert server.api.lessons == {}
    assert json.loads(path.read_text())["counts"]["pending_verification"] == 4


def test_published_lessons_are_not_reported_as_pending_verification(
    batch_harness: Harness, server: FakeServer
) -> None:
    [audio] = processed(batch_harness, "episode.mp3")
    uploader(server, batch_harness).run([audio])

    report, _ = verified_uploader(server, batch_harness).run([audio])

    assert [(f.status, f.reason) for f in report.files] == [("skipped", "already uploaded")]


def test_a_failing_status_check_fails_the_file(batch_harness: Harness, server: FakeServer) -> None:
    [audio] = processed(batch_harness, "episode.mp3")
    server.api.fail("GET lessons", 403)

    report, _ = verified_uploader(server, batch_harness).run([audio])

    assert report.files[0].status == "failed"


def test_the_owner_can_publish_an_unverified_lesson(
    batch_harness: Harness, server: FakeServer
) -> None:
    [audio] = processed(batch_harness, "episode.mp3")
    record_check(batch_harness, audio, "pending")

    report, _ = verified_uploader(server, batch_harness, publish_unverified=True).run([audio])

    [result] = report.files
    assert result.status == "uploaded"
    assert server.api.lessons[result.lesson_id or ""].verified is None


def test_a_verified_transcript_that_does_not_match_its_record_is_refused(
    batch_harness: Harness, server: FakeServer
) -> None:
    [audio] = processed(batch_harness, "episode.mp3")
    record_check(batch_harness, audio, "verified")
    profile = processing_profile(BatchOptions(output_dir=batch_harness.output))
    lesson = local_lesson(audio, batch_harness.output, profile)
    directory = batch_harness.output / "lessons" / lesson.lesson_id / profile.fingerprint
    (directory / VERIFIED_FILE).write_bytes(b"{}")

    report, _ = verified_uploader(server, batch_harness).run([audio])

    [result] = report.files
    assert result.status == "failed"
    assert "does not match its record" in (result.reason or "")
    assert server.api.lessons == {}


# --- CLI ---------------------------------------------------------------------------------------

runner = CliRunner(env={"COLUMNS": "200", "NO_COLOR": "1", "TERM": "dumb"})


def invoke(*args: str, env: dict[str, str] | None = None) -> tuple[int, str, str]:
    result = runner.invoke(cli.app, list(args), prog_name=cli.PROG_NAME, env=env)
    return result.exit_code, result.stdout, result.stderr


@pytest.mark.cli
def test_upload_command(batch_harness: Harness, server: FakeServer) -> None:
    processed(batch_harness, "episode.mp3")
    env = {"DLS_ACCESS_CLIENT_ID": CLIENT_ID, "DLS_ACCESS_CLIENT_SECRET": CLIENT_SECRET}
    args = ["upload", str(batch_harness.audio), "-o", str(batch_harness.output)]

    code, stdout, _ = invoke(*args, "--api-url", server.url, "--podcast", "P", env=env)
    assert code == 0
    assert "Upload completed (fake): 1 uploaded" in stdout

    code, stdout, _ = invoke(*args, "--json", "-q", env={**env, "DLS_API_URL": server.url})
    document = json.loads(stdout)
    assert (code, document["counts"]["skipped"]) == (0, 1)
    assert CLIENT_SECRET not in stdout


@pytest.mark.cli
def test_upload_command_failures(batch_harness: Harness, server: FakeServer) -> None:
    batch_harness.file("new.mp3")
    env = {"DLS_ACCESS_CLIENT_ID": CLIENT_ID, "DLS_ACCESS_CLIENT_SECRET": CLIENT_SECRET}
    (batch_harness.output / "lessons").mkdir()
    args = ["upload", str(batch_harness.audio), "-o", str(batch_harness.output)]

    code, stdout, _ = invoke(*args, "--api-url", server.url, "-q", env=env)
    assert (code, stdout) == (1, "")

    code, _, stderr = invoke(*args, "--api-url", "https://dls.example.com", env={})
    assert code == 1
    assert "DLS_ACCESS_CLIENT_ID" in stderr

    code, _, stderr = invoke("upload", str(batch_harness.output / "none"), "-o", "x", env=env)
    assert code == 1


@pytest.mark.cli
def test_upload_command_to_a_local_api_without_credentials(
    batch_harness: Harness, server: FakeServer
) -> None:
    processed(batch_harness, "episode.mp3")
    server.api.anonymous = True
    args = ["upload", str(batch_harness.audio), "-o", str(batch_harness.output)]

    code, stdout, _ = invoke(*args, "--api-url", server.url, env={})

    assert code == 0
    assert "1 uploaded" in stdout


@pytest.mark.cli
def test_upload_command_keeps_back_unverified_lessons(
    batch_harness: Harness, server: FakeServer
) -> None:
    processed(batch_harness, "episode.mp3")
    env = {"DLS_ACCESS_CLIENT_ID": CLIENT_ID, "DLS_ACCESS_CLIENT_SECRET": CLIENT_SECRET}
    args = ["upload", str(batch_harness.audio), "-o", str(batch_harness.output)]

    code, stdout, _ = invoke(*args, "--api-url", server.url, "--require-verification", env=env)
    assert code == 0
    assert "1 pending verification" in stdout

    code, stdout, _ = invoke(
        *args, "--api-url", server.url, "--require-verification", "--publish-unverified", env=env
    )
    assert (code, "1 uploaded" in stdout) == (0, True)


@pytest.mark.cli
def test_upload_command_without_audio(tmp_path: Path) -> None:
    code, _, stderr = invoke("upload", str(tmp_path), "-o", str(tmp_path))
    assert code == 1
    assert "No supported audio files found" in stderr


@pytest.mark.cli
def test_upload_command_interrupted(
    batch_harness: Harness, server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    processed(batch_harness, "episode.mp3")

    def interrupt(self: Uploader, inputs: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(Uploader, "run", interrupt)
    env = {"DLS_ACCESS_CLIENT_ID": CLIENT_ID, "DLS_ACCESS_CLIENT_SECRET": CLIENT_SECRET}
    args = ["upload", str(batch_harness.audio), "-o", str(batch_harness.output)]

    code, _, stderr = invoke(*args, "--api-url", server.url, env=env)

    assert code == 130
    assert "repeat the command to resume" in stderr
