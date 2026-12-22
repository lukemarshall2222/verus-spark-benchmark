"""Audited live Scheduler queue and Refusal_Log operations."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from typing import cast

from harness.canonical import CanonicalValue, decode, encode
from harness.ids import uuid7
from harness.store.auth import AuthContext
from harness.store.errors import AuthorizationError, QueueStateError
from harness.store.service import ResultsStoreService

EVENT_STATES = {
    "enqueued": "pending",
    "reserved": "reserved",
    "started": "running",
    "finished": "done",
    "abandoned": "abandoned",
}
_ALLOWED_EVENTS = {
    "pending": frozenset({"reserved", "abandoned"}),
    "reserved": frozenset({"started", "abandoned"}),
    "running": frozenset({"finished", "abandoned"}),
    "done": frozenset(),
    "abandoned": frozenset(),
}


@dataclass(frozen=True, slots=True, kw_only=True)
class SchedulerJob:
    job_id: str
    job_kind: str
    priority: int
    timed: bool
    host_affinity: str | None
    exclusive: bool
    references: Mapping[str, CanonicalValue]
    depends_on: tuple[str, ...]
    enqueued_at: int
    state: str
    reserved_host: str | None
    retries_allowed: int
    retries_used: int


class JobQueue:
    """Mutate operational queue rows only beside an immutable JobEvent append."""

    def __init__(self, service: ResultsStoreService) -> None:
        self._service = service

    @staticmethod
    def _authorize(auth: AuthContext) -> None:
        if not auth.can_append("job_event"):
            raise AuthorizationError("the Scheduler capability is required")

    @staticmethod
    def _job_from_row(row: sqlite3.Row) -> SchedulerJob:
        references = decode(row["references_json"])
        depends_on = decode(row["depends_on_json"])
        if not isinstance(references, dict) or not isinstance(depends_on, list):
            raise TypeError("invalid live queue JSON")
        if not all(isinstance(item, str) for item in depends_on):
            raise TypeError("invalid queue dependencies")
        string_dependencies = cast(list[str], depends_on)
        return SchedulerJob(
            job_id=cast(str, row["job_id"]),
            job_kind=cast(str, row["job_kind"]),
            priority=cast(int, row["priority"]),
            timed=bool(row["timed"]),
            host_affinity=cast(str | None, row["host_affinity"]),
            exclusive=bool(row["exclusive_job"]),
            references=references,
            depends_on=tuple(string_dependencies),
            enqueued_at=cast(int, row["enqueued_at"]),
            state=cast(str, row["state"]),
            reserved_host=cast(str | None, row["reserved_host"]),
            retries_allowed=cast(int, row["retries_allowed"]),
            retries_used=cast(int, row["retries_used"]),
        )

    def _event(
        self,
        *,
        job_id: str,
        job_kind: str,
        priority: int,
        event: str,
        host: str | None = None,
        produced: Mapping[str, CanonicalValue] | None = None,
        reason: str | None = None,
    ) -> dict[str, CanonicalValue]:
        value: dict[str, object] = {
            "record_type": "job_event",
            "job_id": job_id,
            "job_kind": job_kind,
            "priority": priority,
            "event": event,
            "time": self._service._now_ms(),
        }
        if host is not None:
            value["host"] = host
        if produced is not None:
            value["produced"] = produced
        if reason is not None:
            value["reason"] = reason
        return self._service._prepare_record(value)

    def enqueue(
        self,
        auth: AuthContext,
        *,
        job_kind: str,
        priority: int,
        timed: bool,
        references: Mapping[str, object] | None = None,
        depends_on: tuple[str, ...] = (),
        host_affinity: str | None = None,
        exclusive: bool = False,
        retries_allowed: int = 0,
        job_id: str | None = None,
    ) -> str:
        self._authorize(auth)
        identifier = job_id or str(uuid7())
        enqueued_at = self._service._now_ms()
        normalized_references = decode(encode(references or {}))
        if not isinstance(normalized_references, dict):
            raise TypeError("references must be an object")
        event = self._event(
            job_id=identifier,
            job_kind=job_kind,
            priority=priority,
            event="enqueued",
        )
        with self._service._storage.transaction() as connection:
            connection.execute(
                """INSERT INTO job_queue
                   (job_id, job_kind, priority, timed, host_affinity, exclusive_job,
                    references_json, depends_on_json, enqueued_at, state, reserved_host,
                    retries_allowed, retries_used)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', NULL, ?, 0)""",
                (
                    identifier,
                    job_kind,
                    priority,
                    int(timed),
                    host_affinity,
                    int(exclusive),
                    encode(normalized_references),
                    encode(list(depends_on)),
                    enqueued_at,
                    retries_allowed,
                ),
            )
            stored = self._service._append_in_transaction(connection, event)
        self._service._notify((stored,))
        return identifier

    def transition(
        self,
        auth: AuthContext,
        job_id: str,
        event: str,
        *,
        host: str | None = None,
        produced: Mapping[str, CanonicalValue] | None = None,
        reason: str | None = None,
    ) -> None:
        self._authorize(auth)
        if event not in EVENT_STATES or event == "enqueued":
            raise QueueStateError(f"invalid transition event: {event}")
        with self._service._storage.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM job_queue WHERE job_id = ?", (job_id,)
            ).fetchone()
            if row is None:
                raise QueueStateError(f"unknown job: {job_id}")
            current = cast(str, row["state"])
            if event not in _ALLOWED_EVENTS[current]:
                raise QueueStateError(f"cannot apply {event} to job in state {current}")
            if event == "reserved" and host is None:
                raise QueueStateError("reserved transition requires host")
            reserved_host = host if event == "reserved" else row["reserved_host"]
            if event == "started" and host is not None and host != row["reserved_host"]:
                raise QueueStateError("started host differs from reserved host")
            next_state = EVENT_STATES[event]
            connection.execute(
                "UPDATE job_queue SET state = ?, reserved_host = ? WHERE job_id = ?",
                (next_state, reserved_host, job_id),
            )
            prepared = self._event(
                job_id=job_id,
                job_kind=cast(str, row["job_kind"]),
                priority=cast(int, row["priority"]),
                event=event,
                host=cast(str | None, reserved_host),
                produced=produced,
                reason=reason,
            )
            stored = self._service._append_in_transaction(connection, prepared)
        self._service._notify((stored,))

    def next_for_host(self, auth: AuthContext, host: str) -> SchedulerJob | None:
        self._authorize(auth)
        with self._service._storage.read() as connection:
            rows = connection.execute(
                """SELECT * FROM job_queue
                   WHERE state = 'pending' AND (host_affinity IS NULL OR host_affinity = ?)
                   ORDER BY priority DESC, enqueued_at, job_id""",
                (host,),
            )
            for row in rows:
                dependencies = decode(row["depends_on_json"])
                if not isinstance(dependencies, list):
                    raise TypeError("invalid queue dependencies")
                incomplete = connection.execute(
                    """SELECT COUNT(*) FROM job_queue
                       WHERE job_id IN (SELECT value FROM json_each(?)) AND state != 'done'""",
                    (row["depends_on_json"],),
                ).fetchone()[0]
                if incomplete == 0:
                    return self._job_from_row(row)
        return None

    def get(self, auth: AuthContext, job_id: str) -> SchedulerJob:
        self._authorize(auth)
        with self._service._storage.read() as connection:
            row = connection.execute(
                "SELECT * FROM job_queue WHERE job_id = ?", (job_id,)
            ).fetchone()
        if row is None:
            raise QueueStateError(f"unknown job: {job_id}")
        return self._job_from_row(row)

    def append_refusal(self, auth: AuthContext, entry: Mapping[str, object]) -> str:
        value = dict(entry)
        value["record_type"] = "refusal_entry"
        return self._service.append(auth, value)
