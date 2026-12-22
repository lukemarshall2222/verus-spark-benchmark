"""Unit tests for the Results Store service and live queue."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

import pytest

from harness.store.auth import AuthContext, Role, TokenSigner, default_principal
from harness.store.client import StoreClient
from harness.store.errors import (
    AlreadySupersededError,
    AppendOnlyError,
    AuthenticationError,
    AuthorizationError,
    CorrectionValidationError,
    DuplicateRecordError,
)
from harness.store.queue import JobQueue
from harness.store.server import StoreServer
from harness.store.service import ResultsStoreService


def _derived(value: int = 1) -> dict[str, object]:
    return {"record_type": "derived_metric_record", "kind": "test", "value": value}


def test_participant_capabilities_allow_only_participant_events(tmp_path: Path) -> None:
    service = ResultsStoreService(tmp_path / "store.sqlite3")
    participant = default_principal("participant_environment", "participant-proxy")

    invocation_id = service.append(
        participant,
        {"record_type": "invocation_record", "participant_id": "anon-001"},
    )
    with pytest.raises(AuthorizationError, match="cannot append"):
        service.append(
            participant,
            {"record_type": "run_record", "run_kind": "verification"},
        )

    assert service.get(invocation_id).record["participant_id"] == "anon-001"
    audits = service.query(record_type="audit_record")
    assert audits[-1]["requester_name"] == "participant-proxy"
    assert audits[-1]["operation"] == "reject"
    service.close()


def test_modify_delete_and_duplicate_run_are_rejected_and_audited(tmp_path: Path) -> None:
    service = ResultsStoreService(tmp_path / "store.sqlite3")
    admin = default_principal("admin")
    runner = default_principal("runner", "runner-component")
    record_id = service.append(admin, _derived())
    original = dict(service.get(record_id).record)

    with pytest.raises(AppendOnlyError):
        service.modify(admin, record_id, {"value": 9})
    with pytest.raises(AppendOnlyError):
        service.delete(admin, record_id)

    run_id = "run-unique"
    service.append(
        runner,
        {"record_type": "run_record", "run_record_id": run_id, "run_kind": "verification"},
    )
    with pytest.raises(DuplicateRecordError):
        service.append(
            runner,
            {"record_type": "run_record", "run_record_id": run_id, "run_kind": "verification"},
        )

    assert service.get(record_id).record == original
    audits = service.query(record_type="audit_record")
    assert [audit["operation"] for audit in audits] == ["modify", "delete", "reject"]
    assert audits[-1]["requester_name"] == "runner-component"
    assert audits[-1]["target_id"] == run_id
    service.close()


def test_correction_validation_role_chain_current_content_and_audit(tmp_path: Path) -> None:
    service = ResultsStoreService(tmp_path / "store.sqlite3")
    admin = default_principal("admin")
    target = service.append(admin, _derived())
    unauthorized = AuthContext("analyst", frozenset(), frozenset({Role.RESEARCHER}))

    with pytest.raises(AuthorizationError, match="Data_Steward"):
        service.correct(unauthorized, target, {"value": 2}, "repair")
    steward = AuthContext("steward-a", frozenset(), frozenset({Role.DATA_STEWARD}))
    with pytest.raises(CorrectionValidationError) as missing:
        service.correct(steward, None, None, "")
    assert missing.value.fields == ("target_id", "content", "reason")
    with pytest.raises(CorrectionValidationError) as unknown:
        service.correct(steward, "missing", {"value": 2}, "repair")
    assert unknown.value.fields == ("target_id",)

    first = service.correct(steward, target, {"kind": "test", "value": 2}, "fix value")
    assert service.get(target).correction_ids == (first,)
    assert service.current_content(target) == {"kind": "test", "value": 2}
    with pytest.raises(AlreadySupersededError) as superseded:
        service.correct(steward, target, {"value": 3}, "second branch")
    assert superseded.value.latest_correction_id == first

    second = service.correct(steward, first, {"kind": "test", "value": 3}, "refine fix")
    assert service.get(target).correction_ids == (first, second)
    assert service.current_content(target) == {"kind": "test", "value": 3}

    audits = service.query(record_type="audit_record")
    assert audits[0]["requester_name"] == "analyst"
    correction_audits = []
    for audit in audits:
        detail = audit["detail"]
        if isinstance(detail, dict) and detail.get("reason") == "correction appended":
            correction_audits.append(detail)
    assert [detail["correction_id"] for detail in correction_audits] == [first, second]
    service.close()


def test_signed_tokens_bind_capability_and_mutual_tls_peer(tmp_path: Path) -> None:
    service = ResultsStoreService(tmp_path / "store.sqlite3")
    signer = TokenSigner()
    server = StoreServer(service, signer)
    principal = default_principal(
        "runner",
        tls_peer_fingerprint="sha256:peer-certificate",
    )
    token = signer.issue(principal, expires_at=int(time.time()) + 60)
    client = StoreClient(server, token, tls_peer_fingerprint="sha256:peer-certificate")

    record_id = client.append(
        {"record_type": "run_record", "run_kind": "verification", "task_id": "t"}
    )
    assert client.get(record_id).record["task_id"] == "t"
    wrong_peer = StoreClient(server, token, tls_peer_fingerprint="sha256:other")
    with pytest.raises(AuthenticationError, match="mutual-TLS"):
        wrong_peer.get(record_id)
    service.close()


def test_queue_updates_and_job_events_are_atomic_and_restart_checked(tmp_path: Path) -> None:
    path = tmp_path / "store.sqlite3"
    service = ResultsStoreService(path)
    scheduler = default_principal("scheduler")
    queue = JobQueue(service)
    job_id = queue.enqueue(
        scheduler,
        job_kind="verification",
        priority=10,
        timed=True,
        references={"run_to_perform": "future-run"},
    )
    queue.transition(scheduler, job_id, "reserved", host="host-a")
    queue.transition(scheduler, job_id, "started")
    queue.transition(scheduler, job_id, "finished", produced={"run_record": "run-result"})

    assert queue.get(scheduler, job_id).state == "done"
    assert [event["event"] for event in service.query(record_type="job_event")] == [
        "enqueued",
        "reserved",
        "started",
        "finished",
    ]
    service.close()

    connection = sqlite3.connect(path)
    connection.execute("UPDATE job_queue SET state = 'running' WHERE job_id = ?", (job_id,))
    connection.commit()
    connection.close()
    reopened = ResultsStoreService(path)
    assert len(reopened.queue_mismatches) == 1
    assert reopened.queue_mismatches[0].job_id == job_id
    assert reopened.queue_mismatches[0].queue_state == "running"
    assert reopened.queue_mismatches[0].event_state == "done"
    reopened.close()


def test_database_triggers_refuse_direct_record_updates_and_deletes(tmp_path: Path) -> None:
    path = tmp_path / "store.sqlite3"
    service = ResultsStoreService(path)
    service.append(default_principal("admin"), _derived())

    with (
        service._storage.transaction() as connection,
        pytest.raises(sqlite3.IntegrityError, match="append-only"),
    ):
        connection.execute("UPDATE records SET created_at = 0")
    with (
        service._storage.transaction() as connection,
        pytest.raises(sqlite3.IntegrityError, match="append-only"),
    ):
        connection.execute("DELETE FROM records")
    service.close()


def test_checkpoint_verifies_untampered_chain(tmp_path: Path) -> None:
    service = ResultsStoreService(tmp_path / "store.sqlite3")
    service.append(default_principal("admin"), _derived())
    checkpoint = service.checkpoint()

    assert checkpoint["record_type"] == "signed_chain_head"
    assert service.verify_chain().valid
    assert service.verify_against_checkpoints().valid
    service.close()
