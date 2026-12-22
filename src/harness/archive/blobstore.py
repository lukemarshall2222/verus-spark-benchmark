"""Filesystem content-addressed storage for raw artifact bytes."""

from __future__ import annotations

import os
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path

import zstandard

from harness.hashing import sha256_hex

_ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"


class BlobIntegrityError(RuntimeError):
    """Stored bytes cannot be decoded to the content named by their path."""


@dataclass(frozen=True, slots=True)
class BlobWrite:
    path: Path
    created: bool
    storage_encoding: str


class BlobStore:
    """Store one immutable blob at ``root/hash[:2]/hash`` for each hash.

    Identity blobs contain their content directly. Zstandard blobs are standard
    zstd frames. The uncompressed SHA-256 digest is always the address.
    """

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    @staticmethod
    def _validate_hash(content_hash: str) -> None:
        if len(content_hash) != 64 or any(
            character not in "0123456789abcdef" for character in content_hash
        ):
            raise ValueError("content_hash must be a lowercase hexadecimal SHA-256 digest")

    def path_for(self, content_hash: str) -> Path:
        self._validate_hash(content_hash)
        return self.root / content_hash[:2] / content_hash

    @staticmethod
    def _payload(data: bytes, *, compress: bool) -> bytes:
        if not compress:
            return data
        return zstandard.ZstdCompressor().compress(data)

    @staticmethod
    def _atomic_create(path: Path, payload: bytes) -> bool:
        path.parent.mkdir(parents=True, exist_ok=True)
        file_descriptor, temporary_name = tempfile.mkstemp(prefix=".blob-", dir=path.parent)
        temporary = Path(temporary_name)
        try:
            with os.fdopen(file_descriptor, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.link(temporary, path)
            except FileExistsError:
                return False
            return True
        finally:
            temporary.unlink(missing_ok=True)

    @staticmethod
    def _atomic_replace(path: Path, payload: bytes) -> None:
        file_descriptor, temporary_name = tempfile.mkstemp(prefix=".blob-", dir=path.parent)
        temporary = Path(temporary_name)
        try:
            with os.fdopen(file_descriptor, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    @staticmethod
    def _decode(stored: bytes, content_hash: str) -> tuple[bytes, str]:
        if sha256_hex(stored) == content_hash:
            return stored, "identity"
        if not stored.startswith(_ZSTD_MAGIC):
            raise BlobIntegrityError("stored bytes are neither matching content nor a zstd frame")
        try:
            content = zstandard.ZstdDecompressor().decompress(stored)
        except zstandard.ZstdError as error:
            raise BlobIntegrityError("stored zstd frame cannot be decompressed") from error
        if sha256_hex(content) != content_hash:
            raise BlobIntegrityError("decompressed content hash differs from its address")
        return content, "zstd"

    def store(self, data: bytes, *, compress: bool) -> tuple[str, BlobWrite]:
        """Store data once and return its uncompressed hash and blob details."""

        content_hash = sha256_hex(data)
        path = self.path_for(content_hash)
        requested_payload = self._payload(data, compress=compress)
        with self._lock:
            created = self._atomic_create(path, requested_payload)
            if created:
                encoding = "zstd" if compress else "identity"
                return content_hash, BlobWrite(path, True, encoding)

            stored = path.read_bytes()
            existing_content, encoding = self._decode(stored, content_hash)
            if existing_content != data:
                raise BlobIntegrityError("content-addressed blob does not match submitted data")
            if compress and encoding == "identity":
                self._atomic_replace(path, requested_payload)
                encoding = "zstd"
            return content_hash, BlobWrite(path, False, encoding)

    def read(self, content_hash: str) -> bytes:
        path = self.path_for(content_hash)
        try:
            stored = path.read_bytes()
        except FileNotFoundError as error:
            raise BlobIntegrityError(f"blob {content_hash} is missing") from error
        content, _ = self._decode(stored, content_hash)
        return content

    def storage_encoding(self, content_hash: str) -> str:
        path = self.path_for(content_hash)
        try:
            stored = path.read_bytes()
        except FileNotFoundError as error:
            raise BlobIntegrityError(f"blob {content_hash} is missing") from error
        _, encoding = self._decode(stored, content_hash)
        return encoding

    def stored_bytes(self, content_hash: str) -> bytes:
        """Return the verified storage representation for publication."""

        path = self.path_for(content_hash)
        try:
            stored = path.read_bytes()
        except FileNotFoundError as error:
            raise BlobIntegrityError(f"blob {content_hash} is missing") from error
        self._decode(stored, content_hash)
        return stored
