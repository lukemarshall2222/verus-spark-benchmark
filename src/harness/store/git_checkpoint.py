"""Publish chain-head anchors as signed Git tags."""

from __future__ import annotations

from harness.gitrepo import GitRepository


class GitCheckpointPublisher:
    def __init__(self, repository: GitRepository, commit: str = "HEAD") -> None:
        self._repository = repository
        self._commit = commit

    def publish(self, tag: str, content: bytes) -> None:
        self._repository.create_signed_tag(tag, self._commit, content.decode("utf-8"))
