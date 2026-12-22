"""Validated Participant_Record intake and locking."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, cast

from harness.canonical import CanonicalValue
from harness.corpus.validate import FieldError
from harness.manual.validate import ManualValidationError, validate_manual
from harness.store.auth import AuthContext, Role


class ParticipantStore(Protocol):
    def append(self, auth: AuthContext, record: Mapping[str, object]) -> str: ...

    def query(
        self, *, record_type: str | None = None, references: str | None = None
    ) -> Sequence[Mapping[str, CanonicalValue]]: ...


@dataclass(frozen=True, slots=True)
class AmendmentStored:
    amendment_record_id: str
    participant_id: str
    researcher: str
    reason: str


EventSink = Callable[[AmendmentStored], None]

_PRIOR_FIELDS = (
    "years_programming",
    "years_ada",
    "years_rust",
    "formal_methods_tools",
    "hours_spark",
    "hours_verus",
    "spark_skill",
    "verus_skill",
    "formal_methods_background",
)
_DEVELOPER_FIELDS = {"spark_developer": "spark", "verus_developer": "verus"}
_TRAINING_FIELDS = {"spark_training_hours": "spark", "verus_training_hours": "verus"}


def _validation_view(record: Mapping[str, object]) -> dict[str, object]:
    view = dict(record)
    prior = record.get("prior_experience")
    if isinstance(prior, Mapping):
        for field in _PRIOR_FIELDS:
            if field in prior:
                view.setdefault(field, prior[field])
    developer = record.get("developer_status")
    if isinstance(developer, Mapping):
        for field, tool in _DEVELOPER_FIELDS.items():
            if tool in developer:
                view.setdefault(field, developer[tool])
    training = record.get("training_hours")
    if isinstance(training, Mapping):
        for field, tool in _TRAINING_FIELDS.items():
            if tool in training:
                view.setdefault(field, training[tool])
    return view


def _copy_mapping(value: object) -> dict[str, object]:
    if not isinstance(value, Mapping):
        return {}
    return {str(key): item for key, item in value.items()}


def _structured_record(record: Mapping[str, object]) -> dict[str, object]:
    result = dict(record)
    prior = _copy_mapping(result.get("prior_experience"))
    for field in _PRIOR_FIELDS:
        if field in result:
            prior[field] = result.pop(field)
    developer = _copy_mapping(result.get("developer_status"))
    for field, tool in _DEVELOPER_FIELDS.items():
        if field in result:
            developer[tool] = result.pop(field)
    training = _copy_mapping(result.get("training_hours"))
    for field, tool in _TRAINING_FIELDS.items():
        if field in result:
            training[tool] = result.pop(field)
    result["prior_experience"] = prior
    result["developer_status"] = developer
    result["training_hours"] = training
    return result


def _participant_id(record: Mapping[str, object]) -> object:
    return record.get("anonymized_id")


def _participant_records(
    store: ParticipantStore, participant_id: object
) -> tuple[Mapping[str, CanonicalValue], ...]:
    return tuple(
        record
        for record in store.query(record_type="participant_record")
        if record.get("anonymized_id") == participant_id
    )


def _has_invocation(store: ParticipantStore, participant_id: object) -> bool:
    return any(
        record.get("participant_id", record.get("anonymized_id")) == participant_id
        for record in store.query(record_type="invocation_record")
    )


def submit_participant(
    record: Mapping[str, object],
    field_defs: Mapping[str, Any],
    registry: object,
    corpus: object,
    store: ParticipantStore,
    auth: AuthContext,
    *,
    event_sink: EventSink | None = None,
) -> str:
    """Validate and append a Participant_Record without storing identity data."""

    submission = dict(record)
    submission.setdefault("record_type", "participant_record")
    view = _validation_view(submission)
    errors = validate_manual(view, field_defs, registry, corpus)
    participant_id = _participant_id(submission)
    arm = submission.get("arm")
    if arm not in {"Expert_Arm", "Novice_Arm"}:
        errors.append(FieldError("arm", "exactly one valid Arm is required", arm))

    existing = _participant_records(store, participant_id)
    latest = existing[-1] if existing else None
    if latest is not None and submission.get("supersedes") != latest.get("record_id"):
        errors.append(
            FieldError(
                "supersedes",
                "duplicate anonymized ID must supersede the most recent Participant_Record",
                participant_id,
            )
        )

    locked = _has_invocation(store, participant_id)
    amendment = submission.get("researcher_amendment") is True
    reason = submission.get("amendment_reason")
    if locked and latest is not None and not amendment:
        errors.append(
            FieldError("supersedes", "Participant_Record is locked after first invocation")
        )
    if locked and amendment and (not isinstance(reason, str) or not reason.strip()):
        errors.append(FieldError("amendment_reason", "researcher amendment requires a reason"))
    if amendment and not auth.has_role(Role.RESEARCHER):
        errors.append(FieldError("researcher_amendment", "researcher role is required"))
    if errors:
        raise ManualValidationError(tuple(errors))

    stored = _structured_record(submission)
    stored["field_definition_version"] = cast(str, field_defs["version"])
    stored["locked"] = locked
    stored.pop("researcher_amendment", None)
    stored.pop("researcher", None)
    record_id = store.append(auth, stored)
    if locked and amendment and event_sink is not None:
        assert isinstance(participant_id, str)
        assert isinstance(reason, str)
        event_sink(AmendmentStored(record_id, participant_id, auth.name, reason))
    return record_id
