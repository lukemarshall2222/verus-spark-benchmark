"""Controller-to-Linux-worker execution boundary for development confirmation."""

from __future__ import annotations

import json
import platform as host_platform
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from harness.development.platforms import OCIPlatformIdentity


class DevelopmentProviderError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class ControllerObservation:
    operating_system: str
    architecture: str


@dataclass(frozen=True, slots=True)
class WorkerInspection:
    provider: str
    provider_version: str
    guest_kernel: str
    guest_os: str
    guest_architecture: str
    virtualization_mode: str
    emulation_mode: str
    allocated_cpu_count: int
    allocated_memory_bytes: int
    cgroup_version: str
    supported_oci_platforms: frozenset[str]


@dataclass(frozen=True, slots=True)
class RawRun:
    argv: tuple[str, ...]
    returncode: int
    stdout: bytes
    stderr: bytes


class DevelopmentWorkerProvider(Protocol):
    def inspect(self) -> WorkerInspection: ...
    def connect(self) -> str: ...
    def execute_in_image(
        self, lock: OCIPlatformIdentity, argv: Sequence[str], *, stdin: bytes | None = None
    ) -> RawRun: ...


def controller_observation() -> ControllerObservation:
    return ControllerObservation(host_platform.system().lower(), host_platform.machine().lower())


def _run(argv: Sequence[str], *, stdin: bytes | None = None) -> RawRun:
    try:
        result = subprocess.run(tuple(argv), input=stdin, check=False, capture_output=True)
    except OSError as error:
        raise DevelopmentProviderError(f"could not execute provider command: {error}") from error
    return RawRun(tuple(argv), result.returncode, result.stdout, result.stderr)


def _json_command(argv: Sequence[str], subject: str) -> Mapping[str, object]:
    result = _run(argv)
    if result.returncode != 0:
        raise DevelopmentProviderError(
            f"{subject} failed: {result.stderr.decode(errors='replace').strip()}"
        )
    try:
        value = json.loads(result.stdout)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise DevelopmentProviderError(f"malformed {subject} JSON") from error
    if not isinstance(value, Mapping):
        raise DevelopmentProviderError(f"{subject} JSON must be an object")
    return value


class PodmanMachineProvider:
    """Use Podman's remote client; all inspected host facts come from its Linux server."""

    def __init__(self, command: Sequence[str] = ("podman",)) -> None:
        if not command:
            raise ValueError("Podman command must not be empty")
        self._command = tuple(command)

    def inspect(self) -> WorkerInspection:
        version = _json_command((*self._command, "version", "--format", "json"), "Podman version")
        info = _json_command((*self._command, "info", "--format", "json"), "Podman guest info")
        server = version.get("Server")
        host = info.get("host")
        if not isinstance(server, Mapping) or not isinstance(host, Mapping):
            raise DevelopmentProviderError("Podman JSON lacks Linux server or host facts")
        os_name = str(host.get("os", ""))
        architecture = str(host.get("arch", ""))
        if os_name != "linux" or not architecture:
            raise DevelopmentProviderError("provider is not connected to a Linux guest")
        distribution = host.get("distribution")
        if not isinstance(distribution, Mapping):
            raise DevelopmentProviderError("Podman guest distribution is missing")
        cgroup = str(host.get("cgroupVersion", ""))
        cpus = host.get("cpus")
        memory = host.get("memTotal")
        kernel = str(host.get("kernel", ""))
        provider_version = str(server.get("Version", ""))
        if (
            not provider_version
            or not kernel
            or cgroup not in {"v1", "v2"}
            or isinstance(cpus, bool)
            or not isinstance(cpus, int)
            or cpus < 1
            or isinstance(memory, bool)
            or not isinstance(memory, int)
            or memory < 1
        ):
            raise DevelopmentProviderError("Podman guest facts are incomplete")
        native_arch = {"aarch64": "arm64", "x86_64": "amd64"}.get(architecture, architecture)
        platforms = {f"linux/{native_arch}"}
        emulated = host.get("emulatedArchitectures", ())
        if isinstance(emulated, Sequence) and not isinstance(emulated, (str, bytes)):
            platforms.update(str(item) for item in emulated if str(item).startswith("linux/"))
        return WorkerInspection(
            provider="podman-machine",
            provider_version=provider_version,
            guest_kernel=kernel,
            guest_os=(
                f"{distribution.get('distribution', '')} {distribution.get('version', '')}"
            ).strip(),
            guest_architecture=architecture,
            virtualization_mode="podman-machine",
            emulation_mode="available" if len(platforms) > 1 else "none",
            allocated_cpu_count=cpus,
            allocated_memory_bytes=memory,
            cgroup_version=cgroup,
            supported_oci_platforms=frozenset(platforms),
        )

    def connect(self) -> str:
        inspection = self.inspect()
        return f"{inspection.provider}:{inspection.guest_architecture}"

    def execute_in_image(
        self, lock: OCIPlatformIdentity, argv: Sequence[str], *, stdin: bytes | None = None
    ) -> RawRun:
        if not argv:
            raise ValueError("container argv must not be empty")
        inspection = self.inspect()
        if lock.platform not in inspection.supported_oci_platforms:
            raise DevelopmentProviderError(f"Linux guest does not support {lock.platform}")
        return _run(
            (
                *self._command,
                "run",
                "--rm",
                "--network=none",
                "--platform",
                lock.platform,
                lock.image_reference,
                *argv,
            ),
            stdin=stdin,
        )


class RemoteLinuxProvider(PodmanMachineProvider):
    """Run the same provider protocol through a fixed SSH endpoint."""

    def __init__(self, host: str, *, ssh_command: str = "ssh") -> None:
        if not host or host.startswith("-") or any(character.isspace() for character in host):
            raise ValueError("remote worker host must be a non-option SSH target")
        super().__init__((ssh_command, host, "podman"))
        self._host = host

    def connect(self) -> str:
        self.inspect()
        return f"remote-linux:{self._host}"
