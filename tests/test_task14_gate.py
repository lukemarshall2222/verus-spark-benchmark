from __future__ import annotations

from pathlib import Path

import pytest

from harness.corpus.model import (
    AcceptedTaskVersion,
    EscapeHatchPermission,
    EscapeHatchPolicy,
    IntegerSemantics,
    PropertyLevel,
    Provenance,
    RecordedSpecElement,
    TaskDefinition,
)
from harness.enrollment.enroll import AssignmentAmended
from harness.gate.decision import ExclusionClass, GateInputs
from harness.gate.deviations import (
    assignment_amendment,
    counterbalancing_mismatch,
    invalid_invocation,
    out_of_order_start,
    participant_amendment,
    reopened_closed_task,
    unequal_training,
    unlogged_commit,
)
from harness.gate.environment import EnvironmentDeclaration
from harness.gate.environment import check as environment_check
from harness.gate.escape import check as escape_check
from harness.gate.evaluate import GateContext, NotGated, ProtocolGate
from harness.gate.freeze import freeze_check, record_frozen_specification
from harness.gate.incompleteness import consequences
from harness.gate.reevaluate import ReEvaluationError, manual_reevaluate
from harness.gate.reference import track6_readiness
from harness.gate.signoff import submit_signoff
from harness.gate.test_vectors import check as vector_check
from harness.gate.test_vectors import should_defer
from harness.manual.participants import AmendmentStored
from harness.spec.elements import SourceSpan, SpecElement
from harness.store.auth import default_principal
from harness.store.service import ResultsStoreService


class Extractor:
    def __init__(self, elements: tuple[SpecElement, ...] = (), fail: bool = False) -> None:
        self.elements = elements
        self.fail = fail

    def extract(
        self,
        tool: str,
        files: object,
        *,
        include_frame_conditions: bool,
    ) -> tuple[SpecElement, ...]:
        del tool, files, include_frame_conditions
        if self.fail:
            raise ValueError("parse failed")
        return self.elements


def task(*, track: int = 1, track6: bool = False) -> AcceptedTaskVersion:
    definition = TaskDefinition(
        task_id="task",
        track=track,
        property_levels=(PropertyLevel.FUNCTIONAL_CORRECTNESS,),
        integer_semantics=IntegerSemantics.MACHINE,
        track5_selected=False,
        track6_selected=track6,
        provenance=Provenance("collection", "spark", "port"),
        topics=("sorting",),
        runtime_depends_on_input_size=False,
        frame_condition_opt_in=False,
        test_vector_time_limit_ms=100,
        matched_task_set="A",
        translations={"spark": ("spec.ads",), "verus": ("spec.rs",)},
        neutral_specification=("neutral.md",),
        test_vectors=("v1",),
        escape_hatch_policy={
            "spark": EscapeHatchPolicy(False, (EscapeHatchPermission("allowed", 1),))
        },
    )
    element = RecordedSpecElement("pkg.f", "contract", "hash", "spec.ads", 2, 2)
    return AcceptedTaskVersion(
        "task",
        1,
        "task/task/v1",
        "corpus-commit",
        definition,
        "neutral",
        {"spark": "spark-hash", "verus": "verus-hash"},
        {"spark": (element,), "verus": ()},
        {"spark": "2", "verus": "2"},
        True,
        {},
    )


def signoff() -> dict[str, object]:
    return {
        "task_id": "task",
        "specification_hashes": {
            "neutral_specification": "neutral",
            "translations": {"spark": "spark-hash", "verus": "verus-hash"},
        },
        "integer_semantics": "machine",
        "property_levels": ["functional_correctness"],
        "reviewers": [
            {
                "reviewer_id": "s",
                "agreement": True,
                "respects_semantics_levels": True,
            },
            {
                "reviewer_id": "v",
                "agreement": True,
                "respects_semantics_levels": True,
            },
        ],
    }


def test_signoff_accepts_and_freezes_or_records_each_rejection() -> None:
    accepted = submit_signoff(signoff(), task(), {"s": "spark", "v": "verus"}, {})
    assert accepted.status == "accepted"
    assert accepted.frozen_specification is not None
    assert accepted.frozen_specification.elements["spark"][0].element_hash == "hash"

    bad = signoff()
    bad["integer_semantics"] = "mathematical"
    bad["reviewers"] = [
        {"reviewer_id": "s", "agreement": False, "respects_semantics_levels": False}
    ]
    rejected = submit_signoff(bad, task(), {"s": "spark", "v": "verus"}, {})
    codes = {reason["code"] for reason in rejected.reasons}
    assert {"integer_semantics_mismatch", "insufficient_reviewers", "reviewer_dissent"} <= codes
    assert rejected.status == "rejected"


def test_freeze_compares_only_frozen_elements_and_reports_parse_failure() -> None:
    frozen = record_frozen_specification(task(), "signoff", accepted_at=1)
    matching = SpecElement("pkg.f", "contract", ("x",), SourceSpan("solution.ads", 4, 4))
    adjusted = frozen.__class__(
        frozen.task_id,
        frozen.neutral_spec_hash,
        frozen.translation_hashes,
        {
            "spark": (
                frozen.elements["spark"][0].__class__(
                    "pkg.f", "contract", matching.hash, "spec.ads", 2
                ),
            )
        },
        frozen.integer_semantics,
        frozen.property_levels,
        frozen.signoff_id,
        frozen.accepted_at,
    )
    run = {"tool": "spark", "solution_files": {"solution.ads": "x"}}
    assert freeze_check(run, adjusted, Extractor((matching,))).result == "passed"
    failed = freeze_check(run, adjusted, Extractor(fail=True))
    assert failed.result == "not_completed"
    assert failed.reasons[0].code == "specification_check_not_completed"


def test_incompleteness_consequences_distinguish_invalid_and_metric_only() -> None:
    run = {
        "run_kind": "verification",
        "incompleteness_markers": {
            "outcome": ["unknown status"],
            "timing": ["solver cpu"],
            "artifact": ["queries", "optional-log"],
        },
    }
    result = consequences(
        run,
        cfg={"required_artifacts": {"verification": {"rederive": ["queries"]}}},
    )
    assert {reason.code for reason in result.reasons} == {
        "outcome_incomplete",
        "required_artifact_incomplete",
    }
    assert "timing:solver cpu" in result.unavailable_metrics
    assert "artifact:optional-log" in result.unavailable_metrics


def test_test_vector_deferral_timeout_invalid_supplier_and_flaky() -> None:
    run = {"record_id": "run", "run_kind": "verification", "created_at": 100}
    assert should_defer(run, None, None, now=149, timeout_ms=50) is not None
    assert should_defer(run, None, None, now=150, timeout_ms=50) is None
    invalid = {
        "eligible": False,
        "exclusion_reasons": [{"class": "invalid", "code": "bad"}],
    }
    assert (
        vector_check(run, {"test_vector_results": []}, invalid).reasons[0].exclusion_class
        is ExclusionClass.UNSCORED
    )
    flaky = {"test_vector_results": [{"vector_id": "v1", "outcome": "pass", "flaky": True}]}
    assert vector_check(run, flaky, {"eligible": True, "exclusion_reasons": []}).failing == (
        {"id": "v1", "result": "fail"},
    )


def test_environment_check_reports_each_gate_failure() -> None:
    declared = EnvironmentDeclaration(
        "pinned",
        {"timeout": 1},
        ("z3@1",),
        ("-O2",),
        "class-a",
        frozenset({"host-a"}),
        "corpus",
        "config",
        {"rlimit": 10},
    )
    run = {
        "run_kind": "verification",
        "container_image_digest": "other",
        "applied_prover_settings": {"timeout": 2},
        "solver_set": ["cvc5@1"],
        "hardware_id": "host-b",
        "corpus_commit": "old",
        "config_commit": "config",
        "in_source_limits": [{"kind": "rlimit", "value": 11, "file": "x", "line": 1}],
    }
    codes = {reason.code for reason in environment_check(run, declared).reasons}
    assert {
        "container_image_mismatch",
        "prover_settings_mismatch",
        "solver_set_mismatch",
        "hardware_class_mismatch",
        "unapproved_commit",
        "in_source_limit_exceeded",
    } <= codes


def test_escape_hatch_unpermitted_maximum_and_missing_count() -> None:
    run = {
        "run_kind": "verification",
        "escape_hatch_occurrences": [
            {"kind": "bad", "enclosing_unit": "f", "file": "x", "line": 1},
            {"kind": "allowed", "enclosing_unit": "g", "file": "x", "line": 2},
            {"kind": "allowed", "enclosing_unit": "h", "file": "x", "line": 3},
        ],
        "escape_hatch_counts": {"bad": 1, "allowed": 2},
        "coverage_check": {"result": "performed"},
    }
    policy = EscapeHatchPolicy(False, (EscapeHatchPermission("allowed", 1),))
    result = escape_check(run, policy, ("bad", "allowed", "missing"))
    codes = {reason.code for reason in result.reasons}
    assert {
        "unpermitted_escape_hatch",
        "escape_hatch_maximum_exceeded",
        "escape_hatch_occurrence_record_missing",
    } == codes


def test_reproduction_is_not_gated_and_manual_reevaluation_requires_reason(tmp_path: Path) -> None:
    with ResultsStoreService(tmp_path / "store.sqlite3") as store:
        run_id = store.append(
            default_principal("runner"),
            {"record_type": "run_record", "run_kind": "reproduction"},
        )
        gate = ProtocolGate(store, default_principal("protocol_gate"))
        context = GateContext(GateInputs("corpus", "cfg", "escape", "lines"))
        result = gate.evaluate(run_id, context)
        assert isinstance(result, NotGated)
        assert not store.query(record_type="gate_decision")
        with pytest.raises(ReEvaluationError, match="requires a reason"):
            manual_reevaluate(
                gate,
                store,
                default_principal("researcher"),
                [run_id],
                None,
                lambda _: context,
            )
        assert not store.query(record_type="re_evaluation_record")


def test_each_protocol_deviation_detector() -> None:
    commit = {
        "participant_id": "p",
        "task_id": "t",
        "tool": "spark",
        "commit": "c",
        "source_hash": "h",
    }
    deviation = unlogged_commit(commit, ())
    assert deviation is not None and deviation.kind == "unlogged_work"
    assert (
        participant_amendment(AmendmentStored("a", "p", "r", "why")).kind
        == "participant_record_amendment"
    )
    assert (
        assignment_amendment(AssignmentAmended("a", "p", "r", "why")).kind == "assignment_amendment"
    )
    enrollment = {
        "anonymized_id": "p",
        "task_order": ["a", "b"],
        "scheme": {"task_order": ["b", "a"]},
    }
    deviation = counterbalancing_mismatch(enrollment)
    assert deviation is not None and deviation.kind == "counterbalancing_mismatch"
    deviation = out_of_order_start({"participant_id": "p", "task_id": "b"}, enrollment, ())
    assert deviation is not None and deviation.kind == "work_out_of_task_order"
    participant = {
        "anonymized_id": "p",
        "arm": "Novice_Arm",
        "training_hours": {"spark": 1, "verus": 8},
    }
    deviation = unequal_training(participant, 8, "0.1")
    assert deviation is not None and deviation.kind == "unequal_training"
    invocation = {"participant_id": "p", "task_id": "t", "tool": "spark", "record_id": "i"}
    deviation = invalid_invocation(invocation, None)
    assert deviation is not None and deviation.kind == "unassigned_work"
    reopened = {**invocation, "created_at": 11}
    deviation = reopened_closed_task(reopened, {"end_time": 10})
    assert deviation is not None and deviation.kind == "reopened_closed_task"


def test_track6_readiness_lists_every_missing_item() -> None:
    result = track6_readiness(
        task(track6=True),
        [
            {
                "identifier": "cr1",
                "changes_neutral_specification": True,
                "changed_specification_parts": ["neutral_specification"],
                "test_vectors": [],
            }
        ],
    )
    assert not result.ready
    assert result.missing_items == (
        "cr1:spark_translation",
        "cr1:verus_translation",
        "cr1:test_vectors",
    )
