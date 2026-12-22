"""Commit-pinned Git repository access.

All content-reading operations use Git object identifiers. They never inspect the
working-tree copy of a file.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path, PurePosixPath


class GitError(RuntimeError):
    """Raised when a Git operation fails."""


def _safe_relative(path: str) -> str:
    value = PurePosixPath(path)
    if value.is_absolute() or ".." in value.parts or str(value) in {"", "."}:
        raise ValueError(f"expected a non-empty repository-relative path: {path!r}")
    return value.as_posix()


@dataclass(frozen=True, slots=True)
class GitRepository:
    """A local Git repository with commit-pinned read helpers."""

    root: Path

    def _run(
        self, *args: str, text: bool = False
    ) -> subprocess.CompletedProcess[bytes] | subprocess.CompletedProcess[str]:
        result = subprocess.run(
            ["git", "-C", str(self.root), *args],
            check=False,
            capture_output=True,
            text=text,
        )
        if result.returncode != 0:
            stderr = (
                result.stderr.strip() if text else result.stderr.decode(errors="replace").strip()
            )
            raise GitError(f"git {' '.join(args)} failed: {stderr}")
        return result

    def read_file(self, commit: str, path: str) -> bytes:
        """Read *path* from *commit*, never from the working tree."""
        relative = _safe_relative(path)
        result = self._run("show", f"{commit}:{relative}")
        assert isinstance(result.stdout, bytes)
        return result.stdout

    def read_tree(self, commit: str, directory: str) -> dict[str, bytes]:
        """Return all blobs below *directory* at *commit*, keyed by repo path."""
        relative = _safe_relative(directory).rstrip("/")
        listing = self._run("ls-tree", "-r", "-z", "--name-only", commit, "--", relative)
        assert isinstance(listing.stdout, bytes)
        paths = [item.decode() for item in listing.stdout.split(b"\0") if item]
        return {path: self.read_file(commit, path) for path in paths}

    def tree_hash(self, commit: str, directory: str) -> str:
        """Return the Git tree object hash for *directory* at *commit*."""
        relative = _safe_relative(directory).rstrip("/")
        result = self._run("rev-parse", f"{commit}:{relative}", text=True)
        assert isinstance(result.stdout, str)
        return result.stdout.strip()

    def uncommitted_changes(self, directory: str) -> tuple[str, ...]:
        """List tracked and untracked changes below *directory*."""
        relative = _safe_relative(directory).rstrip("/")
        result = self._run(
            "status", "--porcelain=v1", "--untracked-files=all", "--", relative, text=True
        )
        assert isinstance(result.stdout, str)
        return tuple(line for line in result.stdout.splitlines() if line)

    def list_tags(self, pattern: str = "*") -> tuple[str, ...]:
        """List tag names matching a non-option Git pattern."""
        if not pattern or pattern.startswith("-"):
            raise ValueError("tag pattern must be non-empty and must not be an option")
        result = self._run("tag", "--list", pattern, text=True)
        assert isinstance(result.stdout, str)
        return tuple(line for line in result.stdout.splitlines() if line)

    def tag_message(self, tag: str) -> str:
        """Read the annotation body of an annotated tag."""
        if not tag or tag.startswith("-"):
            raise ValueError("tag must be a non-option name")
        result = self._run(
            "for-each-ref",
            "--format=%(contents:subject)%0a%(contents:body)",
            f"refs/tags/{tag}",
            text=True,
        )
        assert isinstance(result.stdout, str)
        message = result.stdout.strip()
        if not message:
            raise GitError(f"annotated tag {tag!r} has no acceptance manifest")
        return message

    def resolve(self, revision: str) -> str:
        """Resolve a revision to its peeled commit identifier."""
        result = self._run("rev-parse", f"{revision}^{{commit}}", text=True)
        assert isinstance(result.stdout, str)
        return result.stdout.strip()

    def is_ancestor(self, ancestor: str, descendant: str) -> bool:
        """Return whether *ancestor* is reachable from *descendant*."""
        result = subprocess.run(
            ["git", "-C", str(self.root), "merge-base", "--is-ancestor", ancestor, descendant],
            check=False,
            capture_output=True,
        )
        if result.returncode not in {0, 1}:
            raise GitError(result.stderr.decode(errors="replace").strip())
        return result.returncode == 0

    def create_signed_tag(self, tag: str, commit: str, message: str) -> None:
        """Create a GPG-signed annotated tag."""
        if not tag or tag.startswith("-"):
            raise ValueError("tag must be a non-option name")
        self._run("tag", "--sign", "--message", message, tag, commit)

    def verify_tag(self, tag: str) -> bool:
        """Return whether Git verifies the signature on *tag*."""
        if not tag or tag.startswith("-"):
            raise ValueError("tag must be a non-option name")
        result = subprocess.run(
            ["git", "-C", str(self.root), "tag", "--verify", tag],
            check=False,
            capture_output=True,
        )
        return result.returncode == 0


def read_file(repo: GitRepository, commit: str, path: str) -> bytes:
    return repo.read_file(commit, path)


def read_tree(repo: GitRepository, commit: str, directory: str) -> dict[str, bytes]:
    return repo.read_tree(commit, directory)


def tree_hash(repo: GitRepository, commit: str, directory: str) -> str:
    return repo.tree_hash(commit, directory)


def uncommitted_changes(repo: GitRepository, directory: str) -> tuple[str, ...]:
    return repo.uncommitted_changes(directory)


def create_signed_tag(repo: GitRepository, tag: str, commit: str, message: str) -> None:
    repo.create_signed_tag(tag, commit, message)


def verify_tag(repo: GitRepository, tag: str) -> bool:
    return repo.verify_tag(tag)
