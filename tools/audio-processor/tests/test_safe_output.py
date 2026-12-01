"""Tests for the shared safe output publication module (no FFmpeg or models needed)."""

import errno
import os
from pathlib import Path

import pytest

from audio_processor.errors import OutputExistsError, OutputFileError, OutputPublicationError
from audio_processor.safe_output import (
    temporary_path_for,
    validate_new_output_path,
    write_new_file,
)


def leftovers(directory: Path) -> list[Path]:
    return sorted(directory.glob(".*.partial*"))


def test_write_new_file_publishes_validated_content(tmp_path: Path) -> None:
    seen: list[bytes] = []
    destination = tmp_path / "out.json"

    write_new_file(destination, b'{"ok": true}\n', validate=seen.append)

    assert destination.read_bytes() == b'{"ok": true}\n'
    assert seen == [b'{"ok": true}\n']  # validated from the bytes on disk
    assert destination.stat().st_nlink == 1
    assert leftovers(tmp_path) == []


def test_rejected_content_is_never_published(tmp_path: Path) -> None:
    destination = tmp_path / "out.json"

    def reject(_: bytes) -> None:
        raise ValueError("invalid content")

    with pytest.raises(ValueError, match="invalid content"):
        write_new_file(destination, b"bad", validate=reject)

    assert not destination.exists()
    assert leftovers(tmp_path) == []


def test_interruption_during_write_cleans_up(tmp_path: Path) -> None:
    def interrupt(_: bytes) -> None:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        write_new_file(tmp_path / "out.json", b"x", validate=interrupt)

    assert list(tmp_path.iterdir()) == []


def test_destination_created_concurrently_is_kept(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    destination = tmp_path / "out.json"
    real_link = os.link

    def race(source: Path, target: Path) -> None:
        destination.write_bytes(b"someone else")
        real_link(source, target)

    monkeypatch.setattr("audio_processor.safe_output.os.link", race)

    with pytest.raises(OutputExistsError):
        write_new_file(destination, b"mine")

    assert destination.read_bytes() == b"someone else"
    assert leftovers(tmp_path) == []


def test_unsupported_file_system_fails_closed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def unsupported(source: Path, target: Path) -> None:
        raise OSError(errno.ENOTSUP, os.strerror(errno.ENOTSUP))

    monkeypatch.setattr("audio_processor.safe_output.os.link", unsupported)

    with pytest.raises(OutputPublicationError, match="does not support hard links"):
        write_new_file(tmp_path / "out.json", b"x")

    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("name", "error", "match"),
    [
        ("out.txt", OutputFileError, r"\.json extension"),
        ("missing/out.json", OutputFileError, "directory does not exist"),
    ],
)
def test_invalid_destinations(
    tmp_path: Path, name: str, error: type[Exception], match: str
) -> None:
    with pytest.raises(error, match=match):
        validate_new_output_path(tmp_path / name, suffix=".json")


def test_destination_equal_to_input_is_rejected(tmp_path: Path) -> None:
    source = tmp_path / "audio.json"
    source.write_text("{}")

    with pytest.raises(OutputFileError, match="same file as the input"):
        validate_new_output_path(tmp_path / "." / "audio.json", suffix=".json", inputs=(source,))


def test_symlink_to_input_is_rejected_as_same_file(tmp_path: Path) -> None:
    source = tmp_path / "audio.wav"
    source.write_bytes(b"RIFF")
    link = tmp_path / "out.json"
    link.symlink_to(source)

    with pytest.raises(OutputFileError, match="same file as the input"):
        validate_new_output_path(link, suffix=".json", inputs=(source,))

    assert source.read_bytes() == b"RIFF"


def test_same_location_check_tolerates_unreadable_paths(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    source = tmp_path / "a.wav"
    source.write_bytes(b"x")
    existing = tmp_path / "b.json"
    existing.write_text("{}")

    def broken_samefile(self: Path, other: Path) -> bool:
        raise PermissionError(errno.EACCES, "denied")

    monkeypatch.setattr(Path, "samefile", broken_samefile)

    with pytest.raises(OutputExistsError):  # falls through to the existence check
        validate_new_output_path(existing, suffix=".json", inputs=(source,))


def test_temporary_path_is_hidden_unique_and_alongside(tmp_path: Path) -> None:
    first = temporary_path_for(tmp_path / "lesson.json")
    second = temporary_path_for(tmp_path / "lesson.json")

    assert first != second
    assert first.parent == tmp_path
    assert first.name.startswith(".lesson.")
    assert first.name.endswith(".partial.json")
