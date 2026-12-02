"""Source provenance: Git state and source fingerprints, in isolated temporary repositories."""

import json
import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest

from audio_processor.benchmark import provenance
from audio_processor.benchmark.provenance import (
    GitOutput,
    SourceChange,
    collect_provenance,
    git_environment,
    package_directory,
    parse_status,
    run_git,
    source_fingerprint,
)

pytestmark = pytest.mark.subprocess  # runs the real git executable

IDENTITY = ("Benchmark Tester", "benchmark-tester@example.invalid")
GIT = shutil.which("git") or "git"


def git(repo: Path, *arguments: str) -> str:
    """Run git in a test repository with a local identity, no hooks and no signing."""
    completed = subprocess.run(
        [
            GIT,
            "-C",
            str(repo),
            "-c",
            f"user.name={IDENTITY[0]}",
            "-c",
            f"user.email={IDENTITY[1]}",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "core.hooksPath=/dev/null",
            *arguments,
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
        env=git_environment(),
    )
    return completed.stdout


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A committed repository with a package at ``src/pkg`` and ignored ``out/``."""
    root = tmp_path / "repo"
    write(root / "README.md", "readme\n")
    write(root / ".gitignore", "out/\n")
    write(root / "src" / "pkg" / "__init__.py", "")
    write(root / "src" / "pkg" / "benchmark" / "__init__.py", "")
    write(root / "src" / "pkg" / "benchmark" / "runner.py", "VALUE = 1\n")
    git(root, "init", "--quiet")
    git(root, "add", ".")
    git(root, "commit", "--quiet", "--no-verify", "-m", "initial")
    return root


def collect(package: Path) -> provenance.SourceProvenance:
    return collect_provenance("0.1.0", 3, package_dir=package)


# --- Git state ----------------------------------------------------------------------------------


def test_clean_repository_is_reproducible_from_its_commit(repo: Path) -> None:
    write(repo / "out" / "benchmark-report.json", "{}")  # ignored output does not count

    result = collect(repo / "src" / "pkg")

    assert result.git == "available"
    assert result.commit == git(repo, "rev-parse", "HEAD").strip()
    assert (result.working_tree, result.working_tree_changes) == ("clean", 0)
    assert (result.package_source, result.package_changes) == ("clean", ())
    assert result.clean_commit is True
    assert result.git_unavailable_reason is None


def test_changes_outside_the_package_make_only_the_working_tree_dirty(repo: Path) -> None:
    write(repo / "README.md", "edited\n")

    result = collect(repo / "src" / "pkg")

    assert (result.working_tree, result.working_tree_changes) == ("dirty", 1)
    assert result.package_source == "clean"
    assert result.clean_commit is False


def test_modified_package_source_is_listed_relative_to_the_package(repo: Path) -> None:
    clean = collect(repo / "src" / "pkg")
    write(repo / "src" / "pkg" / "benchmark" / "runner.py", "VALUE = 2\n")

    dirty = collect(repo / "src" / "pkg")

    assert dirty.package_source == "dirty"
    assert dirty.package_changes == (SourceChange(path="benchmark/runner.py", status="modified"),)
    assert dirty.clean_commit is False
    assert dirty.commit == clean.commit
    assert dirty.source_fingerprint != clean.source_fingerprint


def test_untracked_benchmark_source_is_reported_and_fingerprinted(repo: Path) -> None:
    clean = collect(repo / "src" / "pkg")
    write(repo / "src" / "pkg" / "benchmark" / "new_metric.py", "X = 0\n")

    result = collect(repo / "src" / "pkg")

    assert result.package_changes == (
        SourceChange(path="benchmark/new_metric.py", status="untracked"),
    )
    assert result.fingerprint_files == clean.fingerprint_files + 1
    assert result.source_fingerprint != clean.source_fingerprint


def test_staged_rename_and_deletion_are_reported(repo: Path) -> None:
    git(repo, "mv", "src/pkg/benchmark/runner.py", "src/pkg/benchmark/engine.py")
    (repo / "src" / "pkg" / "__init__.py").unlink()

    result = collect(repo / "src" / "pkg")

    assert result.package_changes == (
        SourceChange(path="__init__.py", status="deleted"),
        SourceChange(path="benchmark/engine.py", status="renamed"),
    )
    assert result.working_tree_changes == 2


# --- Git unavailable ----------------------------------------------------------------------------


def test_package_outside_any_repository_reports_git_unavailable(tmp_path: Path) -> None:
    package = tmp_path / "site-packages" / "pkg"
    write(package / "__init__.py", "")

    result = collect(package)

    assert result.git == "unavailable"
    assert result.git_unavailable_reason == "the package is not inside a Git work tree"
    assert (result.commit, result.working_tree, result.package_source) == (
        None,
        "unavailable",
        "unavailable",
    )
    assert result.working_tree_changes is None
    assert result.clean_commit is False
    assert result.fingerprint_files == 1  # the fingerprint never depends on Git


def test_installed_copy_inside_an_ignored_directory_is_not_attributed_to_the_commit(
    repo: Path,
) -> None:
    installed = repo / "out" / "site-packages" / "pkg"
    write(installed / "__init__.py", "")

    result = collect(installed)

    assert result.git == "unavailable"
    assert result.git_unavailable_reason is not None
    assert "ignored by Git" in result.git_unavailable_reason
    assert result.commit is None


def test_repository_without_commits_reports_git_unavailable(tmp_path: Path) -> None:
    root = tmp_path / "empty"
    write(root / "pkg" / "__init__.py", "")
    git(root, "init", "--quiet")

    result = collect(root / "pkg")

    assert result.git_unavailable_reason == "no commit is checked out"


def test_missing_git_reports_unavailable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write(tmp_path / "pkg" / "__init__.py", "")
    monkeypatch.setattr(shutil, "which", lambda name: None)

    assert run_git(["status"], tmp_path) is None
    result = collect(tmp_path / "pkg")
    assert result.git_unavailable_reason == "Git is not installed or could not run"


def test_git_that_hangs_or_fails_is_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def hang(*arguments: object, **options: object) -> None:
        raise subprocess.TimeoutExpired(cmd="git", timeout=10)

    monkeypatch.setattr(subprocess, "run", hang)

    assert run_git(["status"], tmp_path) is None


@pytest.mark.parametrize(
    ("responses", "reason"),
    [
        ({"check-ignore": None}, "ignored by Git"),
        ({"check-ignore": GitOutput(128, "")}, "ignored by Git"),
        ({"rev-parse --verify": GitOutput(0, "not-a-commit\n")}, "no commit"),
        ({"status": None}, "git status failed"),
        ({"status": GitOutput(128, "")}, "git status failed"),
    ],
)
def test_partial_git_failures_fail_soft(
    tmp_path: Path, responses: dict[str, GitOutput | None], reason: str
) -> None:
    write(tmp_path / "pkg" / "__init__.py", "")
    defaults: dict[str, GitOutput | None] = {
        "rev-parse --show-prefix": GitOutput(0, "pkg/\n"),
        "check-ignore": GitOutput(1, ""),
        "rev-parse --verify": GitOutput(0, "a" * 40 + "\n"),
        "status": GitOutput(0, ""),
    }
    defaults.update(responses)

    def fake(arguments: Sequence[str], directory: Path) -> GitOutput | None:
        key = next(k for k in defaults if " ".join(arguments).startswith(k))
        return defaults[key]

    result = collect_provenance("0.1.0", 3, package_dir=tmp_path / "pkg", git=fake)

    assert result.git == "unavailable"
    assert result.git_unavailable_reason is not None
    assert reason in result.git_unavailable_reason
    assert result.commit is None


def test_git_runs_without_inherited_git_variables() -> None:
    environment = git_environment(
        {"GIT_DIR": "/elsewhere", "GIT_WORK_TREE": "/x", "PATH": "/usr/bin", "HOME": "/h"}
    )

    assert "GIT_DIR" not in environment
    assert "GIT_WORK_TREE" not in environment
    assert environment["GIT_OPTIONAL_LOCKS"] == "0"
    assert environment["GIT_TERMINAL_PROMPT"] == "0"
    assert environment["PATH"] == "/usr/bin"


def test_status_parsing_counts_all_entries_and_keeps_package_paths() -> None:
    output = "\0".join(
        [
            " M README.md",
            "R  src/pkg/new.py",
            "src/pkg/old.py",
            "?? src/pkg/benchmark/extra.py",
            "AM src/pkg/added.py",
            "",
        ]
    )

    total, changes = parse_status(output, "src/pkg/")

    assert total == 4
    assert changes == [
        SourceChange(path="added.py", status="added"),
        SourceChange(path="benchmark/extra.py", status="untracked"),
        SourceChange(path="new.py", status="renamed"),
    ]


# --- Fingerprint --------------------------------------------------------------------------------


def make_package(root: Path) -> Path:
    write(root / "__init__.py", "")
    write(root / "benchmark" / "runner.py", "VALUE = 1\n")
    write(root / "benchmark" / "data.json", "{}")  # not Python: not fingerprinted
    write(root / "__pycache__" / "x.cpython-312.pyc", "compiled")
    return root


def test_fingerprint_is_deterministic_and_location_independent(tmp_path: Path) -> None:
    first = make_package(tmp_path / "a" / "pkg")
    second = make_package(tmp_path / "somewhere" / "else" / "pkg")

    assert source_fingerprint(first) == source_fingerprint(first)
    assert source_fingerprint(first) == source_fingerprint(second)
    assert source_fingerprint(first)[1] == 2


def test_fingerprint_changes_with_content_names_and_new_files(tmp_path: Path) -> None:
    package = make_package(tmp_path / "pkg")
    original, _ = source_fingerprint(package)

    write(package / "benchmark" / "runner.py", "VALUE = 2\n")
    edited, _ = source_fingerprint(package)
    (package / "benchmark" / "runner.py").rename(package / "benchmark" / "engine.py")
    renamed, _ = source_fingerprint(package)
    write(package / "benchmark" / "extra.py", "")
    added, count = source_fingerprint(package)
    write(package / "__pycache__" / "y.pyc", "ignored")
    (package / "benchmark" / "data.json").write_text("[]")

    assert len({original, edited, renamed, added}) == 4
    assert source_fingerprint(package) == (added, count)


def test_the_installed_package_is_fingerprinted() -> None:
    result = collect_provenance("0.1.0", 3)

    assert result.fingerprint_files >= 20
    assert (package_directory() / "benchmark" / "provenance.py").is_file()
    if result.git == "available":  # this repository; unavailable from an installed wheel
        assert result.commit is not None


# --- Privacy ------------------------------------------------------------------------------------


@pytest.mark.security
def test_provenance_contains_no_paths_identities_or_remotes(repo: Path, tmp_path: Path) -> None:
    git(repo, "remote", "add", "origin", "https://user:secret-token@example.invalid/repo.git")
    write(repo / "src" / "pkg" / "benchmark" / "runner.py", "VALUE = 3\n")

    dumped = collect(repo / "src" / "pkg").model_dump_json()

    for private in (
        str(tmp_path),
        str(Path.home()),
        "secret-token",
        "example.invalid",
        IDENTITY[0],
        "origin",
    ):
        assert private not in dumped
    paths = [change["path"] for change in json.loads(dumped)["package_changes"]]
    assert paths == ["benchmark/runner.py"]
    assert all(not path.startswith("/") for path in paths)
