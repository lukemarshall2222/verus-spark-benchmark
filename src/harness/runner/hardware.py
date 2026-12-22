"""Hardware_Class observation and comparison for measurement hosts."""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, cast

from harness.config.model import Config

ObservedValue = str | int | bool | None
DeclaredValue = str | int | bool | tuple[str, ...]


class HardwareProbe(Protocol):
    def hardware_id(self) -> str | None: ...

    def cpu_model(self) -> str | None: ...

    def core_count(self) -> int | None: ...

    def frequency_governor(self) -> str | None: ...

    def smt_enabled(self) -> bool | None: ...


@dataclass(frozen=True, slots=True)
class HardwareAttributeCheck:
    name: str
    declared: DeclaredValue
    observed: ObservedValue
    matches: bool
    error: str | None = None


@dataclass(frozen=True, slots=True)
class HardwareCheckResult:
    hardware_class: str
    hardware_id: str | None
    checks: tuple[HardwareAttributeCheck, ...]

    @property
    def passed(self) -> bool:
        return bool(self.checks) and all(item.matches for item in self.checks)

    @property
    def failures(self) -> tuple[HardwareAttributeCheck, ...]:
        return tuple(item for item in self.checks if not item.matches)


class LinuxHardwareProbe:
    """Read the Hardware_Class attributes from Linux ``/proc`` and ``/sys``."""

    def __init__(
        self,
        *,
        read_text: Callable[[Path], str] | None = None,
        cpu_count: Callable[[], int | None] = os.cpu_count,
        proc_root: Path = Path("/proc"),
        sys_root: Path = Path("/sys"),
        machine_id_path: Path = Path("/etc/machine-id"),
    ) -> None:
        self._read_text = read_text or (lambda path: path.read_text(encoding="utf-8"))
        self._cpu_count = cpu_count
        self._proc_root = proc_root
        self._sys_root = sys_root
        self._machine_id_path = machine_id_path

    def hardware_id(self) -> str | None:
        value = self._read_text(self._machine_id_path).strip()
        return value or None

    def cpu_model(self) -> str | None:
        models: set[str] = set()
        for line in self._read_text(self._proc_root / "cpuinfo").splitlines():
            key, separator, value = line.partition(":")
            if separator and key.strip() == "model name" and value.strip():
                models.add(value.strip())
        return next(iter(models)) if len(models) == 1 else None

    def core_count(self) -> int | None:
        return self._cpu_count()

    def frequency_governor(self) -> str | None:
        cpu_root = self._sys_root / "devices/system/cpu"
        governors: set[str] = set()
        for path in cpu_root.glob("cpu[0-9]*/cpufreq/scaling_governor"):
            value = self._read_text(path).strip()
            if value:
                governors.add(value)
        return next(iter(governors)) if len(governors) == 1 else None

    def smt_enabled(self) -> bool | None:
        value = self._read_text(self._sys_root / "devices/system/cpu/smt/active").strip()
        if value == "1":
            return True
        if value == "0":
            return False
        return None


def hardware_classes(cfg: Config) -> tuple[Mapping[str, object], ...]:
    """Normalize the declaration while retaining malformed zero/many cases."""

    value = cfg.raw.get("hardware_class")
    if isinstance(value, Mapping):
        return (cast(Mapping[str, object], value),)
    if isinstance(value, (list, tuple)):
        return tuple(
            cast(Mapping[str, object], item) for item in value if isinstance(item, Mapping)
        )
    return ()


def _observe(
    name: str, declared: DeclaredValue, operation: Callable[[], ObservedValue]
) -> HardwareAttributeCheck:
    try:
        observed = operation()
    except (OSError, ValueError) as caught:
        return HardwareAttributeCheck(name, declared, None, False, str(caught))
    if name == "hardware_id":
        matches = isinstance(declared, tuple) and isinstance(observed, str) and observed in declared
    else:
        matches = observed is not None and observed == declared
    observation_error = None if observed is not None else "attribute could not be determined"
    return HardwareAttributeCheck(name, declared, observed, matches, observation_error)


def check_host(
    cfg: Config,
    probe: HardwareProbe | None = None,
) -> HardwareCheckResult:
    """Compare the current host with the single declared Hardware_Class."""

    classes = hardware_classes(cfg)
    if len(classes) != 1:
        return HardwareCheckResult(
            "not available",
            None,
            (
                HardwareAttributeCheck(
                    "hardware_class_count",
                    1,
                    len(classes),
                    False,
                    "exactly one Hardware_Class must be declared",
                ),
            ),
        )
    declaration = classes[0]
    class_name = declaration.get("name")
    name = class_name if isinstance(class_name, str) else "not available"
    active_probe = probe or LinuxHardwareProbe()

    raw_ids = declaration.get("hardware_ids")
    identifiers = (
        tuple(item for item in raw_ids if isinstance(item, str))
        if isinstance(raw_ids, list)
        else ()
    )
    cpu_model = declaration.get("cpu_model")
    core_count = declaration.get("core_count")
    governor = declaration.get("frequency_governor")
    smt = declaration.get("smt_enabled")
    declared_cpu = cpu_model if isinstance(cpu_model, str) else "not declared"
    declared_cores = (
        core_count if isinstance(core_count, int) and not isinstance(core_count, bool) else -1
    )
    declared_governor = governor if isinstance(governor, str) else "not declared"
    declared_smt = smt if isinstance(smt, bool) else "not declared"

    checks = (
        _observe("hardware_id", identifiers, active_probe.hardware_id),
        _observe("cpu_model", declared_cpu, active_probe.cpu_model),
        _observe("core_count", declared_cores, active_probe.core_count),
        _observe("frequency_governor", declared_governor, active_probe.frequency_governor),
        _observe("smt_enabled", declared_smt, active_probe.smt_enabled),
    )
    hardware_id = checks[0].observed if isinstance(checks[0].observed, str) else None
    return HardwareCheckResult(name, hardware_id, checks)
