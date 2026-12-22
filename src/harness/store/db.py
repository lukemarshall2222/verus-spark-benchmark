"""SQLite storage engine for the append-only Results Store."""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Protocol


class StorageEngine(Protocol):
    """Backend contract retained for a future PostgreSQL implementation."""

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]: ...

    def close(self) -> None: ...


_SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;
PRAGMA synchronous=FULL;

CREATE TABLE IF NOT EXISTS records (
    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    record_id TEXT NOT NULL UNIQUE,
    record_type TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    content BLOB NOT NULL,
    record_hash TEXT NOT NULL,
    prev_hash TEXT,
    schema_version INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS records_type_created_idx ON records(record_type, created_at);
CREATE INDEX IF NOT EXISTS records_hash_idx ON records(record_hash);

CREATE TRIGGER IF NOT EXISTS records_no_update
BEFORE UPDATE ON records
BEGIN SELECT RAISE(ABORT, 'records are append-only'); END;
CREATE TRIGGER IF NOT EXISTS records_no_delete
BEFORE DELETE ON records
BEGIN SELECT RAISE(ABORT, 'records are append-only'); END;

CREATE TABLE IF NOT EXISTS run_record_ids (
    run_record_id TEXT PRIMARY KEY,
    record_id TEXT NOT NULL UNIQUE REFERENCES records(record_id)
);
CREATE TRIGGER IF NOT EXISTS run_record_ids_no_update
BEFORE UPDATE ON run_record_ids
BEGIN SELECT RAISE(ABORT, 'run identifiers are append-only'); END;
CREATE TRIGGER IF NOT EXISTS run_record_ids_no_delete
BEFORE DELETE ON run_record_ids
BEGIN SELECT RAISE(ABORT, 'run identifiers are append-only'); END;

CREATE TABLE IF NOT EXISTS corrections (
    supersedes_id TEXT PRIMARY KEY,
    correction_id TEXT NOT NULL UNIQUE REFERENCES records(record_id)
);
CREATE TRIGGER IF NOT EXISTS corrections_no_update
BEFORE UPDATE ON corrections
BEGIN SELECT RAISE(ABORT, 'correction links are append-only'); END;
CREATE TRIGGER IF NOT EXISTS corrections_no_delete
BEFORE DELETE ON corrections
BEGIN SELECT RAISE(ABORT, 'correction links are append-only'); END;

CREATE TABLE IF NOT EXISTS record_references (
    source_record_id TEXT NOT NULL REFERENCES records(record_id),
    field_name TEXT NOT NULL,
    target_record_id TEXT NOT NULL,
    PRIMARY KEY(source_record_id, field_name, target_record_id)
);
CREATE INDEX IF NOT EXISTS record_references_target_idx
    ON record_references(target_record_id, field_name);
CREATE TRIGGER IF NOT EXISTS references_no_update
BEFORE UPDATE ON record_references
BEGIN SELECT RAISE(ABORT, 'record references are append-only'); END;
CREATE TRIGGER IF NOT EXISTS references_no_delete
BEFORE DELETE ON record_references
BEGIN SELECT RAISE(ABORT, 'record references are append-only'); END;

CREATE TABLE IF NOT EXISTS artifact_entries (
    artifact_entry_id TEXT PRIMARY KEY,
    run_record_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    metadata BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS artifact_run_idx ON artifact_entries(run_record_id);
CREATE TRIGGER IF NOT EXISTS artifact_entries_no_update
BEFORE UPDATE ON artifact_entries
BEGIN SELECT RAISE(ABORT, 'artifact entries are append-only'); END;
CREATE TRIGGER IF NOT EXISTS artifact_entries_no_delete
BEFORE DELETE ON artifact_entries
BEGIN SELECT RAISE(ABORT, 'artifact entries are append-only'); END;

CREATE TABLE IF NOT EXISTS job_queue (
    job_id TEXT PRIMARY KEY,
    job_kind TEXT NOT NULL,
    priority INTEGER NOT NULL,
    timed INTEGER NOT NULL,
    host_affinity TEXT,
    exclusive_job INTEGER NOT NULL,
    references_json BLOB NOT NULL,
    depends_on_json BLOB NOT NULL,
    enqueued_at INTEGER NOT NULL,
    state TEXT NOT NULL,
    reserved_host TEXT,
    retries_allowed INTEGER NOT NULL,
    retries_used INTEGER NOT NULL
);
"""


class SQLiteStorage:
    """Thread-safe SQLite connection configured for WAL and durable appends."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._connection = sqlite3.connect(
            self.path,
            isolation_level=None,
            check_same_thread=False,
        )
        self._connection.row_factory = sqlite3.Row
        self._connection.executescript(_SCHEMA)

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                yield self._connection
            except BaseException:
                self._connection.rollback()
                raise
            else:
                self._connection.commit()

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            yield self._connection

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    def pragmas(self) -> Mapping[str, str | int]:
        with self.read() as connection:
            journal_mode = connection.execute("PRAGMA journal_mode").fetchone()[0]
            foreign_keys = connection.execute("PRAGMA foreign_keys").fetchone()[0]
        return {"journal_mode": journal_mode, "foreign_keys": foreign_keys}
