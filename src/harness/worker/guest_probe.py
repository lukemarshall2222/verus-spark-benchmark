"""Strict Linux guest probes executed through the scored Podman machine."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from harness.canonical import CanonicalValue


class GuestProbeError(RuntimeError):
    """Raised when a required guest fact is unavailable or contradictory."""


@dataclass(frozen=True, slots=True)
class GuestCommandOutput:
    returncode: int
    stdout: str
    stderr: str = ""


class GuestCommandRunner(Protocol):
    def run_guest(self, argv: Sequence[str]) -> GuestCommandOutput: ...

    def guest_podman_info(self) -> GuestCommandOutput: ...

    def podman_versions(self) -> tuple[str, str]: ...

    def machine_identity(self) -> tuple[str, str]: ...


@dataclass(frozen=True, slots=True)
class GuestObservation:
    podman_client_version: str
    podman_server_version: str
    provider: str
    provider_version: str
    vm_id: str
    guest_machine_id: str
    guest_kernel: str
    guest_os: str
    guest_architecture: str
    virtualization_mode: str
    emulation_mode: str
    allocated_cpu_count: int
    allocated_memory_bytes: int
    cgroup_version: str
    cgroup_mode: str
    delegated_cgroup_confirmed: bool
    effective_cpuset: str
    measurement_job_exclusive: bool
    supported_oci_platforms: frozenset[str]

    def podman_fields(self) -> dict[str, CanonicalValue]:
        return {
            "client_version": self.podman_client_version,
            "server_version": self.podman_server_version,
            "provider": self.provider,
            "provider_version": self.provider_version,
        }

    def guest_fields(self) -> dict[str, CanonicalValue]:
        return {
            "vm_id": self.vm_id,
            "machine_id": self.guest_machine_id,
            "kernel": self.guest_kernel,
            "operating_system": self.guest_os,
            "architecture": self.guest_architecture,
            "virtualization_mode": self.virtualization_mode,
            "emulation_mode": self.emulation_mode,
        }

    def worker_run_fields(self) -> dict[str, CanonicalValue]:
        return {
            **self.podman_fields(),
            **self.guest_fields(),
            "allocated_cpu_count": self.allocated_cpu_count,
            "allocated_memory_bytes": self.allocated_memory_bytes,
            "cgroup_version": self.cgroup_version,
            "cgroup_mode": self.cgroup_mode,
            "delegated_cgroup_confirmed": self.delegated_cgroup_confirmed,
            "fixed_cpuset": self.effective_cpuset,
            "measurement_job_exclusive": self.measurement_job_exclusive,
        }


def _required(runner: GuestCommandRunner, argv: Sequence[str], subject: str) -> str:
    result = runner.run_guest(argv)
    value = result.stdout.strip()
    if result.returncode != 0 or not value:
        raise GuestProbeError(f"{subject} probe failed: {result.stderr.strip() or 'no output'}")
    return value


def _os_release(content: str) -> str:
    values: dict[str, str] = {}
    for line in content.splitlines():
        key, separator, value = line.partition("=")
        if separator:
            values[key] = value.strip().strip('"')
    name = values.get("ID") or values.get("NAME")
    version = values.get("VERSION_ID") or values.get("VERSION")
    if not name or not version:
        raise GuestProbeError("/etc/os-release omitted OS identity")
    return f"{name} {version}"


def _memory_bytes(content: str) -> int:
    match = re.search(r"^MemTotal:\s+([0-9]+)\s+kB$", content, re.MULTILINE)
    if match is None:
        raise GuestProbeError("/proc/meminfo omitted MemTotal")
    return int(match.group(1)) * 1024


def _podman_info(content: str) -> tuple[str, bool]:
    try:
        value = json.loads(content)
    except json.JSONDecodeError as error:
        raise GuestProbeError("guest podman info returned malformed JSON") from error
    host = value.get("host") if isinstance(value, Mapping) else None
    if not isinstance(host, Mapping):
        raise GuestProbeError("guest podman info omitted host facts")
    security = host.get("security")
    rootless = security.get("rootless") if isinstance(security, Mapping) else None
    if not isinstance(rootless, bool):
        raise GuestProbeError("guest podman info omitted rootless mode")
    cgroup_version = host.get("cgroupVersion")
    if cgroup_version not in {"v1", "v2"}:
        raise GuestProbeError("guest podman info omitted cgroup version")
    return str(cgroup_version), rootless


class GuestProbe:
    """Read Linux identity and control facts from inside the Podman VM."""

    def __init__(self, runner: GuestCommandRunner) -> None:
        self._runner = runner

    def probe(self) -> GuestObservation:
        client_version, server_version = self._runner.podman_versions()
        vm_id, provider_version = self._runner.machine_identity()
        kernel = _required(self._runner, ("uname", "-r"), "guest kernel")
        architecture = _required(self._runner, ("uname", "-m"), "guest architecture")
        normalized_arch = {"aarch64": "arm64", "x86_64": "amd64"}.get(architecture, architecture)
        guest_os = _os_release(_required(self._runner, ("cat", "/etc/os-release"), "guest OS"))
        machine_id = _required(self._runner, ("cat", "/etc/machine-id"), "guest machine-id")
        cpus_text = _required(
            self._runner, ("getconf", "_NPROCESSORS_ONLN"), "guest CPU allocation"
        )
        try:
            cpus = int(cpus_text)
        except ValueError as error:
            raise GuestProbeError("guest CPU allocation is not an integer") from error
        if cpus < 1:
            raise GuestProbeError("guest CPU allocation must be positive")
        memory = _memory_bytes(
            _required(self._runner, ("cat", "/proc/meminfo"), "guest memory allocation")
        )
        filesystem = _required(
            self._runner,
            ("stat", "-fc", "%T", "/sys/fs/cgroup"),
            "guest cgroup filesystem",
        )
        if filesystem != "cgroup2fs":
            raise GuestProbeError(f"guest does not use cgroup v2: {filesystem!r}")
        podman_info = self._runner.guest_podman_info()
        if podman_info.returncode != 0 or not podman_info.stdout.strip():
            raise GuestProbeError(
                "guest Podman probe failed: "
                + (podman_info.stderr.strip() or "no output")
            )
        cgroup_version, rootless = _podman_info(podman_info.stdout)
        if cgroup_version != "v2":
            raise GuestProbeError("guest Podman is not using cgroup v2")
        cpuset = _required(
            self._runner,
            ("cat", "/sys/fs/cgroup/cpuset.cpus.effective"),
            "guest effective cpuset",
        )
        virtualization = _required(
            self._runner, ("systemd-detect-virt",), "guest virtualization mode"
        )
        active_jobs = _required(
            self._runner,
            (
                "sh",
                "-c",
                (
                    "test -d /run/harness-measurements && "
                    "find /run/harness-measurements -mindepth 1 -maxdepth 1 "
                    "-type d | wc -l || echo 0"
                ),
            ),
            "measurement-job exclusivity",
        )
        try:
            job_count = int(active_jobs)
        except ValueError as error:
            raise GuestProbeError("measurement-job count is not an integer") from error
        if not all((client_version, server_version, vm_id, provider_version, machine_id, cpuset)):
            raise GuestProbeError("guest/provider identity contains an empty fact")
        emulation = "none" if normalized_arch == "arm64" else "active"
        cgroup_mode = "delegated" if rootless else "rootful"
        return GuestObservation(
            podman_client_version=client_version,
            podman_server_version=server_version,
            provider="podman-machine-libkrun",
            provider_version=provider_version,
            vm_id=vm_id,
            guest_machine_id=machine_id,
            guest_kernel=kernel,
            guest_os=guest_os,
            guest_architecture=normalized_arch,
            virtualization_mode=virtualization,
            emulation_mode=emulation,
            allocated_cpu_count=cpus,
            allocated_memory_bytes=memory,
            cgroup_version="v2",
            cgroup_mode=cgroup_mode,
            delegated_cgroup_confirmed=False,
            effective_cpuset=cpuset,
            measurement_job_exclusive=job_count == 0,
            supported_oci_platforms=frozenset({f"linux/{normalized_arch}"}),
        )
