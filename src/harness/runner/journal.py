"""Durable started-run journal and crash reconstruction."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, cast

from harness.canonical import NOT_AVAILABLE, CanonicalValue, decode, encode
from harness.records import record_to_dict
from harness.runner.assemble import assemble
from harness.store.errors import DuplicateRecordError


class JournalStore(Protocol):
    def append(self, record: Mapping[str, object]) -> str: ...


@dataclass(frozen=True, slots=True)
class StartedRun:
    """The applied values durable before a run's first measured process."""

    run_id: str
    run_kind: str
    created_at: int
    applied: Mapping[str, CanonicalValue]

    def mapping(self) -> dict[str, CanonicalValue]:
        return {
            "run_id": self.run_id,
            "run_kind": self.run_kind,
            "created_at": self.created_at,
            "applied": dict(self.applied),
        }


class StartedRunJournal:
    """One atomically replaced and fsynced file per started run."""

    def __init__(self, directory: str | Path) -> None:
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)

    def _path(self, run_id: str) -> Path:
        if not run_id or any(
            character not in "0123456789abcdefghijklmnopqrstuvwxyz-" for character in run_id.lower()
        ):
            raise ValueError("run_id is not safe for the journal")
        return self.directory / f"{run_id}.json"

    def start(self, entry: StartedRun) -> None:
        destination = self._path(entry.run_id)
        temporary = destination.with_suffix(".tmp")
        data = encode(entry.mapping())
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, destination)
            self._sync_directory()
        finally:
            temporary.unlink(missing_ok=True)

    def finish(self, run_id: str) -> None:
        path = self._path(run_id)
        path.unlink(missing_ok=True)
        self._sync_directory()

    def entries(self) -> tuple[StartedRun, ...]:
        result: list[StartedRun] = []
        for path in sorted(self.directory.glob("*.json")):
            value = decode(path.read_bytes())
            if not isinstance(value, dict):
                raise ValueError(f"journal entry {path} is not an object")
            run_id = value.get("run_id")
            run_kind = value.get("run_kind")
            created_at = value.get("created_at")
            applied = value.get("applied")
            if (
                not isinstance(run_id, str)
                or not isinstance(run_kind, str)
                or isinstance(created_at, bool)
                or not isinstance(created_at, int)
                or not isinstance(applied, dict)
            ):
                raise ValueError(f"journal entry {path} has invalid fields")
            result.append(StartedRun(run_id, run_kind, created_at, applied))
        return tuple(result)

    def _sync_directory(self) -> None:
        try:
            descriptor = os.open(self.directory, os.O_RDONLY)
        except OSError:
            return
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def recover_started_runs(journal: StartedRunJournal, store: JournalStore) -> tuple[str, ...]:
    """Append exactly one interrupted record for every durable journal entry.

    A duplicate means the original append committed and the Runner stopped
    before clearing the journal. In that case recovery only clears the entry.
    Other store errors leave the entry durable for the next restart.
    """

    recovered: list[str] = []
    for entry in journal.entries():
        collected: dict[str, CanonicalValue] = {
            "end_timestamp": NOT_AVAILABLE,
            "termination_cause": "runner_interruption",
            "goal_results_state": "no_results",
            "task_outcome": NOT_AVAILABLE,
            "recovered_from_started_run_journal": True,
        }
        record = assemble(
            entry.applied,
            collected,
            run_id=entry.run_id,
            run_kind=entry.run_kind,
            created_at=entry.created_at,
        )
        try:
            store.append(cast(Mapping[str, object], record_to_dict(record)))
        except DuplicateRecordError:
            pass
        else:
            recovered.append(entry.run_id)
        journal.finish(entry.run_id)
    return tuple(recovered)
