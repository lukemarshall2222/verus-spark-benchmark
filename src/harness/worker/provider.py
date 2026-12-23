"""Podman/libkrun provider boundary for the scored Linux ARM64 worker."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from harness.development.platforms import OCIPlatformIdentity
from harness.worker.controller_probe import ControllerObservation, ControllerProbe
from harness.worker.guest_probe import GuestCommandOutput, GuestObservation, GuestProbe


class ScoredProviderError(RuntimeError):
    """Raised when the scored VM cannot be inspected or controlled safely."""


@dataclass(frozen=True, slots=True)
class ProviderCommandOutput:
    returncode: int
    stdout: bytes = b""
    stderr: bytes = b""


class ProviderCommandRunner(Protocol):
    def __call__(
        self, argv: Sequence[str], stdin: bytes | None = None
    ) -> ProviderCommandOutput: ...


@dataclass(frozen=True, slots=True)
class VMInspection:
    name: str
    vm_id: str
    running: bool
    provider: str
    provider_version: str
    cpus: int
    memory_mib: int
    rootful: bool


@dataclass(frozen=True, slots=True)
class ScoredVMSpec:
    name: str
    cpus: int
    memory_mib: int
    rootful: bool = True

    def __post_init__(self) -> None:
        if not self.name or self.name.startswith("-") or any(char.isspace() for char in self.name):
            raise ValueError("Podman machine name must be a non-option token")
        if self.cpus < 1 or self.memory_mib < 1024:
            raise ValueError("scored VM allocation must include CPUs and at least 1 GiB RAM")


@dataclass(frozen=True, slots=True)
class ReversibleChange:
    field: str
    before: object
    after: object


@dataclass(frozen=True, slots=True)
class ReversibleChangeSet:
    machine_name: str
    changes: tuple[ReversibleChange, ...]
    created: bool = False


@dataclass(frozen=True, slots=True)
class RawRun:
    argv: tuple[str, ...]
    returncode: int
    stdout: bytes
    stderr: bytes


def _default_runner(argv: Sequence[str], stdin: bytes | None = None) -> ProviderCommandOutput:
    try:
        completed = subprocess.run(tuple(argv), input=stdin, check=False, capture_output=True)
    except OSError as error:
        raise ScoredProviderError(
            f"could not execute provider command {argv[0]!r}: {error}"
        ) from error
    return ProviderCommandOutput(completed.returncode, completed.stdout, completed.stderr)


def _json(result: ProviderCommandOutput, subject: str) -> object:
    if result.returncode != 0:
        raise ScoredProviderError(
            f"{subject} failed: {result.stderr.decode(errors='replace').strip() or 'unknown error'}"
        )
    try:
        return json.loads(result.stdout)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ScoredProviderError(f"{subject} returned malformed JSON") from error


def _mapping(value: object, subject: str) -> Mapping[str, object]:
    if isinstance(value, list) and len(value) == 1 and isinstance(value[0], Mapping):
        return value[0]
    if isinstance(value, Mapping):
        return value
    raise ScoredProviderError(f"{subject} did not return exactly one object")


class ScoredWorkerProvider:
    """Create, inspect, start, and execute through one Podman/libkrun VM."""

    def __init__(
        self,
        machine_name: str,
        *,
        command: Sequence[str] = ("podman",),
        runner: ProviderCommandRunner = _default_runner,
        controller_probe: ControllerProbe | None = None,
    ) -> None:
        if (
            not machine_name
            or machine_name.startswith("-")
            or any(character.isspace() for character in machine_name)
        ):
            raise ValueError("Podman machine name must be a non-option token")
        if not command:
            raise ValueError("Podman command must not be empty")
        self.machine_name = machine_name
        self._command = tuple(command)
        self._runner = runner
        self._controller_probe = controller_probe or ControllerProbe()

    def _invoke(
        self, arguments: Sequence[str], stdin: bytes | None = None
    ) -> ProviderCommandOutput:
        return self._runner((*self._command, *arguments), stdin)

    def _invoke_scored(
        self, arguments: Sequence[str], stdin: bytes | None = None
    ) -> ProviderCommandOutput:
        """Invoke the machine's root connection without changing its default."""

        return self._runner(
            (*self._command, "--connection", f"{self.machine_name}-root", *arguments), stdin
        )

    def inspect_controller(self) -> ControllerObservation:
        return self._controller_probe.probe()

    def inspect_vm(self) -> VMInspection:
        value = _mapping(
            _json(
                self._invoke(("machine", "inspect", self.machine_name)),
                "Podman machine inspect",
            ),
            "Podman machine inspect",
        )
        resources = value.get("Resources") or value.get("resources")
        resource_map = resources if isinstance(resources, Mapping) else value
        cpus = resource_map.get("CPUs") or resource_map.get("cpus")
        memory = resource_map.get("Memory") or resource_map.get("memory")
        state = str(value.get("State") or value.get("state") or "").casefold()
        vm_id = str(value.get("ID") or value.get("id") or value.get("Name") or "")
        rootful = value.get("Rootful") if "Rootful" in value else value.get("rootful")
        provider = str(value.get("VMType") or value.get("vmType") or "libkrun")
        version_value = value.get("Version") or value.get("version")
        version = str(version_value) if version_value else ""
        if not version or version == provider:
            package = self._runner(("brew", "list", "--versions", provider))
            if package.returncode == 0 and package.stdout.strip():
                version = package.stdout.decode("utf-8", errors="replace").strip()
        if (
            not vm_id
            or isinstance(cpus, bool)
            or not isinstance(cpus, int)
            or cpus < 1
            or isinstance(memory, bool)
            or not isinstance(memory, int)
            or memory < 1
            or not isinstance(rootful, bool)
            or not provider
            or not version
        ):
            raise ScoredProviderError("Podman machine inspection is incomplete")
        memory_mib = memory // (1024 * 1024) if memory > 1024 * 1024 else memory
        return VMInspection(
            self.machine_name,
            vm_id,
            state in {"running", "started"},
            provider,
            version,
            cpus,
            memory_mib,
            rootful,
        )

    def create_or_update_vm(self, spec: ScoredVMSpec) -> ReversibleChangeSet:
        if spec.name != self.machine_name:
            raise ScoredProviderError("VM specification names a different Podman machine")
        try:
            current = self.inspect_vm()
        except ScoredProviderError:
            result = self._invoke(
                (
                    "machine",
                    "init",
                    "--cpus",
                    str(spec.cpus),
                    "--memory",
                    str(spec.memory_mib),
                    "--rootful" if spec.rootful else "--rootless",
                    spec.name,
                )
            )
            if result.returncode != 0:
                raise ScoredProviderError(
                    "Podman machine creation failed: "
                    + result.stderr.decode(errors="replace").strip()
                ) from None
            return ReversibleChangeSet(spec.name, (), created=True)
        changes = tuple(
            ReversibleChange(field, before, after)
            for field, before, after in (
                ("cpus", current.cpus, spec.cpus),
                ("memory_mib", current.memory_mib, spec.memory_mib),
                ("rootful", current.rootful, spec.rootful),
            )
            if before != after
        )
        if changes:
            arguments = ["machine", "set"]
            if current.cpus != spec.cpus:
                arguments.extend(("--cpus", str(spec.cpus)))
            if current.memory_mib != spec.memory_mib:
                arguments.extend(("--memory", str(spec.memory_mib)))
            if current.rootful != spec.rootful:
                arguments.append("--rootful" if spec.rootful else "--rootless")
            arguments.append(spec.name)
            result = self._invoke(tuple(arguments))
            if result.returncode != 0:
                raise ScoredProviderError(
                    "Podman machine update failed: "
                    + result.stderr.decode(errors="replace").strip()
                )
        return ReversibleChangeSet(spec.name, changes)

    def start_vm(self) -> None:
        if self.inspect_vm().running:
            return
        result = self._invoke(("machine", "start", self.machine_name))
        if result.returncode != 0:
            raise ScoredProviderError(
                f"Podman machine start failed: {result.stderr.decode(errors='replace').strip()}"
            )

    def connect(self) -> str:
        inspection = self.inspect_vm()
        if not inspection.running:
            raise ScoredProviderError("scored Podman machine is not running")
        return f"podman-machine:{inspection.vm_id}"

    def configure_measurement_exclusivity(self) -> None:
        """Create the root-owned scored-job reservation directory."""

        result = self.run_guest(
            (
                "sudo",
                "install",
                "-d",
                "-m",
                "0700",
                "-o",
                "root",
                "-g",
                "root",
                "/run/harness-measurements",
            )
        )
        if result.returncode != 0:
            raise ScoredProviderError(
                "could not configure measurement-job exclusivity: "
                + (result.stderr.strip() or "unknown error")
            )

    @staticmethod
    def _validate_job_id(job_id: str) -> None:
        if (
            not job_id
            or job_id.startswith("-")
            or any(char.isspace() for char in job_id)
            or "/" in job_id
        ):
            raise ValueError("measurement job identifier must be a non-option path token")

    def reserve_measurement_job(self, job_id: str) -> None:
        """Atomically reserve the guest for exactly one measurement job."""

        self._validate_job_id(job_id)
        active = "/run/harness-measurements/active"
        result = self.run_guest(("sudo", "mkdir", active))
        if result.returncode != 0:
            raise ScoredProviderError("another measurement job already reserves the guest")
        marker = f"{active}/{job_id}"
        marked = self.run_guest(("sudo", "touch", marker))
        if marked.returncode != 0:
            self.run_guest(("sudo", "rmdir", active))
            raise ScoredProviderError("could not record measurement reservation owner")

    def release_measurement_job(self, job_id: str) -> None:
        """Release only the reservation owned by *job_id*."""

        self._validate_job_id(job_id)
        active = "/run/harness-measurements/active"
        marker = f"{active}/{job_id}"
        owned = self.run_guest(("sudo", "test", "-f", marker))
        if owned.returncode != 0:
            raise ScoredProviderError("measurement reservation is absent or owned by another job")
        removed = self.run_guest(("sudo", "rm", marker))
        released = self.run_guest(("sudo", "rmdir", active))
        if removed.returncode != 0 or released.returncode != 0:
            raise ScoredProviderError("could not release measurement reservation")

    def run_guest(self, argv: Sequence[str]) -> GuestCommandOutput:
        if not argv:
            raise ValueError("guest probe command must not be empty")
        result = self._invoke(("machine", "ssh", self.machine_name, "--", *argv))
        return GuestCommandOutput(
            result.returncode,
            result.stdout.decode("utf-8", errors="replace"),
            result.stderr.decode("utf-8", errors="replace"),
        )

    def guest_podman_info(self) -> GuestCommandOutput:
        return self.run_guest(("sudo", "podman", "info", "--format", "json"))

    def podman_versions(self) -> tuple[str, str]:
        value = _mapping(
            _json(self._invoke_scored(("version", "--format", "json")), "Podman version"),
            "Podman version",
        )
        client = value.get("Client")
        server = value.get("Server")
        client_version = client.get("Version") if isinstance(client, Mapping) else None
        server_version = server.get("Version") if isinstance(server, Mapping) else None
        if not isinstance(client_version, str) or not isinstance(server_version, str):
            raise ScoredProviderError("Podman client/server versions are missing")
        return client_version, server_version

    def machine_identity(self) -> tuple[str, str]:
        inspection = self.inspect_vm()
        return inspection.vm_id, inspection.provider_version

    def inspect_guest(self) -> GuestObservation:
        return GuestProbe(self).probe()

    def execute_in_image(
        self,
        lock: OCIPlatformIdentity,
        argv: Sequence[str],
        cpuset: str,
        *,
        stdin: bytes | None = None,
    ) -> RawRun:
        if lock.execution_profile != "ordinary" or lock.platform != "linux/arm64":
            raise ScoredProviderError(
                "scored execution requires an ordinary linux/arm64 image lock"
            )
        if not argv or not cpuset:
            raise ValueError("scored image execution requires argv and a fixed cpuset")
        interactive = ("--interactive",) if stdin is not None else ()
        result = self._invoke_scored(
            (
                "run",
                "--rm",
                *interactive,
                "--network=none",
                "--platform",
                "linux/arm64",
                "--cpuset-cpus",
                cpuset,
                lock.image_reference,
                *argv,
            ),
            stdin,
        )
        return RawRun(
            (
                *self._command,
                "--connection",
                f"{self.machine_name}-root",
                "run",
                lock.image_reference,
                *argv,
            ),
            result.returncode,
            result.stdout,
            result.stderr,
        )
