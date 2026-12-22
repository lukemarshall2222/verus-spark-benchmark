"""Shared injected boundaries for Runner execution pipelines."""

from __future__ import annotations

import hashlib
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol

from harness.adapters.base import ToolRunResult, VersionInfo
from harness.canonical import CanonicalValue
from harness.metrics.collect import Metrics, SolutionInputs


class RecordStore(Protocol):
    def append(self, record: Mapping[str, object]) -> str: ...


class ArtifactSink(Protocol):
    def store(self, run_id: str, kind: str, data: bytes) -> object: ...

    def missing_expected_kinds(
        self, tool: str, run_kind: str, stored: Sequence[str]
    ) -> tuple[str, ...]: ...


class Clock(Protocol):
    def now_ms(self) -> int: ...


class SystemClock:
    def now_ms(self) -> int:
        return time.time_ns() // 1_000_000


@dataclass(frozen=True, slots=True)
class PreparedRun:
    """A network-isolated, commit-pinned workspace prepared for execution."""

    workdir: str
    image_digest: str
    network_disabled_confirmed: bool
    object_directory_empty: bool = True
    project_file: str | None = None
    source_file: str | None = None


class EnvironmentPreparer(Protocol):
    def prepare(
        self,
        *,
        run_id: str,
        image_digest: str,
        build_files: Mapping[str, bytes],
        solution_files: Mapping[str, bytes],
        measurement_host: bool,
    ) -> PreparedRun: ...

    def close(self, prepared: PreparedRun) -> None: ...


@dataclass(frozen=True, slots=True)
class VerificationExecution:
    result: ToolRunResult
    reported_goal_count: int | None
    wall_clock_exceeded: bool = False
    signaled: int | None = None
    runner_interrupted: bool = False
    raw_timing: bytes | None = None


class VerificationBackend(Protocol):
    def execute(
        self,
        *,
        prepared: PreparedRun,
        settings: Mapping[str, object],
        solver_set: tuple[str, ...],
        cores: int,
        condition: str,
        archive_queries: bool,
        wall_clock_limit_ms: int,
    ) -> VerificationExecution: ...

    def effective_settings(self, workdir: str) -> Mapping[str, object]: ...

    def versions(self, image: str) -> VersionInfo: ...

    def captured_queries(self, result: ToolRunResult) -> Mapping[str, bytes | Sequence[bytes]]: ...


MetricCollector = Callable[
    [Mapping[str, bytes | Sequence[bytes]], SolutionInputs, object, str, str, tuple[str, ...]],
    Metrics | Mapping[str, CanonicalValue],
]


def source_content_hash(files: Mapping[str, bytes]) -> str:
    """Hash paths and bytes without depending on mapping insertion order."""

    digest = hashlib.sha256()
    for path, content in sorted(files.items()):
        encoded_path = path.encode("utf-8")
        digest.update(len(encoded_path).to_bytes(8, "big"))
        digest.update(encoded_path)
        digest.update(len(content).to_bytes(8, "big"))
        digest.update(content)
    return digest.hexdigest()


def canonical_mapping(value: Metrics | Mapping[str, CanonicalValue]) -> dict[str, CanonicalValue]:
    return value.to_mapping() if isinstance(value, Metrics) else dict(value)


def artifact_bytes(
    result: ToolRunResult,
    *,
    raw_timing: bytes | None = None,
    extra: Mapping[str, bytes | Sequence[bytes]] | None = None,
) -> dict[str, bytes | Sequence[bytes]]:
    """Normalize standard streams and adapter artifacts for archiving."""

    artifacts: dict[str, bytes | Sequence[bytes]] = dict(result.artifacts)
    artifacts.setdefault("stdout", result.stdout)
    artifacts.setdefault("stderr", result.stderr)
    if raw_timing is not None:
        artifacts["raw_timing"] = raw_timing
    if extra is not None:
        artifacts.update(extra)
    return artifacts


def flatten_artifacts(
    artifacts: Mapping[str, bytes | Sequence[bytes]],
) -> tuple[tuple[str, bytes], ...]:
    """Expand multi-file artifact kinds while retaining their configured kind."""

    values: list[tuple[str, bytes]] = []
    for kind, content in artifacts.items():
        if isinstance(content, bytes):
            values.append((kind, content))
        else:
            values.extend((kind, item) for item in content if isinstance(item, bytes))
    return tuple(values)


def config_mapping(config: object, key: str) -> Mapping[str, object]:
    raw = getattr(config, "raw", config)
    if not isinstance(raw, Mapping):
        return {}
    value = raw.get(key, {})
    return value if isinstance(value, Mapping) else {}


def positive_config_int(config: object, section: str, key: str) -> int:
    value = config_mapping(config, section).get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{section}.{key} must be a positive integer")
    return value


def nested_strings(config: object, section: str, owner: str, key: str) -> tuple[str, ...]:
    root = config_mapping(config, section)
    owned = root.get(owner, {})
    if not isinstance(owned, Mapping):
        return ()
    value = owned.get(key, ())
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return ()
    return tuple(str(item) for item in value)


@dataclass(frozen=True, slots=True)
class ArchivedArtifacts:
    values: Mapping[str, bytes | Sequence[bytes]]
    stored_kinds: tuple[str, ...] = field(default_factory=tuple)
    missing_kinds: tuple[str, ...] = field(default_factory=tuple)
