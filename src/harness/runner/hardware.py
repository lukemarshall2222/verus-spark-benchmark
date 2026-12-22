"""Hardware_Class observation and comparison for measurement hosts."""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, cast

from harness.config.model import Config
from harness.worker.comparability import classify_scored
from harness.worker.controller_probe import ControllerObservation
from harness.worker.guest_probe import GuestObservation
from harness.worker.provider import ScoredWorkerProvider

ObservedValue = object
DeclaredValue = object


class HardwareProbe(Protocol):
    def hardware_id(self) -> str | None: ...

    def cpu_model(self) -> str | None: ...

    def core_count(self) -> int | None: ...

    def frequency_governor(self) -> str | None: ...

    def smt_enabled(self) -> bool | None: ...


class ScoredHardwareProbe(Protocol):
    def inspect_controller(self) -> object: ...

    def inspect_guest(self) -> object: ...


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
    probe: HardwareProbe | ScoredHardwareProbe | None = None,
) -> HardwareCheckResult:
    """Compare the controller/guest pair with the approved scored manifest.

    A pending or absent manifest fails closed. The legacy Linux probe remains
    available only for old records and tests; it is never selected by default.
    """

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
    manifest = cfg.scored_hardware_manifest
    if manifest is None or not manifest.approved:
        return HardwareCheckResult(
            name,
            None,
            (
                HardwareAttributeCheck(
                    "scored_hardware_manifest",
                    "approved reviewed manifest",
                    cfg.scored_manifest_status,
                    False,
                    "approved Scored_Hardware_Identity_Manifest is unavailable",
                ),
            ),
        )
    matching_locks = tuple(
        lock
        for lock in cfg.image_locks.locks
        if lock.execution_profile == "ordinary"
        and lock.platform == "linux/arm64"
        and lock.platform_manifest_digest == manifest.image.get("platform_manifest_digest")
    )
    if len(matching_locks) != 1:
        return HardwareCheckResult(
            name,
            None,
            (
                HardwareAttributeCheck(
                    "scored_image_lock",
                    "one native linux/arm64 lock matching the manifest",
                    len(matching_locks),
                    False,
                    "scored image lock is missing or ambiguous",
                ),
            ),
        )
    active_probe: ScoredHardwareProbe
    if probe is None:
        machine = declaration.get("podman_machine")
        if not isinstance(machine, str) or not machine:
            return HardwareCheckResult(
                name,
                None,
                (
                    HardwareAttributeCheck(
                        "podman_machine", "declared machine", machine, False, "machine is missing"
                    ),
                ),
            )
        active_probe = ScoredWorkerProvider(machine)
    elif hasattr(probe, "inspect_controller") and hasattr(probe, "inspect_guest"):
        active_probe = cast(ScoredHardwareProbe, probe)
    else:
        return HardwareCheckResult(
            name,
            None,
            (
                HardwareAttributeCheck(
                    "scored_probe",
                    "controller/guest probe",
                    type(probe).__name__,
                    False,
                    "legacy host-only probes cannot establish scored identity",
                ),
            ),
        )
    try:
        controller = cast(ControllerObservation, active_probe.inspect_controller())
        guest = cast(GuestObservation, active_probe.inspect_guest())
        classification = classify_scored(
            controller,
            guest,
            manifest,
            matching_locks[0],
            cpuset_role="verification",
            benchmark_process_os="linux",
        )
    except (OSError, RuntimeError, ValueError) as error:
        return HardwareCheckResult(
            name,
            None,
            (HardwareAttributeCheck("scored_probe", "complete", None, False, str(error)),),
        )
    checks: list[HardwareAttributeCheck] = []
    for field in classification.missing_facts:
        checks.append(HardwareAttributeCheck(field, "declared", None, False, "fact is missing"))
    for mismatch in classification.mismatches:
        checks.append(
            HardwareAttributeCheck(
                mismatch.field, mismatch.declared, mismatch.observed, False, "exact match required"
            )
        )
    if not checks:
        checks.append(HardwareAttributeCheck("scored_exact_match", True, True, True))
    compound_id = f"{controller.mac_model}/{guest.vm_id}/{guest.guest_machine_id}"
    return HardwareCheckResult(name, compound_id, tuple(checks))


def check_legacy_linux_host(
    cfg: Config,
    probe: HardwareProbe | None = None,
) -> HardwareCheckResult:
    """Compare an old bare-metal declaration for historical record handling only."""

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
