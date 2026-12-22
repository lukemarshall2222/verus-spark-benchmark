"""A small, injectable Podman execution boundary.

The executor accepts only digest-qualified OCI references and places every new
container in Podman's ``none`` network mode.  Higher Runner layers can create a
container, verify its network namespace, and only then call :meth:`exec` for a
Tool, Solver, compiler, or test process.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Protocol

_IMAGE_REFERENCE = re.compile(r"^[^@\s]+@sha256:[0-9a-f]{64}$")


class PodmanError(RuntimeError):
    """Raised when Podman cannot perform a requested operation safely."""


@dataclass(frozen=True, slots=True)
class CommandResult:
    returncode: int
    stdout: bytes = b""
    stderr: bytes = b""


class CommandRunner(Protocol):
    def __call__(
        self,
        argv: Sequence[str],
        stdin: bytes | None = None,
        timeout_seconds: int | None = None,
    ) -> CommandResult: ...


@dataclass(frozen=True, slots=True)
class Mount:
    source: Path
    target: str
    read_only: bool = True


@dataclass(frozen=True, slots=True)
class Container:
    container_id: str
    image: str


@dataclass(frozen=True, slots=True)
class ImageStatus:
    expected_reference: str
    present: bool
    actual_references: tuple[str, ...]
    detail: str | None = None


def validate_image_reference(image: str) -> str:
    """Return *image* when it is an OCI name pinned by a SHA-256 digest."""

    if not _IMAGE_REFERENCE.fullmatch(image):
        raise ValueError("container image must use name@sha256:<64 lowercase hex digits>")
    return image


def _default_runner(
    argv: Sequence[str],
    stdin: bytes | None = None,
    timeout_seconds: int | None = None,
) -> CommandResult:
    try:
        completed = subprocess.run(
            tuple(argv),
            input=stdin,
            capture_output=True,
            check=False,
            timeout=timeout_seconds,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise PodmanError(f"could not execute {argv[0]!r}: {error}") from error
    return CommandResult(completed.returncode, completed.stdout, completed.stderr)


def _mount_argument(mount: Mount) -> str:
    target = PurePosixPath(mount.target)
    if not target.is_absolute() or ".." in target.parts:
        raise ValueError(f"container mount target must be absolute: {mount.target!r}")
    source = mount.source.resolve(strict=False)
    options = ["type=bind", f"src={source}", f"dst={target.as_posix()}"]
    if mount.read_only:
        options.append("ro=true")
    return ",".join(options)


def _cpuset_value(cpuset: Sequence[int] | None) -> str | None:
    if cpuset is None:
        return None
    values = tuple(cpuset)
    if not values or any(isinstance(core, bool) or core < 0 for core in values):
        raise ValueError("cpuset must contain non-negative CPU identifiers")
    if len(set(values)) != len(values):
        raise ValueError("cpuset contains duplicate CPU identifiers")
    return ",".join(str(core) for core in values)


class PodmanExecutor:
    """Execute digest-pinned images through Podman.

    ``rootful`` records the operating mode expected by the caller. Measurement
    hosts call :meth:`require_rootful` before creating a container. Participant
    environments may use rootless mode because they do not run timed hardware-
    class measurements.
    """

    def __init__(
        self,
        *,
        runner: CommandRunner = _default_runner,
        podman_command: Sequence[str] = ("podman",),
        rootful: bool = False,
        effective_uid: Callable[[], int] = os.geteuid,
        proc_root: Path = Path("/proc"),
    ) -> None:
        if not podman_command:
            raise ValueError("podman_command must not be empty")
        self._runner = runner
        self._command = tuple(podman_command)
        self.rootful = rootful
        self._effective_uid = effective_uid
        self._proc_root = proc_root

    def _invoke(
        self,
        arguments: Sequence[str],
        *,
        stdin: bytes | None = None,
        timeout_seconds: int | None = None,
    ) -> CommandResult:
        return self._runner((*self._command, *arguments), stdin, timeout_seconds)

    @staticmethod
    def _raise_for_failure(operation: str, result: CommandResult) -> None:
        if result.returncode != 0:
            detail = result.stderr.decode("utf-8", errors="replace").strip()
            raise PodmanError(f"Podman {operation} failed: {detail or 'unknown error'}")

    def require_rootful(self) -> None:
        """Reject a measurement-host executor that is not actually rootful."""

        if not self.rootful or self._effective_uid() != 0:
            raise PodmanError("measurement containers require rootful Podman")

    def image_status(self, image: str) -> ImageStatus:
        """Inspect an image and require the exact pinned reference to be present."""

        expected = validate_image_reference(image)
        result = self._invoke(("image", "inspect", "--format", "{{json .RepoDigests}}", expected))
        if result.returncode != 0:
            detail = result.stderr.decode("utf-8", errors="replace").strip() or None
            return ImageStatus(expected, False, (), detail)
        try:
            decoded = json.loads(result.stdout)
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            return ImageStatus(expected, False, (), f"invalid inspect output: {error}")
        if not isinstance(decoded, list) or not all(isinstance(item, str) for item in decoded):
            return ImageStatus(expected, False, (), "inspect output did not contain RepoDigests")
        references = tuple(sorted(set(decoded)))
        return ImageStatus(expected, expected in references, references)

    def image_present(self, image: str) -> bool:
        return self.image_status(image).present

    def _container_options(
        self,
        mounts: Sequence[Mount],
        cpuset: Sequence[int] | None,
        platform: str | None,
    ) -> list[str]:
        options = ["--network=none"]
        if platform is not None:
            if not re.fullmatch(r"linux/(?:arm64|amd64)(?:/[A-Za-z0-9_.-]+)?", platform):
                raise ValueError(f"unsupported Linux OCI platform: {platform!r}")
            options.extend(("--platform", platform))
        cpus = _cpuset_value(cpuset)
        if cpus is not None:
            options.extend(("--cpuset-cpus", cpus))
        for mount in mounts:
            options.extend(("--mount", _mount_argument(mount)))
        return options

    def create(
        self,
        image: str,
        mounts: Sequence[Mount] = (),
        cpuset: Sequence[int] | None = None,
        *,
        platform: str | None = None,
        measurement_host: bool = False,
    ) -> Container:
        """Create and start an isolated container for later verified execution."""

        reference = validate_image_reference(image)
        if measurement_host:
            self.require_rootful()
            if platform != "linux/arm64" or cpuset is None:
                raise PodmanError(
                    "scored measurement containers require native linux/arm64 and a fixed cpuset"
                )
        result = self._invoke(
            (
                "create",
                *self._container_options(mounts, cpuset, platform),
                reference,
                "sleep",
                "infinity",
            )
        )
        self._raise_for_failure("create", result)
        identifier = result.stdout.decode("utf-8", errors="strict").strip()
        if not identifier:
            raise PodmanError("Podman create returned no container identifier")
        started = self._invoke(("start", identifier))
        self._raise_for_failure("start", started)
        return Container(identifier, reference)

    def run(
        self,
        image: str,
        argv: Sequence[str],
        mounts: Sequence[Mount] = (),
        cpuset: Sequence[int] | None = None,
        *,
        environment: Mapping[str, str] | None = None,
        stdin: bytes | None = None,
        timeout_seconds: int | None = None,
        platform: str | None = None,
        measurement_host: bool = False,
    ) -> CommandResult:
        """Run one process in a new, network-disabled container."""

        reference = validate_image_reference(image)
        if not argv:
            raise ValueError("container argv must not be empty")
        if measurement_host:
            self.require_rootful()
            if platform != "linux/arm64" or cpuset is None:
                raise PodmanError(
                    "scored measurement containers require native linux/arm64 and a fixed cpuset"
                )
        options = ["run", "--rm", *self._container_options(mounts, cpuset, platform)]
        for key, value in sorted((environment or {}).items()):
            if not key or "=" in key or "\x00" in key + value:
                raise ValueError(f"invalid container environment entry: {key!r}")
            options.extend(("--env", f"{key}={value}"))
        return self._invoke(
            (*options, reference, *argv),
            stdin=stdin,
            timeout_seconds=timeout_seconds,
        )

    def exec(
        self,
        container: Container | str,
        argv: Sequence[str],
        *,
        environment: Mapping[str, str] | None = None,
        stdin: bytes | None = None,
        timeout_seconds: int | None = None,
    ) -> CommandResult:
        """Execute a process in an already isolated running container."""

        if not argv:
            raise ValueError("container argv must not be empty")
        identifier = container.container_id if isinstance(container, Container) else container
        if not identifier or identifier.startswith("-"):
            raise ValueError("invalid container identifier")
        arguments = ["exec"]
        for key, value in sorted((environment or {}).items()):
            if not key or "=" in key or "\x00" in key + value:
                raise ValueError(f"invalid container environment entry: {key!r}")
            arguments.extend(("--env", f"{key}={value}"))
        arguments.extend((identifier, *argv))
        return self._invoke(arguments, stdin=stdin, timeout_seconds=timeout_seconds)

    def stop(self, container: Container | str) -> None:
        identifier = container.container_id if isinstance(container, Container) else container
        result = self._invoke(("rm", "--force", identifier))
        self._raise_for_failure("remove", result)

    def container_pid(self, container: Container | str) -> int:
        identifier = container.container_id if isinstance(container, Container) else container
        result = self._invoke(("inspect", "--format", "{{.State.Pid}}", identifier))
        self._raise_for_failure("inspect", result)
        try:
            pid = int(result.stdout.strip())
        except ValueError as error:
            raise PodmanError("Podman inspect returned an invalid container PID") from error
        if pid < 1:
            raise PodmanError("container does not have a running process")
        return pid

    def cgroup_path(self, container: Container | str) -> Path:
        """Discover the unified cgroup-v2 path of a running container."""

        pid = self.container_pid(container)
        try:
            lines = (self._proc_root / str(pid) / "cgroup").read_text(encoding="utf-8").splitlines()
        except OSError as error:
            raise PodmanError(f"could not read container cgroup membership: {error}") from error
        for line in lines:
            hierarchy, controllers, path = line.split(":", 2)
            if hierarchy == "0" and controllers == "":
                if not path.startswith("/"):
                    raise PodmanError("container cgroup-v2 path is not absolute")
                return Path("/sys/fs/cgroup") / path.removeprefix("/")
        raise PodmanError("container has no unified cgroup-v2 membership")
