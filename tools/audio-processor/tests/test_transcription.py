"""Tests for the backend-independent transcription engine (mocked backend).

All transcription output in these tests is produced by a fake backend. No speech
recognition model is loaded and no AI inference is performed.
"""

import wave
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from pydantic import ValidationError

from audio_processor.errors import (
    BackendUnavailableError,
    InferenceError,
    InputFileError,
    InvalidAudioError,
    ModelNotAvailableError,
    TranscriptionOutputError,
)
from audio_processor.mlx_backend import MlxWhisperBackend
from audio_processor.transcription import (
    BackendTranscription,
    TranscribedWord,
    TranscriptionBackend,
    TranscriptionOptions,
    TranscriptSegment,
    transcribe_audio,
)
from tests.conftest import AudioFactory, requires_ffmpeg, sha256

MOCK_TRANSCRIPTION = BackendTranscription(
    language="da",
    text="Hej verden. Godmorgen.",
    segments=(
        TranscriptSegment(
            index=0,
            start=0.0,
            end=1.0,
            text="Hej verden.",
            words=(
                TranscribedWord(text="Hej", start=0.0, end=0.4, probability=0.98),
                TranscribedWord(text="verden.", start=0.4, end=1.0, probability=0.91),
            ),
            avg_logprob=-0.2,
            no_speech_probability=0.01,
            compression_ratio=1.1,
            temperature=0.0,
        ),
        TranscriptSegment(
            index=1,
            start=1.0,
            end=2.0,
            text="Godmorgen.",
            words=(TranscribedWord(text="Godmorgen.", start=1.1, end=1.9, probability=0.87),),
        ),
    ),
)


@dataclass
class FakeBackend:
    """Deterministic backend that records how it was called."""

    result: BackendTranscription = MOCK_TRANSCRIPTION
    error: BaseException | None = None
    prepare_error: BaseException | None = None
    prepared: bool = False
    calls: list[tuple[Path, TranscriptionOptions]] = field(default_factory=list)
    audio_layout: tuple[int, int, int] | None = None

    @property
    def name(self) -> str:
        return "fake"

    @property
    def model_id(self) -> str:
        return "fake/model@test"

    def prepare(self) -> None:
        if self.prepare_error is not None:
            raise self.prepare_error
        self.prepared = True

    def transcribe(self, audio_path: Path, options: TranscriptionOptions) -> BackendTranscription:
        self.calls.append((audio_path, options))
        with wave.open(str(audio_path), "rb") as wav:
            self.audio_layout = (wav.getnchannels(), wav.getframerate(), wav.getsampwidth())
        if self.error is not None:
            raise self.error
        return self.result


def test_backends_satisfy_the_protocol() -> None:
    assert isinstance(FakeBackend(), TranscriptionBackend)
    assert isinstance(MlxWhisperBackend(), TranscriptionBackend)


def test_default_options_are_danish_transcription_with_word_timestamps() -> None:
    options = TranscriptionOptions()

    assert options.language == "da"
    assert options.task == "transcribe"
    assert options.word_timestamps is True


@pytest.mark.parametrize(
    "changes",
    [{"language": "en"}, {"task": "translate"}, {"word_timestamps": False}, {"beam": 5}],
    ids=["other-language", "translate-task", "no-word-timestamps", "unknown-option"],
)
def test_options_reject_anything_but_danish_transcription(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        TranscriptionOptions.model_validate(changes)


@pytest.mark.parametrize(
    "word",
    [
        {"text": "x", "start": 1.0, "end": 0.5, "probability": 0.5},
        {"text": "x", "start": -0.1, "end": 0.5, "probability": 0.5},
        {"text": "x", "start": 0.0, "end": 0.5, "probability": 1.5},
    ],
    ids=["end-before-start", "negative-start", "probability-above-one"],
)
def test_invalid_word_timing_is_rejected(word: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        TranscribedWord.model_validate(word)


@requires_ffmpeg
def test_successful_transcription_with_mocked_backend(
    make_audio: AudioFactory, tmp_path: Path
) -> None:
    source = make_audio("Dansk lyd æøå.mp3", "mp3")
    original_hash = sha256(source)
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    backend = FakeBackend()

    result = transcribe_audio(source, backend, work_dir=work_dir)

    # Mocked output is passed through, with segment and word timing preserved.
    assert result.backend == "fake"
    assert result.model == "fake/model@test"
    assert result.language == "da"
    assert result.text == "Hej verden. Godmorgen."
    assert [segment.text for segment in result.segments] == ["Hej verden.", "Godmorgen."]
    assert [(w.text, w.start, w.end) for w in result.words] == [
        ("Hej", 0.0, 0.4),
        ("verden.", 0.4, 1.0),
        ("Godmorgen.", 1.1, 1.9),
    ]
    assert result.segments[0].no_speech_probability == 0.01
    assert result.source_audio.format_name == "mp3"
    assert result.source_audio.sample_rate == 44100
    # The backend was prepared and given Danish transcription options and a 16 kHz mono WAV.
    assert backend.prepared
    [(audio_path, options)] = backend.calls
    assert options == TranscriptionOptions(language="da", task="transcribe", word_timestamps=True)
    assert backend.audio_layout == (1, 16000, 2)
    # Temporary audio is removed and the original is unchanged.
    assert not audio_path.exists()
    assert list(work_dir.iterdir()) == []
    assert sha256(source) == original_hash


@requires_ffmpeg
def test_inference_failure_is_wrapped_redacted_and_cleaned_up(
    make_audio: AudioFactory, tmp_path: Path
) -> None:
    source = make_audio("input.flac", "flac")
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    backend = FakeBackend(error=RuntimeError(f"Metal failure while reading {tmp_path}/secret"))

    with pytest.raises(InferenceError, match=r"fake failed to transcribe input\.flac") as exc_info:
        transcribe_audio(source, backend, work_dir=work_dir)

    assert "RuntimeError" in str(exc_info.value)
    assert str(work_dir) not in str(exc_info.value)
    assert list(work_dir.iterdir()) == []


@requires_ffmpeg
def test_backend_processing_errors_propagate_unchanged_and_clean_up(
    make_audio: AudioFactory, tmp_path: Path
) -> None:
    source = make_audio("input.wav", "wav")
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    error = TranscriptionOutputError("bad structure")

    with pytest.raises(TranscriptionOutputError, match="bad structure"):
        transcribe_audio(source, FakeBackend(error=error), work_dir=work_dir)

    assert list(work_dir.iterdir()) == []


@requires_ffmpeg
def test_wrong_language_from_backend_is_rejected(make_audio: AudioFactory, tmp_path: Path) -> None:
    english = MOCK_TRANSCRIPTION.model_copy(update={"language": "en"})

    with pytest.raises(TranscriptionOutputError, match="returned language 'en', expected 'da'"):
        transcribe_audio(make_audio("input.m4a", "m4a"), FakeBackend(result=english))


@pytest.mark.parametrize(
    "error",
    [BackendUnavailableError("no mlx"), ModelNotAvailableError("no model")],
    ids=["backend-unavailable", "model-unavailable"],
)
def test_backend_is_prepared_before_any_audio_is_processed(
    tmp_path: Path, error: Exception
) -> None:
    source = tmp_path / "input.mp3"
    source.write_bytes(b"not inspected because prepare fails first")
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    backend = FakeBackend(prepare_error=error)

    with pytest.raises(type(error)):
        transcribe_audio(source, backend, work_dir=work_dir)

    assert backend.calls == []
    assert list(work_dir.iterdir()) == []


def test_missing_input_is_reported_and_cleaned_up(tmp_path: Path) -> None:
    work_dir = tmp_path / "work"
    work_dir.mkdir()

    with pytest.raises(InputFileError, match=r"missing\.mp3"):
        transcribe_audio(tmp_path / "missing.mp3", FakeBackend(), work_dir=work_dir)

    assert list(work_dir.iterdir()) == []


@requires_ffmpeg
def test_invalid_audio_is_reported_and_cleaned_up(tmp_path: Path) -> None:
    corrupted = tmp_path / "corrupted.mp3"
    corrupted.write_bytes(b"\x00\x01not audio" * 100)
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    backend = FakeBackend()

    with pytest.raises(InvalidAudioError, match=r"corrupted\.mp3"):
        transcribe_audio(corrupted, backend, work_dir=work_dir)

    assert backend.calls == []
    assert list(work_dir.iterdir()) == []
