"""taskstats and psacct fallback interfaces for Solver CPU attribution.

Both Linux facilities require host policy and privileges. The Runner injects a
site-specific listener that is started before the Tool. Keeping that listener
behind this interface lets unit tests exercise real attribution behavior
without depending on host accounting configuration.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Protocol

from harness.cpu.model import ProcessCpuUsage


class AccountingUnavailable(RuntimeError):
    """Raised when one process-accounting mechanism cannot be used."""


class ProcessAccountingSession(Protocol):
    """A cgroup-scoped listener active for one Tool invocation."""

    source: str

    def finish(self) -> Sequence[ProcessCpuUsage]: ...


class ProcessAccountingProbe(Protocol):
    """Start a process-accounting listener before the Tool invocation."""

    source: str

    def start(self, container_cgroup: Path) -> ProcessAccountingSession: ...


def _integer(record: Mapping[str, object], name: str, *, default: int | None = None) -> int:
    value = record.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"process accounting field {name} must be an integer")
    return value


def parse_process_accounting(data: bytes | str | object) -> tuple[ProcessCpuUsage, ...]:
    """Parse the canonical JSON emitted by taskstats/psacct helper probes."""

    decoded: object = json.loads(data) if isinstance(data, (bytes, str)) else data
    records = decoded.get("processes") if isinstance(decoded, Mapping) else decoded
    if not isinstance(records, Sequence) or isinstance(records, (bytes, str)):
        raise ValueError("process accounting output must contain a processes array")
    result: list[ProcessCpuUsage] = []
    for raw in records:
        if not isinstance(raw, Mapping):
            raise ValueError("each process accounting entry must be an object")
        executable = raw.get("executable")
        if not isinstance(executable, str) or not executable:
            raise ValueError("process accounting executable must be a non-empty string")
        if "cpu_usec" in raw:
            user_usec = _integer(raw, "cpu_usec")
            system_usec = 0
        else:
            user_usec = _integer(raw, "user_usec", default=0)
            system_usec = _integer(raw, "system_usec", default=0)
        pid = _integer(raw, "pid") if raw.get("pid") is not None else None
        parent_pid = _integer(raw, "parent_pid") if raw.get("parent_pid") is not None else None
        result.append(ProcessCpuUsage(executable, user_usec, system_usec, pid, parent_pid))
    return tuple(result)


class HelperAccountingSession:
    """Adapt an injected taskstats or psacct helper call to a session."""

    def __init__(self, source: str, finish_probe: Callable[[], object]) -> None:
        if source not in {"taskstats", "psacct"}:
            raise ValueError("fallback accounting source must be taskstats or psacct")
        self.source = source
        self._finish_probe = finish_probe
        self._finished = False

    def finish(self) -> tuple[ProcessCpuUsage, ...]:
        if self._finished:
            raise RuntimeError("process accounting session already finished")
        self._finished = True
        try:
            output = self._finish_probe()
        except AccountingUnavailable:
            raise
        except Exception as error:
            raise AccountingUnavailable(f"{self.source} collection failed: {error}") from error
        return parse_process_accounting(output)
