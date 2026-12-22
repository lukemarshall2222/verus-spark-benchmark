from __future__ import annotations

from harness.canonical import NOT_AVAILABLE
from harness.metrics.goals import GoalOutcome, MappedGoal
from harness.metrics.outcome import TaskOutcome
from harness.metrics.performance import (
    PerformanceBatch,
    PerformanceRepetition,
    PerformanceRun,
    performance_metrics,
)
from harness.metrics.stability import (
    GoalDecisionStatus,
    MutatedRun,
    QueryExecution,
    evaluate_mutated_run,
    stability_metrics,
)
from harness.stats.descriptive import summarize

GOAL_ID = ("verus", "main.rs", "crate::f", "assert", 1)


def _config(*, repetitions: int = 3, minimum_ms: int = 1) -> dict[str, object]:
    return {
        "decimal_precision": 2,
        "statistics": {"quantile_method": "linear"},
        "performance": {
            "repetitions": repetitions,
            "minimum_repetition_ms": minimum_ms,
        },
    }


def _repetition(
    index: int,
    wall_us: int | None,
    cpu_us: int | None,
    outcome: str = "completed",
    cause: str | None = None,
) -> PerformanceRepetition:
    return PerformanceRepetition(index, index * 2, wall_us, cpu_us, outcome, cause)


def test_descriptive_statistics_use_decimal_linear_quantiles_and_censor_count() -> None:
    result = summarize((1, 3), (5,), precision=2)

    assert result.median == "3.00"
    assert result.iqr == "2.00"
    assert result.minimum == "1.00"
    assert result.maximum == "5.00"
    assert result.count == 3
    assert result.censored == 1
    assert summarize(()).median == NOT_AVAILABLE


def test_query_run_requires_a_decided_goal_and_records_queries() -> None:
    not_decided = MutatedRun(
        "q0",
        "query_mutation",
        "assertion_shuffling",
        query_executions=(QueryExecution(GOAL_ID, "z3", "4.13", "proved", 2, False),),
        base_goal_ids=(GOAL_ID,),
    )
    proved = MutatedRun(
        "q1",
        "query_mutation",
        "assertion_shuffling",
        query_executions=(QueryExecution(GOAL_ID, "z3", "4.13", "proved", 2),),
        base_goal_ids=(GOAL_ID,),
    )

    terminated = MutatedRun(
        "q2",
        "query_mutation",
        "assertion_shuffling",
        query_executions=(QueryExecution(GOAL_ID, "z3", "4.13", "proved", 2),),
        base_goal_ids=(GOAL_ID,),
        termination_cause="wall_clock_limit",
    )

    undecided_result = evaluate_mutated_run(not_decided)
    proved_result = evaluate_mutated_run(proved)

    assert not undecided_result.passed
    assert undecided_result.goal_decisions[0].status is GoalDecisionStatus.NOT_DECIDED
    assert proved_result.passed
    assert proved_result.query_records == proved.query_executions
    assert not evaluate_mutated_run(terminated).passed


def test_discarded_source_mutation_is_excluded_and_counted_by_kind() -> None:
    runs = (
        MutatedRun(
            "pass",
            "source_mutation",
            "identifier_renaming",
            TaskOutcome.FULLY_VERIFIED,
        ),
        MutatedRun(
            "discard",
            "source_mutation",
            "identifier_renaming",
            TaskOutcome.PARTIALLY_VERIFIED,
            discarded=True,
        ),
    )

    result = stability_metrics("task", "spark", "source_mutation", runs, precision=2)

    assert result.stability_rate == "1.00"
    assert result.passing == 1
    assert result.counted == 1
    assert result.discarded_counts == {"identifier_renaming": 1}


def test_source_goal_is_mapped_through_inverse_rename_for_per_goal_rate() -> None:
    renamed_goal = MappedGoal(
        "verus",
        "proved",
        "main.rs",
        10,
        "crate::renamed",
        "assert",
        1,
        GoalOutcome.PROVED,
        None,
        "assertions",
    )
    run = MutatedRun(
        "source",
        "source_mutation",
        "identifier_renaming",
        TaskOutcome.FULLY_VERIFIED,
        goals=(renamed_goal,),
        base_goal_ids=(GOAL_ID,),
        inverse_rename_map={"renamed": "f"},
    )

    result = stability_metrics("task", "verus", "source_mutation", (run,), precision=2)

    assert result.per_goal_rates[0].proof_goal == GOAL_ID
    assert result.per_goal_rates[0].stability_rate == "1.00"


def test_seed_time_spread_includes_censored_failures_and_default_seed() -> None:
    passing = MutatedRun(
        "seed-pass",
        "query_mutation",
        "solver_seed_change",
        query_executions=(QueryExecution(GOAL_ID, "z3", "4.13", "proved", 4),),
        base_goal_ids=(GOAL_ID,),
        verification_time_ms=10,
    )
    failing = MutatedRun(
        "seed-fail",
        "query_mutation",
        "solver_seed_change",
        query_executions=(QueryExecution(GOAL_ID, "z3", "4.13", "timeout", 20),),
        base_goal_ids=(GOAL_ID,),
        verification_time_ms=20,
        termination_cause="solver_timeout",
    )
    default = MutatedRun(
        "default",
        "query_mutation",
        "solver_seed_change",
        query_executions=(QueryExecution(GOAL_ID, "z3", "4.13", "proved", 5),),
        base_goal_ids=(GOAL_ID,),
        default_seed=True,
        verification_time_ms=15,
    )

    result = stability_metrics(
        "task", "verus", "query_mutation", (passing, failing, default), precision=2
    )

    assert result.counted == 2
    assert result.passing == 1
    assert result.failing == 1
    assert result.time_spread.included == 3
    assert result.time_spread.censored == 1
    assert result.time_spread.timeouts == 1
    assert result.time_spread.summary != NOT_AVAILABLE
    assert result.per_goal_time_spreads[0].summary.count == 3


def test_fewer_than_two_seed_runs_make_time_spread_unavailable() -> None:
    run = MutatedRun(
        "seed",
        "query_mutation",
        "solver_seed_change",
        query_executions=(QueryExecution(GOAL_ID, "z3", "4.13", "proved", 4),),
        base_goal_ids=(GOAL_ID,),
        verification_time_ms=10,
    )

    result = stability_metrics("task", "verus", "query_mutation", (run,))

    assert result.time_spread.summary == NOT_AVAILABLE
    assert result.time_spread.included == 1


def test_incomplete_performance_run_keeps_order_and_marks_ratios_incomplete() -> None:
    target = PerformanceRun(
        "verified",
        "batch",
        "verus_release",
        "small",
        (
            _repetition(1, 2_000, 1_800),
            _repetition(2, 3_000, 2_700),
            _repetition(3, None, None, "failed", "output_mismatch"),
        ),
    )
    baseline = PerformanceRun(
        "baseline",
        "batch",
        "c_baseline",
        "small",
        (
            _repetition(1, 1_000, 900),
            _repetition(2, 1_100, 1_000),
            _repetition(3, 1_200, 1_100),
        ),
        baseline_language="c",
    )
    batch = PerformanceBatch("batch", (target, baseline))

    result = performance_metrics(target, batch, _config(), {"baseline": True})

    assert result.per_repetition == target.repetitions
    assert result.completed_repetitions == 2
    assert result.incomplete
    assert result.failed
    assert result.failure_causes == ("output_mismatch",)
    assert result.ratios["c"].incomplete
    assert result.ratios["c"].wall_clock == "2.27"


def test_not_eligible_baseline_makes_ratio_unavailable_with_reason() -> None:
    target = PerformanceRun(
        "verified",
        "batch",
        "spark_checks_on",
        "small",
        tuple(_repetition(index, 2_000, 1_500) for index in range(1, 4)),
    )
    baseline = PerformanceRun(
        "baseline",
        "batch",
        "c_baseline",
        "small",
        tuple(_repetition(index, 1_000, 800) for index in range(1, 4)),
        baseline_language="c",
    )

    result = performance_metrics(
        target,
        PerformanceBatch("batch", (target, baseline)),
        _config(),
        {"baseline": False},
    )

    assert result.ratios["c"].wall_clock == NOT_AVAILABLE
    assert result.ratios["c"].cpu == NOT_AVAILABLE
    assert result.ratios["c"].reason == "baseline_not_eligible"


def test_crash_marks_likely_correctness_bug_and_short_median_for_attention() -> None:
    run = PerformanceRun(
        "verified",
        "batch",
        "verus_release",
        "small",
        (
            _repetition(1, 500, 400),
            _repetition(2, None, None, "failed", "panic"),
        ),
    )

    result = performance_metrics(run, PerformanceBatch("batch", (run,)), _config(repetitions=2), {})

    assert result.likely_correctness_bug
    assert result.below_minimum_repetition_duration
    assert result.program_outputs == ()
