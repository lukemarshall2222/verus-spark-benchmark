"""SHA-256 helpers used by records and content-addressed data."""

from __future__ import annotations

import hashlib


def sha256_hex(data: bytes) -> str:
    """Return the lowercase hexadecimal SHA-256 digest of *data*."""

    return hashlib.sha256(data).hexdigest()


def record_hash(content_bytes: bytes, prev_hash: str | None) -> str:
    """Hash canonical record content followed by the previous record hash.

    ``None`` denotes the absence of a previous hash for the first record.
    """

    previous = b"" if prev_hash is None else prev_hash.encode("ascii")
    return sha256_hex(content_bytes + previous)
