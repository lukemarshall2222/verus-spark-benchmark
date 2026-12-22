"""Property 11: artifact content-hash round trip and deduplication."""

from __future__ import annotations

import tempfile
import time
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from harness.archive import ArtifactArchive, IntegrityError
from harness.hashing import sha256_hex
from harness.store.auth import TokenSigner, default_principal
from harness.store.client import StoreClient
from harness.store.server import StoreServer
from harness.store.service import ResultsStoreService

# Feature: spark-verus-e2e-benchmark, Property 11: Artifact content-hash round trip and
# deduplication. **Validates: Requirements 35.6, 35.9, 35.12, 35.13**


def _client(service: ResultsStoreService) -> StoreClient:
    signer = TokenSigner()
    server = StoreServer(service, signer)
    token = signer.issue(
        default_principal("artifact_archive"),
        expires_at=int(time.time()) + 60,
    )
    return StoreClient(server, token)


@given(
    content=st.binary(max_size=2048),
    kind=st.sampled_from(("stdout", "tool_log", "smt_queries", "saved_queries")),
)
def test_artifact_round_trip_deduplication_and_tamper_detection(
    content: bytes,
    kind: str,
) -> None:
    with tempfile.TemporaryDirectory(prefix="archive-property-") as directory:
        root = Path(directory)
        service = ResultsStoreService(root / "store.sqlite3")
        archive_root = root / "archive"
        archive = ArtifactArchive(archive_root, _client(service))

        first = archive.store("run-a", kind, content)
        second = archive.store("run-b", kind, content)

        assert first.content_hash == sha256_hex(content)
        assert second.content_hash == first.content_hash
        assert archive.fetch("run-a")[0].content == content
        assert archive.fetch("run-b")[0].content == content
        blob_files = [path for path in archive_root.rglob("*") if path.is_file()]
        assert blob_files == [archive.blobs.path_for(first.content_hash)]

        blob_path = archive.blobs.path_for(first.content_hash)
        stored = blob_path.read_bytes()
        tampered = bytes([stored[0] ^ 1]) + stored[1:] if stored else b"tampered"
        blob_path.write_bytes(tampered)
        with pytest.raises(
            IntegrityError,
            match=f"artifact {second.artifact_entry_id} for Run_Record {second.run_record_id}",
        ):
            archive.verify(second)
        service.close()
