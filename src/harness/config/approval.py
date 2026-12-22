"""Signed append-only approvals for Corpus and Harness_Configuration trees."""

from __future__ import annotations

import json
import time
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Protocol, cast

from harness.canonical import encode
from harness.config.loader import load_config
from harness.corpus.validate import _DEFAULT_ESCAPE_HATCHES


class ApprovalRepository(Protocol):
    def read_file(self, commit: str, path: str) -> bytes: ...
    def read_tree(self, commit: str, directory: str) -> dict[str, bytes]: ...
    def tree_hash(self, commit: str, directory: str) -> str: ...
    def list_tags(self, pattern: str = "*") -> tuple[str, ...]: ...
    def tag_message(self, tag: str) -> str: ...
    def create_signed_tag(self, tag: str, commit: str, message: str) -> None: ...


@dataclass(frozen=True, slots=True)
class ApprovalError:
    field: str
    message: str


@dataclass(frozen=True, slots=True)
class ApprovalEntry:
    kind: str
    version_id: str
    commit: str
    directory_tree_hash: str
    current_from: int
    current_to: int | None = None
    escape_hatch_list_version: str | None = None


@dataclass(frozen=True, slots=True)
class ApprovalRejected:
    errors: tuple[ApprovalError, ...]


@dataclass(frozen=True, slots=True)
class ApprovalAccepted:
    entry: ApprovalEntry


def _entries(repo: ApprovalRepository, directory: str) -> tuple[ApprovalEntry, ...]:
    values: list[ApprovalEntry] = []
    for tag in repo.list_tags(f"approved/{directory}/v*"):
        raw = cast(dict[str, Any], json.loads(repo.tag_message(tag)))
        values.append(
            ApprovalEntry(
                kind=cast(str, raw["kind"]),
                version_id=cast(str, raw["version_id"]),
                commit=cast(str, raw["commit"]),
                directory_tree_hash=cast(str, raw["directory_tree_hash"]),
                current_from=cast(int, raw["current_from"]),
                escape_hatch_list_version=cast(str | None, raw.get("escape_hatch_list_version")),
            )
        )
    values.sort(key=lambda item: item.current_from)
    return tuple(
        replace(
            item, current_to=values[index + 1].current_from if index + 1 < len(values) else None
        )
        for index, item in enumerate(values)
    )


def _reviews(repo: ApprovalRepository, commit: str) -> Sequence[Mapping[str, Any]]:
    path = "config/escape_hatch_reviews.toml"
    try:
        raw = tomllib.loads(repo.read_file(commit, path).decode("utf-8"))
    except Exception:
        return ()
    return cast(list[Mapping[str, Any]], raw.get("reviews", []))


def _config_errors(
    repo: ApprovalRepository, commit: str, previous: ApprovalEntry | None
) -> tuple[list[ApprovalError], str]:
    errors: list[ApprovalError] = []
    try:
        config = load_config(repo, commit)
    except Exception as error:
        return [ApprovalError("config", str(error))], ""
    escape = cast(Mapping[str, Any], config.raw["escape_hatches"])
    if config.scored_hardware_manifest is None or not config.scored_hardware_manifest.approved:
        errors.append(
            ApprovalError(
                "scored_hardware_manifest",
                "approved config requires a reviewed, content-hashed scored hardware manifest",
            )
        )
    confirmation_j = config.confirmations.get("J")
    required = {tool: set(kinds) for tool, kinds in _DEFAULT_ESCAPE_HATCHES.items()}
    if confirmation_j is not None and confirmation_j.confirmed:
        required["spark"].update(cast(list[str], confirmation_j.values.get("spark_candidates", [])))
        required["verus"].update(cast(list[str], confirmation_j.values.get("verus_candidates", [])))
    for tool in ("spark", "verus"):
        actual = {cast(str, item["kind"]) for item in cast(list[Mapping[str, Any]], escape[tool])}
        for omitted in sorted(required[tool] - actual):
            errors.append(
                ApprovalError(f"escape_hatches.{tool}", f"default entry omitted: {omitted}")
            )
    for item, confirmation in config.confirmations.items():
        if not confirmation.confirmed:
            errors.append(
                ApprovalError(f"confirmations.{item}", "required confirmation is unconfirmed")
            )

    previous_config = None
    if previous is not None:
        try:
            previous_config = load_config(repo, previous.commit)
        except Exception:
            previous_config = None
    list_changed = (
        previous_config is None
        or previous_config.raw["escape_hatches"] != config.raw["escape_hatches"]
    )
    tool_changed = previous_config is None or any(
        cast(Mapping[str, Any], previous_config.raw["images"])[tool]
        != cast(Mapping[str, Any], config.raw["images"])[tool]
        for tool in ("spark", "verus")
    )
    if list_changed or tool_changed:
        reviews = _reviews(repo, commit)
        for community in ("spark", "verus"):
            valid = any(
                review.get("community") == community
                and review.get("escape_hatch_list_version") == escape["version"]
                and review.get("spark_image")
                == cast(Mapping[str, Any], config.raw["images"])["spark"]
                and review.get("verus_image")
                == cast(Mapping[str, Any], config.raw["images"])["verus"]
                for review in reviews
            )
            if not valid:
                errors.append(
                    ApprovalError(
                        "escape_hatch_reviews",
                        f"missing {community} community review for the pinned Tool versions",
                    )
                )
    version = cast(str, escape["version"])
    if list_changed and previous is not None and version == previous.escape_hatch_list_version:
        errors.append(
            ApprovalError(
                "escape_hatches.version",
                "changed Escape_Hatch_List requires a new version identifier",
            )
        )
    return errors, version


def approve(
    repo: ApprovalRepository, commit: str, directory: str, *, current_from: int | None = None
) -> ApprovalAccepted | ApprovalRejected:
    """Approve ``corpus`` or ``config`` independently with a signed tag."""

    if directory not in {"corpus", "config"}:
        return ApprovalRejected((ApprovalError("directory", "must be corpus or config"),))
    existing = _entries(repo, directory)
    previous = existing[-1] if existing else None
    escape_version: str | None = None
    if directory == "config":
        errors, escape_version_value = _config_errors(repo, commit, previous)
        if errors:
            return ApprovalRejected(tuple(errors))
        escape_version = escape_version_value
    timestamp = time.time_ns() // 1_000_000 if current_from is None else current_from
    if previous is not None and timestamp <= previous.current_from:
        return ApprovalRejected(
            (ApprovalError("current_from", "must be later than the previous approval"),)
        )
    version = len(existing) + 1
    tag = f"approved/{directory}/v{version}"
    entry = ApprovalEntry(
        directory, tag, commit, repo.tree_hash(commit, directory), timestamp, None, escape_version
    )
    manifest = {
        "record_type": "approved_configuration_log_entry",
        "kind": directory,
        "version_id": tag,
        "commit": commit,
        "directory_tree_hash": entry.directory_tree_hash,
        "current_from": timestamp,
        "escape_hatch_list_version": escape_version,
    }
    try:
        repo.create_signed_tag(tag, commit, encode(manifest).decode("utf-8"))
    except Exception as error:
        return ApprovalRejected((ApprovalError("signed_tag", str(error)),))
    return ApprovalAccepted(entry)


def current_at(repo: ApprovalRepository, directory: str, timestamp: int) -> ApprovalEntry | None:
    """Look up the approval whose half-open period contains *timestamp*."""

    for entry in _entries(repo, directory):
        if entry.current_from <= timestamp and (
            entry.current_to is None or timestamp < entry.current_to
        ):
            return entry
    return None
