"""Record model and JSON Schema tests."""

from __future__ import annotations

import json
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, RefResolver

from harness.records import RECORD_CLASSES, RunRecord

SCHEMA_DIR = Path(__file__).parents[1] / "src" / "harness" / "schemas" / "records"


def test_every_top_level_record_class_has_a_schema() -> None:
    for record_type in RECORD_CLASSES:
        assert (SCHEMA_DIR / f"{record_type}.schema.json").is_file(), record_type


def test_record_dataclasses_are_frozen_and_carry_common_fields() -> None:
    record = RunRecord(record_id="r", created_at=1, run_kind="verification")
    with pytest.raises(FrozenInstanceError):
        record.created_at = 2  # type: ignore[misc]
    assert record.schema_version == 1
    assert record.record_hash is None
    assert record.prev_hash is None


def test_stored_run_record_validates_against_schema(tmp_path: Path) -> None:
    from harness.store.auth import default_principal
    from harness.store.service import ResultsStoreService

    service = ResultsStoreService(tmp_path / "store.sqlite3")
    record_id = service.append(
        default_principal("runner"),
        {"record_type": "run_record", "run_kind": "verification"},
    )
    record = dict(service.get(record_id).record)
    service.close()

    schemas = {
        schema_path.name: json.loads(schema_path.read_text())
        for schema_path in SCHEMA_DIR.glob("*.schema.json")
    }
    schema = schemas["run_record.schema.json"]
    resolver = RefResolver.from_schema(schema, store=schemas)
    Draft202012Validator(schema, resolver=resolver).validate(record)
