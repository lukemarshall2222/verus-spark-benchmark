"""Canonical JSON encoding and scalar representations for records."""

from __future__ import annotations

import json
import re
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation, localcontext
from enum import StrEnum
from typing import Final, NewType, cast

import rfc8785

Millis = NewType("Millis", int)
"""An integer duration or timestamp measured in milliseconds."""

Micros = NewType("Micros", int)
"""An integer duration measured in microseconds."""


class _Sentinel(StrEnum):
    NOT_APPLICABLE = "not applicable"
    NOT_AVAILABLE = "not available"


NOT_APPLICABLE: Final = _Sentinel.NOT_APPLICABLE
"""A present field whose value does not apply to the record."""

NOT_AVAILABLE: Final = _Sentinel.NOT_AVAILABLE
"""A present field whose applicable value could not be determined."""


type CanonicalScalar = bool | int | str | None
type CanonicalValue = CanonicalScalar | list[CanonicalValue] | dict[str, CanonicalValue]
type DecimalInput = Decimal | int | str

_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class FloatNotAllowedError(ValueError):
    """Raised when a value contains a binary floating-point number."""

    def __init__(self, path: str) -> None:
        self.path = path
        super().__init__(f"binary floating-point value is not allowed at {path}")


def _key_path(path: str, key: str) -> str:
    if _IDENTIFIER.fullmatch(key):
        return f"{path}.{key}"
    return f"{path}[{json.dumps(key, ensure_ascii=False)}]"


def _normalize(value: object, path: str, active: set[int]) -> CanonicalValue:
    if isinstance(value, float):
        raise FloatNotAllowedError(path)
    if isinstance(value, _Sentinel):
        return value.value
    if value is None or isinstance(value, (bool, int, str)):
        return value

    if isinstance(value, (list, tuple)):
        identity = id(value)
        if identity in active:
            raise ValueError(f"cyclic value is not valid JSON at {path}")
        active.add(identity)
        try:
            return [
                _normalize(item, f"{path}[{index}]", active) for index, item in enumerate(value)
            ]
        finally:
            active.remove(identity)

    if isinstance(value, dict):
        identity = id(value)
        if identity in active:
            raise ValueError(f"cyclic value is not valid JSON at {path}")
        active.add(identity)
        try:
            normalized: dict[str, CanonicalValue] = {}
            for key, item in value.items():
                if isinstance(key, float):
                    raise FloatNotAllowedError(f"{path}[key {key!r}]")
                if not isinstance(key, str):
                    raise TypeError(
                        f"JSON object key at {path} must be a string, got {type(key).__name__}"
                    )
                normalized[key] = _normalize(item, _key_path(path, key), active)
            return normalized
        finally:
            active.remove(identity)

    raise TypeError(f"value at {path} is not JSON-compatible: {type(value).__name__}")


def encode(obj: object) -> bytes:
    """Encode *obj* as RFC 8785 JSON Canonicalization Scheme bytes.

    Binary floating-point values are rejected before encoding. The exception
    identifies the root-based path of the offending value.
    """

    return rfc8785.dumps(_normalize(obj, "$", set()))


def _reject_decoded_float(value: str) -> object:
    del value
    raise FloatNotAllowedError("$")


def _decoded_value(value: object, path: str) -> CanonicalValue:
    if isinstance(value, float):
        raise FloatNotAllowedError(path)
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, str):
        if value == NOT_APPLICABLE.value:
            return NOT_APPLICABLE
        if value == NOT_AVAILABLE.value:
            return NOT_AVAILABLE
        return value
    if isinstance(value, list):
        return [_decoded_value(item, f"{path}[{index}]") for index, item in enumerate(value)]
    if isinstance(value, dict):
        decoded: dict[str, CanonicalValue] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError(f"decoded JSON object key at {path} is not a string")
            decoded[key] = _decoded_value(item, _key_path(path, key))
        return decoded
    raise TypeError(f"decoded value at {path} is not JSON-compatible: {type(value).__name__}")


def decode(data: bytes) -> CanonicalValue:
    """Decode JSON bytes while preserving integer, string, and sentinel types."""

    raw = cast(object, json.loads(data, parse_float=_reject_decoded_float))
    return _decoded_value(raw, "$")


def decimal_str(value: DecimalInput, precision: int) -> str:
    """Round *value* to fixed decimal places using round-half-even.

    The returned string always has exactly ``precision`` digits after the
    decimal point. Binary floats are deliberately outside the accepted input
    type and are rejected at runtime as well.
    """

    if isinstance(precision, bool) or not isinstance(precision, int) or precision < 0:
        raise ValueError("precision must be a non-negative integer")
    if isinstance(value, (bool, float)):
        raise TypeError("decimal values must be Decimal, int, or str, not binary float or bool")

    try:
        decimal_value = value if isinstance(value, Decimal) else Decimal(value)
    except (InvalidOperation, ValueError) as error:
        raise ValueError(f"invalid decimal value: {value!r}") from error
    if not decimal_value.is_finite():
        raise ValueError("decimal value must be finite")

    quantum = Decimal(1).scaleb(-precision)
    required_precision = max(
        28,
        len(decimal_value.as_tuple().digits) + precision + 2,
        decimal_value.adjusted() + precision + 2,
    )
    with localcontext() as context:
        context.prec = required_precision
        rounded = decimal_value.quantize(quantum, rounding=ROUND_HALF_EVEN)

    if rounded.is_zero():
        rounded = rounded.copy_abs()
    return f"{rounded:.{precision}f}"
