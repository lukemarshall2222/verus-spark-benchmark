"""Fail-closed verification of a container's network namespace."""

from __future__ import annotations

import ipaddress
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from harness.runner.podman import CommandResult, Container


@dataclass(frozen=True, slots=True)
class NetworkSnapshot:
    default_routes: tuple[str, ...]
    reachable_non_loopback: tuple[str, ...]
    errors: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class NetworkIsolationResult:
    isolated: bool
    default_routes: tuple[str, ...] = ()
    reachable_non_loopback: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()

    @property
    def refusal_message(self) -> str | None:
        return None if self.isolated else "network could not be disabled"


class NetworkProbe(Protocol):
    def snapshot(self, container: Container | str) -> NetworkSnapshot: ...


class NamespaceCommandRunner(Protocol):
    def __call__(self, argv: Sequence[str]) -> CommandResult: ...


def _route_description(route: Mapping[str, object]) -> str:
    destination = route.get("dst", "default")
    device = route.get("dev", "unknown")
    gateway = route.get("gateway")
    suffix = f" via {gateway}" if isinstance(gateway, str) else ""
    return f"{destination}{suffix} dev {device}"


def _is_non_loopback_destination(destination: str) -> bool:
    if destination == "default":
        return True
    try:
        network = ipaddress.ip_network(destination, strict=False)
    except ValueError:
        return True
    return not network.is_loopback


class LinuxNamespaceNetworkProbe:
    """Inspect routes and addresses through rootful ``nsenter``.

    Probe commands are infrastructure checks, not processes of the benchmark
    run. Any unavailable or malformed observation fails isolation verification.
    """

    def __init__(
        self,
        pid_lookup: Callable[[Container | str], int],
        command_runner: NamespaceCommandRunner,
    ) -> None:
        self._pid_lookup = pid_lookup
        self._command_runner = command_runner

    def _ip_json(self, pid: int, arguments: Sequence[str]) -> list[object]:
        result = self._command_runner(
            ("nsenter", "--target", str(pid), "--net", "ip", "--json", *arguments)
        )
        if result.returncode != 0:
            detail = result.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(detail or "namespace ip probe failed")
        value = json.loads(result.stdout)
        if not isinstance(value, list):
            raise ValueError("namespace ip probe returned a non-list value")
        return value

    def snapshot(self, container: Container | str) -> NetworkSnapshot:
        try:
            pid = self._pid_lookup(container)
            route_values = self._ip_json(pid, ("route", "show", "table", "all"))
            address_values = self._ip_json(pid, ("address", "show"))
        except (OSError, RuntimeError, ValueError, json.JSONDecodeError) as error:
            return NetworkSnapshot((), (), (str(error),))

        defaults: list[str] = []
        reachable: list[str] = []
        for value in route_values:
            if not isinstance(value, dict):
                return NetworkSnapshot((), (), ("route probe contained a non-object",))
            route = value
            destination = route.get("dst", "default")
            route_type = route.get("type", "unicast")
            device = route.get("dev")
            if not isinstance(destination, str):
                return NetworkSnapshot((), (), ("route destination was not a string",))
            description = _route_description(route)
            if destination == "default":
                defaults.append(description)
            if (
                route_type == "unicast"
                and device != "lo"
                and _is_non_loopback_destination(destination)
            ):
                reachable.append(description)

        for value in address_values:
            if not isinstance(value, dict):
                return NetworkSnapshot((), (), ("address probe contained a non-object",))
            if value.get("ifname") == "lo":
                continue
            addresses = value.get("addr_info", [])
            if not isinstance(addresses, list):
                return NetworkSnapshot((), (), ("addr_info was not a list",))
            for address in addresses:
                if not isinstance(address, dict):
                    return NetworkSnapshot((), (), ("address entry was not an object",))
                local = address.get("local")
                scope = address.get("scope")
                if isinstance(local, str) and scope != "host":
                    try:
                        if not ipaddress.ip_address(local).is_loopback:
                            reachable.append(f"address {local} on {value.get('ifname', 'unknown')}")
                    except ValueError:
                        reachable.append(f"invalid address {local}")

        return NetworkSnapshot(tuple(defaults), tuple(sorted(set(reachable))))


def verify_isolation(
    container: Container | str,
    probe: NetworkProbe,
) -> NetworkIsolationResult:
    """Confirm that *container* has no default or non-loopback network path."""

    try:
        snapshot = probe.snapshot(container)
    except Exception as error:  # probes are a trust boundary and must fail closed
        return NetworkIsolationResult(False, errors=(f"network probe failed: {error}",))
    isolated = not (snapshot.default_routes or snapshot.reachable_non_loopback or snapshot.errors)
    return NetworkIsolationResult(
        isolated,
        snapshot.default_routes,
        snapshot.reachable_non_loopback,
        snapshot.errors,
    )
