from __future__ import annotations

import copy
from collections.abc import Callable
from types import MappingProxyType, SimpleNamespace
from typing import Any, cast

import pytest

from harness.config import approval
from harness.config.model import Config, Confirmation
from harness.corpus.accept import Accepted, accept_task
from harness.corpus.judgments import JudgmentStore, JudgmentTask, applicable_judgment
from harness.corpus.validate import ValidationContext, validate_task
from harness.spec.elements import (
    SourceSpan,
    SpecElement,
    element_hash,
    neutral_spec_hash,
    specification_hash,
)
from tests.task6_support import Extractor, Formatter, config_for, valid_task


def test_specification_hash_is_order_independent_and_element_sensitive() -> None:
    first = SpecElement("P.F", "contract", ("requires", "x", ">", "0"), SourceSpan("p.rs", 1, 1))
    second = SpecElement("P.G", "predicate", ("x", "==", "x"), SourceSpan("p.rs", 2, 2))

    assert specification_hash([first, second]) == specification_hash([second, first])
    assert element_hash(first.tokens) != element_hash((*first.tokens, ";"))
    assert (
        neutral_spec_hash({"spec.md": b"abc"}) == __import__("hashlib").sha256(b"abc").hexdigest()
    )


@pytest.mark.parametrize(
    ("mutate", "field"),
    [
        (
            lambda task: task.__setitem__("property_levels", ["absence_of_runtime_errors"]),
            "property_levels",
        ),
        (
            lambda task: task["test_vectors"][0].__setitem__("input", ["1.5"]),
            "test_vectors.0.input",
        ),
        (
            lambda task: task["escape_hatch_policy"]["spark"].update(
                {"forbid_all": False, "permitted": [{"kind": "unknown"}]}
            ),
            "escape_hatch_policy.spark",
        ),
        (
            lambda task: task["provenance"].update(
                {"source_collection": "SPARK by Example", "original_tool": "Verus"}
            ),
            "provenance",
        ),
        (
            lambda task: task.__setitem__("runtime_depends_on_input_size", True),
            "performance_inputs",
        ),
        (lambda task: task.__setitem__("track6_selected", True), "change_request_series"),
    ],
)
def test_validation_reports_track_io_policy_and_provenance_rules(
    mutate: Callable[[dict[str, Any]], object], field: str
) -> None:
    task, repo = valid_task()
    mutate(task)
    repo.install_task(task)
    errors = validate_task(task, ValidationContext(repo, repo.commit, config_for(repo)))

    assert any(error.field == field for error in errors)


def test_complete_task_validates() -> None:
    task, repo = valid_task()
    assert validate_task(task, ValidationContext(repo, repo.commit, config_for(repo))) == []


def test_applicable_judgment_uses_newest_valid_matching_hash() -> None:
    records = [
        {
            "record_id": "old",
            "record_type": "expressibility_judgment",
            "task_id": "t",
            "neutral_spec_hash": "h",
            "tool": "spark",
            "classification": "expressible",
            "rationale": "old",
            "reviewers": [
                {"reviewer_id": "s", "classification": "expressible", "tool_community": "spark"},
                {"reviewer_id": "v", "classification": "expressible", "tool_community": "verus"},
            ],
        },
        {
            "record_id": "new",
            "record_type": "expressibility_judgment",
            "task_id": "t",
            "neutral_spec_hash": "h",
            "tool": "spark",
            "classification": "not_expressible",
            "rationale": "new",
            "reviewers": [
                {
                    "reviewer_id": "s",
                    "classification": "not_expressible",
                    "tool_community": "spark",
                },
                {
                    "reviewer_id": "v",
                    "classification": "not_expressible",
                    "tool_community": "verus",
                },
            ],
        },
    ]
    store = SimpleNamespace(query=lambda **_: records)
    task = SimpleNamespace(task_id="t", neutral_spec_hash="h", track=2)

    judgment = applicable_judgment(cast(JudgmentTask, task), "spark", cast(JudgmentStore, store))
    assert judgment is not None
    assert judgment.record_id == "new"
    assert judgment.classification == "not_expressible"


def test_acceptance_records_hashes_and_retrievable_version() -> None:
    _, repo = valid_task()

    result = accept_task(repo, repo.commit, Extractor(), Formatter())

    assert isinstance(result, Accepted)
    assert result.version_id == "task/binary-search/v1"
    assert result.manifest["translation_hashes"]["spark"]


def _approval_config(*, omit_default: bool = False, unconfirmed_item: str | None = None) -> Config:
    _, repo = valid_task()
    base = config_for(repo)
    raw = copy.deepcopy(dict(base.raw))
    if omit_default:
        raw["escape_hatches"]["spark"] = [
            item for item in raw["escape_hatches"]["spark"] if item["kind"] != "pragma Assume"
        ]
    confirmations = {
        key: Confirmation(
            value.item,
            "unconfirmed" if key == unconfirmed_item else "confirmed",
            value.tool_version,
            value.image_digest,
            ("0" * 64,),
            value.values,
        )
        for key, value in base.confirmations.items()
    }
    return Config(
        base.repository_commit,
        base.schema_version,
        base.verification_core_count,
        base.performance_core,
        base.track7_cores,
        base.decimal_precision,
        MappingProxyType(raw),
        MappingProxyType(confirmations),
        base.analysis_plan,
        base.manual_record_fields,
        base.image_locks,
    )


def test_config_approval_blocks_unconfirmed_items(monkeypatch: pytest.MonkeyPatch) -> None:
    _, repo = valid_task()
    monkeypatch.setattr(
        approval, "load_config", lambda _repo, _commit: _approval_config(unconfirmed_item="I")
    )
    result = approval.approve(repo, repo.commit, "config", current_from=1)
    assert isinstance(result, approval.ApprovalRejected)
    assert any(error.field.startswith("confirmations.") for error in result.errors)


def test_config_approval_blocks_missing_default_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    _, repo = valid_task()
    monkeypatch.setattr(
        approval, "load_config", lambda _repo, _commit: _approval_config(omit_default=True)
    )
    result = approval.approve(repo, repo.commit, "config", current_from=1)
    assert isinstance(result, approval.ApprovalRejected)
    assert any("default entry omitted" in error.message for error in result.errors)


def test_config_approval_blocks_missing_cross_community_review(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, repo = valid_task()
    monkeypatch.setattr(approval, "load_config", lambda _repo, _commit: _approval_config())
    result = approval.approve(repo, repo.commit, "config", current_from=1)
    assert isinstance(result, approval.ApprovalRejected)
    assert {
        error.message.split()[1] for error in result.errors if "community review" in error.message
    } == {"spark", "verus"}


def test_corpus_approval_periods_close_at_next_entry() -> None:
    _, repo = valid_task()
    first = approval.approve(repo, repo.commit, "corpus", current_from=10)
    second = approval.approve(repo, repo.commit, "corpus", current_from=20)
    assert isinstance(first, approval.ApprovalAccepted)
    assert isinstance(second, approval.ApprovalAccepted)
    at_19 = approval.current_at(repo, "corpus", 19)
    at_20 = approval.current_at(repo, "corpus", 20)
    assert at_19 is not None and at_19.version_id.endswith("v1")
    assert at_20 is not None and at_20.version_id.endswith("v2")
