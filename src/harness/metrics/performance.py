"""Performance repetition summaries and same-batch baseline ratios."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from harness.canonical import NOT_AVAILABLE, decimal_str
from harness.stats.descriptive import Summary, summarize


@dataclass(frozen=True, slots=True)
class PerformanceRepetition:
    repetition: int
    batch_position: int
    wall_us: int | None
    cpu_us: int | None
    outcome: str
    termination_cause: str | None = None
    program_output: str | None = None

    @property
    def completed_normally(self) -> bool:
        return (
            self.outcome.lower() in {"completed", "normal", "passed", "success"}
            and self.wall_us is not None
            and self.cpu_us is not None
        )


@dataclass(frozen=True, slots=True)
class PerformanceRun:
    run_id: str
    batch_id: str
    configuration: str
    performance_input: str
    repetitions: tuple[PerformanceRepetition, ...]
    baseline_language: str | None = None
    build_succeeded: bool = True
    compiler_output: str | None = None


@dataclass(frozen=True, slots=True)
class PerformanceBatch:
    batch_id: str
    runs: tuple[PerformanceRun, ...]
    target_run_id: str | None = None


@dataclass(frozen=True, slots=True)
class RatioMetric:
    wall_clock: str
    cpu: str
    incomplete: bool
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class PerformanceMetrics:
    run_id: str
    per_repetition: tuple[PerformanceRepetition, ...]
    wall_clock: Summary
    cpu: Summary
    ratios: Mapping[str, RatioMetric]
    completed_repetitions: int
    expected_repetitions: int
    incomplete: bool
    failed: bool
    failure_causes: tuple[str, ...]
    compiler_output: str | None
    program_outputs: tuple[str, ...]
    likely_correctness_bug: bool
    below_minimum_repetition_duration: bool


def _raw_config(cfg: object) -> Mapping[str, Any]:
    if isinstance(cfg, Mapping):
        return cfg
    raw = getattr(cfg, "raw", {})
    return raw if isinstance(raw, Mapping) else {}


def _config_values(cfg: object) -> tuple[int, int, int, str]:
    raw = _raw_config(cfg)
    performance = raw.get("performance", {})
    if not isinstance(performance, Mapping):
        raise ValueError("performance configuration is missing")
    repetitions = performance.get("repetitions")
    minimum_ms = performance.get("minimum_repetition_ms")
    precision = getattr(cfg, "decimal_precision", raw.get("decimal_precision", 6))
    statistics = raw.get("statistics", {})
    quantile_method = (
        statistics.get("quantile_method", "linear") if isinstance(statistics, Mapping) else "linear"
    )
    if isinstance(repetitions, bool) or not isinstance(repetitions, int) or repetitions < 1:
        raise ValueError("performance repetitions must be a positive integer")
    if isinstance(minimum_ms, bool) or not isinstance(minimum_ms, int) or minimum_ms < 1:
        raise ValueError("minimum repetition duration must be a positive integer")
    if isinstance(precision, bool) or not isinstance(precision, int) or precision < 0:
        raise ValueError("decimal precision must be a non-negative integer")
    if not isinstance(quantile_method, str):
        raise ValueError("quantile method must be a string")
    return repetitions, minimum_ms * 1000, precision, quantile_method


def _target_run(
    reps: PerformanceRun | Sequence[PerformanceRepetition], batch: PerformanceBatch
) -> PerformanceRun:
    if isinstance(reps, PerformanceRun):
        return reps
    if batch.target_run_id is None:
        raise ValueError("a target_run_id is required when reps is a repetition sequence")
    for run in batch.runs:
        if run.run_id == batch.target_run_id:
            return PerformanceRun(
                run.run_id,
                run.batch_id,
                run.configuration,
                run.performance_input,
                tuple(reps),
                run.baseline_language,
                run.build_succeeded,
                run.compiler_output,
            )
    raise ValueError(f"target Performance_Run {batch.target_run_id!r} is not in the batch")


def _eligible(gate_view: object, run_id: str) -> bool:
    if isinstance(gate_view, Mapping):
        value = gate_view.get(run_id, False)
        if isinstance(value, bool):
            return value
        eligible = getattr(value, "eligible", None)
        return eligible is True
    method = getattr(gate_view, "is_eligible", None)
    if callable(method):
        return bool(method(run_id))
    raise TypeError("gate_view must be a mapping or expose is_eligible(run_id)")


def _normal_repetitions(run: PerformanceRun) -> tuple[PerformanceRepetition, ...]:
    return tuple(repetition for repetition in run.repetitions if repetition.completed_normally)


def _median_ratio(numerator: str, denominator: str, precision: int) -> str:
    baseline = Decimal(denominator)
    if baseline == 0:
        return NOT_AVAILABLE
    return decimal_str(Decimal(numerator) / baseline, precision)


def _ratios(
    target: PerformanceRun,
    batch: PerformanceBatch,
    gate_view: object,
    expected: int,
    precision: int,
    quantile_method: str,
    target_wall: Summary,
    target_cpu: Summary,
) -> dict[str, RatioMetric]:
    if target.baseline_language is not None:
        return {}
    ratios: dict[str, RatioMetric] = {}
    baselines = tuple(
        run
        for run in batch.runs
        if run.batch_id == target.batch_id
        and run.performance_input == target.performance_input
        and run.baseline_language is not None
    )
    for baseline in baselines:
        language = baseline.baseline_language
        assert language is not None
        if not _eligible(gate_view, baseline.run_id):
            ratios[language] = RatioMetric(
                NOT_AVAILABLE, NOT_AVAILABLE, False, "baseline_not_eligible"
            )
            continue
        target_completed = _normal_repetitions(target)
        baseline_completed = _normal_repetitions(baseline)
        if not target_completed or not baseline_completed:
            ratios[language] = RatioMetric(
                NOT_AVAILABLE, NOT_AVAILABLE, False, "no_completed_repetition"
            )
            continue
        baseline_wall = summarize(
            (item.wall_us for item in baseline_completed if item.wall_us is not None),
            precision=precision,
            quantile_method=quantile_method,
        )
        baseline_cpu = summarize(
            (item.cpu_us for item in baseline_completed if item.cpu_us is not None),
            precision=precision,
            quantile_method=quantile_method,
        )
        wall_ratio = _median_ratio(target_wall.median, baseline_wall.median, precision)
        cpu_ratio = _median_ratio(target_cpu.median, baseline_cpu.median, precision)
        reason = "zero_baseline_median" if NOT_AVAILABLE in {wall_ratio, cpu_ratio} else None
        ratios[language] = RatioMetric(
            wall_ratio,
            cpu_ratio,
            len(target_completed) < expected or len(baseline_completed) < expected,
            reason,
        )
    return ratios


def performance_metrics(
    reps: PerformanceRun | Sequence[PerformanceRepetition],
    batch: PerformanceBatch,
    cfg: object,
    gate_view: object,
) -> PerformanceMetrics:
    """Derive ordered timings, summaries, failures, flags, and baseline ratios."""

    target = _target_run(reps, batch)
    target = PerformanceRun(
        target.run_id,
        target.batch_id,
        target.configuration,
        target.performance_input,
        tuple(sorted(target.repetitions, key=lambda item: item.repetition)),
        target.baseline_language,
        target.build_succeeded,
        target.compiler_output,
    )
    if target.batch_id != batch.batch_id:
        raise ValueError("Performance_Run does not belong to the supplied batch")
    expected, minimum_us, precision, quantile_method = _config_values(cfg)
    completed = _normal_repetitions(target)
    wall = summarize(
        (item.wall_us for item in completed if item.wall_us is not None),
        precision=precision,
        quantile_method=quantile_method,
    )
    cpu = summarize(
        (item.cpu_us for item in completed if item.cpu_us is not None),
        precision=precision,
        quantile_method=quantile_method,
    )
    ratios = _ratios(
        target,
        batch,
        gate_view,
        expected,
        precision,
        quantile_method,
        wall,
        cpu,
    )

    failed_repetitions = tuple(item for item in target.repetitions if not item.completed_normally)
    causes = tuple(
        dict.fromkeys(
            cause
            for cause in (
                "build_failure" if not target.build_succeeded else None,
                *(item.termination_cause or item.outcome for item in failed_repetitions),
            )
            if cause is not None
        )
    )
    correctness_causes = {"crash", "panic", "unhandled_runtime_error", "runtime_error"}
    likely_bug = any(
        (item.termination_cause or item.outcome).lower() in correctness_causes
        for item in failed_repetitions
    )
    below_minimum = bool(completed) and Decimal(wall.median) < Decimal(minimum_us)
    return PerformanceMetrics(
        run_id=target.run_id,
        per_repetition=target.repetitions,
        wall_clock=wall,
        cpu=cpu,
        ratios=ratios,
        completed_repetitions=len(completed),
        expected_repetitions=expected,
        incomplete=len(completed) < expected,
        failed=not target.build_succeeded or bool(failed_repetitions),
        failure_causes=causes,
        compiler_output=target.compiler_output,
        program_outputs=tuple(
            item.program_output for item in failed_repetitions if item.program_output is not None
        ),
        likely_correctness_bug=likely_bug,
        below_minimum_repetition_duration=below_minimum,
    )
