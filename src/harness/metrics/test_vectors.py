"""Pure Test_Vector and Stress_Test outcome derivation."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum


class TestOutcomeStatus(StrEnum):
    """The three protocol outcomes for a required executable test."""

    PASS = "pass"
    FAIL = "fail"
    NOT_RUN = "not_run"


@dataclass(frozen=True, slots=True)
class RequiredTestVector:
    vector_id: str
    expected_output: str | bytes


@dataclass(frozen=True, slots=True)
class RequiredStressTest:
    stress_test_id: str
    invariants: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class VectorExecution:
    """One archived execution result for a Test_Vector."""

    vector_id: str
    observed_output: str | bytes | None = None
    termination_cause: str = "completed"


@dataclass(frozen=True, slots=True)
class StressScheduleExecution:
    """One archived schedule result for a Stress_Test."""

    stress_test_id: str
    seed: int | str
    violated_invariants: tuple[str, ...] = ()
    termination_cause: str = "completed"


@dataclass(frozen=True, slots=True)
class TestExecutionData:
    """Archived inputs and build metadata for one Test_Vector execution."""

    vector_executions: tuple[VectorExecution, ...] = ()
    stress_schedules: tuple[StressScheduleExecution, ...] = ()
    compile_succeeded: bool = True
    compiler_output_artifact: str | None = None
    compiler_version: str = "not available"
    compiler_flags: tuple[str, ...] = ()
    test_driver_hash: str = "not available"


@dataclass(frozen=True, slots=True)
class FailingSchedule:
    seed: int | str
    violated_invariants: tuple[str, ...]
    termination_cause: str | None = None


@dataclass(frozen=True, slots=True)
class TestOutcome:
    test_id: str
    kind: str
    outcome: TestOutcomeStatus
    observed_output: str | bytes | None = None
    termination_causes: tuple[str, ...] = ()
    failing_schedules: tuple[FailingSchedule, ...] = ()
    reason: str | None = None
    compiler_output_artifact: str | None = None
    flaky: bool = False


@dataclass(frozen=True, slots=True)
class TestOutcomeResults:
    outcomes: tuple[TestOutcome, ...]
    compiler_version: str
    compiler_flags: tuple[str, ...]
    test_driver_hash: str

    def for_test(self, test_id: str, kind: str = "test_vector") -> TestOutcome:
        """Return the unique outcome for one required test."""

        matches = [item for item in self.outcomes if item.test_id == test_id and item.kind == kind]
        if len(matches) != 1:  # pragma: no cover - construction invariant
            raise KeyError(f"expected exactly one {kind} outcome for {test_id!r}")
        return matches[0]


type RawOutput = TestExecutionData | Iterable[VectorExecution | StressScheduleExecution]

_FAILURE_CAUSES = frozenset(
    {
        "runtime_error",
        "unhandled_runtime_error",
        "panic",
        "crash",
        "timeout",
        "per_vector_timeout",
        "time_limit_exceeded",
    }
)


def _required_vector(value: RequiredTestVector | Mapping[str, object]) -> RequiredTestVector:
    if isinstance(value, RequiredTestVector):
        return value
    identifier = value.get("vector_id", value.get("id"))
    expected = value.get("expected_output")
    if not isinstance(identifier, str) or not isinstance(expected, (str, bytes)):
        raise TypeError(
            "required Test_Vector needs a string id and string or bytes expected_output"
        )
    return RequiredTestVector(identifier, expected)


def _required_stress(value: RequiredStressTest | Mapping[str, object]) -> RequiredStressTest:
    if isinstance(value, RequiredStressTest):
        return value
    identifier = value.get("stress_test_id", value.get("id"))
    invariants = value.get("invariants", ())
    if not isinstance(identifier, str):
        raise TypeError("required Stress_Test needs a string id")
    if not isinstance(invariants, Sequence) or isinstance(invariants, (str, bytes)):
        raise TypeError("Stress_Test invariants must be a sequence")
    return RequiredStressTest(identifier, tuple(str(item) for item in invariants))


def _execution_data(outputs: RawOutput | Mapping[str, object]) -> TestExecutionData:
    if isinstance(outputs, TestExecutionData):
        return outputs
    if isinstance(outputs, Mapping):
        raw_vectors = outputs.get("vector_executions", outputs.get("outputs", ()))
        raw_stress = outputs.get("stress_schedules", ())
        vectors: list[VectorExecution] = []
        stress: list[StressScheduleExecution] = []
        if isinstance(raw_vectors, Iterable) and not isinstance(raw_vectors, (str, bytes)):
            for item in raw_vectors:
                if isinstance(item, VectorExecution):
                    vectors.append(item)
                elif isinstance(item, Mapping):
                    identifier = item.get("vector_id", item.get("id"))
                    if not isinstance(identifier, str):
                        raise TypeError("Test_Vector execution needs a string id")
                    observed = item.get("observed_output")
                    if observed is not None and not isinstance(observed, (str, bytes)):
                        raise TypeError("observed output must be string, bytes, or None")
                    vectors.append(
                        VectorExecution(
                            identifier,
                            observed,
                            str(item.get("termination_cause", "completed")),
                        )
                    )
        if isinstance(raw_stress, Iterable) and not isinstance(raw_stress, (str, bytes)):
            for item in raw_stress:
                if isinstance(item, StressScheduleExecution):
                    stress.append(item)
                elif isinstance(item, Mapping):
                    identifier = item.get("stress_test_id", item.get("id"))
                    seed = item.get("seed")
                    violations = item.get("violated_invariants", ())
                    if not isinstance(identifier, str) or not isinstance(seed, (int, str)):
                        raise TypeError("Stress_Test schedule needs an id and seed")
                    if not isinstance(violations, Sequence) or isinstance(violations, (str, bytes)):
                        raise TypeError("violated invariants must be a sequence")
                    stress.append(
                        StressScheduleExecution(
                            identifier,
                            seed,
                            tuple(str(value) for value in violations),
                            str(item.get("termination_cause", "completed")),
                        )
                    )
        flags = outputs.get("compiler_flags", ())
        if not isinstance(flags, Sequence) or isinstance(flags, (str, bytes)):
            raise TypeError("compiler_flags must be a sequence")
        artifact = outputs.get("compiler_output_artifact")
        return TestExecutionData(
            tuple(vectors),
            tuple(stress),
            bool(outputs.get("compile_succeeded", True)),
            str(artifact) if artifact is not None else None,
            str(outputs.get("compiler_version", "not available")),
            tuple(str(flag) for flag in flags),
            str(outputs.get("test_driver_hash", "not available")),
        )
    items = tuple(outputs)
    return TestExecutionData(
        tuple(item for item in items if isinstance(item, VectorExecution)),
        tuple(item for item in items if isinstance(item, StressScheduleExecution)),
    )


def _vector_outcome(
    required: RequiredTestVector, executions: tuple[VectorExecution, ...]
) -> TestOutcome:
    if not executions:
        return TestOutcome(required.vector_id, "test_vector", TestOutcomeStatus.NOT_RUN)

    statuses: list[TestOutcomeStatus] = []
    causes: list[str] = []
    for execution in executions:
        failed_termination = (
            execution.termination_cause != "completed"
            or execution.termination_cause in _FAILURE_CAUSES
        )
        if failed_termination:
            statuses.append(TestOutcomeStatus.FAIL)
            causes.append(execution.termination_cause)
        elif execution.observed_output == required.expected_output:
            statuses.append(TestOutcomeStatus.PASS)
        else:
            statuses.append(TestOutcomeStatus.FAIL)

    flaky = len(set(statuses)) > 1
    outcome = TestOutcomeStatus.FAIL if flaky or TestOutcomeStatus.FAIL in statuses else statuses[0]
    observed = next(
        (
            execution.observed_output
            for execution, status in zip(executions, statuses, strict=True)
            if status is TestOutcomeStatus.FAIL and execution.observed_output is not None
        ),
        None,
    )
    return TestOutcome(
        required.vector_id,
        "test_vector",
        outcome,
        observed_output=observed,
        termination_causes=tuple(dict.fromkeys(causes)),
        flaky=flaky,
    )


def _stress_outcome(
    required: RequiredStressTest, schedules: tuple[StressScheduleExecution, ...]
) -> TestOutcome:
    if not schedules:
        return TestOutcome(required.stress_test_id, "stress_test", TestOutcomeStatus.NOT_RUN)

    failing: list[FailingSchedule] = []
    for schedule in schedules:
        cause = schedule.termination_cause if schedule.termination_cause != "completed" else None
        if schedule.violated_invariants or cause is not None:
            failing.append(
                FailingSchedule(
                    schedule.seed, schedule.violated_invariants, termination_cause=cause
                )
            )
    return TestOutcome(
        required.stress_test_id,
        "stress_test",
        TestOutcomeStatus.FAIL if failing else TestOutcomeStatus.PASS,
        termination_causes=tuple(
            dict.fromkeys(item.termination_cause for item in failing if item.termination_cause)
        ),
        failing_schedules=tuple(failing),
    )


def derive_outcomes(
    outputs: RawOutput | Mapping[str, object],
    required_vectors: Iterable[RequiredTestVector | Mapping[str, object]],
    stress_tests: Iterable[RequiredStressTest | Mapping[str, object]],
) -> TestOutcomeResults:
    """Derive exactly one outcome per required Test_Vector and Stress_Test.

    All inputs are archived execution data. The function does not invoke a
    compiler, Test_Driver, or Tool.
    """

    data = _execution_data(outputs)
    vectors = tuple(_required_vector(value) for value in required_vectors)
    stresses = tuple(_required_stress(value) for value in stress_tests)
    vector_ids = [item.vector_id for item in vectors]
    stress_ids = [item.stress_test_id for item in stresses]
    if len(set(vector_ids)) != len(vector_ids) or len(set(stress_ids)) != len(stress_ids):
        raise ValueError("required test identifiers must be unique within their kind")

    if not data.compile_succeeded:
        outcomes = tuple(
            TestOutcome(
                test_id,
                kind,
                TestOutcomeStatus.NOT_RUN,
                reason="compile_failure",
                compiler_output_artifact=data.compiler_output_artifact,
            )
            for kind, identifiers in (("test_vector", vector_ids), ("stress_test", stress_ids))
            for test_id in identifiers
        )
    else:
        outcomes = tuple(
            _vector_outcome(
                required,
                tuple(
                    output
                    for output in data.vector_executions
                    if output.vector_id == required.vector_id
                ),
            )
            for required in vectors
        ) + tuple(
            _stress_outcome(
                required,
                tuple(
                    schedule
                    for schedule in data.stress_schedules
                    if schedule.stress_test_id == required.stress_test_id
                ),
            )
            for required in stresses
        )

    return TestOutcomeResults(
        outcomes,
        data.compiler_version,
        data.compiler_flags,
        data.test_driver_hash,
    )
