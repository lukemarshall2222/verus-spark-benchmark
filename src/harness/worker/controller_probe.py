"""Strict Apple Silicon macOS controller probes for scored execution."""

from __future__ import annotations

import json
import os
import platform
import re
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from harness.canonical import CanonicalValue


class ControllerProbeError(RuntimeError):
    """Raised when a required controller fact cannot be observed."""


@dataclass(frozen=True, slots=True)
class CommandOutput:
    returncode: int
    stdout: str
    stderr: str = ""


class CommandRunner(Protocol):
    def __call__(self, argv: Sequence[str]) -> CommandOutput: ...


@dataclass(frozen=True, slots=True)
class ControllerObservation:
    mac_model: str
    soc: str
    architecture: str
    macos_version: str
    macos_build: str
    ac_power: bool
    power_mode: str
    thermal_state: str
    load_1m: str
    load_5m: str
    load_15m: str
    frequency_governor: str = "not-applicable"
    smt: str = "not-applicable"

    def identity_fields(self) -> dict[str, CanonicalValue]:
        return {
            "mac_model": self.mac_model,
            "soc": self.soc,
            "architecture": self.architecture,
            "macos_version": self.macos_version,
            "macos_build": self.macos_build,
            "frequency_governor": self.frequency_governor,
            "smt": self.smt,
        }

    def run_fields(self) -> dict[str, CanonicalValue]:
        return {
            **self.identity_fields(),
            "ac_power": self.ac_power,
            "power_mode": self.power_mode,
            "thermal_state": self.thermal_state,
            "load_observation": {
                "one_minute": self.load_1m,
                "five_minutes": self.load_5m,
                "fifteen_minutes": self.load_15m,
            },
        }


def _default_runner(argv: Sequence[str]) -> CommandOutput:
    try:
        result = subprocess.run(tuple(argv), check=False, capture_output=True, text=True)
    except OSError as error:
        raise ControllerProbeError(
            f"could not execute controller probe {argv[0]!r}: {error}"
        ) from error
    return CommandOutput(result.returncode, result.stdout, result.stderr)


def _required_command(runner: CommandRunner, argv: Sequence[str], subject: str) -> str:
    result = runner(argv)
    value = result.stdout.strip()
    if result.returncode != 0 or not value:
        detail = result.stderr.strip() or "no output"
        raise ControllerProbeError(f"{subject} probe failed: {detail}")
    return value


def _hardware(value: str) -> tuple[str, str]:
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as error:
        raise ControllerProbeError("system_profiler returned malformed JSON") from error
    if not isinstance(parsed, Mapping):
        raise ControllerProbeError("system_profiler JSON must be an object")
    entries = parsed.get("SPHardwareDataType")
    if not isinstance(entries, list) or len(entries) != 1 or not isinstance(entries[0], Mapping):
        raise ControllerProbeError("system_profiler did not return exactly one hardware record")
    model = entries[0].get("machine_model") or entries[0].get("model_name")
    soc = entries[0].get("chip_type") or entries[0].get("chip")
    if not isinstance(model, str) or not model or not isinstance(soc, str) or not soc:
        raise ControllerProbeError("system_profiler omitted the Mac model or Apple SoC")
    return model, soc


def _ac_power(value: str) -> bool:
    if "AC Power" in value:
        return True
    if "Battery Power" in value:
        return False
    raise ControllerProbeError("pmset did not report the controller power source")


def _power_mode(value: str) -> str:
    settings: dict[str, str] = {}
    for line in value.splitlines():
        match = re.match(r"\s*([A-Za-z0-9_]+)\s+([0-9]+)\s*$", line)
        if match:
            settings[match.group(1).casefold()] = match.group(2)
    if "powermode" in settings:
        return {"0": "automatic", "1": "low-power", "2": "high-power"}.get(
            settings["powermode"], f"unknown-{settings['powermode']}"
        )
    if "lowpowermode" in settings:
        return "low-power" if settings["lowpowermode"] == "1" else "automatic"
    raise ControllerProbeError("pmset did not report a power mode")


def _thermal_state(value: str) -> str:
    limits = [int(item) for item in re.findall(r"(?:CPU|GPU|IO)_Speed_Limit\s*=\s*([0-9]+)", value)]
    if limits:
        return "normal" if min(limits) == 100 else "throttled"
    normalized = value.casefold()
    if (
        "no thermal warning level has been recorded" in normalized
        and "no performance warning level has been recorded" in normalized
    ):
        return "normal"
    raise ControllerProbeError("pmset did not report a recognizable thermal state")


class ControllerProbe:
    """Probe only macOS controller APIs; never inspect Linux pseudo-files locally."""

    def __init__(
        self,
        runner: CommandRunner = _default_runner,
        *,
        architecture: Callable[[], str] = platform.machine,
        load_average: Callable[[], tuple[float, float, float]] = os.getloadavg,
    ) -> None:
        self._runner = runner
        self._architecture = architecture
        self._load_average = load_average

    def probe(self) -> ControllerObservation:
        architecture = self._architecture().casefold()
        if architecture not in {"arm64", "aarch64"}:
            raise ControllerProbeError(f"scored controller is not Apple Silicon: {architecture!r}")
        model, soc = _hardware(
            _required_command(
                self._runner,
                ("system_profiler", "SPHardwareDataType", "-json"),
                "Mac hardware",
            )
        )
        version = _required_command(self._runner, ("sw_vers", "-productVersion"), "macOS version")
        build = _required_command(self._runner, ("sw_vers", "-buildVersion"), "macOS build")
        battery = _required_command(self._runner, ("pmset", "-g", "batt"), "AC power")
        settings = _required_command(self._runner, ("pmset", "-g", "custom"), "power mode")
        thermal = _required_command(self._runner, ("pmset", "-g", "therm"), "thermal state")
        try:
            loads = self._load_average()
        except OSError as error:
            raise ControllerProbeError(f"controller load could not be observed: {error}") from error
        if len(loads) != 3 or any(value < 0 for value in loads):
            raise ControllerProbeError("controller load observation is invalid")
        return ControllerObservation(
            mac_model=model,
            soc=soc,
            architecture="arm64" if architecture == "aarch64" else architecture,
            macos_version=version,
            macos_build=build,
            ac_power=_ac_power(battery),
            power_mode=_power_mode(settings),
            thermal_state=_thermal_state(thermal),
            load_1m=format(loads[0], ".2f"),
            load_5m=format(loads[1], ".2f"),
            load_15m=format(loads[2], ".2f"),
        )
