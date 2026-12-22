from __future__ import annotations

from pathlib import Path

import pytest

from harness.metrics.goals import map_goals
from harness.toolout.gnatprove import parse_gnatprove
from harness.toolout.verus import parse_verus

GOLDEN = Path(__file__).parent / "fixtures" / "golden" / "task17"


def test_gnatprove_parser_reads_sarif_statistics_summary_and_header() -> None:
    parsed = parse_gnatprove(
        {
            "sarif": (GOLDEN / "gnatprove.sarif").read_bytes(),
            "gnatprove.out": (GOLDEN / "gnatprove.out").read_bytes(),
        },
        {"preferred_goal_source": "sarif"},
    )

    assert len(parsed.goals) == 4
    assert parsed.goals[0].check_kind == "range_check"
    assert parsed.goal_statistics[0].prover == "z3"
    assert parsed.goal_statistics[0].steps == 120
    assert parsed.goal_statistics[0].time_ms == 7
    assert parsed.summary_totals == {
        "runtime_checks": 1,
        "flow_dependencies": 1,
        "initialization": 1,
        "functional_contracts": 1,
    }
    assert parsed.effective_command[:2] == ("gnatprove", "-P")
    assert "P.F" in parsed.analyzed_units.analyzed


def test_gnatprove_parser_preserves_unmapped_flow_and_package_goals() -> None:
    parsed = parse_gnatprove(
        {
            "sarif": (GOLDEN / "gnatprove.sarif").read_bytes(),
            "gnatprove.out": (GOLDEN / "gnatprove.out").read_bytes(),
        },
        {"preferred_goal_source": "sarif"},
    )
    mapped = map_goals(
        parsed.goals,
        {"version": "golden-v1", "spark": {"valid": "proved"}},
    )

    flow = next(goal for goal in parsed.goals if goal.check_kind == "flow_dependency")
    package = next(goal for goal in parsed.goals if goal.enclosing_unit == "P")
    assert parsed.goal_statistics[parsed.goals.index(flow)].prover is None
    assert package.file == "src/p.ads"
    assert mapped.unmapped_count == 1
    assert mapped.goals[-1].unmapped_status == "future-status"


def test_gnatprove_parser_falls_back_to_spark_json() -> None:
    parsed = parse_gnatprove(
        {"spark_files": ((GOLDEN / "sample.spark").read_bytes(),)},
        {"preferred_goal_source": "spark"},
    )

    assert parsed.goals[0].tool_status == "invalid"
    assert parsed.goals[0].enclosing_unit == "Q.G"
    assert parsed.goal_statistics[0].prover == "z3"


def test_verus_parser_reads_functions_errors_obligations_and_smt_times() -> None:
    parsed = parse_verus(
        (GOLDEN / "verus.json").read_bytes(),
        (GOLDEN / "verus.stdout").read_bytes(),
        {"function_details": True},
        {"per_assertion_results": True},
    )

    assert [
        (item.name, item.verified_count, item.error_count) for item in parsed.function_results
    ] == [
        ("crate::bad", 0, 1),
        ("crate::good", 2, 0),
    ]
    assert parsed.analyzed_units.analyzed == frozenset({"crate::bad", "crate::good"})
    assert [(goal.enclosing_unit, goal.tool_status) for goal in parsed.goals] == [
        ("crate::bad", "error"),
        ("crate::good", "verified"),
    ]
    assert parsed.per_function_smt_ms == {"crate::bad": 11, "crate::good": 5}
    assert parsed.tool_reported_solver_ms == {"z3": 16}


def test_verus_parser_rejects_disagreeing_stdout_summary() -> None:
    with pytest.raises(ValueError, match="disagrees"):
        parse_verus(
            (GOLDEN / "verus.json").read_bytes(),
            b"verification results:: 3 verified, 0 errors\n",
            {"function_details": True},
            {"per_assertion_results": True},
        )
