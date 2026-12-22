from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.enrollment import (
    AssignmentAmended,
    EnrollmentValidationError,
    balance_report,
    build_scheme,
    enroll,
)
from harness.manual import (
    AmendmentStored,
    ManualValidationError,
    submit_judgment,
    submit_participant,
    validate_manual,
)
from harness.store.auth import default_principal
from harness.store.service import ResultsStoreService

FIELD_DEFS = {
    "version": "fields-v1",
    "expressibility_judgment": {
        "required_fields": [
            "task_id",
            "neutral_specification_hash",
            "tool",
            "classification",
            "rationale",
            "reviewers",
            "date",
        ],
        "allowed_values": {
            "tool": ["spark", "verus"],
            "classification": ["expressible", "partially expressible", "not expressible"],
        },
    },
    "equivalence_sign_off": {
        "required_fields": [
            "task_id",
            "specification_hashes",
            "integer_semantics",
            "property_levels",
            "reviewers",
            "date",
        ],
        "allowed_values": {
            "integer_semantics": ["machine", "mathematical"],
            "property_levels": ["absence_of_runtime_errors", "functional_correctness"],
        },
    },
    "participant_record": {
        "required_fields": [
            "anonymized_id",
            "arm",
            "years_programming",
            "years_ada",
            "years_rust",
            "formal_methods_tools",
            "hours_spark",
            "hours_verus",
            "spark_skill",
            "verus_skill",
            "formal_methods_background",
            "spark_developer",
            "verus_developer",
            "spark_training_hours",
            "verus_training_hours",
            "training_materials_version",
            "consent_form_version",
        ],
        "allowed_values": {
            "arm": ["Expert_Arm", "Novice_Arm"],
            "formal_methods_background": ["none", "course", "research"],
        },
        "ranges": {
            "years_programming": [0, 100],
            "years_ada": [0, 100],
            "years_rust": [0, 100],
            "hours_spark": [0, 100000],
            "hours_verus": [0, 100000],
            "spark_skill": [1, 5],
            "verus_skill": [1, 5],
            "spark_training_hours": [0, 1000],
            "verus_training_hours": [0, 1000],
        },
    },
}
REGISTRY = {"spark-r": "spark", "verus-r": "verus", "spark-r2": "spark"}


@dataclass(frozen=True)
class Task:
    definition: object


CORPUS = {
    "both": Task(SimpleNamespace(translations={"spark": (), "verus": ()})),
    "spark-only": Task(SimpleNamespace(translations={"spark": ()})),
}


def judgment(**updates: object) -> dict[str, object]:
    value: dict[str, object] = {
        "record_type": "expressibility_judgment",
        "task_id": "both",
        "neutral_specification_hash": "a" * 64,
        "tool": "spark",
        "classification": "expressible",
        "rationale": "The translation covers every clause.",
        "reviewers": [
            {"reviewer_id": "spark-r", "classification": "expressible"},
            {"reviewer_id": "verus-r", "classification": "expressible"},
        ],
        "date": "2025-01-02",
    }
    value.update(updates)
    return value


def participant(participant_id: str = "p-001", **updates: object) -> dict[str, object]:
    value: dict[str, object] = {
        "record_type": "participant_record",
        "anonymized_id": participant_id,
        "arm": "Novice_Arm",
        "years_programming": 3,
        "years_ada": 1,
        "years_rust": 2,
        "formal_methods_tools": ["spark", "verus"],
        "hours_spark": 10,
        "hours_verus": 10,
        "spark_skill": 3,
        "verus_skill": 3,
        "formal_methods_background": "course",
        "spark_developer": False,
        "verus_developer": False,
        "spark_training_hours": 8,
        "verus_training_hours": 8,
        "training_materials_version": "training-v1",
        "consent_form_version": "consent-v1",
    }
    value.update(updates)
    return value


def test_manual_validation_reports_all_field_reviewer_task_and_partial_errors() -> None:
    invalid = judgment(
        task_id="missing",
        tool="other",
        classification="partially expressible",
        rationale="",
        reviewers=[{"reviewer_id": "unknown", "classification": "partially expressible"}],
        undeclared="value",
    )

    errors = validate_manual(invalid, FIELD_DEFS, REGISTRY, CORPUS)
    fields = {error.field for error in errors}

    assert {
        "task_id",
        "tool",
        "rationale",
        "reviewers.0.reviewer_id",
        "omitted_clauses",
        "undeclared",
    } <= fields


def test_manual_validation_enforces_ranges_and_single_tool_confirmation() -> None:
    invalid_participant = participant(spark_skill=6, years_programming=-1)
    participant_errors = validate_manual(invalid_participant, FIELD_DEFS, REGISTRY, CORPUS)
    signoff = {
        "record_type": "equivalence_sign_off",
        "task_id": "spark-only",
        "specification_hashes": {},
        "integer_semantics": "machine",
        "property_levels": ["functional_correctness"],
        "reviewers": [{"reviewer_id": "spark-r"}],
        "date": "2025-01-02",
    }
    signoff_errors = validate_manual(signoff, FIELD_DEFS, REGISTRY, CORPUS)

    assert {error.field for error in participant_errors} >= {"spark_skill", "years_programming"}
    assert any(
        error.field == "single_tool_not_expressible_confirmation" for error in signoff_errors
    )


def test_judgment_intake_is_atomic_and_requires_latest_replacement(tmp_path: Path) -> None:
    service = ResultsStoreService(tmp_path / "store.sqlite3")
    researcher = default_principal("researcher", "researcher-a")
    first = submit_judgment(judgment(), FIELD_DEFS, REGISTRY, CORPUS, service, researcher)

    before = service.query(record_type="expressibility_judgment")
    with pytest.raises(ManualValidationError) as rejected:
        submit_judgment(judgment(), FIELD_DEFS, REGISTRY, CORPUS, service, researcher)
    assert any(
        error.field == "replaces" and error.value == first for error in rejected.value.errors
    )
    assert service.query(record_type="expressibility_judgment") == before

    second = submit_judgment(
        judgment(replaces=first), FIELD_DEFS, REGISTRY, CORPUS, service, researcher
    )
    stored = service.get(second).record
    assert stored["neutral_spec_hash"] == "a" * 64
    assert stored["field_definition_version"] == "fields-v1"
    service.close()


def test_judgment_reviewer_checks_are_aggregated_and_store_unchanged(tmp_path: Path) -> None:
    service = ResultsStoreService(tmp_path / "store.sqlite3")
    researcher = default_principal("researcher")
    bad = judgment(
        reviewers=[
            {"reviewer_id": "verus-r", "classification": "not expressible"},
            {"reviewer_id": "verus-r", "classification": "expressible"},
        ]
    )

    with pytest.raises(ManualValidationError) as rejected:
        submit_judgment(bad, FIELD_DEFS, REGISTRY, CORPUS, service, researcher)

    messages = " ".join(error.message for error in rejected.value.errors)
    assert "distinct" in messages
    assert "must equal" in messages
    assert "Tool_Community" in messages
    assert not service.query(record_type="expressibility_judgment")
    service.close()


def test_participant_record_supersession_lock_and_researcher_amendment(tmp_path: Path) -> None:
    service = ResultsStoreService(tmp_path / "store.sqlite3")
    researcher = default_principal("researcher", "researcher-a")
    first = submit_participant(participant(), FIELD_DEFS, REGISTRY, CORPUS, service, researcher)
    with pytest.raises(ManualValidationError, match="duplicate anonymized ID"):
        submit_participant(participant(), FIELD_DEFS, REGISTRY, CORPUS, service, researcher)

    service.append(
        default_principal("runner"),
        {"record_type": "invocation_record", "participant_id": "p-001"},
    )
    with pytest.raises(ManualValidationError, match="locked"):
        submit_participant(
            participant(supersedes=first), FIELD_DEFS, REGISTRY, CORPUS, service, researcher
        )
    with pytest.raises(ManualValidationError, match="requires a reason"):
        submit_participant(
            participant(supersedes=first, researcher_amendment=True),
            FIELD_DEFS,
            REGISTRY,
            CORPUS,
            service,
            researcher,
        )

    events: list[AmendmentStored] = []
    amended = submit_participant(
        participant(
            supersedes=first,
            researcher_amendment=True,
            amendment_reason="Correct training hours",
            spark_training_hours=9,
        ),
        FIELD_DEFS,
        REGISTRY,
        CORPUS,
        service,
        researcher,
        event_sink=events.append,
    )
    assert service.get(amended).record["locked"] is True
    assert service.get(amended).record["training_hours"] == {"spark": 9, "verus": 8}
    assert events == [AmendmentStored(amended, "p-001", "researcher-a", "Correct training hours")]
    service.close()


def test_scheme_fixed_sequence_and_enrollment_balance(tmp_path: Path) -> None:
    scheme = build_scheme({"track-1": (["a1", "a2", "a3"], ["b1", "b2", "b3"])}, 3)
    assert len(scheme.orders) == 6
    assert len(scheme.entries) == 24
    assert [(entry.cell, entry.order_index) for entry in scheme.entries[:4]] == [
        (0, 0),
        (1, 1),
        (2, 2),
        (3, 3),
    ]

    service = ResultsStoreService(tmp_path / "store.sqlite3")
    researcher = default_principal("researcher")
    for index in range(7):
        novice = participant(f"p-{index:03}")
        enroll(
            novice,
            "Novice_Arm",
            service,
            researcher,
            scheme=scheme,
            training_budget=8,
            training_hour_tolerance="0.10",
            enrollment_timestamp=index,
        )
    report = balance_report(service.query(record_type="enrollment_record"), scheme)
    assert report.entry_spread == 1
    assert report.cell_spread == 1
    assert report.orders_used == (0, 1, 2, 3)
    assert report.position_counts
    service.close()


def test_expert_enrollment_records_seeded_random_order(tmp_path: Path) -> None:
    service = ResultsStoreService(tmp_path / "store.sqlite3")
    researcher = default_principal("researcher")
    expert = participant("expert", arm="Expert_Arm")
    enrollment_id = enroll(
        expert,
        "Expert_Arm",
        service,
        researcher,
        task_assignment={"spark": ["t1", "t2", "t3"]},
        random_seed=7,
        enrollment_timestamp=10,
    )
    stored = service.get(enrollment_id).record
    assert stored["tool_assignment"] == ["spark"]
    assert stored["expert_random_seed"] == 7
    task_order = stored["task_order"]
    assert isinstance(task_order, list)
    assert sorted(str(task) for task in task_order) == ["t1", "t2", "t3"]
    service.close()


def test_enrollment_rejects_every_invalid_assignment_without_storing(tmp_path: Path) -> None:
    service = ResultsStoreService(tmp_path / "store.sqlite3")
    researcher = default_principal("researcher")
    scheme = build_scheme({"pair": (["a1", "a2"], ["b1", "b2"])}, 2)

    with pytest.raises(EnrollmentValidationError) as missing:
        enroll(participant(), "Novice_Arm", service, researcher)
    assert {error.field for error in missing.value.errors} >= {
        "scheme",
        "training_budget",
        "training_hour_tolerance",
        "tool_assignment",
        "task_assignment",
        "task_order",
    }
    with pytest.raises(EnrollmentValidationError, match="exactly one Tool"):
        enroll(
            participant("expert", arm="Expert_Arm"),
            "Expert_Arm",
            service,
            researcher,
            task_assignment={"spark": ["a1"], "verus": ["b1"]},
            random_seed=1,
        )
    with pytest.raises(EnrollmentValidationError) as mismatch:
        enroll(
            participant("novice-2"),
            "Novice_Arm",
            service,
            researcher,
            scheme=scheme,
            task_assignment={"spark": ["a1"], "verus": ["a1"]},
            training_budget=8,
            training_hour_tolerance="0.1",
        )
    assert {error.field for error in mismatch.value.errors} >= {"task_assignment", "task_order"}
    assert not service.query(record_type="enrollment_record")
    service.close()


def test_assignment_locks_after_invocation_and_amendment_emits_event(tmp_path: Path) -> None:
    service = ResultsStoreService(tmp_path / "store.sqlite3")
    researcher = default_principal("researcher", "researcher-a")
    expert = participant("expert", arm="Expert_Arm")
    enroll(
        expert,
        "Expert_Arm",
        service,
        researcher,
        task_assignment={"spark": ["t1", "t2"]},
        random_seed=1,
    )
    service.append(
        default_principal("runner"),
        {"record_type": "invocation_record", "participant_id": "expert"},
    )
    with pytest.raises(EnrollmentValidationError, match="assignment is locked"):
        enroll(
            expert,
            "Expert_Arm",
            service,
            researcher,
            task_assignment={"spark": ["t2", "t1"]},
            random_seed=2,
        )

    events: list[AssignmentAmended] = []
    amended = enroll(
        expert,
        "Expert_Arm",
        service,
        researcher,
        task_assignment={"spark": ["t2", "t1"]},
        random_seed=2,
        amendment_reason="Correct task allocation",
        event_sink=events.append,
    )
    assert events == [
        AssignmentAmended(amended, "expert", "researcher-a", "Correct task allocation")
    ]
    current_report_records = service.query(record_type="enrollment_record")
    assert current_report_records[-1]["supersedes"] == current_report_records[0]["record_id"]
    service.close()
