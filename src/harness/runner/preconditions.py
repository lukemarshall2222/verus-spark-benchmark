"""Pure precondition assembly and append-only refusal recording."""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Protocol, cast

from harness.canonical import CanonicalValue
from harness.config.model import Config
from harness.corpus.model import AcceptedTaskVersion, Condition, Corpus
from harness.development.platforms import ImageLockError
from harness.ids import uuid7
from harness.records import RefusalEntry, record_to_dict
from harness.runner.hardware import HardwareCheckResult, check_host, hardware_classes
from harness.runner.network import NetworkIsolationResult
from harness.runner.podman import ImageStatus, PodmanExecutor, validate_image_reference
from harness.worker.platforms import select_scored_image_lock


class ImageProbe(Protocol):
    def image_status(self, image: str) -> ImageStatus: ...


class RepositoryProbe(Protocol):
    def uncommitted_changes(self, directory: str) -> tuple[str, ...]: ...


class RefusalStore(Protocol):
    def append(self, record: Mapping[str, object]) -> str: ...


@dataclass(frozen=True, slots=True)
class RefusalReason:
    code: str
    message: str
    details: Mapping[str, CanonicalValue] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class RunRequest:
    """The fields needed to decide whether any run process may start."""

    run_kind: str
    tool: str | None = None
    task_id: str | None = None
    task_version: int | None = None
    condition: str = Condition.PRIMARY.value
    participant_id: str | None = None
    requested_at_ms: int | None = None
    participant_invocation: bool = False
    reproduction: bool = False
    solver_version_change: bool = False
    baseline_language: str | None = None
    recorded_image: str | None = None
    supplied_prover_settings: Mapping[str, object] = field(default_factory=dict)
    repository: RepositoryProbe | None = None
    network_container: str | None = None
    execution_profile: str = "ordinary"
    image_role: str = "tool"

    def log_value(self) -> dict[str, CanonicalValue]:
        value: dict[str, CanonicalValue] = {
            "run_kind": self.run_kind,
            "condition": self.condition,
            "participant_invocation": self.participant_invocation,
            "reproduction": self.reproduction,
            "solver_version_change": self.solver_version_change,
            "execution_profile": self.execution_profile,
            "image_role": self.image_role,
        }
        optional: dict[str, str | int | None] = {
            "tool": self.tool,
            "task_id": self.task_id,
            "task_version": self.task_version,
            "participant_id": self.participant_id,
            "requested_at_ms": self.requested_at_ms,
            "baseline_language": self.baseline_language,
            "recorded_image": self.recorded_image,
            "network_container": self.network_container,
        }
        value.update({key: item for key, item in optional.items() if item is not None})
        if self.supplied_prover_settings:
            value["supplied_prover_settings"] = {
                str(key): _canonical_scalar(item)
                for key, item in self.supplied_prover_settings.items()
            }
        return value


@dataclass(frozen=True, slots=True)
class PreconditionProbes:
    images: ImageProbe = field(default_factory=PodmanExecutor)
    hardware: Callable[[Config], HardwareCheckResult] = check_host
    network: Callable[[str], NetworkIsolationResult] | None = None


def _canonical_scalar(value: object) -> CanonicalValue:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, (list, tuple)):
        return [_canonical_scalar(item) for item in value]
    if isinstance(value, Mapping):
        return {str(key): _canonical_scalar(item) for key, item in value.items()}
    return repr(value)


def _mapping(value: object) -> Mapping[str, object]:
    return cast(Mapping[str, object], value) if isinstance(value, Mapping) else {}


def _required_image(request: RunRequest, cfg: Config) -> tuple[str | None, str]:
    if request.reproduction:
        return request.recorded_image, "original Run_Record"
    images = _mapping(cfg.raw.get("images"))
    if request.solver_version_change:
        value = images.get("alternate_solver")
        return value if isinstance(value, str) else None, "alternate-Solver image"
    if request.baseline_language == "c":
        value = images.get("baseline_c")
        return value if isinstance(value, str) else None, "C baseline image"
    if request.baseline_language == "rust":
        value = images.get("verus")
        return value if isinstance(value, str) else None, "plain Rust baseline image"
    value = images.get(request.tool or "")
    return value if isinstance(value, str) else None, f"{request.tool or 'Tool'} image"


def _scored_lock_key(request: RunRequest) -> tuple[str, str]:
    if request.solver_version_change:
        return request.tool or "", "alternate_solver"
    if request.baseline_language == "c":
        return "baseline", "baseline"
    if request.baseline_language == "rust":
        return "verus", "baseline"
    return request.tool or "", request.image_role


def _run_limit_key(request: RunRequest) -> str:
    if request.participant_invocation:
        return "participant_invocation_ms"
    normalized = request.run_kind.casefold().replace("-", "_").replace(" ", "_")
    aliases = {
        "verification": "verification_run_ms",
        "verification_run": "verification_run_ms",
        "test_vector": "test_vector_ms",
        "test_vector_execution": "test_vector_ms",
        "mutated": "mutated_run_ms",
        "mutated_run": "mutated_run_ms",
        "performance": "performance_run_ms",
        "performance_run": "performance_run_ms",
        "reproduction": "reproduction_run_ms",
        "reproduction_run": "reproduction_run_ms",
    }
    return aliases.get(normalized, f"{normalized}_ms")


def _task_version(request: RunRequest, corpus: Corpus) -> AcceptedTaskVersion | None:
    if request.task_id is None:
        return None
    try:
        return corpus.task(request.task_id, request.task_version)
    except (KeyError, IndexError):
        return None


def _study_phase_reasons(request: RunRequest, cfg: Config, at_ms: int) -> list[RefusalReason]:
    reasons: list[RefusalReason] = []
    phases = _mapping(cfg.raw.get("study_phases"))
    if request.participant_id is not None:
        participants = _mapping(phases.get("participants"))
        raw_phase = participants.get(request.participant_id)
        values = tuple(raw_phase) if isinstance(raw_phase, (list, tuple)) else (raw_phase,)
        matches = tuple(item for item in values if item in {"pilot", "main"})
        if len(matches) != 1:
            state = "missing" if not matches else "duplicated"
            reasons.append(
                RefusalReason(
                    "study_phase",
                    f"Participant {request.participant_id} has a {state} Study_Phase",
                    {"participant_id": request.participant_id, "match_count": len(matches)},
                )
            )
        return reasons

    periods = phases.get("ownerless_periods")
    matching_periods = 0
    if isinstance(periods, list):
        for item in periods:
            period = _mapping(item)
            start = period.get("start_ms")
            end = period.get("end_ms")
            if (
                isinstance(start, int)
                and not isinstance(start, bool)
                and start <= at_ms
                and (
                    end is None
                    or (isinstance(end, int) and not isinstance(end, bool) and at_ms < end)
                )
            ):
                matching_periods += 1
    if matching_periods != 1:
        state = "no period" if matching_periods == 0 else "more than one period"
        reasons.append(
            RefusalReason(
                "study_phase",
                f"{state} contains ownerless run time {at_ms}",
                {"requested_at_ms": at_ms, "match_count": matching_periods},
            )
        )
    return reasons


def _hardware_reason(result: HardwareCheckResult) -> RefusalReason:
    failures: list[CanonicalValue] = []
    for item in result.failures:
        failure: dict[str, CanonicalValue] = {
            "attribute": item.name,
            "declared": _canonical_scalar(item.declared),
            "observed": _canonical_scalar(item.observed),
        }
        if item.error is not None:
            failure["error"] = item.error
        failures.append(failure)
    hardware_id = result.hardware_id or "unknown"
    return RefusalReason(
        "hardware_class_mismatch",
        (
            f"host {hardware_id} does not match Hardware_Class "
            f"{result.hardware_class}: "
            + "; ".join(
                f"{item.name} declared={item.declared!r} observed={item.observed!r}"
                for item in result.failures
            )
        ),
        {
            "hardware_class": result.hardware_class,
            "hardware_id": hardware_id,
            "failures": failures,
        },
    )


def check(
    request: RunRequest,
    cfg: Config,
    corpus: Corpus,
    *,
    probes: PreconditionProbes | None = None,
) -> list[RefusalReason]:
    """Return every applicable refusal reason without starting a process."""

    active_probes = probes or PreconditionProbes()
    reasons: list[RefusalReason] = []
    at_ms = (
        request.requested_at_ms
        if request.requested_at_ms is not None
        else time.time_ns() // 1_000_000
    )

    scored_request = (
        request.execution_profile == "ordinary"
        and not request.reproduction
        and not request.participant_invocation
    )
    image: str | None
    image_role: str
    if scored_request:
        if cfg.scored_hardware_manifest is None or not cfg.scored_hardware_manifest.approved:
            reasons.append(
                RefusalReason(
                    "scored_hardware_manifest",
                    "an approved reviewed Scored_Hardware_Identity_Manifest is required",
                    {"status": cfg.scored_manifest_status},
                )
            )
        tool, image_role = _scored_lock_key(request)
        try:
            lock = select_scored_image_lock(cfg.image_locks, tool, image_role)
        except ImageLockError as error:
            image = None
            reasons.append(
                RefusalReason(
                    "scored_image_lock",
                    f"native linux/arm64 scored image lock is unavailable: {error}",
                    {"tool": tool, "image_role": image_role, "platform": "linux/arm64"},
                )
            )
        else:
            image = lock.image_reference
    else:
        image, image_role = _required_image(request, cfg)
    if image is None:
        if not scored_request:
            reasons.append(
                RefusalReason(
                    "image_not_pinned",
                    f"no Container_Image digest is pinned for the {image_role}",
                    {"image_role": image_role},
                )
            )
    else:
        try:
            validate_image_reference(image)
        except ValueError:
            reasons.append(
                RefusalReason(
                    "image_not_pinned",
                    f"Container_Image for the {image_role} is not digest-pinned: {image}",
                    {"image_role": image_role, "image": image},
                )
            )
        else:
            status = active_probes.images.image_status(image)
            if not status.present:
                actual = list(status.actual_references)
                reasons.append(
                    RefusalReason(
                        "image_unavailable",
                        (
                            f"required image digest {image} is unavailable; "
                            f"actual digests: {actual or 'none'}"
                        ),
                        {
                            "expected_digest": image,
                            "actual_digests": _canonical_scalar(actual),
                        },
                    )
                )

    classes = hardware_classes(cfg)
    if scored_request:
        if len(classes) != 1:
            reasons.append(
                RefusalReason(
                    "hardware_class_count",
                    f"exactly one Hardware_Class is required; found {len(classes)}",
                    {"declared_count": len(classes)},
                )
            )
        else:
            hardware = active_probes.hardware(cfg)
            if not hardware.passed:
                reasons.append(_hardware_reason(hardware))

    runtime_limits = _mapping(cfg.raw.get("runtime_limits"))
    limit_key = _run_limit_key(request)
    limit = runtime_limits.get(limit_key)
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        if request.participant_invocation:
            message = "Participant invocation wall-clock limit is missing"
        else:
            message = f"run-level wall-clock limit is missing for {request.run_kind}"
        reasons.append(RefusalReason("wall_clock_limit", message, {"limit_key": limit_key}))

    if request.supplied_prover_settings:
        supplied = {
            str(key): _canonical_scalar(value)
            for key, value in request.supplied_prover_settings.items()
        }
        reasons.append(
            RefusalReason(
                "supplied_prover_settings",
                "run request supplied Prover_Settings directly: "
                + ", ".join(f"{key}={value!r}" for key, value in supplied.items()),
                {"supplied": supplied},
            )
        )

    task = _task_version(request, corpus)
    condition = Condition.PRIMARY.value if request.participant_invocation else request.condition
    uses_prover_settings = request.participant_invocation or request.run_kind in {
        "verification",
        "verification_run",
        "mutated",
        "mutated_run",
        "reproduction",
        "reproduction_run",
    }
    if uses_prover_settings and request.tool is not None and request.task_id is not None:
        settings = task.definition.prover_settings if task is not None else {}
        tool_settings = settings.get(request.tool, {})
        if condition not in tool_settings:
            version: CanonicalValue = (
                request.task_version if request.task_version is not None else "current"
            )
            reasons.append(
                RefusalReason(
                    "prover_settings_missing",
                    (
                        f"Task {request.task_id} version {version}, Tool {request.tool}, "
                        f"Condition {condition} lacks declared Prover_Settings"
                    ),
                    {
                        "task_id": request.task_id,
                        "task_version": version,
                        "tool": request.tool,
                        "condition": condition,
                    },
                )
            )

        solver_sets = _mapping(cfg.raw.get("solver_sets"))
        tool_sets = _mapping(solver_sets.get(request.tool))
        solver_set = tool_sets.get(condition)
        if not isinstance(solver_set, list) or not solver_set:
            reasons.append(
                RefusalReason(
                    "solver_set_missing",
                    f"Tool {request.tool} and Condition {condition} lack a Solver set",
                    {"tool": request.tool, "condition": condition},
                )
            )
        elif condition == Condition.Z3_ONLY.value and solver_set != ["z3"]:
            reasons.append(
                RefusalReason(
                    "z3_only_solver_set",
                    f"Z3_Only_Condition requires Z3 alone; declared Solver set is {solver_set}",
                    {"declared_solver_set": [_canonical_scalar(item) for item in solver_set]},
                )
            )

    if request.repository is None:
        reasons.append(
            RefusalReason(
                "repository_cleanliness_unknown",
                "Corpus and config working-tree cleanliness could not be checked",
            )
        )
    else:
        for directory in ("corpus", "config"):
            try:
                changes = request.repository.uncommitted_changes(directory)
            except (OSError, RuntimeError, ValueError) as error:
                reasons.append(
                    RefusalReason(
                        "repository_cleanliness_unknown",
                        f"could not check uncommitted {directory} changes: {error}",
                        {"directory": directory},
                    )
                )
                continue
            if changes:
                reasons.append(
                    RefusalReason(
                        "uncommitted_changes",
                        f"uncommitted {directory} changes: {', '.join(changes)}",
                        {"directory": directory, "changes": list(changes)},
                    )
                )

    reasons.extend(_study_phase_reasons(request, cfg, at_ms))

    if request.network_container is not None:
        if active_probes.network is None:
            network = NetworkIsolationResult(False, errors=("network probe is unavailable",))
        else:
            try:
                network = active_probes.network(request.network_container)
            except (OSError, RuntimeError, ValueError) as error:
                network = NetworkIsolationResult(False, errors=(str(error),))
        if not network.isolated:
            reasons.append(
                RefusalReason(
                    "network_isolation",
                    "network could not be disabled",
                    {
                        "default_routes": list(network.default_routes),
                        "reachable_non_loopback": list(network.reachable_non_loopback),
                        "errors": list(network.errors),
                    },
                )
            )

    return reasons


def refuse(
    request: RunRequest,
    reasons: list[RefusalReason],
    store: RefusalStore,
    *,
    now_ms: int | None = None,
) -> RefusalEntry:
    """Append one Refusal_Log entry and return the immutable submitted value."""

    if not reasons:
        raise ValueError("a refusal must contain at least one reason")
    timestamp = now_ms if now_ms is not None else time.time_ns() // 1_000_000
    payload: dict[str, CanonicalValue] = {
        "request": request.log_value(),
        "refusal_time": timestamp,
        "reasons": [reason.message for reason in reasons],
        "reason_details": [
            {"code": reason.code, "message": reason.message, "details": dict(reason.details)}
            for reason in reasons
        ],
    }
    entry = RefusalEntry(
        record_id=str(uuid7()),
        created_at=timestamp,
        payload=payload,
    )
    store.append(cast(Mapping[str, object], record_to_dict(entry)))
    return entry
