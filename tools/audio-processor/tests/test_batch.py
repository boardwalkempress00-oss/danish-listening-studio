"""Batch processing: discovery, input-based identity, resumable stages, safety and reports."""

import json
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest

from audio_processor import batch
from audio_processor.batch import (
    BatchOptions,
    BatchReport,
    BatchRunner,
    LessonManifest,
    assess_quality,
    check_output_location,
    discover_inputs,
    exclusive_lock,
    lesson_identity,
    processing_profile,
    sha256_of,
    timeout_for,
    worker_command,
)
from audio_processor.benchmark.system import GIB, MemorySample
from audio_processor.errors import InputFileError, OutputFileError, ResourceLimitError
from audio_processor.public_transcript import loads
from audio_processor.resources import ResourceGuard, ResourcePolicy
from tests.test_resources import ScriptedProbe, sample
from tests.translation_support import minimal_document, minimal_transcript

FAKE_WORKER = Path(__file__).with_name("fake_batch_worker.py")


# --- Pure helpers -----------------------------------------------------------------------------


@pytest.mark.parametrize("recursive", [False, True])
def test_inputs_are_discovered_sorted_and_deduplicated(tmp_path: Path, recursive: bool) -> None:
    (tmp_path / "b.MP3").write_bytes(b"1")
    (tmp_path / "a.wav").write_bytes(b"2")
    (tmp_path / ".hidden.wav").write_bytes(b"3")
    (tmp_path / "notes.txt").write_text("x")
    (tmp_path / "nested").mkdir()
    (tmp_path / "nested" / "c.m4a").write_bytes(b"4")
    single = tmp_path / "a.wav"

    found = discover_inputs([tmp_path, single, tmp_path / "notes.txt"], recursive=recursive)

    names = [path.name for path in found]
    assert names == (["a.wav", "b.MP3", "c.m4a"] if recursive else ["a.wav", "b.MP3"])


def test_missing_input_is_reported(tmp_path: Path) -> None:
    with pytest.raises(InputFileError, match="does not exist: absent"):
        discover_inputs([tmp_path / "absent"])


def test_identity_is_derived_from_content(tmp_path: Path) -> None:
    first, second = tmp_path / "one.wav", tmp_path / "two.wav"
    first.write_bytes(b"audio")
    second.write_bytes(b"audio")

    assert sha256_of(first) == sha256_of(second)
    lesson, transcript = lesson_identity(sha256_of(first))
    assert lesson == sha256_of(first)[:32]
    assert lesson_identity(sha256_of(second)) == (lesson, transcript)
    assert transcript.count("-") == 4
    assert lesson_identity("f" * 64)[1] != transcript


def test_quality_of_a_clean_transcript() -> None:
    report = assess_quality(minimal_transcript())

    assert (report.segments, report.words, report.zero_duration_words) == (3, 4, 0)
    assert report.long_gaps == ()
    assert report.sparse_segments == ()
    assert report.warnings == []


def test_quality_flags_gaps_sparse_segments_and_zero_duration_words() -> None:
    document = minimal_document()
    first, music, last = document["segments"]
    first["words"][1]["end_ms"] = first["words"][1]["start_ms"]  # zero duration
    music.update(start_ms=1900, end_ms=2600)
    last.update(start_ms=15_000, end_ms=30_000)  # 15 s segment with one word
    last["words"][0].update(start_ms=15_000, end_ms=30_000)
    transcript = minimal_transcript(duration_ms=45_000, segments=[first, music, last])

    report = assess_quality(transcript)

    assert [(gap.after_segment, gap.gap_ms) for gap in report.long_gaps] == [
        (1, 12_400),
        (2, 15_000),
    ]
    assert [(s.segment, s.words) for s in report.sparse_segments] == [(2, 1)]
    assert report.zero_duration_words == 1
    assert len(report.warnings) == 3


def test_quality_flags_a_leading_gap() -> None:
    document = minimal_document()
    segments = document["segments"]
    shift = 12_000
    for segment in segments:
        segment["start_ms"] += shift
        segment["end_ms"] += shift
        for word in segment["words"]:
            word["start_ms"] += shift
            word["end_ms"] += shift

    report = assess_quality(minimal_transcript(duration_ms=16_200, segments=segments))

    assert [(gap.after_segment, gap.start_ms) for gap in report.long_gaps] == [(None, 0)]


def test_timeouts_scale_with_duration() -> None:
    assert timeout_for("transcribe", 3600) == 600 + 3600
    assert timeout_for("translate", 3600) == 600 + 1800
    assert worker_command(Path("job.json"))[1:] == [
        "-m",
        "audio_processor.batch_worker",
        "job.json",
    ]


# --- Output location and lock -----------------------------------------------------------------


def _git_runner(top: str | None, ignored: bool) -> Callable[[Sequence[str]], str | None]:
    def run(arguments: Sequence[str]) -> str | None:
        if "rev-parse" in arguments:
            return top
        return "" if ignored else None

    return run


def test_output_outside_any_repository_is_accepted(tmp_path: Path) -> None:
    check_output_location(tmp_path, _git_runner(None, ignored=False))


def test_ignored_output_inside_a_repository_is_accepted(tmp_path: Path) -> None:
    check_output_location(tmp_path, _git_runner(str(tmp_path), ignored=True))


@pytest.mark.security
def test_tracked_output_inside_a_repository_is_refused(tmp_path: Path) -> None:
    with pytest.raises(OutputFileError, match="not ignored by Git"):
        check_output_location(tmp_path, _git_runner(str(tmp_path), ignored=False))


def test_missing_git_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("audio_processor.batch.shutil.which", lambda name: None)

    with pytest.raises(OutputFileError, match="Git is not available"):
        check_output_location(tmp_path, _git_runner(None, ignored=False))


def test_a_second_batch_on_the_same_output_is_refused(tmp_path: Path) -> None:
    with exclusive_lock(tmp_path):
        second = exclusive_lock(tmp_path)
        with pytest.raises(OutputFileError, match="already running"):
            second.__enter__()


# --- Runner with a scripted worker process -----------------------------------------------------


class Harness:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root = tmp_path
        self.output = tmp_path / "out"
        self.output.mkdir()
        self.audio = tmp_path / "audio"
        self.audio.mkdir()
        self.script = tmp_path / "script.json"
        self.script.write_text("{}")
        monkeypatch.setenv("FAKE_WORKER_SCRIPT", str(self.script))
        self.messages: list[str] = []
        self.probe = ScriptedProbe([sample()])

    def file(self, name: str, content: bytes | None = None) -> Path:
        path = self.audio / name
        path.write_bytes(content if content is not None else name.encode())
        return path

    def behave(self, **actions: str) -> None:
        self.script.write_text(json.dumps({k.replace("__", ":"): v for k, v in actions.items()}))

    def runner(
        self, *, translate: bool = True, model: str | None = None, **policy: Any
    ) -> BatchRunner:
        guard = ResourceGuard(
            policy=ResourcePolicy(sample_interval_seconds=0.02, grace_seconds=2, **policy),
            probe=self.probe,
        )
        return BatchRunner(
            BatchOptions(output_dir=self.output, translate=translate, model=model),
            guard=guard,
            command_factory=lambda job: [sys.executable, str(FAKE_WORKER), str(job)],
            duration_probe=lambda path: 60.0,
            progress=self.messages.append,
            command_runner=_git_runner(None, ignored=False),
        )

    def run(self, inputs: Sequence[Path], **kwargs: Any) -> BatchReport:
        report, path = self.runner(**kwargs).run(inputs)
        stored = json.loads(path.read_text())
        assert stored["status"] == report.status
        assert stored["counts"] == report.counts()
        assert path.parent == self.output / "reports"
        return report

    def lesson(self, audio: Path, *, translate: bool = True) -> Path:
        """The lesson's output directory for the profile of a run with ``translate``."""
        profile = processing_profile(BatchOptions(output_dir=self.output, translate=translate))
        return self.output / "lessons" / lesson_identity(sha256_of(audio))[0] / profile.fingerprint


@pytest.fixture
def batch_harness(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Harness:
    return Harness(tmp_path, monkeypatch)


def test_files_become_bilingual_lessons(batch_harness: Harness) -> None:
    audio = batch_harness.file("episode.wav")

    report = batch_harness.run([audio])

    assert report.status == "completed"
    [result] = report.files
    assert result.status == "completed"
    assert [(s.stage, s.status, s.attempts) for s in result.stages] == [
        ("transcribe", "completed", 1),
        ("translate", "completed", 1),
    ]
    lesson = batch_harness.lesson(audio)
    assert sorted(p.name for p in lesson.iterdir()) == [
        "manifest.json",
        "transcript.da.json",
        "transcript.json",
    ]
    final = loads((lesson / "transcript.json").read_bytes())
    danish = loads((lesson / "transcript.da.json").read_bytes())
    assert final.segments[0].translations["en"].text == "EN(Hej og velkommen.)"
    assert [s.model_copy(update={"translations": {}}) for s in final.segments] == list(
        danish.segments
    )
    manifest = LessonManifest.model_validate_json((lesson / "manifest.json").read_bytes())
    assert manifest.transcript_id == final.transcript_id == lesson_identity(sha256_of(audio))[1]
    assert manifest.audio.sha256 == sha256_of(audio)
    assert manifest.transcript_sha256 == sha256_of(lesson / "transcript.json")
    assert manifest.translation is not None
    assert manifest.translation.backend == "fake-translate"
    assert manifest.target_languages == ("en",)
    assert not any((batch_harness.output / ".staging").iterdir())  # staging removed


def test_danish_only_lessons(batch_harness: Harness) -> None:
    audio = batch_harness.file("episode.wav")

    report = batch_harness.run([audio], translate=False)

    assert report.files[0].status == "completed"
    lesson = batch_harness.lesson(audio, translate=False)
    assert (lesson / "transcript.json").read_bytes() == (lesson / "transcript.da.json").read_bytes()
    manifest = LessonManifest.model_validate_json((lesson / "manifest.json").read_bytes())
    assert (manifest.translation, manifest.target_languages) == (None, ())


def test_completed_lessons_are_skipped_on_the_next_run(batch_harness: Harness) -> None:
    audio = batch_harness.file("episode.wav")
    batch_harness.run([audio])
    before = {p.name: p.stat().st_mtime_ns for p in batch_harness.lesson(audio).iterdir()}

    report = batch_harness.run([audio])

    assert (report.files[0].status, report.files[0].reason) == ("skipped", "already completed")
    assert {p.name: p.stat().st_mtime_ns for p in batch_harness.lesson(audio).iterdir()} == before


def test_translation_after_a_danish_only_run_uses_its_own_profile(
    batch_harness: Harness,
) -> None:
    audio = batch_harness.file("episode.wav")
    batch_harness.run([audio], translate=False)
    danish_only = batch_harness.lesson(audio, translate=False)

    report = batch_harness.run([audio])

    assert report.files[0].status == "completed"
    assert [s.status for s in report.files[0].stages] == ["completed", "completed"]
    assert batch_harness.lesson(audio) != danish_only
    assert (danish_only / "manifest.json").exists()
    final = loads((batch_harness.lesson(audio) / "transcript.json").read_bytes())
    assert final.segments[0].translations["en"].text.startswith("EN(")


def test_same_recording_under_two_names_is_processed_once(batch_harness: Harness) -> None:
    first = batch_harness.file("a.wav", b"same audio")
    second = batch_harness.file("b.mp3", b"same audio")

    report = batch_harness.run([first, second])

    assert [f.status for f in report.files] == ["completed", "skipped"]
    assert report.files[1].reason == "same audio as a.wav in this batch"


def test_failed_translation_resumes_from_the_danish_transcript(batch_harness: Harness) -> None:
    audio = batch_harness.file("episode.wav")
    batch_harness.behave(translate="fail")

    failed = batch_harness.run([audio])

    assert failed.status == "completed_with_failures"
    assert failed.files[0].status == "failed"
    assert "translate failed: InferenceError: scripted failure" in (failed.files[0].reason or "")
    lesson = batch_harness.lesson(audio)
    assert sorted(p.name for p in lesson.iterdir()) == ["transcript.da.json"]

    batch_harness.behave(translate="ok")
    resumed = batch_harness.run([audio])

    assert resumed.status == "completed"
    assert [(s.stage, s.status) for s in resumed.files[0].stages] == [
        ("transcribe", "reused"),
        ("translate", "completed"),
    ]


def test_one_failure_does_not_stop_the_batch(batch_harness: Harness) -> None:
    bad, good = batch_harness.file("bad.wav"), batch_harness.file("good.wav")
    batch_harness.behave(transcribe__bad="fail")

    report = batch_harness.run([bad, good])

    assert [f.status for f in report.files] == ["failed", "completed"]
    assert report.counts()["failed"] == 1


def test_a_crashed_stage_is_retried_once(batch_harness: Harness) -> None:
    audio = batch_harness.file("episode.wav")
    batch_harness.behave(transcribe="crash_once")

    report = batch_harness.run([audio])

    assert report.files[0].stages[0].attempts == 2
    assert report.files[0].status == "completed"


def test_a_stage_that_keeps_crashing_fails_the_file(batch_harness: Harness) -> None:
    audio = batch_harness.file("episode.wav")
    batch_harness.behave(transcribe="crash")

    report = batch_harness.run([audio])

    stage = report.files[0].stages[0]
    assert (stage.status, stage.attempts, stage.error_type) == ("failed", 2, "WorkerCrashed")
    assert "exited with code 3" in (stage.message or "")


def test_success_without_output_is_treated_as_a_crash(batch_harness: Harness) -> None:
    batch_harness.behave(transcribe="no_output")

    report = batch_harness.run([batch_harness.file("episode.wav")])

    assert report.files[0].stages[0].error_type == "WorkerCrashed"


def test_memory_stress_stops_the_batch_and_later_files_wait(batch_harness: Harness) -> None:
    first, second = batch_harness.file("a.wav"), batch_harness.file("b.wav")
    batch_harness.behave(transcribe="sleep")
    batch_harness.probe = ScriptedProbe([sample(swap=0), sample(swap=0), sample(swap=3 * GIB)])

    report = batch_harness.run([first, second])

    assert report.status == "stopped"
    assert report.stop_reason == "swap_growth"
    assert [f.status for f in report.files] == ["stopped", "not_started"]
    assert report.files[0].stages[0].status == "stopped"
    assert not (batch_harness.lesson(first) / "transcript.da.json").exists()  # nothing partial


def test_resource_preflight_failure_stops_the_batch(batch_harness: Harness) -> None:
    batch_harness.probe = ScriptedProbe([sample(), sample(pressure=4)])

    report = batch_harness.run([batch_harness.file("a.wav")], preflight_wait_seconds=0)

    assert (report.status, report.stop_reason) == ("stopped", "memory_pressure")


def test_interruption_is_recorded_and_stops_the_batch(
    batch_harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    def interrupt(*args: object, **kwargs: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(batch, "supervise", interrupt)

    report = batch_harness.run([batch_harness.file("a.wav"), batch_harness.file("b.wav")])

    assert (report.status, report.stop_reason) == ("stopped", "interrupted")
    assert [f.status for f in report.files] == ["stopped", "not_started"]


def test_transcript_that_does_not_belong_to_the_audio_fails(batch_harness: Harness) -> None:
    batch_harness.behave(transcribe="wrong_id")

    report = batch_harness.run([batch_harness.file("episode.wav")])

    assert "does not belong to this audio" in (report.files[0].reason or "")


@pytest.mark.security
def test_invalid_leftover_output_is_never_overwritten(batch_harness: Harness) -> None:
    audio = batch_harness.file("episode.wav")
    lesson = batch_harness.lesson(audio)
    lesson.mkdir(parents=True)
    (lesson / "transcript.da.json").write_text("{broken")

    report = batch_harness.run([audio])

    assert report.files[0].status == "failed"
    assert "TranscriptContractError" in (report.files[0].reason or "")
    assert (lesson / "transcript.da.json").read_text() == "{broken"


def test_unreadable_manifest_fails_the_file(batch_harness: Harness) -> None:
    audio = batch_harness.file("episode.wav")
    lesson = batch_harness.lesson(audio)
    lesson.mkdir(parents=True)
    (lesson / "manifest.json").write_text("{}")

    report = batch_harness.run([audio])

    assert "unreadable manifest.json" in (report.files[0].reason or "")


def test_reused_translation_completes_an_interrupted_lesson(batch_harness: Harness) -> None:
    audio = batch_harness.file("episode.wav")
    batch_harness.run([audio])
    (batch_harness.lesson(audio) / "manifest.json").unlink()  # interrupted before the manifest

    report = batch_harness.run([audio])

    assert [s.status for s in report.files[0].stages] == ["reused", "reused"]
    manifest = LessonManifest.model_validate_json(
        (batch_harness.lesson(audio) / "manifest.json").read_bytes()
    )
    assert manifest.translation is not None
    assert (manifest.translation.integrity, manifest.transcription.backend) == (
        "unknown",
        "mlx-whisper",
    )


def test_final_transcript_that_does_not_match_the_audio_fails(batch_harness: Harness) -> None:
    audio = batch_harness.file("episode.wav")
    lesson = batch_harness.lesson(audio, translate=False)
    batch_harness.run([audio], translate=False)
    for name in ("manifest.json", "transcript.json"):
        (lesson / name).unlink()
    data = minimal_document()  # a valid transcript of something else
    (lesson / "transcript.json").write_text(json.dumps(data))

    report = batch_harness.run([audio], translate=False)

    assert "does not match its audio" in (report.files[0].reason or "")


def test_input_that_disappears_fails(batch_harness: Harness) -> None:
    audio = batch_harness.file("episode.wav")
    audio.unlink()

    report = batch_harness.run([audio])

    assert "disappeared" in (report.files[0].reason or "")


def test_missing_output_directory_is_refused(batch_harness: Harness) -> None:
    runner = batch_harness.runner()
    runner.options = BatchOptions(output_dir=batch_harness.root / "absent")

    with pytest.raises(OutputFileError, match="does not exist"):
        runner.run([batch_harness.file("a.wav")])


def test_unmonitored_system_is_refused(batch_harness: Harness) -> None:
    batch_harness.probe = ScriptedProbe([MemorySample(None, None, None)])

    with pytest.raises(ResourceLimitError, match="cannot be read"):
        batch_harness.run([batch_harness.file("a.wav")])


def test_stages_must_run_inside_a_batch(batch_harness: Harness) -> None:
    with pytest.raises(RuntimeError, match="must be used"):
        batch_harness.runner()._run_stage("transcribe", batch_harness.file("a.wav"), 1.0, None)
    with pytest.raises(RuntimeError, match="must be used"):
        batch_harness.runner()._require_profile()


def test_quality_warnings_are_reported(batch_harness: Harness) -> None:
    batch_harness.behave(transcribe="zero_word")

    report = batch_harness.run([batch_harness.file("episode.wav")])

    assert report.files[0].warnings == ["1 zero-duration word(s)"]
    assert "  warning: 1 zero-duration word(s)" in batch_harness.messages


def test_danish_only_lesson_resumes_after_an_interruption(batch_harness: Harness) -> None:
    audio = batch_harness.file("episode.wav")
    batch_harness.run([audio], translate=False)
    (batch_harness.lesson(audio, translate=False) / "manifest.json").unlink()

    report = batch_harness.run([audio], translate=False)

    assert report.files[0].status == "completed"
    assert [s.status for s in report.files[0].stages] == ["reused"]


@pytest.mark.security
def test_untranslated_final_transcript_is_never_completed(batch_harness: Harness) -> None:
    audio = batch_harness.file("episode.wav")
    batch_harness.run([audio])
    lesson = batch_harness.lesson(audio)
    (lesson / "manifest.json").unlink()
    (lesson / "transcript.json").unlink()
    (lesson / "transcript.json").write_bytes((lesson / "transcript.da.json").read_bytes())
    before = (lesson / "transcript.json").read_bytes()

    report = batch_harness.run([audio])

    assert report.files[0].status == "failed"
    assert "no English translation" in (report.files[0].reason or "")
    assert (lesson / "transcript.json").read_bytes() == before
    assert not (lesson / "manifest.json").exists()


def test_another_model_never_reuses_existing_outputs(batch_harness: Harness) -> None:
    audio = batch_harness.file("episode.wav")
    batch_harness.run([audio])

    report = batch_harness.run([audio], model="small")

    assert report.files[0].status == "completed"
    assert [s.status for s in report.files[0].stages] == ["completed", "completed"]
    lesson_root = batch_harness.lesson(audio).parent
    assert len([p for p in lesson_root.iterdir() if p.is_dir()]) == 2
    assert report.profile is not None
    assert report.profile.transcription.model.startswith("mlx-community/whisper-small-mlx@")
    assert report.files[0].profile_fingerprint == report.profile_fingerprint


@pytest.mark.security
def test_modified_completed_transcript_is_detected(batch_harness: Harness) -> None:
    audio = batch_harness.file("episode.wav")
    batch_harness.run([audio])
    final = batch_harness.lesson(audio) / "transcript.json"
    final.write_bytes(final.read_bytes().replace(b"EN(", b"XX("))

    report = batch_harness.run([audio])

    assert report.files[0].status == "failed"
    assert "modified after completion" in (report.files[0].reason or "")


@pytest.mark.parametrize("damage", ["profile", "missing"])
def test_inconsistent_completed_lesson_is_reported(batch_harness: Harness, damage: str) -> None:
    audio = batch_harness.file("episode.wav")
    batch_harness.run([audio])
    lesson = batch_harness.lesson(audio)
    if damage == "profile":
        manifest = json.loads((lesson / "manifest.json").read_text())
        manifest["profile"]["pipeline_version"] = 0
        (lesson / "manifest.json").write_text(json.dumps(manifest))
    else:
        (lesson / "transcript.json").unlink()

    report = batch_harness.run([audio])

    assert report.files[0].status == "failed"
    assert "inspect it manually" in (report.files[0].reason or "")


def test_copied_translations_are_flagged(batch_harness: Harness) -> None:
    batch_harness.behave(translate="copy")

    report = batch_harness.run([batch_harness.file("episode.wav")])

    assert report.files[0].status == "completed"
    assert "2 translation(s) identical to the Danish text (possibly untranslated)" in (
        report.files[0].warnings
    )


def test_profile_fingerprint_follows_output_affecting_options(tmp_path: Path) -> None:
    def fingerprint(**options: Any) -> str:
        return processing_profile(BatchOptions(output_dir=tmp_path, **options)).fingerprint

    default = fingerprint()
    assert default == fingerprint(mlx_cache_limit_mib=4096, translation_device="cpu")
    assert len(default) == 16
    changed = {
        fingerprint(translate=False),
        fingerprint(model="small"),
        fingerprint(model_path=tmp_path / "whisper"),
        fingerprint(translation_model_path=tmp_path / "opus"),
    }
    assert default not in changed
    assert len(changed) == 4
