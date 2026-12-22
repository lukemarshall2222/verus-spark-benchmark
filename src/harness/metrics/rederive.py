"""Audit and alternate-version metric re-derivation from archived inputs."""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol, cast

from harness.archive.archive import ArtifactEntry, IntegrityError, RetrievedArtifact
from harness.canonical import CanonicalValue, decode, encode
from harness.config.model import Config
from harness.ids import uuid7
from harness.metrics.collect import (
    CollectionRun,
    MetricHelpers,
    Metrics,
    SolutionInputs,
    collect_metrics,
)
from harness.metrics.effort import EffortRecordHistory, derive_effort
from harness.records import record_to_dict


class ReDerivationStore(Protocol):
    def get(self, record_id: str) -> object: ...

    def append(self, record: Mapping[str, object]) -> str: ...


class ReDerivationArchive(Protocol):
    def entries(self, run_id: str) -> tuple[ArtifactEntry, ...]: ...

    def retrieve(self, entry: ArtifactEntry) -> RetrievedArtifact: ...


class ReDerivationInputs(Protocol):
    """Loads only commit-pinned inputs named by the target record."""

    def solution(self, record: Mapping[str, CanonicalValue]) -> SolutionInputs: ...

    def config(
        self, record: Mapping[str, CanonicalValue], metric_collector_version: str
    ) -> Config | Mapping[str, object]: ...

    def run(self, record: Mapping[str, CanonicalValue]) -> CollectionRun: ...

    def helpers(self, record: Mapping[str, CanonicalValue]) -> MetricHelpers | None: ...

    def effort_history(self, record: Mapping[str, CanonicalValue]) -> EffortRecordHistory: ...


@dataclass(frozen=True, slots=True)
class ReDerivationContext:
    store: ReDerivationStore
    archive: ReDerivationArchive
    inputs: ReDerivationInputs
    requester_name: str = "metric_collector"
    now_ms: int | None = None


@dataclass(frozen=True, slots=True)
class MetricDifference:
    path: str
    recorded: CanonicalValue | None
    rederived: CanonicalValue | None


@dataclass(frozen=True, slots=True)
class ReDerivationResult:
    record_id: str
    status: str
    metric_collector_version: str
    differences: tuple[MetricDifference, ...] = ()
    stored_record_id: str | None = None
    bad_inputs: tuple[str, ...] = ()
    metrics: Mapping[str, CanonicalValue] | None = None


class InputUnavailable(RuntimeError):
    """Raised by a pinned-input loader with all unavailable input names."""

    def __init__(self, *inputs: str) -> None:
        self.inputs = tuple(inputs)
        super().__init__(", ".join(inputs))


def _record(value: object) -> Mapping[str, CanonicalValue]:
    record = getattr(value, "record", value)
    if not isinstance(record, Mapping):
        raise TypeError("Results Store get() did not return a record mapping")
    normalized = decode(encode(dict(record)))
    if not isinstance(normalized, dict):  # pragma: no cover - normalized above
        raise TypeError("record is not an object")
    return normalized


def _now(context: ReDerivationContext) -> int:
    return context.now_ms if context.now_ms is not None else time.time_ns() // 1_000_000


def _artifact_map(
    context: ReDerivationContext, run_id: str
) -> tuple[dict[str, bytes | Sequence[bytes]], tuple[str, ...]]:
    values: dict[str, list[bytes]] = {}
    bad: list[str] = []
    try:
        entries = context.archive.entries(run_id)
    except Exception as error:  # metadata absence is an unavailable archived input
        return {}, (f"artifact-metadata:{error}",)
    for entry in entries:
        try:
            artifact = context.archive.retrieve(entry)
        except IntegrityError as error:
            bad.append(f"artifact:{entry.kind}:{entry.content_hash}:{error.detail}")
            continue
        except Exception as error:
            bad.append(f"artifact:{entry.kind}:{entry.content_hash}:{error}")
            continue
        values.setdefault(entry.kind, []).append(artifact.content)
    result: dict[str, bytes | Sequence[bytes]] = {}
    for kind, contents in values.items():
        result[kind] = contents[0] if len(contents) == 1 else tuple(contents)
    return result, tuple(bad)


def _metric_payload(record: Mapping[str, CanonicalValue]) -> Mapping[str, CanonicalValue]:
    metrics = record.get("metrics")
    if isinstance(metrics, Mapping):
        return metrics
    payload = record.get("payload")
    if isinstance(payload, Mapping):
        nested = payload.get("metrics")
        if isinstance(nested, Mapping):
            return nested
    raise InputUnavailable("recorded-metrics")


def _version(record: Mapping[str, CanonicalValue], metrics: Mapping[str, CanonicalValue]) -> str:
    value = record.get("metric_collector_version", metrics.get("metric_collector_version"))
    if not isinstance(value, str) or not value:
        raise InputUnavailable("metric-collector-version")
    return value


def _differences(
    recorded: CanonicalValue | None,
    rederived: CanonicalValue | None,
    path: str = "metrics",
) -> tuple[MetricDifference, ...]:
    if isinstance(recorded, Mapping) and isinstance(rederived, Mapping):
        result: list[MetricDifference] = []
        for key in sorted(set(recorded) | set(rederived)):
            result.extend(_differences(recorded.get(key), rederived.get(key), f"{path}.{key}"))
        return tuple(result)
    if isinstance(recorded, list) and isinstance(rederived, list):
        result = []
        for index in range(max(len(recorded), len(rederived))):
            left = recorded[index] if index < len(recorded) else None
            right = rederived[index] if index < len(rederived) else None
            result.extend(_differences(left, right, f"{path}[{index}]"))
        return tuple(result)
    return () if recorded == rederived else (MetricDifference(path, recorded, rederived),)


def _difference_values(
    differences: tuple[MetricDifference, ...],
) -> list[dict[str, CanonicalValue]]:
    values: list[dict[str, CanonicalValue]] = []
    for difference in differences:
        values.append(
            {
                "path": difference.path,
                "recorded": difference.recorded,
                "rederived": difference.rederived,
            }
        )
    return values


def _strip_effort_envelope(value: Mapping[str, CanonicalValue]) -> dict[str, CanonicalValue]:
    excluded = {
        "record_id",
        "record_type",
        "created_at",
        "schema_version",
        "record_hash",
        "prev_hash",
    }
    return {key: item for key, item in value.items() if key not in excluded}


def _rederive_effort(
    record: Mapping[str, CanonicalValue], mc_version: str, context: ReDerivationContext
) -> Mapping[str, CanonicalValue]:
    participant = record.get("participant_id")
    task = record.get("task_id")
    tool = record.get("tool")
    property_level = record.get("property_level")
    if not all(isinstance(item, str) for item in (participant, task, tool)):
        raise InputUnavailable("effort-scope")
    history = context.inputs.effort_history(record)
    history = EffortRecordHistory(
        history.records,
        history.idle_gap_threshold_ms,
        mc_version,
        history.track,
    )
    derived = derive_effort(
        cast(str, participant),
        cast(str, task),
        cast(str, tool),
        property_level if isinstance(property_level, str) else None,
        history,
    )
    canonical = decode(encode(record_to_dict(derived)))
    if not isinstance(canonical, dict):  # pragma: no cover
        raise TypeError("derived Effort_Proxy did not encode as an object")
    return _strip_effort_envelope(canonical)


def _append_audit(
    context: ReDerivationContext,
    target_id: str,
    mc_version: str,
    differences: tuple[MetricDifference, ...],
) -> str:
    detail: dict[str, object] = {
        "metric_collector_version": mc_version,
        "matched": not differences,
        "differences": _difference_values(differences),
    }
    return context.store.append(
        {
            "record_type": "audit_record",
            "record_id": str(uuid7()),
            "requester_name": context.requester_name,
            "target_id": target_id,
            "operation": "rederive",
            "time": _now(context),
            "detail": detail,
        }
    )


def _append_derived(
    context: ReDerivationContext,
    target_id: str,
    mc_version: str,
    metrics: Mapping[str, CanonicalValue],
) -> str:
    return context.store.append(
        {
            "record_type": "derived_metric_record",
            "record_id": str(uuid7()),
            "created_at": _now(context),
            "references_run": target_id,
            "kind": "metric_rederivation",
            "metric_collector_version": mc_version,
            "payload": dict(metrics),
        }
    )


def rederive(
    record_id: str,
    mc_version: str,
    *,
    context: ReDerivationContext,
) -> ReDerivationResult:
    """Re-derive one Run_Record or Effort_Proxy without invoking a Tool.

    Same-version requests append an AuditRecord even when every byte matches.
    Alternate-version requests append a DerivedMetricRecord and never mutate
    the target. Any missing or corrupt input returns ``not_rederivable`` and
    stores no audit or derived record.
    """

    if not record_id or not mc_version:
        raise ValueError("record_id and mc_version must be non-empty")
    try:
        record = _record(context.store.get(record_id))
    except Exception as error:
        return ReDerivationResult(
            record_id, "not_rederivable", mc_version, bad_inputs=(f"record:{error}",)
        )

    record_type = record.get("record_type")
    recorded_metrics: Mapping[str, CanonicalValue]
    rederived: Mapping[str, CanonicalValue]
    try:
        if record_type == "effort_proxy_record":
            recorded_metrics = _strip_effort_envelope(record)
            rederived = _rederive_effort(record, mc_version, context)
            recorded_version = _version(record, recorded_metrics)
        elif record_type == "run_record":
            recorded_metrics = _metric_payload(record)
            recorded_version = _version(record, recorded_metrics)
            run_id_value = record.get("run_record_id", record_id)
            run_id = run_id_value if isinstance(run_id_value, str) else record_id
            artifacts, bad = _artifact_map(context, run_id)
            if bad:
                return ReDerivationResult(record_id, "not_rederivable", mc_version, bad_inputs=bad)
            bad_inputs: list[str] = []
            solution: SolutionInputs | None = None
            cfg: Config | Mapping[str, object] | None = None
            run: CollectionRun | None = None
            helpers: MetricHelpers | None = None
            for name, loader in (
                ("solution-version", lambda: context.inputs.solution(record)),
                ("configuration-version", lambda: context.inputs.config(record, mc_version)),
                ("run-inputs", lambda: context.inputs.run(record)),
                ("parser-helpers", lambda: context.inputs.helpers(record)),
            ):
                try:
                    loaded = loader()
                    if name == "solution-version":
                        solution = cast(SolutionInputs, loaded)
                    elif name == "configuration-version":
                        cfg = cast(Config | Mapping[str, object], loaded)
                    elif name == "run-inputs":
                        run = cast(CollectionRun, loaded)
                    else:
                        helpers = cast(MetricHelpers | None, loaded)
                except InputUnavailable as error:
                    bad_inputs.extend(error.inputs)
                except Exception as error:
                    bad_inputs.append(f"{name}:{error}")
            if bad_inputs or solution is None or cfg is None or run is None:
                return ReDerivationResult(
                    record_id,
                    "not_rederivable",
                    mc_version,
                    bad_inputs=tuple(dict.fromkeys(bad_inputs)),
                )
            metrics: Metrics = collect_metrics(
                artifacts,
                solution,
                cfg,
                helpers,
                run=run,
                collector_version=mc_version,
            )
            rederived = metrics.to_mapping()
        else:
            return ReDerivationResult(
                record_id,
                "not_rederivable",
                mc_version,
                bad_inputs=(f"unsupported-record-type:{record_type}",),
            )
    except InputUnavailable as error:
        return ReDerivationResult(record_id, "not_rederivable", mc_version, bad_inputs=error.inputs)
    except Exception as error:
        return ReDerivationResult(
            record_id, "not_rederivable", mc_version, bad_inputs=(str(error),)
        )

    differences = _differences(
        cast(CanonicalValue, dict(recorded_metrics)),
        cast(CanonicalValue, dict(rederived)),
    )
    if mc_version == recorded_version:
        stored = _append_audit(context, record_id, mc_version, differences)
        return ReDerivationResult(
            record_id,
            "matched" if not differences else "differs",
            mc_version,
            differences,
            stored,
            metrics=rederived,
        )
    stored = _append_derived(context, record_id, mc_version, rederived)
    return ReDerivationResult(
        record_id,
        "derived",
        mc_version,
        differences,
        stored,
        metrics=rederived,
    )
