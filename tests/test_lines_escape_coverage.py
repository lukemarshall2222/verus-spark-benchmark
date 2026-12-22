from __future__ import annotations

from harness.canonical import NOT_AVAILABLE
from harness.metrics.coverage import (
    AnalyzedUnits,
    CompilationUnitStatus,
    CoverageResultKind,
    CoverageRun,
    ExecutableUnit,
    coverage_check,
)
from harness.metrics.escape import (
    EscapeList,
    EscapeRule,
    EscapeSpanMode,
    InSourceLimitRule,
    ItemSpan,
    ScannedToken,
    scan_escape_hatches,
    scan_in_source_limits,
)
from harness.metrics.lines import (
    ConstructSpan,
    LineCategory,
    LineClassificationRules,
    LineCounts,
    LineCountsNotAvailable,
    SourceToken,
    classify_lines,
)
from harness.metrics.markers import MarkerKind
from harness.spec.elements import SourceSpan


def test_line_classification_precedence_tokens_added_and_file_selection() -> None:
    files = {
        "solution.rs": "requires(x);\nproof();\nexecute();\n// comment\n",
        "driver.rs": "execute_driver();\n",
    }
    spans = (
        ConstructSpan("solution.rs", 1, 1, "spec"),
        ConstructSpan("solution.rs", 1, 1, "proof"),
        ConstructSpan(
            "solution.rs",
            2,
            2,
            "limit",
            (SourceToken("solution.rs", 2, "proof", "limit"),),
        ),
        ConstructSpan("solution.rs", 3, 3, "exec"),
    )
    rules = LineClassificationRules(
        "rules-v4",
        {
            "spec": LineCategory.SPECIFICATION,
            "proof": LineCategory.PROOF_ANNOTATION,
            "exec": LineCategory.EXECUTABLE,
        },
        counted_files=frozenset({"solution.rs"}),
        in_source_limit_kinds=frozenset({"limit"}),
    )

    result = classify_lines(
        files,
        spans,
        (),
        rules,
        starting_files={"solution.rs": "requires(x);\nexecute();\n"},
    )

    assert isinstance(result, LineCounts)
    assert result.rules_version == "rules-v4"
    assert result.total == 3
    assert result.assignments[("solution.rs", 1)] is LineCategory.PROOF_ANNOTATION
    assert result.assignments[("solution.rs", 2)] is LineCategory.PROOF_ANNOTATION
    assert result.added_by_category[LineCategory.PROOF_ANNOTATION] == 1
    assert ("driver.rs", 1) not in result.assignments


def test_unclassified_line_and_missing_rules_are_not_available() -> None:
    unclassified = classify_lines(
        {"solution.adb": "X := 1;"}, (), (), LineClassificationRules("v1", {})
    )
    missing = classify_lines({"solution.adb": "X := 1;"}, (), (), None)

    assert isinstance(unclassified, LineCountsNotAvailable)
    assert unclassified.value == NOT_AVAILABLE
    assert unclassified.unclassified_lines == (("solution.adb", 1),)
    assert unclassified.markers.has(MarkerKind.LINE_COUNT)
    assert isinstance(missing, LineCountsNotAvailable)
    assert missing.rules_version is None


def test_escape_spans_override_other_line_categories() -> None:
    result = classify_lines(
        {"solution.adb": "X := 1;\nY := 2;"},
        (
            ConstructSpan("solution.adb", 1, 1, "exec"),
            ConstructSpan("solution.adb", 2, 2, "exec"),
        ),
        (SourceSpan("solution.adb", 2, 2),),
        LineClassificationRules("v1", {"exec": LineCategory.EXECUTABLE}),
    )

    assert isinstance(result, LineCounts)
    assert result.assignments[("solution.adb", 2)] is LineCategory.TRUSTED_ESCAPE_HATCH


def test_scans_spark_mode_regions_in_each_file() -> None:
    rule = EscapeRule(
        "SPARK_Mode Off region",
        (("spark_mode", "=>", "off"),),
        EscapeSpanMode.REGION,
    )
    streams = {
        "parent.ads": (
            ScannedToken("spark_mode", 2, enclosing_unit="Parent"),
            ScannedToken("=>", 2, enclosing_unit="Parent"),
            ScannedToken("off", 2, enclosing_unit="Parent"),
        ),
        "parent-child.adb": (),
    }
    spans = (
        ItemSpan("parent.ads", 2, 8, "Parent", frozenset({rule.kind})),
        ItemSpan("parent-child.adb", 1, 12, "Parent.Child", frozenset({rule.kind})),
    )

    result = scan_escape_hatches(streams, spans, EscapeList("escape-v2", (rule,)))

    assert result.list_version == "escape-v2"
    assert result.counts == {rule.kind: 2}
    assert {
        (item.file, item.span_first_line, item.span_last_line) for item in result.occurrences
    } == {
        ("parent.ads", 2, 8),
        ("parent-child.adb", 1, 12),
    }


def test_scanner_ignores_constructs_absent_from_parser_tokens() -> None:
    # The source contains `assume` only in a comment/string. A parser token stream
    # omits comments and literals, so the scanner receives no matching token.
    result = scan_escape_hatches(
        {"solution.rs": (ScannedToken("let", 3), ScannedToken("x", 3))},
        (),
        EscapeList("v1", (EscapeRule("assume", (("assume",),)),)),
    )

    assert result.occurrences == ()
    assert result.counts == {"assume": 0}


def test_external_attribute_uses_marked_item_span() -> None:
    rule = EscapeRule(
        "verifier external_body",
        (("verifier", "external_body"),),
        EscapeSpanMode.ITEM,
    )
    result = scan_escape_hatches(
        {
            "solution.rs": (
                ScannedToken("#", 4),
                ScannedToken("[", 4),
                ScannedToken("verifier", 4),
                ScannedToken("::", 4),
                ScannedToken("external_body", 4),
                ScannedToken("]", 4),
            )
        },
        (ItemSpan("solution.rs", 5, 9, "crate::f", frozenset({rule.kind})),),
        EscapeList("v1", (rule,)),
    )

    occurrence = result.occurrences[0]
    assert (occurrence.line, occurrence.span_first_line, occurrence.span_last_line) == (4, 5, 9)


def test_unreadable_lists_and_unscannable_files_mark_inventory_incomplete() -> None:
    unreadable = scan_escape_hatches({}, (), None)
    unscanned = scan_escape_hatches(
        {"bad.rs": None}, (), EscapeList("v1", (EscapeRule("assume", (("assume",),)),))
    )
    limits = scan_in_source_limits({}, None, {})

    assert unreadable.markers.has(MarkerKind.ESCAPE_HATCH)
    assert unscanned.markers.escape_hatch == ("unscanned:bad.rs",)
    assert limits.markers.escape_hatch == ("unreadable:in_source_limit_list",)


def test_in_source_limit_records_value_and_cap() -> None:
    result = scan_in_source_limits(
        {
            "solution.rs": (
                ScannedToken("verifier", 2),
                ScannedToken("rlimit", 2),
                ScannedToken("20_000", 2),
            )
        },
        {
            "version": "limits-v3",
            "rules": (InSourceLimitRule("verifier rlimit", (("verifier", "rlimit"),)),),
        },
        {"verifier rlimit": 10_000},
    )

    assert result.list_version == "limits-v3"
    assert result.occurrences[0].value == 20_000
    assert result.occurrences[0].exceeds_cap


def test_coverage_not_performed_records_termination_cause() -> None:
    result = coverage_check(
        CoverageRun("spark", "wall_clock_exceeded", "partial"),
        (ExecutableUnit("P.F", "p.adb", 2, 5, "P"),),
        {},
        (),
    )

    assert result.result is CoverageResultKind.NOT_PERFORMED
    assert result.cause == "wall_clock_exceeded"
    assert result.occurrences == ()


def test_incomplete_compilation_unit_is_uncovered_even_when_reported() -> None:
    unit = ExecutableUnit("P.F", "p.adb", 2, 5, "P")
    result = coverage_check(
        CoverageRun("spark", "completed", "has_results"),
        (unit,),
        AnalyzedUnits(
            frozenset({"P.F"}),
            {"P": CompilationUnitStatus.INCOMPLETE_BECAUSE_OF_ERRORS},
        ),
        (),
    )

    assert result.result is CoverageResultKind.PERFORMED
    assert result.occurrences[0].kind == "unanalyzed unit"
    assert result.occurrences[0].span_last_line == 5


def test_unknown_coverage_marks_escape_hatch_incomplete() -> None:
    unit = ExecutableUnit("P.F", "p.adb", 2, 5, "P")
    result = coverage_check(
        CoverageRun("spark", "completed", "has_results"),
        (unit,),
        AnalyzedUnits(frozenset(), {"P": CompilationUnitStatus.UNKNOWN}),
        (),
    )

    assert result.result is CoverageResultKind.INCOMPLETE
    assert result.unknown_units == (unit,)
    assert result.markers.has(MarkerKind.ESCAPE_HATCH)


def test_analyzed_unit_with_zero_goals_is_covered() -> None:
    unit = ExecutableUnit("crate::f", "solution.rs", 1, 3, "crate")
    result = coverage_check(
        CoverageRun("verus", "completed", "has_results"),
        (unit,),
        {"crate::f": True},
        (),
    )

    assert result.result is CoverageResultKind.PERFORMED
    assert result.occurrences == ()
