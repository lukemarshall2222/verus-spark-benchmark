"""Unit tests for canonical encoding, hashes, and identifiers."""

from __future__ import annotations

import hashlib
from decimal import Decimal

import pytest

from harness.canonical import (
    NOT_APPLICABLE,
    NOT_AVAILABLE,
    FloatNotAllowedError,
    Micros,
    Millis,
    decimal_str,
    decode,
    encode,
)
from harness.hashing import record_hash, sha256_hex
from harness.ids import uuid7


def test_encode_rejects_nested_float_and_names_its_path() -> None:
    value = {"run": {"samples": [Millis(1), {"elapsed": 1.25}]}}

    with pytest.raises(FloatNotAllowedError, match=r"\$\.run\.samples\[1\]\.elapsed"):
        encode(value)


def test_encode_is_insensitive_to_object_key_order() -> None:
    first = {"z": 3, "nested": {"b": Micros(2), "a": 1}}
    second = {"nested": {"a": 1, "b": Micros(2)}, "z": 3}

    assert encode(first) == encode(second)
    assert encode(first) == b'{"nested":{"a":1,"b":2},"z":3}'


def test_decode_preserves_integer_string_and_sentinel_types() -> None:
    decoded = decode(
        encode(
            {
                "integer": Millis(1000),
                "text": "1000",
                "not_applicable": NOT_APPLICABLE,
                "not_available": NOT_AVAILABLE,
            }
        )
    )

    assert isinstance(decoded, dict)
    assert type(decoded["integer"]) is int
    assert type(decoded["text"]) is str
    assert decoded["not_applicable"] is NOT_APPLICABLE
    assert decoded["not_available"] is NOT_AVAILABLE


def test_sentinel_values_are_distinct_from_each_other_and_absence() -> None:
    absent = encode({})
    not_applicable = encode({"value": NOT_APPLICABLE})
    not_available = encode({"value": NOT_AVAILABLE})

    assert len({absent, not_applicable, not_available}) == 3
    assert decode(not_applicable) == {"value": NOT_APPLICABLE}
    assert decode(not_available) == {"value": NOT_AVAILABLE}


@pytest.mark.parametrize(
    ("value", "precision", "expected"),
    [
        (Decimal("2.345"), 2, "2.34"),
        (Decimal("2.355"), 2, "2.36"),
        ("10", 3, "10.000"),
        (Decimal("-0.001"), 2, "0.00"),
    ],
)
def test_decimal_str_uses_fixed_precision_half_even_rounding(
    value: Decimal | str, precision: int, expected: str
) -> None:
    assert decimal_str(value, precision) == expected


def test_decimal_str_rejects_binary_float() -> None:
    with pytest.raises(TypeError, match="binary float"):
        decimal_str(1.5, 2)  # type: ignore[arg-type]


def test_sha256_helpers_hash_bytes_and_previous_hash() -> None:
    content = b'{"record_id":"example"}'
    previous = "ab" * 32

    assert sha256_hex(content) == hashlib.sha256(content).hexdigest()
    assert (
        record_hash(content, previous)
        == hashlib.sha256(content + previous.encode("ascii")).hexdigest()
    )
    assert record_hash(content, None) == sha256_hex(content)


def test_uuid7_values_are_versioned_and_time_ordered() -> None:
    identifiers = [uuid7() for _ in range(100)]

    assert all(identifier.version == 7 for identifier in identifiers)
    assert all(identifier.variant == "specified in RFC 4122" for identifier in identifiers)
    assert identifiers == sorted(identifiers)
    assert len(set(identifiers)) == len(identifiers)
