"""Property 10: record-chain and signed-head tamper detection."""

from __future__ import annotations

import sqlite3
import tempfile
from pathlib import Path
from typing import Literal

from hypothesis import given
from hypothesis import strategies as st

from harness.canonical import decode, encode
from harness.store.auth import default_principal
from harness.store.chain import compute_record_hash
from harness.store.service import ResultsStoreService

# Feature: spark-verus-e2e-benchmark, Property 10: Record hash chain and chain-head anchoring
# detects tampering. **Validates: Requirements 34.12, 34.13, 34.14**


@given(st.lists(st.integers(min_value=0, max_value=10**9), min_size=1, max_size=20))
def test_generated_append_sequences_verify(values: list[int]) -> None:
    with tempfile.TemporaryDirectory(prefix="chain-property-") as directory:
        service = ResultsStoreService(Path(directory) / "generated.sqlite3")
        admin = default_principal("admin")
        for value in values:
            service.append(
                admin,
                {"record_type": "derived_metric_record", "kind": "generated", "value": value},
            )
        report = service.verify_chain()
        service.close()

    assert report.valid
    assert report.checked_records == len(values)


_SURROGATE_CATEGORY: tuple[Literal["Cs"], ...] = ("Cs",)
_SAFE_TEXT = st.text(
    alphabet=st.characters(blacklist_categories=_SURROGATE_CATEGORY),
    min_size=1,
    max_size=20,
)


@given(st.lists(_SAFE_TEXT, min_size=2, max_size=12), st.integers())
def test_single_tampered_record_is_reported_first(values: list[str], selected: int) -> None:
    with tempfile.TemporaryDirectory(prefix="chain-property-") as directory:
        path = Path(directory) / "tampered.sqlite3"
        service = ResultsStoreService(path)
        admin = default_principal("admin")
        identifiers = [
            service.append(
                admin,
                {"record_type": "derived_metric_record", "kind": "generated", "value": value},
            )
            for value in values
        ]
        service.close()
        index = selected % len(identifiers)

        connection = sqlite3.connect(path)
        connection.execute("DROP TRIGGER records_no_update")
        connection.execute(
            "UPDATE records SET content = ? WHERE record_id = ?",
            (b'{"tampered":true}', identifiers[index]),
        )
        connection.commit()
        connection.close()

        reopened = ResultsStoreService(path)
        report = reopened.verify_chain()
        reopened.close()

    assert not report.valid
    assert report.first_bad_record_id == identifiers[index]


def test_wholesale_rechain_is_detected_by_signed_checkpoint(tmp_path: Path) -> None:
    path = tmp_path / "rechain.sqlite3"
    service = ResultsStoreService(path)
    key = service._signing_key
    admin = default_principal("admin")
    for value in range(4):
        service.append(
            admin,
            {"record_type": "derived_metric_record", "kind": "generated", "value": value},
        )
    service.checkpoint()
    service.close()

    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.execute("DROP TRIGGER records_no_update")
    rows = connection.execute("SELECT sequence, content FROM records ORDER BY sequence").fetchall()
    previous_hash: str | None = None
    for index, row in enumerate(rows):
        content = decode(row["content"])
        assert isinstance(content, dict)
        if index == 0:
            content["kind"] = "silently-rewritten"
        digest = compute_record_hash(content, previous_hash)
        content["prev_hash"] = previous_hash
        content["record_hash"] = digest
        connection.execute(
            "UPDATE records SET content = ?, record_hash = ?, prev_hash = ? WHERE sequence = ?",
            (encode(content), digest, previous_hash, row["sequence"]),
        )
        previous_hash = digest
    connection.commit()
    connection.close()

    reopened = ResultsStoreService(path, signing_key=key)
    assert reopened.verify_chain().valid
    anchored = reopened.verify_against_checkpoints()
    reopened.close()

    assert not anchored.valid
    assert anchored.detail == "signed chain head moved"
