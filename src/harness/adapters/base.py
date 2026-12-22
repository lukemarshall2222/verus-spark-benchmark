"""Common interfaces and immutable values for Tool adapters."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from harness.metrics.coverage import AnalyzedUnits

ExitClass = str


@dataclass(frozen=True, slots=True)
class ProcessResult:
    """Raw result returned by an injected container or test executor."""

    exit_status: int
    stdout: bytes = b""
    stderr: bytes = b""
    artifacts: Mapping[str, bytes | Sequence[bytes]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ExecutionRequest:
    """One process launch requested by an adapter.

    The Task 19 Podman executor will consume this value. Keeping execution
    behind a protocol lets command construction and adapter behavior be tested
    without a Tool installation.
    """

    image: str
    argv: tuple[str, ...]
    workdir: str
    environment: Mapping[str, str] = field(default_factory=dict)
    stdin: bytes | None = None
    timeout_seconds: int | None = None


class AdapterExecutor(Protocol):
    def __call__(self, request: ExecutionRequest) -> ProcessResult: ...


@dataclass(frozen=True, slots=True)
class AdapterInvocation:
    """Version-independent inputs needed for a verifier invocation."""

    workdir: str
    settings: Mapping[str, object]
    cores: int
    condition: str = "primary"
    run_kind: str = "verification"
    project_file: str | None = None
    source_file: str | None = None
    archive_queries: bool = False
    solver_version_change: bool = False
    smt_random_seed: int | None = None
    why3_conf: str | None = None
    environment: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ToolRunResult:
    """Normalized process evidence returned by every Tool adapter."""

    tool: str
    command: tuple[str, ...]
    stdout: bytes
    stderr: bytes
    exit_status: int
    exit_class: ExitClass
    artifacts: Mapping[str, bytes | Sequence[bytes]]


@dataclass(frozen=True, slots=True)
class VersionInfo:
    tool: str
    tool_version: str
    compiler_versions: Mapping[str, str]
    solver_versions: Mapping[str, str]


@dataclass(frozen=True, slots=True)
class QueryFile:
    """One replayable query captured from a verifier run."""

    key: str
    solver: str
    content: bytes
    query_format: str = "smtlib"
    command: tuple[str, ...] = ()
    limits: Mapping[str, int] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class SolverResult:
    solver: str
    version: str
    result: str
    time_ms: int
    exit_status: int
    stdout: bytes = b""
    stderr: bytes = b""


class ToolAdapter(Protocol):
    """Interface implemented by GNATprove and Verus adapters."""

    tool: str

    def invoke(self, command_environment: AdapterInvocation) -> ToolRunResult: ...

    def effective_settings(self, workdir: str) -> Mapping[str, object]: ...

    def versions(self, image: str | None = None) -> VersionInfo: ...

    def capture_queries(
        self, artifacts: Mapping[str, bytes | Sequence[bytes]]
    ) -> Sequence[QueryFile]: ...

    def replay_query(
        self, query: QueryFile, solver: str, limits: Mapping[str, int]
    ) -> SolverResult: ...

    def call_graph(self, solution: Mapping[str, bytes]) -> Mapping[str, Sequence[str]]: ...

    def analyzed_units(self, raw: Mapping[str, bytes | Sequence[bytes]]) -> AnalyzedUnits: ...

    def expected_artifacts(self, run_kind: str) -> tuple[str, ...]: ...

    def exit_class(self, status: int) -> ExitClass: ...


def normalized_exit_map(raw: object, tool: str) -> Mapping[str, str]:
    """Return the configured status map for *tool*."""

    if not isinstance(raw, Mapping):
        return {}
    value = raw.get(tool.casefold(), {})
    if not isinstance(value, Mapping):
        return {}
    return {str(status): str(classification) for status, classification in value.items()}


def classify_exit(status: int, mapping: Mapping[str, str]) -> ExitClass:
    """Map an exit status, conservatively classing unknown statuses as errors."""

    classification = mapping.get(str(status), "error")
    return classification if classification in {"success", "unproved", "error"} else "error"


def first_output_line(output: bytes) -> str:
    text = output.decode("utf-8", errors="replace").strip()
    return text.splitlines()[0] if text else "unknown"


def require_positive_int(settings: Mapping[str, object], key: str) -> int:
    value = settings.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{key} must be a positive integer")
    return value


def require_nonempty_path(path: str | None, name: str) -> str:
    if path is None or not path:
        raise ValueError(f"{name} is required")
    if Path(path).name in {"", ".", ".."}:
        raise ValueError(f"{name} is invalid")
    return path
