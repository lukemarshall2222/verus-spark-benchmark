"""Single-writer append API for immutable benchmark evidence."""

from __future__ import annotations

import queue
import sqlite3
import threading
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, cast

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from harness.canonical import CanonicalValue, decode, encode
from harness.ids import uuid7
from harness.records import BaseRecord, record_to_dict
from harness.store.auth import AuthContext, Role
from harness.store.chain import (
    IntegrityReport,
    checkpoint_message,
    compute_record_hash,
    encode_signature,
    generate_signing_key,
    signer_key_id,
    verify_connection,
    verify_signature,
)
from harness.store.db import SQLiteStorage
from harness.store.errors import (
    AlreadySupersededError,
    AppendOnlyError,
    AuthorizationError,
    CorrectionValidationError,
    DuplicateRecordError,
    RecordNotFoundError,
)


class CheckpointPublisher(Protocol):
    """Publishes a signed checkpoint outside the Results Store."""

    def publish(self, tag: str, content: bytes) -> None: ...


@dataclass(frozen=True, slots=True)
class RecordView:
    record: Mapping[str, CanonicalValue]
    correction_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class QueueMismatch:
    job_id: str
    queue_state: str
    event_state: str | None


class Subscription(Iterator[Mapping[str, CanonicalValue]]):
    """Blocking notification stream returned by ``subscribe``."""

    def __init__(self, service: ResultsStoreService) -> None:
        self._service = service
        self._queue: queue.SimpleQueue[Mapping[str, CanonicalValue] | None] = queue.SimpleQueue()
        self._closed = False

    def __iter__(self) -> Subscription:
        return self

    def __next__(self) -> Mapping[str, CanonicalValue]:
        item = self._queue.get()
        if item is None:
            raise StopIteration
        return item

    def _notify(self, record: Mapping[str, CanonicalValue]) -> None:
        if not self._closed:
            self._queue.put(record)

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._service._remove_subscription(self)
            self._queue.put(None)


class ResultsStoreService:
    """Own the database connection and enforce append-only authenticated writes."""

    def __init__(
        self,
        database_path: str | Path,
        *,
        signing_key: Ed25519PrivateKey | None = None,
        checkpoint_publisher: CheckpointPublisher | None = None,
    ) -> None:
        self._storage = SQLiteStorage(database_path)
        self._signing_key = signing_key or generate_signing_key()
        self._checkpoint_publisher = checkpoint_publisher
        self._subscriptions: set[Subscription] = set()
        self._subscription_lock = threading.Lock()
        self.queue_mismatches = self.check_job_queue_consistency()

    @property
    def database_path(self) -> Path:
        return self._storage.path

    @property
    def checkpoint_public_key(self) -> Ed25519PublicKey:
        return self._signing_key.public_key()

    def close(self) -> None:
        with self._subscription_lock:
            subscriptions = tuple(self._subscriptions)
        for subscription in subscriptions:
            subscription.close()
        self._storage.close()

    def __enter__(self) -> ResultsStoreService:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    @staticmethod
    def _now_ms() -> int:
        return time.time_ns() // 1_000_000

    @staticmethod
    def _mapping(record: Mapping[str, object] | BaseRecord) -> dict[str, object]:
        if isinstance(record, BaseRecord):
            return cast(dict[str, object], record_to_dict(record))
        return dict(record)

    def _prepare_record(
        self,
        record: Mapping[str, object] | BaseRecord,
    ) -> dict[str, CanonicalValue]:
        raw = self._mapping(record)
        record_type = raw.get("record_type", raw.pop("type", None))
        if not isinstance(record_type, str) or not record_type:
            raise ValueError("record_type must be a non-empty string")
        record_id = raw.get("record_id")
        if record_id is None:
            record_id = str(uuid7())
        if not isinstance(record_id, str) or not record_id:
            raise ValueError("record_id must be a non-empty string")
        created_at = raw.get("created_at", self._now_ms())
        schema_version = raw.get("schema_version", 1)
        if not isinstance(created_at, int) or isinstance(created_at, bool):
            raise ValueError("created_at must be an integer millisecond timestamp")
        if not isinstance(schema_version, int) or isinstance(schema_version, bool):
            raise ValueError("schema_version must be an integer")
        raw["record_type"] = record_type
        raw["record_id"] = record_id
        raw["created_at"] = created_at
        raw["schema_version"] = schema_version
        raw.pop("record_hash", None)
        raw.pop("prev_hash", None)
        if record_type == "run_record":
            run_record_id = raw.get("run_record_id", record_id)
            if not isinstance(run_record_id, str) or not run_record_id:
                raise ValueError("run_record_id must be a non-empty string")
            raw["run_record_id"] = run_record_id
            if not isinstance(raw.get("run_kind"), str):
                raise ValueError("run_kind must be present on a Run_Record")
        # Encoding validates the complete graph and rejects floats. Decode gives
        # us the precise CanonicalValue shape used by storage and hashing.
        normalized = decode(encode(raw))
        if not isinstance(normalized, dict):
            raise TypeError("record must encode as a JSON object")
        return normalized

    @staticmethod
    def _head(connection: sqlite3.Connection) -> sqlite3.Row | None:
        row = connection.execute(
            "SELECT sequence, record_id, record_hash FROM records ORDER BY sequence DESC LIMIT 1"
        ).fetchone()
        return cast(sqlite3.Row | None, row)

    @staticmethod
    def _reference_values(
        value: CanonicalValue,
        *,
        prefix: str = "",
    ) -> Iterator[tuple[str, str]]:
        if isinstance(value, dict):
            for key, item in value.items():
                path = f"{prefix}.{key}" if prefix else key
                if isinstance(item, str) and (
                    key.endswith("_record_id")
                    or key.endswith("_run")
                    or key in {"supersedes", "target_id", "run_record"}
                ):
                    yield path, item
                else:
                    yield from ResultsStoreService._reference_values(item, prefix=path)
        elif isinstance(value, list):
            for index, item in enumerate(value):
                yield from ResultsStoreService._reference_values(item, prefix=f"{prefix}[{index}]")

    def _append_in_transaction(
        self,
        connection: sqlite3.Connection,
        prepared: dict[str, CanonicalValue],
    ) -> dict[str, CanonicalValue]:
        head = self._head(connection)
        previous_hash = None if head is None else cast(str, head["record_hash"])
        digest = compute_record_hash(prepared, previous_hash)
        stored = dict(prepared)
        stored["prev_hash"] = previous_hash
        stored["record_hash"] = digest
        content = encode(stored)
        record_id = cast(str, stored["record_id"])
        record_type = cast(str, stored["record_type"])
        try:
            connection.execute(
                """INSERT INTO records
                   (record_id, record_type, created_at, content, record_hash, prev_hash,
                    schema_version) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    record_id,
                    record_type,
                    stored["created_at"],
                    content,
                    digest,
                    previous_hash,
                    stored["schema_version"],
                ),
            )
            if record_type == "run_record":
                connection.execute(
                    "INSERT INTO run_record_ids(run_record_id, record_id) VALUES (?, ?)",
                    (stored["run_record_id"], record_id),
                )
            if record_type == "correction_record":
                connection.execute(
                    "INSERT INTO corrections(supersedes_id, correction_id) VALUES (?, ?)",
                    (stored["supersedes"], record_id),
                )
            for field_name, target_id in self._reference_values(stored):
                if target_id == record_id:
                    continue
                connection.execute(
                    """INSERT OR IGNORE INTO record_references
                       (source_record_id, field_name, target_record_id) VALUES (?, ?, ?)""",
                    (record_id, field_name, target_id),
                )
        except sqlite3.IntegrityError as error:
            raise DuplicateRecordError(f"duplicate record identifier: {record_id}") from error
        return stored

    def _notify(self, records: tuple[Mapping[str, CanonicalValue], ...]) -> None:
        with self._subscription_lock:
            subscriptions = tuple(self._subscriptions)
        for record in records:
            for subscription in subscriptions:
                subscription._notify(record)

    def subscribe(self) -> Subscription:
        subscription = Subscription(self)
        with self._subscription_lock:
            self._subscriptions.add(subscription)
        return subscription

    def _remove_subscription(self, subscription: Subscription) -> None:
        with self._subscription_lock:
            self._subscriptions.discard(subscription)

    def _audit_record(
        self,
        requester: str,
        target_id: str,
        operation: str,
        detail: Mapping[str, CanonicalValue] | str,
    ) -> dict[str, CanonicalValue]:
        return self._prepare_record(
            {
                "record_type": "audit_record",
                "requester_name": requester,
                "target_id": target_id,
                "operation": operation,
                "time": self._now_ms(),
                "detail": detail,
            }
        )

    def _append_audit(
        self,
        requester: str,
        target_id: str,
        operation: str,
        detail: Mapping[str, CanonicalValue] | str,
    ) -> Mapping[str, CanonicalValue]:
        prepared = self._audit_record(requester, target_id, operation, detail)
        with self._storage.transaction() as connection:
            stored = self._append_in_transaction(connection, prepared)
        self._notify((stored,))
        return stored

    def append(
        self,
        auth: AuthContext,
        record: Mapping[str, object] | BaseRecord,
    ) -> str:
        prepared = self._prepare_record(record)
        record_type = cast(str, prepared["record_type"])
        record_id = cast(str, prepared["record_id"])
        if not auth.can_append(record_type):
            self._append_audit(
                auth.name,
                record_id,
                "reject",
                {"reason": "capability denied", "record_type": record_type},
            )
            raise AuthorizationError(
                f"principal {auth.name!r} cannot append record type {record_type!r}"
            )

        if record_type == "correction_record":
            raise AuthorizationError("corrections must use the correct endpoint")
        if record_type in {"audit_record", "signed_chain_head", "job_event"}:
            # JobEvent writes must be coupled atomically to queue transitions.
            self._append_audit(
                auth.name,
                record_id,
                "reject",
                {"reason": "service-managed record type", "record_type": record_type},
            )
            raise AuthorizationError(f"record type {record_type!r} is service-managed")

        try:
            with self._storage.transaction() as connection:
                if record_type == "run_record":
                    duplicate = connection.execute(
                        "SELECT record_id FROM run_record_ids WHERE run_record_id = ?",
                        (prepared["run_record_id"],),
                    ).fetchone()
                    if duplicate is not None:
                        raise DuplicateRecordError(
                            f"duplicate Run_Record identifier: {prepared['run_record_id']}"
                        )
                stored = self._append_in_transaction(connection, prepared)
        except DuplicateRecordError:
            if record_type == "run_record":
                self._append_audit(
                    auth.name,
                    cast(str, prepared["run_record_id"]),
                    "reject",
                    {
                        "reason": "duplicate Run_Record identifier",
                        "submitted_record_id": record_id,
                    },
                )
            raise
        self._notify((stored,))
        return record_id

    def modify(self, auth: AuthContext, record_id: str, content: Mapping[str, object]) -> None:
        del content
        self._append_audit(auth.name, record_id, "modify", "immutable record modification refused")
        raise AppendOnlyError(f"record {record_id} is immutable")

    def delete(self, auth: AuthContext, record_id: str) -> None:
        self._append_audit(auth.name, record_id, "delete", "immutable record deletion refused")
        raise AppendOnlyError(f"record {record_id} is immutable")

    @staticmethod
    def _decode_row(row: sqlite3.Row) -> dict[str, CanonicalValue]:
        value = decode(row["content"])
        if not isinstance(value, dict):
            raise TypeError("stored record content is not an object")
        return value

    def _correction_ids(
        self,
        connection: sqlite3.Connection,
        record_id: str,
    ) -> tuple[str, ...]:
        chain: list[str] = []
        current = record_id
        while True:
            row = connection.execute(
                "SELECT correction_id FROM corrections WHERE supersedes_id = ?", (current,)
            ).fetchone()
            if row is None:
                return tuple(chain)
            current = cast(str, row["correction_id"])
            chain.append(current)

    def get(self, record_id: str) -> RecordView:
        with self._storage.read() as connection:
            row = connection.execute(
                "SELECT content FROM records WHERE record_id = ?", (record_id,)
            ).fetchone()
            if row is None:
                raise RecordNotFoundError(record_id)
            record = self._decode_row(row)
            correction_ids = self._correction_ids(connection, record_id)
        return RecordView(record, correction_ids)

    def current_content(self, record_id: str) -> Mapping[str, CanonicalValue]:
        view = self.get(record_id)
        if not view.correction_ids:
            return view.record
        latest = self.get(view.correction_ids[-1]).record
        content = latest.get("content")
        if not isinstance(content, dict):
            raise TypeError("stored correction content is not an object")
        return content

    def query(
        self,
        *,
        record_type: str | None = None,
        references: str | None = None,
    ) -> tuple[Mapping[str, CanonicalValue], ...]:
        parameters: list[str] = []
        if references is not None:
            sql = """SELECT DISTINCT r.content, r.sequence FROM records r
                     JOIN record_references x ON x.source_record_id = r.record_id
                     WHERE x.target_record_id = ?"""
            parameters.append(references)
            if record_type is not None:
                sql += " AND r.record_type = ?"
                parameters.append(record_type)
        else:
            sql = "SELECT content, sequence FROM records"
            if record_type is not None:
                sql += " WHERE record_type = ?"
                parameters.append(record_type)
        sql += " ORDER BY sequence"
        with self._storage.read() as connection:
            return tuple(self._decode_row(row) for row in connection.execute(sql, parameters))

    def append_artifact_entry(
        self,
        auth: AuthContext,
        entry: Mapping[str, object],
    ) -> str:
        """Append immutable artifact metadata through the single-writer boundary."""

        raw = dict(entry)
        artifact_entry_id = raw.get("artifact_entry_id")
        if artifact_entry_id is None:
            artifact_entry_id = str(uuid7())
            raw["artifact_entry_id"] = artifact_entry_id
        run_record_id = raw.get("run_record_id")
        kind = raw.get("kind")
        content_hash = raw.get("content_hash")
        scalar_fields = {
            "artifact_entry_id": artifact_entry_id,
            "run_record_id": run_record_id,
            "kind": kind,
            "content_hash": content_hash,
        }
        for field_name, value in scalar_fields.items():
            if not isinstance(value, str) or not value:
                raise ValueError(f"{field_name} must be a non-empty string")
        assert isinstance(artifact_entry_id, str)
        assert isinstance(run_record_id, str)
        assert isinstance(kind, str)
        assert isinstance(content_hash, str)
        if len(content_hash) != 64 or any(
            character not in "0123456789abcdef" for character in content_hash
        ):
            raise ValueError("content_hash must be a lowercase hexadecimal SHA-256 digest")
        if not auth.can_append("artifact_entry"):
            self._append_audit(
                auth.name,
                artifact_entry_id,
                "reject",
                {"reason": "capability denied", "entry_type": "artifact_entry"},
            )
            raise AuthorizationError(f"principal {auth.name!r} cannot append artifact entries")

        normalized = decode(encode(raw))
        if not isinstance(normalized, dict):
            raise TypeError("artifact entry must encode as a JSON object")
        try:
            with self._storage.transaction() as connection:
                connection.execute(
                    """INSERT INTO artifact_entries
                       (artifact_entry_id, run_record_id, kind, content_hash, metadata)
                       VALUES (?, ?, ?, ?, ?)""",
                    (
                        artifact_entry_id,
                        run_record_id,
                        kind,
                        content_hash,
                        encode(normalized),
                    ),
                )
        except sqlite3.IntegrityError as error:
            raise DuplicateRecordError(
                f"duplicate artifact entry identifier: {artifact_entry_id}"
            ) from error
        return artifact_entry_id

    def artifact_entries(
        self,
        *,
        run_record_id: str | None = None,
    ) -> tuple[Mapping[str, CanonicalValue], ...]:
        """Return artifact metadata in append order, optionally for one run."""

        parameters: tuple[str, ...] = ()
        sql = "SELECT metadata FROM artifact_entries"
        if run_record_id is not None:
            sql += " WHERE run_record_id = ?"
            parameters = (run_record_id,)
        sql += " ORDER BY rowid"
        with self._storage.read() as connection:
            entries: list[Mapping[str, CanonicalValue]] = []
            for row in connection.execute(sql, parameters):
                value = decode(row["metadata"])
                if not isinstance(value, dict):
                    raise TypeError("stored artifact metadata is not an object")
                entries.append(value)
        return tuple(entries)

    def correct(
        self,
        auth: AuthContext,
        target_id: str | None,
        content: Mapping[str, object] | None,
        reason: str | None,
    ) -> str:
        display_target = target_id or ""
        if not auth.has_role(Role.DATA_STEWARD):
            self._append_audit(
                auth.name,
                display_target,
                "reject",
                {"reason": "Data_Steward role required", "request": "correction"},
            )
            raise AuthorizationError("the Data_Steward role is required for corrections")

        invalid: list[str] = []
        if not target_id:
            invalid.append("target_id")
        if content is None:
            invalid.append("content")
        if not reason or not reason.strip():
            invalid.append("reason")
        if invalid:
            raise CorrectionValidationError(tuple(invalid))
        assert target_id is not None and content is not None and reason is not None
        normalized_content = decode(encode(content))
        if not isinstance(normalized_content, dict):
            raise CorrectionValidationError(("content",))

        correction_id = str(uuid7())
        prepared = self._prepare_record(
            {
                "record_id": correction_id,
                "record_type": "correction_record",
                "supersedes": target_id,
                "content": normalized_content,
                "reason": reason,
                "steward_name": auth.name,
            }
        )
        audit = self._audit_record(
            auth.name,
            target_id,
            "modify",
            {"reason": "correction appended", "correction_id": correction_id},
        )
        with self._storage.transaction() as connection:
            target = connection.execute(
                "SELECT 1 FROM records WHERE record_id = ?", (target_id,)
            ).fetchone()
            if target is None:
                raise CorrectionValidationError(("target_id",))
            existing = connection.execute(
                "SELECT correction_id FROM corrections WHERE supersedes_id = ?", (target_id,)
            ).fetchone()
            if existing is not None:
                latest = self._correction_ids(connection, target_id)[-1]
                raise AlreadySupersededError(latest)
            stored_correction = self._append_in_transaction(connection, prepared)
            stored_audit = self._append_in_transaction(connection, audit)
        self._notify((stored_correction, stored_audit))
        return correction_id

    def verify_chain(self) -> IntegrityReport:
        with self._storage.read() as connection:
            return verify_connection(connection)

    def checkpoint(self) -> Mapping[str, CanonicalValue]:
        with self._storage.transaction() as connection:
            head = self._head(connection)
            if head is None:
                raise ValueError("cannot checkpoint an empty Results Store")
            sequence = cast(int, head["sequence"])
            head_id = cast(str, head["record_id"])
            head_hash = cast(str, head["record_hash"])
            signature = self._signing_key.sign(checkpoint_message(head_id, head_hash, sequence))
            prepared = self._prepare_record(
                {
                    "record_type": "signed_chain_head",
                    "head_record_id": head_id,
                    "head_record_hash": head_hash,
                    "head_sequence": sequence,
                    "signature": encode_signature(signature),
                    "signer_key_id": signer_key_id(self._signing_key.public_key()),
                    "time": self._now_ms(),
                }
            )
            stored = self._append_in_transaction(connection, prepared)
        if self._checkpoint_publisher is not None:
            self._checkpoint_publisher.publish(f"chain-head/{sequence}", encode(stored))
        self._notify((stored,))
        return stored

    def verify_against_checkpoints(
        self,
        *,
        public_key: Ed25519PublicKey | None = None,
        external_checkpoints: tuple[Mapping[str, CanonicalValue], ...] = (),
    ) -> IntegrityReport:
        key = public_key or self._signing_key.public_key()
        stored_checkpoints = self.query(record_type="signed_chain_head")
        checkpoints = (*stored_checkpoints, *external_checkpoints)
        checked = 0
        with self._storage.read() as connection:
            for checkpoint in checkpoints:
                checked += 1
                try:
                    head_id = cast(str, checkpoint["head_record_id"])
                    head_hash = cast(str, checkpoint["head_record_hash"])
                    sequence = cast(int, checkpoint["head_sequence"])
                    signature = cast(str, checkpoint["signature"])
                except KeyError:
                    return IntegrityReport(False, checked, None, "checkpoint fields are missing")
                if not verify_signature(key, signature, head_id, head_hash, sequence):
                    return IntegrityReport(False, checked, head_id, "checkpoint signature differs")
                row = connection.execute(
                    "SELECT record_id, record_hash FROM records WHERE sequence = ?", (sequence,)
                ).fetchone()
                if row is None or row["record_id"] != head_id or row["record_hash"] != head_hash:
                    return IntegrityReport(False, checked, head_id, "signed chain head moved")
        return IntegrityReport(True, checked)

    def check_job_queue_consistency(self) -> tuple[QueueMismatch, ...]:
        from harness.store.queue import EVENT_STATES

        mismatches: list[QueueMismatch] = []
        with self._storage.read() as connection:
            jobs = connection.execute("SELECT job_id, state FROM job_queue ORDER BY job_id")
            for job in jobs:
                event_row = connection.execute(
                    """SELECT content FROM records
                       WHERE record_type = 'job_event'
                         AND json_extract(CAST(content AS TEXT), '$.job_id') = ?
                       ORDER BY sequence DESC LIMIT 1""",
                    (job["job_id"],),
                ).fetchone()
                event_state: str | None = None
                if event_row is not None:
                    event = self._decode_row(event_row)
                    event_name = event.get("event")
                    if isinstance(event_name, str):
                        event_state = EVENT_STATES.get(event_name)
                if event_state != job["state"]:
                    mismatches.append(
                        QueueMismatch(
                            cast(str, job["job_id"]), cast(str, job["state"]), event_state
                        )
                    )
        return tuple(mismatches)
