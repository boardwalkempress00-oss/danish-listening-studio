"""Source provenance for benchmark reports: which code produced a result.

Two independent pieces of evidence are recorded:

- **Source fingerprint** (always available): SHA-256 over every ``*.py`` file of the
  installed ``audio_processor`` package, which includes the benchmark harness *and* the
  production transcription code it runs. Files are hashed by their package-relative POSIX
  path and contents, in sorted order, so the value is deterministic, independent of where the
  package is installed, and changes with any uncommitted edit, added or removed file.
- **Git state** (when the package is part of a Git work tree and not ignored by it): the
  commit SHA, whether the whole working tree is clean, and the package's own uncommitted
  changes (package-relative paths and a status). Outside a repository, for example an
  installed wheel, or if Git fails, Git state is reported as unavailable, never guessed.

Git runs with fixed argument lists, a timeout, no optional locks (``status`` never rewrites
the index), no terminal prompts and no inherited ``GIT_*`` variables. Only ``rev-parse``,
``check-ignore`` and ``status`` are used: no remote URLs, author names, e-mail addresses or
absolute paths are read into the report.
"""

import hashlib
import os
import re
import shutil
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

import audio_processor

GIT_TIMEOUT_SECONDS = 10
FINGERPRINT_SCOPE = "all *.py files of the audio_processor package (harness and production code)"
_COMMIT = re.compile(r"[0-9a-f]{40}")
_STATUS_NAMES = {
    "M": "modified",
    "T": "modified",
    "A": "added",
    "D": "deleted",
    "R": "renamed",
    "C": "copied",
    "U": "conflicted",
    "?": "untracked",
}


@dataclass(frozen=True, slots=True)
class GitOutput:
    returncode: int
    stdout: str


GitRunner = Callable[[Sequence[str], Path], GitOutput | None]


def git_environment(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """The caller's environment without ``GIT_*`` overrides, made non-interactive."""
    source = os.environ if environ is None else environ
    clean = {key: value for key, value in source.items() if not key.startswith("GIT_")}
    clean.update({"GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"})
    return clean


def run_git(arguments: Sequence[str], directory: Path) -> GitOutput | None:
    """Run ``git -C directory ...``; ``None`` if Git is missing, fails to start or hangs."""
    git = shutil.which("git")
    if git is None:
        return None
    try:
        completed = subprocess.run(  # noqa: S603 - fixed argument list, no shell
            [git, "-C", str(directory), *arguments],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=GIT_TIMEOUT_SECONDS,
            check=False,
            stdin=subprocess.DEVNULL,
            env=git_environment(),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return GitOutput(completed.returncode, completed.stdout)


class SourceChange(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Path relative to the ``audio_processor`` package, for example ``benchmark/runner.py``.
    path: str
    status: str


class SourceProvenance(BaseModel):
    """Which code produced a report (schema version 3)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    harness_version: str
    report_schema_version: int
    source_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    fingerprint_scope: str = FINGERPRINT_SCOPE
    fingerprint_files: int
    git: Literal["available", "unavailable"]
    git_unavailable_reason: str | None = None
    commit: str | None = Field(default=None, pattern=r"^[0-9a-f]{40}$")
    #: Whole repository, ignoring files that Git ignores (such as benchmark outputs).
    working_tree: Literal["clean", "dirty", "unavailable"]
    working_tree_changes: int | None = None
    #: The ``audio_processor`` package only: ``clean`` means it matches ``commit`` exactly.
    package_source: Literal["clean", "dirty", "unavailable"]
    package_changes: tuple[SourceChange, ...] = ()
    #: ``True`` only when the commit is known and the whole working tree is clean, so the
    #: result can be reproduced from ``commit`` alone.
    clean_commit: bool


def package_directory() -> Path:
    return Path(audio_processor.__file__).resolve().parent


def source_files(package_dir: Path) -> list[Path]:
    return sorted(
        (path for path in package_dir.rglob("*.py") if "__pycache__" not in path.parts),
        key=lambda path: path.relative_to(package_dir).as_posix(),
    )


def source_fingerprint(package_dir: Path) -> tuple[str, int]:
    """Deterministic SHA-256 of the package's Python sources and the number of files."""
    manifest = hashlib.sha256()
    files = source_files(package_dir)
    for path in files:
        content = hashlib.sha256(path.read_bytes()).hexdigest()
        manifest.update(f"{path.relative_to(package_dir).as_posix()}\0{content}\n".encode())
    return manifest.hexdigest(), len(files)


def parse_status(output: str, prefix: str) -> tuple[int, list[SourceChange]]:
    """Count ``git status --porcelain=v1 -z`` entries; return those under ``prefix``.

    Paths are relative to the repository root; package entries are returned relative to the
    package (``prefix`` is the package's path from the root, ending with ``/``).
    """
    tokens = output.split("\0")
    total = 0
    changes: list[SourceChange] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if len(token) < 4:
            continue
        code, path = token[:2], token[3:]
        if "R" in code or "C" in code:
            index += 1  # the original path of a rename or copy follows
        total += 1
        if path.startswith(prefix):
            status = _STATUS_NAMES.get(code.strip()[:1] or "?", "changed")
            changes.append(SourceChange(path=path[len(prefix) :], status=status))
    return total, sorted(changes, key=lambda change: change.path)


def collect_provenance(
    harness_version: str,
    report_schema_version: int,
    package_dir: Path | None = None,
    git: GitRunner = run_git,
) -> SourceProvenance:
    """Fingerprint the package and read its Git state, failing soft to ``unavailable``."""
    directory = package_dir or package_directory()
    fingerprint, count = source_fingerprint(directory)

    def result(
        reason: str | None = None,
        commit: str | None = None,
        total: int | None = None,
        changes: Sequence[SourceChange] = (),
    ) -> SourceProvenance:
        available = reason is None
        return SourceProvenance(
            harness_version=harness_version,
            report_schema_version=report_schema_version,
            source_fingerprint=fingerprint,
            fingerprint_files=count,
            git="available" if available else "unavailable",
            git_unavailable_reason=reason,
            commit=commit,
            working_tree=("dirty" if total else "clean") if available else "unavailable",
            working_tree_changes=total,
            package_source=("dirty" if changes else "clean") if available else "unavailable",
            package_changes=tuple(changes),
            clean_commit=available and total == 0,
        )

    prefix = git(["rev-parse", "--show-prefix"], directory)
    if prefix is None:
        return result("Git is not installed or could not run")
    if prefix.returncode != 0:
        return result("the package is not inside a Git work tree")
    ignored = git(["check-ignore", "--quiet", "."], directory)
    if ignored is None or ignored.returncode != 1:  # 0: ignored; other codes: Git error
        return result("the package directory is ignored by Git (installed copy) or unreadable")
    commit = git(["rev-parse", "--verify", "--quiet", "HEAD"], directory)
    if commit is None or commit.returncode != 0 or not _COMMIT.fullmatch(commit.stdout.strip()):
        return result("no commit is checked out")
    status = git(
        ["status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignore-submodules"],
        directory,
    )
    if status is None or status.returncode != 0:
        return result("git status failed")
    total, changes = parse_status(status.stdout, prefix.stdout.strip())
    return result(commit=commit.stdout.strip(), total=total, changes=changes)
