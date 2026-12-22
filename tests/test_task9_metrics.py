from __future__ import annotations

from harness.canonical import NOT_AVAILABLE
from harness.metrics.broken_goals import (
    ChangeRequest,
    MaintenanceRun,
    MaintenanceSolution,
    broken_goals,
    pre_change_run,
)
from harness.metrics.callgraph import (
    CallGraph,
    ModuleElaboration,
    PackageElaboration,
    add_implicit_nodes,
)
from harness.metrics.cr_matching import match_across_cr
from harness.metrics.entry_points import EntryPointRun, entry_point_results
from harness.metrics.goals import GoalOutcome, MappedGoal
from harness.metrics.outcome import TaskOutcome
from harness.metrics.patch import parse_patch


def _goal(
    file: str,
    line: int,
    unit: str,
    outcome: GoalOutcome,
    ordinal: int = 1,
    *,
    category: str = "assertions",
) -> MappedGoal:
    return MappedGoal(
        "spark",
        outcome.value,
        file,
        line,
        unit,
        "assert",
        ordinal,
        outcome,
        None,
        category,
    )


def test_call_graph_adds_elaboration_nodes_and_attributes_package_goals() -> None:
    base = CallGraph(("Main", "P.Helper"), {"Main": ("P.Helper",)})
    graph = add_implicit_nodes(
        base,
        (PackageElaboration("P", "p.ads", "p.adb", ("P.Helper",), (), "Main"),),
    )
    goals = (
        _goal("p.ads", 4, "P", GoalOutcome.UNPROVED),
        _goal("main.adb", 8, "Main", GoalOutcome.PROVED),
    )

    result = entry_point_results(
        EntryPointRun("spark", "completed", "has_results"),
        goals,
        graph,
        ("Main", "Missing"),
        {"call_graph_extraction_version": "cg-v3"},
    )

    assert graph.attribution_node("P", "p.ads") == "P'Elab_Spec"
    assert "P'Elab_Spec" in graph.descendants("Main")
    assert result.call_graph_version == "cg-v3"
    assert result.declared == 2
    assert result.fully_proved == 0
    assert isinstance(result.per_entry, tuple)
    assert result.per_entry[0].qualified_name == "Main"
    assert not result.per_entry[0].fully_proved
    assert not result.per_entry[1].fully_proved


def test_library_elaboration_does_not_affect_unrelated_entry_point() -> None:
    graph = add_implicit_nodes(
        CallGraph(("Main",)),
        (PackageElaboration("Library", "library.ads", "library.adb"),),
    )
    result = entry_point_results(
        EntryPointRun("spark", "completed", "has_results"),
        (_goal("library.ads", 2, "Library", GoalOutcome.UNPROVED),),
        graph,
        ("Main",),
        {"call_graph_version": "v1"},
    )

    assert result.fully_proved == 1


def test_verus_module_nodes_require_confirmation_e() -> None:
    module = ModuleElaboration("crate", ("crate::f",))
    base = CallGraph(("crate::f",))

    assert module.node not in add_implicit_nodes(base, modules=(module,)).nodes
    confirmed = add_implicit_nodes(
        base, modules=(module,), confirmations={"E": {"module_level_obligations": True}}
    )
    assert module.node in confirmed.nodes


def test_entry_points_not_available_records_every_applicable_reason() -> None:
    unmapped = _goal("x.rs", 1, "missing", GoalOutcome.PROVED)
    unmapped = MappedGoal(
        unmapped.tool,
        "future",
        unmapped.file,
        unmapped.line,
        unmapped.enclosing_unit,
        unmapped.check_kind,
        unmapped.position_ordinal,
        None,
        "future",
        unmapped.goal_category,
    )
    result = entry_point_results(
        EntryPointRun("verus", "timeout", "partial"),
        (unmapped,),
        None,
        ("entry",),
        {"call_graph_version": "v1"},
        extraction_error="parser failed",
    )

    assert result.declared == NOT_AVAILABLE
    assert any("did not complete" in reason for reason in result.reasons)
    assert any("parser failed" in reason for reason in result.reasons)
    assert any("unmapped" in reason for reason in result.reasons)


def test_patch_maps_context_renames_deletions_and_replacements() -> None:
    patch = parse_patch(
        """diff --git a/old.adb b/new.adb
similarity index 80%
rename from old.adb
rename to new.adb
--- a/old.adb
+++ b/new.adb
@@ -2,4 +2,5 @@
 context
-old-a
-old-b
+new-a
+new-b
+new-c
 context-two
"""
    )

    assert patch.map_file("old.adb") == "new.adb"
    assert patch.map_line("old.adb", 1) == 1
    assert patch.map_line("old.adb", 2) == 2
    assert patch.map_line("old.adb", 3) is None
    assert patch.map_line("old.adb", 4) is None
    assert patch.map_line("old.adb", 5) == 6
    assert patch.map_line("old.adb", 6) == 7
    assert patch.pre_changed("old.adb", 3)
    assert patch.post_added("new.adb", 5)

    deleted = parse_patch(
        """diff --git a/gone.rs b/gone.rs
deleted file mode 100644
--- a/gone.rs
+++ /dev/null
@@ -1,1 +0,0 @@
-old
"""
    )
    assert deleted.map_file("gone.rs") is None
    assert deleted.map_line("gone.rs", 1) is None


def test_matching_uses_position_order_and_marks_missing_fields_removed() -> None:
    patch = parse_patch(
        """diff --git a/p.adb b/p.adb
--- a/p.adb
+++ b/p.adb
@@ -1,3 +1,3 @@
 same
-old
+new
 end
"""
    )
    missing = MappedGoal(
        "spark",
        "valid",
        NOT_AVAILABLE,
        NOT_AVAILABLE,
        "P.F",
        "assert",
        NOT_AVAILABLE,
        GoalOutcome.PROVED,
        None,
    )
    pre = (
        _goal("p.adb", 1, "P.F", GoalOutcome.PROVED, 2),
        _goal("p.adb", 1, "P.F", GoalOutcome.PROVED, 1),
        _goal("p.adb", 2, "P.F", GoalOutcome.PROVED, 3),
        missing,
    )
    post = (
        _goal("p.adb", 1, "P.F", GoalOutcome.PROVED, 1),
        _goal("p.adb", 1, "P.F", GoalOutcome.PROVED, 2),
        _goal("p.adb", 2, "P.F", GoalOutcome.UNPROVED, 3),
    )

    result = match_across_cr(pre, post, patch)

    assert [(match.pre_index, match.post_index) for match in result.matched] == [
        (0, 1),
        (1, 0),
        (2, 2),
    ]
    assert result.removed == (missing,)
    assert result.added == ()


def _run(
    run_id: str,
    start: int,
    outcome: TaskOutcome | None,
    goals: tuple[MappedGoal, ...],
    *,
    completed: bool = True,
    incomplete: bool = False,
) -> MaintenanceRun:
    return MaintenanceRun(
        run_id,
        "before",
        "primary",
        start,
        start + 1,
        "completed" if completed else "timeout",
        "has_results" if completed else "partial",
        incomplete,
        outcome,
        goals,
    )


def test_pre_change_run_prefers_earliest_eligible_fully_verified_then_fallback() -> None:
    goals = (_goal("p.adb", 1, "P.F", GoalOutcome.PROVED),)
    runs = (
        _run("fallback", 1, TaskOutcome.PARTIALLY_VERIFIED, goals),
        _run("later-eligible", 3, TaskOutcome.FULLY_VERIFIED, goals),
        _run("earlier-eligible", 2, TaskOutcome.FULLY_VERIFIED, goals),
    )
    cr = ChangeRequest("cr", "before", {"spark": parse_patch("")})
    solution = MaintenanceSolution("s", "spark")

    selected = pre_change_run(
        cr,
        solution,
        runs,
        {"earlier-eligible": True, "later-eligible": True},
        pre_repair_end=10,
    )
    assert selected is not None and selected.run_id == "earlier-eligible"

    fallback = pre_change_run(cr, solution, runs, {}, pre_repair_end=10)
    assert fallback is not None and fallback.run_id == "fallback"


def test_broken_goals_take_values_from_the_required_source_runs() -> None:
    patch = parse_patch(
        """diff --git a/p.adb b/p.adb
--- a/p.adb
+++ b/p.adb
@@ -1,2 +1,2 @@
-old
+new
 context
"""
    )
    pre_goals = (
        _goal("p.adb", 1, "P.F", GoalOutcome.PROVED, category="contracts"),
        _goal("p.adb", 2, "P.F", GoalOutcome.PROVED, category="assertions"),
    )
    post_goals = (
        _goal("p.adb", 1, "P.F", GoalOutcome.UNPROVED, category="contracts"),
        _goal("p.adb", 2, "P.F", GoalOutcome.PROVED, category="assertions"),
        _goal("p.adb", 3, "P.F", GoalOutcome.ERROR, 3, category="runtime_checks"),
    )
    pre = _run("pre", 1, TaskOutcome.FULLY_VERIFIED, pre_goals)
    repair = MaintenanceRun(
        "repair",
        "after",
        "primary",
        4,
        5,
        "completed",
        "has_results",
        False,
        TaskOutcome.PARTIALLY_VERIFIED,
        post_goals,
    )

    result = broken_goals(
        ChangeRequest("cr", "before", {"spark": patch}),
        MaintenanceSolution("s", "spark"),
        (pre,),
        {"pre": True},
        repair,
    )

    assert result.counts == {"broke": 1, "added": 1, "removed": 0}
    assert isinstance(result.broke, tuple) and result.broke[0].run_id == "repair"
    assert result.broke[0].goal_category == "contracts"
    assert result.broke[0].goal_outcome is GoalOutcome.UNPROVED
    assert isinstance(result.added, tuple) and result.added[0].run_id == "repair"


def test_broken_goals_not_available_lists_pre_repair_failures() -> None:
    repair = MaintenanceRun(
        "repair",
        "after",
        "primary",
        4,
        5,
        "timeout",
        "partial",
        True,
        None,
        (),
        "solver crashed",
    )
    result = broken_goals(
        ChangeRequest("cr", "before", {}),
        MaintenanceSolution("s", "spark"),
        (),
        {},
        repair,
    )

    assert not result.available
    assert result.counts == NOT_AVAILABLE
    assert any("solver crashed" in reason for reason in result.reasons)
    assert "Pre_Repair run is outcome-incomplete" in result.reasons
    assert "no pre-change Verification_Run" in result.reasons
