"""Results Store error types."""

from __future__ import annotations

from dataclasses import dataclass


class StoreError(RuntimeError):
    """Base class for Results Store failures."""


class AuthenticationError(StoreError):
    """A credential is invalid, expired, or bound to another TLS peer."""


class AuthorizationError(StoreError):
    """A principal lacks the required capability."""


class AppendOnlyError(StoreError):
    """A caller attempted to modify or delete immutable evidence."""


class DuplicateRecordError(StoreError):
    """A record or Run_Record identifier is already present."""


@dataclass(slots=True)
class CorrectionValidationError(StoreError):
    """A correction request has invalid or missing fields."""

    fields: tuple[str, ...]

    def __str__(self) -> str:
        return f"invalid correction fields: {', '.join(self.fields)}"


@dataclass(slots=True)
class AlreadySupersededError(StoreError):
    """A correction target already has a successor."""

    latest_correction_id: str

    def __str__(self) -> str:
        return f"target already superseded; latest correction is {self.latest_correction_id}"


class RecordNotFoundError(StoreError):
    """A referenced record does not exist."""


class QueueStateError(StoreError):
    """A job queue transition is invalid."""
