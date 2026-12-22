"""Deterministic publication packages for the Artifact Archive."""

from __future__ import annotations

import io
import os
import tarfile
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from harness.canonical import CanonicalValue, encode

if TYPE_CHECKING:
    from collections.abc import Mapping

    from harness.archive.archive import ArtifactArchive

_PACKAGE_NAME = "artifact-archive.tar"


def _tar_info(name: str, size: int) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.size = size
    info.mtime = 0
    info.mode = 0o644
    info.uid = 0
    info.gid = 0
    info.uname = ""
    info.gname = ""
    return info


def _add_bytes(archive: tarfile.TarFile, name: str, content: bytes) -> None:
    archive.addfile(_tar_info(name, len(content)), io.BytesIO(content))


def _checkpoint_sort_key(checkpoint: Mapping[str, CanonicalValue]) -> tuple[int, str]:
    sequence = checkpoint.get("head_sequence")
    record_id = checkpoint.get("record_id")
    return (
        sequence if isinstance(sequence, int) else -1,
        record_id if isinstance(record_id, str) else "",
    )


def build_package(out_dir: str | Path, artifact_archive: ArtifactArchive) -> Path:
    """Build a byte-reproducible tar containing a manifest, blobs, and checkpoints."""

    output_directory = Path(out_dir)
    output_directory.mkdir(parents=True, exist_ok=True)
    package_path = output_directory / _PACKAGE_NAME

    entries = sorted(
        artifact_archive.all_entries(),
        key=lambda entry: (
            entry.run_record_id,
            entry.kind,
            entry.content_hash,
            entry.artifact_entry_id,
        ),
    )
    for entry in entries:
        artifact_archive.verify(entry)
    checkpoints = sorted(
        artifact_archive.signed_chain_head_checkpoints(),
        key=_checkpoint_sort_key,
    )
    unique_hashes = sorted({entry.content_hash for entry in entries})

    checkpoint_files: list[tuple[str, bytes]] = []
    checkpoint_manifest: list[dict[str, Any]] = []
    for index, checkpoint in enumerate(checkpoints):
        sequence = checkpoint.get("head_sequence")
        sequence_name = sequence if isinstance(sequence, int) else index
        name = f"checkpoints/{sequence_name:020d}.json"
        content = encode(checkpoint)
        checkpoint_files.append((name, content))
        checkpoint_manifest.append(
            {
                "file": name,
                "head_record_id": checkpoint.get("head_record_id"),
                "head_record_hash": checkpoint.get("head_record_hash"),
                "head_sequence": checkpoint.get("head_sequence"),
                "record_id": checkpoint.get("record_id"),
            }
        )

    manifest = {
        "schema_version": 1,
        "blob_format": "identity-or-zstandard",
        "artifacts": [
            {
                "artifact_kind": entry.kind,
                "content_hash": entry.content_hash,
                "run_record_id": entry.run_record_id,
                "storage_encoding": artifact_archive.blobs.storage_encoding(entry.content_hash),
            }
            for entry in entries
        ],
        "blobs": [
            {
                "content_hash": content_hash,
                "file": f"blobs/{content_hash[:2]}/{content_hash}",
                "storage_encoding": artifact_archive.blobs.storage_encoding(content_hash),
            }
            for content_hash in unique_hashes
        ],
        "signed_chain_head_checkpoints": checkpoint_manifest,
    }

    file_descriptor, temporary_name = tempfile.mkstemp(
        prefix=".artifact-archive-",
        suffix=".tar",
        dir=output_directory,
    )
    os.close(file_descriptor)
    temporary_path = Path(temporary_name)
    try:
        with tarfile.open(temporary_path, mode="w", format=tarfile.USTAR_FORMAT) as package:
            _add_bytes(package, "manifest.json", encode(manifest))
            for content_hash in unique_hashes:
                name = f"blobs/{content_hash[:2]}/{content_hash}"
                _add_bytes(package, name, artifact_archive.blobs.stored_bytes(content_hash))
            for name, content in checkpoint_files:
                _add_bytes(package, name, content)
        os.replace(temporary_path, package_path)
    finally:
        temporary_path.unlink(missing_ok=True)
    return package_path
