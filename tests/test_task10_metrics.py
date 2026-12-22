from __future__ import annotations

from harness.canonical import NOT_AVAILABLE
from harness.metrics.effort import NOT_REACHED, EffortRecordHistory, derive_effort
from harness.metrics.goals import GoalOutcome, MappedGoal
from harness.metrics.lines import LineCategory, LineCounts
from harness.metrics.test_vectors import (
    RequiredStressTest,
    RequiredTestVector,
    StressScheduleExecution,
    VectorExecution,
    derive_outcomes,
)
from harness.metrics.test_vectors import TestExecutionData as ExecutionData
from harness.metrics.test_vectors import TestOutcomeStatus as OutcomeStatus
from harness.metrics.track4 import track4_metrics


def _goal(
    tool: str,
    category: str,
    outcome: GoalOutcome,
    *,
    check_kind: str = "range_check",
) -> MappedGoal:
    return MappedGoal(
        tool,
        outcome.value,
        "source",
        1,
        "unit",
        check_kind,
        1,
        outcome,
        None,
        category,
    )


def _line_counts(executable: int) -> LineCounts:
    counts = {
        LineCategory.EXECUTABLE: executable,
        LineCategory.SPECIFICATION: 10,
        LineCategory.FLOW_CONTRACT: 5,
        LineCategory.PROOF_ANNOTATION: 4,
        LineCategory.TRUSTED_ESCAPE_HATCH: 1,
    }
    return LineCounts(
        sum(counts.values()),
        counts,
        {category: 0 for category in LineCategory},
        {category: 0 for category in LineCategory},
        "lines-v1",
    )


def _track4_config(tool: str) -> dict[str, object]:
    return {
        "tool": tool,
        "decimal_precision": 2,
        "annotation_lines": {
            "version": "annotations-v2",
            "categories": [
                "specification",
                "flow_contract",
                "proof_annotation",
                "trusted_escape_hatch",
            ],
        },
        "runtime_check_goals": {
            "spark": {"category": "runtime_checks", "exclude_user_assertions": True},
            "verus": {"category": "runtime_checks", "exclude_user_assertions": True},
        },
    }


def test_vector_differing_repeated_outcomes_are_failed_and_flaky() -> None:
    result = derive_outcomes(
        ExecutionData(
            vector_executions=(
                VectorExecution("v", "expected"),
                VectorExecution("v", "different"),
            ),
            compiler_version="rustc 1",
            compiler_flags=("overflow-checks=true",),
            test_driver_hash="abc",
        ),
        (RequiredTestVector("v", "expected"),),
        (),
    )

    outcome = result.for_test("v")
    assert outcome.outcome is OutcomeStatus.FAIL
    assert outcome.flaky
    assert outcome.observed_output == "different"
    assert result.compiler_version == "rustc 1"
    assert result.compiler_flags == ("overflow-checks=true",)
    assert result.test_driver_hash == "abc"


def test_compile_failure_marks_every_vector_and_stress_test_not_run() -> None:
    result = derive_outcomes(
        ExecutionData(
            compile_succeeded=False,
            compiler_output_artifact="artifact:compiler-output",
        ),
        (RequiredTestVector("a", "1"), RequiredTestVector("b", "2")),
        (RequiredStressTest("s"),),
    )

    assert len(result.outcomes) == 3
    assert all(outcome.outcome is OutcomeStatus.NOT_RUN for outcome in result.outcomes)
    assert all(outcome.reason == "compile_failure" for outcome in result.outcomes)
    assert all(
        outcome.compiler_output_artifact == "artifact:compiler-output"
        for outcome in result.outcomes
    )


def test_stress_test_reports_each_failing_seed_and_invariant() -> None:
    result = derive_outcomes(
        ExecutionData(
            stress_schedules=(
                StressScheduleExecution("s", 11),
                StressScheduleExecution("s", 12, ("queue remains bounded",)),
                StressScheduleExecution("s", 13, (), "panic"),
            )
        ),
        (),
        (RequiredStressTest("s", ("queue remains bounded",)),),
    )

    outcome = result.for_test("s", "stress_test")
    assert outcome.outcome is OutcomeStatus.FAIL
    assert [(item.seed, item.violated_invariants) for item in outcome.failing_schedules] == [
        (12, ("queue remains bounded",)),
        (13, ()),
    ]
    assert outcome.termination_causes == ("panic",)


def test_not_reached_work_period_keeps_all_invocations_and_elapsed_to_last() -> None:
    records = EffortRecordHistory(
        (
            {
                "record_type": "task_start_event",
                "record_id": "start",
                "created_at": 100,
                "timestamp": 100,
                "participant_id": "p",
                "task_id": "t",
                "tool": "spark",
            },
            {
                "record_type": "invocation_record",
                "record_id": "i1",
                "created_at": 150,
                "start_timestamp": 150,
                "participant_id": "p",
                "task_id": "t",
                "tool": "spark",
                "checked_source_hash": "a",
            },
            {
                "record_type": "invocation_record",
                "record_id": "i2",
                "created_at": 220,
                "start_timestamp": 220,
                "participant_id": "p",
                "task_id": "t",
                "tool": "spark",
                "checked_source_hash": "b",
            },
            {
                "record_type": "work_period_end",
                "record_id": "end",
                "created_at": 250,
                "end_time": 250,
                "cause": "gave_up",
                "participant_id": "p",
                "task_id": "t",
                "tool": "spark",
            },
        ),
        idle_gap_threshold_ms=100,
        metric_collector_version="metrics-v1",
    )

    result = derive_effort("p", "t", "spark", None, records)

    assert result.first_fully_verified_commit == NOT_REACHED
    assert result.iterations == NOT_REACHED
    assert result.calendar_time_ms == NOT_REACHED
    assert result.active_time_ms == NOT_REACHED
    assert result.invocations_counted == 2
    assert result.counted_invocation_timestamps == (150, 220)
    assert result.elapsed_to_last_invocation_ms == 120
    assert result.work_period_end_time == 250
    assert result.work_period_end_cause == "gave_up"


def test_track4_zero_executable_lines_make_annotation_density_unavailable() -> None:
    result = track4_metrics(_line_counts(0), (), _track4_config("spark"), {})

    assert result.annotation_lines_per_kloc == NOT_AVAILABLE
    assert set(result.per_category_per_kloc.values()) == {NOT_AVAILABLE}
    assert result.annotation_line_config_version == "annotations-v2"


def test_track4_spark_density_runtime_and_initialization_counts() -> None:
    goals = (
        _goal("spark", "runtime_checks", GoalOutcome.PROVED),
        _goal("spark", "runtime_checks", GoalOutcome.UNPROVED),
        _goal("spark", "initialization", GoalOutcome.PROVED, check_kind="initialization"),
        _goal("spark", "assertions", GoalOutcome.PROVED, check_kind="assertion"),
    )
    result = track4_metrics(_line_counts(100), goals, _track4_config("spark"), {})

    assert result.annotation_lines_per_kloc == "200.00"
    assert result.per_category_per_kloc == {
        "specification": "100.00",
        "flow_contract": "50.00",
        "proof_annotation": "40.00",
        "trusted_escape_hatch": "10.00",
    }
    assert result.runtime_checks.total == 2
    assert result.runtime_checks.proved == 1
    assert result.initialization.total == 1
    assert result.initialization.proved == 1


def test_track4_verus_without_per_assertion_results_uses_function_fallback() -> None:
    config = _track4_config("verus")
    config["within_tool_units"] = {"reported": 4, "fully_proved": 3}
    result = track4_metrics(
        _line_counts(100),
        (_goal("verus", "runtime_checks", GoalOutcome.PROVED),),
        config,
        {"H": {"status": "confirmed", "values": {"per_assertion_results": False}}},
    )

    assert result.runtime_checks.total == NOT_AVAILABLE
    assert result.runtime_checks.proved == NOT_AVAILABLE
    fallback = result.runtime_checks.fully_proved_function_fallback
    assert fallback is not None
    assert fallback.reported_functions == 4
    assert fallback.fully_proved_functions == 3
