"""Record-chain verification and Ed25519 chain-head anchoring."""

from __future__ import annotations

import base64
import sqlite3
from dataclasses import dataclass

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from harness.canonical import CanonicalValue, decode, encode
from harness.hashing import record_hash, sha256_hex


@dataclass(frozen=True, slots=True)
class IntegrityReport:
    valid: bool
    checked_records: int
    first_bad_record_id: str | None = None
    detail: str | None = None


def hashable_content(record: dict[str, CanonicalValue]) -> dict[str, CanonicalValue]:
    """Return the submitted record content, excluding store-computed chain fields."""

    return {key: value for key, value in record.items() if key not in {"record_hash", "prev_hash"}}


def compute_record_hash(record: dict[str, CanonicalValue], prev_hash: str | None) -> str:
    return record_hash(encode(hashable_content(record)), prev_hash)


def verify_connection(connection: sqlite3.Connection) -> IntegrityReport:
    previous_hash: str | None = None
    checked = 0
    rows = connection.execute(
        "SELECT record_id, content, record_hash, prev_hash FROM records ORDER BY sequence"
    )
    for row in rows:
        checked += 1
        decoded = decode(row["content"])
        if not isinstance(decoded, dict):
            return IntegrityReport(False, checked, row["record_id"], "content is not an object")
        if row["prev_hash"] != previous_hash or decoded.get("prev_hash") != previous_hash:
            return IntegrityReport(False, checked, row["record_id"], "previous hash differs")
        recomputed = compute_record_hash(decoded, previous_hash)
        if row["record_hash"] != recomputed or decoded.get("record_hash") != recomputed:
            return IntegrityReport(False, checked, row["record_id"], "record hash differs")
        previous_hash = row["record_hash"]
    return IntegrityReport(True, checked)


def checkpoint_message(head_record_id: str, head_record_hash: str, sequence: int) -> bytes:
    return encode(
        {
            "head_record_id": head_record_id,
            "head_record_hash": head_record_hash,
            "sequence": sequence,
        }
    )


def signer_key_id(public_key: Ed25519PublicKey) -> str:
    raw = public_key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return sha256_hex(raw)


def encode_signature(signature: bytes) -> str:
    return base64.b64encode(signature).decode("ascii")


def verify_signature(
    public_key: Ed25519PublicKey,
    signature: str,
    head_record_id: str,
    head_record_hash: str,
    sequence: int,
) -> bool:
    try:
        public_key.verify(
            base64.b64decode(signature, validate=True),
            checkpoint_message(head_record_id, head_record_hash, sequence),
        )
    except (InvalidSignature, ValueError):
        return False
    return True


def generate_signing_key() -> Ed25519PrivateKey:
    return Ed25519PrivateKey.generate()
