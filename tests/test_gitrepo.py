"""Unit tests for commit-pinned Git helpers."""

from __future__ import annotations

import subprocess
from pathlib import Path

from harness.gitrepo import GitRepository
from harness.version import harness_version


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _repository(tmp_path: Path) -> tuple[GitRepository, str]:
    _git(tmp_path, "init", "-q")
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "value.txt").write_text("committed\n")
    _git(tmp_path, "add", "config/value.txt")
    _git(
        tmp_path,
        "-c",
        "user.name=Harness Tests",
        "-c",
        "user.email=tests@example.invalid",
        "commit",
        "-q",
        "-m",
        "initial",
    )
    commit = _git(tmp_path, "rev-parse", "HEAD")
    return GitRepository(tmp_path), commit


def test_read_helpers_use_commit_not_working_tree(tmp_path: Path) -> None:
    repo, commit = _repository(tmp_path)
    (tmp_path / "config" / "value.txt").write_text("working tree\n")
    (tmp_path / "config" / "new.txt").write_text("untracked\n")

    assert repo.read_file(commit, "config/value.txt") == b"committed\n"
    assert repo.read_tree(commit, "config") == {"config/value.txt": b"committed\n"}
    assert len(repo.tree_hash(commit, "config")) == 40
    assert len(repo.uncommitted_changes("config")) == 2


def test_harness_version_returns_repository_head(tmp_path: Path) -> None:
    _, commit = _repository(tmp_path)

    assert harness_version(tmp_path) == commit
