"""Test_Vector gate selection, deferral, and result checks."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from harness.canonical import CanonicalValue
from harness.gate.decision import ExclusionClass, ExclusionReason


@dataclass(frozen=True, slots=True)
class TestVectorCheck:
    result: str
    checked: int
    test_vectors: int
    stress_tests: int
    failing: tuple[Mapping[str, CanonicalValue], ...]
    reasons: tuple[ExclusionReason, ...]

    def as_record(self) -> dict[str, CanonicalValue]:
        return {
            "result": self.result,
            "checked": self.checked,
            "test_vectors": self.test_vectors,
            "stress_tests": self.stress_tests,
            "failing": [dict(item) for item in self.failing],
        }


@dataclass(frozen=True, slots=True)
class Deferred:
    run_record_id: str
    cause: str
    deadline: int


def applies(run: Mapping[str, object]) -> bool:
    return run.get("run_kind") in {"verification", "mutated"}


def should_defer(
    run: Mapping[str, object],
    execution: Mapping[str, object] | None,
    execution_gate: Mapping[str, object] | None,
    *,
    now: int,
    timeout_ms: int,
) -> Deferred | None:
    """Defer only a Verification_Run's first evaluation until data or timeout."""

    if run.get("run_kind") != "verification":
        return None
    start = run.get("created_at", run.get("end_timestamp", run.get("start_timestamp", 0)))
    start_ms = start if isinstance(start, int) and not isinstance(start, bool) else 0
    deadline = start_ms + timeout_ms
    if (execution is None or execution_gate is None) and now < deadline:
        run_id = run.get("run_record_id", run.get("record_id", ""))
        return Deferred(str(run_id), "awaiting gated Test_Vector execution", deadline)
    return None


def _results(execution: Mapping[str, object]) -> tuple[tuple[str, Mapping[str, object]], ...]:
    result: list[tuple[str, Mapping[str, object]]] = []
    for field, identifier in (
        ("test_vector_results", "vector_id"),
        ("stress_test_results", "stress_id"),
    ):
        values = execution.get(field, ())
        if isinstance(values, Sequence) and not isinstance(values, (str, bytes)):
            for item in values:
                if isinstance(item, Mapping):
                    raw_id = item.get(identifier, item.get("id", "unknown"))
                    result.append((field, {**item, "_id": str(raw_id)}))
    return tuple(result)


def check(
    run: Mapping[str, object],
    execution: Mapping[str, object] | None,
    execution_gate: Mapping[str, object] | None,
) -> TestVectorCheck:
    """Treat invalid suppliers as absent and flaky outcomes as failures."""

    if not applies(run):
        return TestVectorCheck("not_applicable", 0, 0, 0, (), ())
    invalid_supplier = False
    if execution_gate is not None:
        raw_reasons = execution_gate.get("exclusion_reasons", ())
        if isinstance(raw_reasons, Sequence) and not isinstance(raw_reasons, (str, bytes)):
            invalid_supplier = any(
                isinstance(item, Mapping) and item.get("class") == "invalid" for item in raw_reasons
            )
    entries = () if execution is None else _results(execution)
    failing: list[Mapping[str, CanonicalValue]] = []
    vectors = 0
    stress = 0
    if execution is None or execution_gate is None or invalid_supplier:
        expected = run.get("applicable_test_ids", ())
        if isinstance(expected, Sequence) and not isinstance(expected, (str, bytes)) and expected:
            failing.extend({"id": str(item), "result": "no recorded result"} for item in expected)
        else:
            failing.append({"id": "test-vector-execution", "result": "no recorded result"})
    else:
        for field, item in entries:
            if field == "test_vector_results":
                vectors += 1
            else:
                stress += 1
            raw_outcome = item.get("outcome", "not_run")
            outcome = "fail" if item.get("flaky") is True else str(raw_outcome)
            if outcome != "pass":
                failing.append(
                    {
                        "id": str(item["_id"]),
                        "result": "not run" if outcome == "not_run" else outcome,
                    }
                )
    reasons = (
        (
            ExclusionReason(
                ExclusionClass.UNSCORED,
                "test_vectors_not_passed",
                {"results": [dict(item) for item in failing]},
            ),
        )
        if failing
        else ()
    )
    return TestVectorCheck(
        "failed" if failing else "passed",
        vectors + stress,
        vectors,
        stress,
        tuple(failing),
        reasons,
    )
