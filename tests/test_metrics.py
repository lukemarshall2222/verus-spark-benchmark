from __future__ import annotations

import pytest

from harness.canonical import NOT_APPLICABLE, NOT_AVAILABLE
from harness.metrics.categories import (
    CategoryConfig,
    CategoryCrossCheckError,
    categorize,
    cross_check,
)
from harness.metrics.environment import (
    EnvironmentRun,
    ObservedEnvironment,
    environment_fields,
)
from harness.metrics.goals import (
    GoalOutcome,
    MappedGoal,
    ReportedGoal,
    goal_identity,
    map_goals,
)
from harness.metrics.markers import MarkerKind, Markers
from harness.metrics.outcome import RunOutcomeInput, TaskOutcome, task_outcome, within_tool_units
from harness.metrics.times import InvariantViolation, RawTimingFile, derive_times


def _mapped_goals() -> tuple[MappedGoal, ...]:
    return map_goals(
        [
            ReportedGoal("spark", "valid", "p.adb", 20, "P.F", "range"),
            ReportedGoal("spark", "invalid", "p.adb", 10, "P.F", "range"),
            ReportedGoal("spark", "valid", None, None, None, None),
        ],
        {
            "version": "map-v1",
            "spark": {"valid": "proved", "invalid": "unproved"},
        },
    ).goals


def test_goal_mapping_uses_source_order_and_identity_excludes_line() -> None:
    goals = _mapped_goals()

    assert goals[0].position_ordinal == 2
    assert goals[1].position_ordinal == 1
    assert goals[2].position_ordinal == NOT_AVAILABLE
    identity = goal_identity(goals[0])
    assert identity == ("spark", "p.adb", "P.F", "range", 2)
    assert goals[0].line not in identity


def test_unmapped_goal_sets_outcome_marker_and_preserves_status() -> None:
    result = map_goals(
        [ReportedGoal("verus", "future", "p.rs", 1, "p::f", "assert")],
        {"version": "v2", "verus": {}},
    )

    assert result.goals[0].goal_outcome is None
    assert result.goals[0].unmapped_status == "future"
    assert result.markers.has(MarkerKind.OUTCOME)


def test_zero_goal_completed_run_is_fully_verified_and_flagged() -> None:
    result = task_outcome(RunOutcomeInput(False, "has_results", "completed", ()))

    assert result.outcome is TaskOutcome.FULLY_VERIFIED
    assert result.zero_goal_attention


def test_partial_goal_results_have_no_task_result() -> None:
    result = task_outcome(RunOutcomeInput(False, "partial", "completed", _mapped_goals()))

    assert result.outcome is TaskOutcome.NOT_VERIFIED


def test_spark_within_tool_counts_goal_bearing_units() -> None:
    counts = within_tool_units(_mapped_goals()[:2], "spark", {})

    assert counts.reported == 1
    assert counts.fully_proved == 0


def test_category_no_results_is_not_available() -> None:
    result = categorize(
        (),
        {},
        CategoryConfig("cat-v1", "spark", ("runtime_checks",), "no_results"),
    )

    assert result.counts == NOT_AVAILABLE


def test_unrecognized_category_marks_outcome_incomplete_and_zero_fills() -> None:
    goal = _mapped_goals()[0]
    result = categorize(
        (goal,), {}, CategoryConfig("cat-v1", "spark", ("runtime_checks", "assertions"))
    )

    assert result.unrecognized_labels == ("range",)
    assert result.markers.has(MarkerKind.OUTCOME)
    assert isinstance(result.counts, dict)
    assert result.counts["assertions"] == {
        "proved": 0,
        "unproved": 0,
        "error": 0,
        "timeout": 0,
    }
    assert result.counts[NOT_AVAILABLE][GoalOutcome.PROVED.value] == 1


def test_summary_table_cross_check_detects_disagreement() -> None:
    result = categorize(
        _mapped_goals()[:2],
        {"range": "runtime_checks"},
        CategoryConfig("cat-v1", "spark", ("runtime_checks",)),
    )
    cross_check({"runtime_checks": 2}, result.counts)
    with pytest.raises(CategoryCrossCheckError, match="runtime_checks"):
        cross_check({"runtime_checks": 3}, result.counts)


def _observed_environment(**changes: object) -> ObservedEnvironment:
    values: dict[str, object] = {
        "tool_version": "GNATprove 27",
        "compiler_versions": {"gnat": "27"},
        "container_image_digest": "spark@sha256:abc",
        "hardware_id": "host-1",
        "solver_versions": {"z3": "4.13"},
        "repository_commit": "commit",
        "corpus_tree_hash_start": "corpus",
        "config_tree_hash_start": "config",
        "harness_version": "harness-commit",
        "corpus_tree_hash_end": "corpus",
        "config_tree_hash_end": "config",
        "gnatprove_z3_version": "4.12",
        "verus_z3_version": "4.13",
        "z3_version_used": "4.12",
    }
    values.update(changes)
    return ObservedEnvironment(**values)  # type: ignore[arg-type]


def test_z3_only_environment_records_both_z3_versions_and_used_version() -> None:
    result = environment_fields(
        _observed_environment(),
        EnvironmentRun("spark", "verification", "z3_only", ("z3",)),
    )

    assert result.gnatprove_z3_version == "4.12"
    assert result.verus_z3_version == "4.13"
    assert result.z3_version_used == "4.12"
    assert not result.markers.has(MarkerKind.ENVIRONMENT)


def test_tree_hash_change_marks_environment_incomplete() -> None:
    result = environment_fields(
        _observed_environment(config_tree_hash_end="changed"),
        EnvironmentRun("spark", "verification", solver_set=("z3",)),
    )

    assert result.markers.environment == ("changed:config",)


def test_baseline_tool_version_is_not_applicable() -> None:
    result = environment_fields(
        _observed_environment(tool_version=None),
        EnvironmentRun("c", "performance", unverified_baseline=True),
    )

    assert result.tool_version == NOT_APPLICABLE
    assert not result.markers.has(MarkerKind.ENVIRONMENT)


def test_times_derive_query_wall_cpu_and_truncation_from_raw_file() -> None:
    result = derive_times(
        RawTimingFile(
            tool="verus",
            tool_start_us=1_000,
            tool_exit_us=12_000,
            first_solver_start_us=2_000,
            last_solver_exit_us=10_000,
            container_startup_us=3_000,
            cgroup_usage_before_us=100,
            cgroup_usage_after_us=9_100,
            cores=4,
            termination_cause="wall_clock_exceeded",
            per_executable_cpu_us={"/bin/z3": 7_000},
            solver_executables={"z3": ("/bin/z3",)},
            tool_reported_solver_ms={"z3": 6},
        ),
        "query_mutation",
        {"G": {"z3_separate_process": True}},
    )

    assert result.wall_clock_ms == 8
    assert result.total_cpu_ms == 9
    assert result.solver_cpu_ms == 7
    assert result.verification_time_ms == 7
    assert result.truncated_by_termination
    assert result.tool_reported_per_solver_ms == {"z3": 6}


def test_unattributable_solver_time_marks_only_solver_field() -> None:
    result = derive_times(
        RawTimingFile("spark", 0, 5_000, 1_000, 0, 4_000, 2),
        "verification",
        {},
    )

    assert result.wall_clock_ms == 5
    assert result.total_cpu_ms == 4
    assert result.solver_cpu_ms == NOT_AVAILABLE
    assert result.markers.timing == ("solver_cpu_ms",)


def test_solver_cpu_above_total_raises_invariant_violation() -> None:
    raw = RawTimingFile(
        "spark",
        0,
        10_000,
        1_000,
        0,
        1_000,
        1,
        per_executable_cpu_us={"z3": 2_000},
        solver_executables={"z3": ("z3",)},
    )
    with pytest.raises(InvariantViolation, match="exceeds"):
        derive_times(raw, "verification", {})


def test_markers_deduplicate_details_and_report_present_kinds() -> None:
    markers = Markers().add(MarkerKind.ARTIFACT, "stdout", "stdout")

    assert markers.artifact == ("stdout",)
    assert markers.present() == (MarkerKind.ARTIFACT,)
