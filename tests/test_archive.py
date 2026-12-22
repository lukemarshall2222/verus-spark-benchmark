"""Unit tests for the content-addressed Artifact Archive."""

from __future__ import annotations

import tarfile
import time
from pathlib import Path

import zstandard

from harness.archive import ArtifactArchive
from harness.canonical import decode
from harness.store.auth import TokenSigner, default_principal
from harness.store.client import StoreClient
from harness.store.server import StoreServer
from harness.store.service import ResultsStoreService


def _archive_client(service: ResultsStoreService) -> StoreClient:
    signer = TokenSigner()
    server = StoreServer(service, signer)
    token = signer.issue(
        default_principal("artifact_archive", "archive-component"),
        expires_at=int(time.time()) + 60,
    )
    return StoreClient(server, token)


def test_only_smtlib_kinds_request_zstandard_compression(tmp_path: Path) -> None:
    service = ResultsStoreService(tmp_path / "store.sqlite3")
    archive = ArtifactArchive(tmp_path / "archive", _archive_client(service))
    plain_content = b"ordinary tool output"
    query_content = b"(assert true)\n(check-sat)\n"

    plain = archive.store("run-1", "stdout", plain_content)
    query = archive.store("run-1", "smt_queries", query_content)

    assert archive.blobs.path_for(plain.content_hash).read_bytes() == plain_content
    compressed = archive.blobs.path_for(query.content_hash).read_bytes()
    assert compressed != query_content
    assert zstandard.ZstdDecompressor().decompress(compressed) == query_content
    assert archive.blobs.storage_encoding(plain.content_hash) == "identity"
    assert archive.blobs.storage_encoding(query.content_hash) == "zstd"
    assert [(item.kind, item.content) for item in archive.fetch("run-1")] == [
        ("stdout", plain_content),
        ("smt_queries", query_content),
    ]
    service.close()


def test_missing_expected_kinds_uses_tool_and_run_configuration(tmp_path: Path) -> None:
    service = ResultsStoreService(tmp_path / "store.sqlite3")
    archive = ArtifactArchive(
        tmp_path / "archive",
        _archive_client(service),
        expected_kinds={
            "spark": {"verification": ("gnatprove.out", "spark_files", "tool_log", "raw_timing")}
        },
    )
    stored = archive.store("run-2", "gnatprove.out", b"summary")

    assert archive.missing_expected_kinds("SPARK", "verification", [stored]) == (
        "spark_files",
        "tool_log",
        "raw_timing",
    )
    assert archive.missing_expected_kinds("spark", "performance", [stored]) == ()
    service.close()


def test_publication_manifest_and_tar_are_reproducible(tmp_path: Path) -> None:
    service = ResultsStoreService(tmp_path / "store.sqlite3")
    run_id = "publication-run"
    service.append(
        default_principal("runner"),
        {
            "record_type": "run_record",
            "run_record_id": run_id,
            "run_kind": "verification",
        },
    )
    archive = ArtifactArchive(tmp_path / "archive", _archive_client(service))
    first = archive.store(run_id, "stdout", b"verification output")
    second = archive.store(run_id, "smt_queries", b"(check-sat)\n")
    checkpoint = service.checkpoint()

    package_a = archive.build_package(tmp_path / "package-a")
    package_b = archive.build_package(tmp_path / "package-b")

    assert package_a.read_bytes() == package_b.read_bytes()
    with tarfile.open(package_a, mode="r") as package:
        names = package.getnames()
        manifest_stream = package.extractfile("manifest.json")
        assert manifest_stream is not None
        manifest = decode(manifest_stream.read())
    assert isinstance(manifest, dict)
    assert manifest["artifacts"] == [
        {
            "artifact_kind": "smt_queries",
            "content_hash": second.content_hash,
            "run_record_id": run_id,
            "storage_encoding": "zstd",
        },
        {
            "artifact_kind": "stdout",
            "content_hash": first.content_hash,
            "run_record_id": run_id,
            "storage_encoding": "identity",
        },
    ]
    assert f"blobs/{first.content_hash[:2]}/{first.content_hash}" in names
    assert f"blobs/{second.content_hash[:2]}/{second.content_hash}" in names
    checkpoint_name = f"checkpoints/{checkpoint['head_sequence']:020d}.json"
    assert checkpoint_name in names
    assert manifest["signed_chain_head_checkpoints"] == [
        {
            "file": checkpoint_name,
            "head_record_hash": checkpoint["head_record_hash"],
            "head_record_id": checkpoint["head_record_id"],
            "head_sequence": checkpoint["head_sequence"],
            "record_id": checkpoint["record_id"],
        }
    ]
    service.close()
