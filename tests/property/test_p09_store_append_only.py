"""Property 9: append-only, read-stable Results Store behavior."""

from __future__ import annotations

import tempfile
from contextlib import suppress
from pathlib import Path

from hypothesis.stateful import RuleBasedStateMachine, invariant, rule

from harness.ids import uuid7
from harness.store.auth import default_principal
from harness.store.errors import AppendOnlyError, DuplicateRecordError
from harness.store.service import ResultsStoreService

# Feature: spark-verus-e2e-benchmark, Property 9: Results_Store is append-only and read-stable
# **Validates: Requirements 34.2, 34.11, 34.15**


class AppendOnlyStoreMachine(RuleBasedStateMachine):
    def __init__(self) -> None:
        super().__init__()
        self.path = Path(self._new_temp_dir()) / "results.sqlite3"
        self.service = ResultsStoreService(self.path)
        self.admin = default_principal("admin")
        self.runner = default_principal("runner")
        self.written: dict[str, dict[str, object]] = {}
        self.run_ids: list[str] = []

    def _new_temp_dir(self) -> str:
        return tempfile.mkdtemp(prefix="store-property-")

    @rule()
    def append(self) -> None:
        record_id = str(uuid7())
        value = {
            "record_id": record_id,
            "record_type": "derived_metric_record",
            "kind": "property-sample",
            "payload": {"integer": len(self.written), "text": record_id},
        }
        self.service.append(self.admin, value)
        self.written[record_id] = dict(self.service.get(record_id).record)

    @rule()
    def append_run(self) -> None:
        record_id = str(uuid7())
        run_id = str(uuid7())
        self.service.append(
            self.runner,
            {
                "record_id": record_id,
                "record_type": "run_record",
                "run_record_id": run_id,
                "run_kind": "verification",
                "task_id": "property-task",
            },
        )
        self.written[record_id] = dict(self.service.get(record_id).record)
        self.run_ids.append(run_id)

    @rule()
    def modify_attempt(self) -> None:
        if not self.written:
            return
        record_id = next(iter(self.written))
        with suppress(AppendOnlyError):
            self.service.modify(self.admin, record_id, {"changed": True})

    @rule()
    def delete_attempt(self) -> None:
        if not self.written:
            return
        record_id = next(reversed(self.written))
        with suppress(AppendOnlyError):
            self.service.delete(self.admin, record_id)

    @rule()
    def duplicate_run_record(self) -> None:
        if not self.run_ids:
            return
        with suppress(DuplicateRecordError):
            self.service.append(
                self.runner,
                {
                    "record_type": "run_record",
                    "run_record_id": self.run_ids[0],
                    "run_kind": "verification",
                },
            )

    @rule()
    def read(self) -> None:
        for record_id, expected in self.written.items():
            assert self.service.get(record_id).record == expected

    @rule()
    def service_restart(self) -> None:
        self.service.close()
        self.service = ResultsStoreService(self.path)

    @invariant()
    def every_read_is_identical_to_the_written_fields(self) -> None:
        for record_id, expected in self.written.items():
            assert self.service.get(record_id).record == expected

    def teardown(self) -> None:
        self.service.close()


TestAppendOnlyStore = AppendOnlyStoreMachine.TestCase
