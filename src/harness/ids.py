"""Time-ordered UUIDv7 identifiers."""

from __future__ import annotations

import secrets
import threading
import time
import uuid

_RANDOM_BITS = 74
_RANDOM_MASK = (1 << _RANDOM_BITS) - 1
_TIMESTAMP_MASK = (1 << 48) - 1

_lock = threading.Lock()
_last_timestamp_ms = -1
_last_random = 0


def _unix_ms() -> int:
    return time.time_ns() // 1_000_000


def uuid7() -> uuid.UUID:
    """Generate a monotonic RFC 9562 UUID version 7.

    The random field is incremented for calls in the same millisecond. If the
    wall clock moves backward, generation continues from the most recently
    emitted timestamp so identifiers remain ordered within this process.
    """

    global _last_random, _last_timestamp_ms

    with _lock:
        timestamp_ms = _unix_ms()
        if timestamp_ms > _last_timestamp_ms:
            random_bits = secrets.randbits(_RANDOM_BITS)
        else:
            timestamp_ms = _last_timestamp_ms
            random_bits = (_last_random + 1) & _RANDOM_MASK
            if random_bits == 0:
                timestamp_ms += 1
                random_bits = secrets.randbits(_RANDOM_BITS)

        if not 0 <= timestamp_ms <= _TIMESTAMP_MASK:
            raise OverflowError("UUIDv7 timestamp does not fit in 48 bits")

        _last_timestamp_ms = timestamp_ms
        _last_random = random_bits

    random_a = random_bits >> 62
    random_b = random_bits & ((1 << 62) - 1)
    value = (timestamp_ms << 80) | (0x7 << 76) | (random_a << 64) | (0b10 << 62) | random_b
    return uuid.UUID(int=value)
