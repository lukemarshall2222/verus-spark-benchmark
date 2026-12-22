"""Validation for human-supplied Manual_Records."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from harness.corpus.validate import FieldError


class ManualCorpus(Protocol):
    @property
    def current(self) -> Mapping[str, object]: ...


@dataclass(frozen=True, slots=True)
class ManualValidationError(ValueError):
    """A Manual_Record failed one or more checks."""

    errors: tuple[FieldError, ...]

    def __str__(self) -> str:
        return "invalid Manual_Record: " + "; ".join(str(error) for error in self.errors)


_ENVELOPE_FIELDS = frozenset(
    {"record_id", "record_type", "type", "created_at", "schema_version", "record_hash", "prev_hash"}
)
_OPTIONAL_FIELDS: dict[str, frozenset[str]] = {
    "expressibility_judgment": frozenset(
        {"omitted_clauses", "replaces", "field_definition_version", "neutral_spec_hash"}
    ),
    "equivalence_sign_off": frozenset(
        {
            "single_tool_not_expressible_confirmation",
            "field_definition_version",
            "status",
            "reasons",
            "neutral_spec_hash",
            "translation_hashes",
        }
    ),
    "participant_record": frozenset(
        {
            "prior_experience",
            "developer_status",
            "training_hours",
            "supersedes",
            "locked",
            "amendment_reason",
            "researcher_amendment",
            "researcher",
            "field_definition_version",
        }
    ),
}
_RECORD_ALIASES = {
    "Expressibility_Judgment": "expressibility_judgment",
    "Equivalence_Sign_Off": "equivalence_sign_off",
    "Participant_Record": "participant_record",
}


def _record_kind(record: Mapping[str, object]) -> str | None:
    value = record.get("record_type", record.get("type"))
    if not isinstance(value, str):
        return None
    return _RECORD_ALIASES.get(value, value)


def _is_empty(value: object) -> bool:
    return value is None or (isinstance(value, (str, Sequence, Mapping)) and len(value) == 0)


def _registry_community(registry: object, reviewer_id: str) -> str | None:
    if isinstance(registry, Mapping):
        value = registry.get(reviewer_id)
    else:
        lookup = getattr(registry, "community", None) or getattr(registry, "get", None)
        value = lookup(reviewer_id) if callable(lookup) else None
    return value.lower() if isinstance(value, str) else None


def _corpus_tasks(corpus: object) -> Mapping[str, object]:
    current = getattr(corpus, "current", None)
    if isinstance(current, Mapping):
        return current
    if isinstance(corpus, Mapping):
        return corpus
    return {}


def _field_set(field_defs: Mapping[str, Any], kind: str) -> tuple[str, Mapping[str, Any]]:
    version = field_defs.get("version")
    definitions = field_defs.get(kind)
    if not isinstance(version, str) or not version:
        raise ValueError("Manual_Record field definitions require a non-empty version")
    if not isinstance(definitions, Mapping):
        raise ValueError(f"Manual_Record field definitions do not declare {kind!r}")
    return version, definitions


def _check_format(value: object, declared: object) -> bool:
    if declared == "string":
        return isinstance(value, str)
    if declared == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if declared == "number":
        return isinstance(value, (int, str)) and not isinstance(value, bool)
    if declared == "boolean":
        return isinstance(value, bool)
    if isinstance(declared, str):
        return isinstance(value, str) and re.fullmatch(declared, value) is not None
    return False


def _task_translation_tools(task: object) -> set[str]:
    definition = getattr(task, "definition", task)
    translations = getattr(definition, "translations", None)
    if translations is None and isinstance(definition, Mapping):
        translations = definition.get("translations")
    return set(translations) if isinstance(translations, Mapping) else set()


def validate_manual(
    record: Mapping[str, object],
    field_defs: Mapping[str, Any],
    registry: object,
    corpus: object,
) -> list[FieldError]:
    """Return every field, reviewer, and Corpus-reference error in a submission."""

    errors: list[FieldError] = []
    kind = _record_kind(record)
    if kind not in _OPTIONAL_FIELDS:
        return [FieldError("record_type", "unknown Manual_Record type", kind)]
    version, definitions = _field_set(field_defs, kind)
    required = definitions.get("required_fields", ())
    allowed_values = definitions.get("allowed_values", {})
    ranges = definitions.get("ranges", {})
    formats = definitions.get("formats", {})
    if not isinstance(required, Sequence) or isinstance(required, str):
        raise ValueError(f"required_fields for {kind!r} must be a sequence")
    if not all(isinstance(item, str) for item in required):
        raise ValueError(f"required_fields for {kind!r} must contain strings")
    declared = set(required)
    for collection in (allowed_values, ranges, formats):
        if isinstance(collection, Mapping):
            declared.update(str(key) for key in collection)
    declared.update(_OPTIONAL_FIELDS[kind])
    declared.update(_ENVELOPE_FIELDS)

    for field in required:
        if field not in record:
            errors.append(FieldError(field, "required field is missing"))
        elif _is_empty(record[field]):
            errors.append(FieldError(field, "required field is empty", record[field]))

    for field in record:
        if field not in declared:
            errors.append(FieldError(field, "field is not declared", record[field]))

    if isinstance(allowed_values, Mapping):
        for field, choices in allowed_values.items():
            if field not in record:
                continue
            value = record[field]
            if isinstance(value, list):
                invalid = [item for item in value if item not in choices]
                if invalid:
                    errors.append(
                        FieldError(str(field), "value is outside the allowed set", invalid)
                    )
            elif value not in choices:
                errors.append(FieldError(str(field), "value is outside the allowed set", value))

    if isinstance(ranges, Mapping):
        for field, bounds in ranges.items():
            if field not in record or not isinstance(bounds, Sequence) or len(bounds) != 2:
                continue
            value = record[field]
            if (
                not isinstance(value, (int, str))
                or isinstance(value, bool)
                or (isinstance(value, str) and not re.fullmatch(r"-?\d+(?:\.\d+)?", value))
            ):
                errors.append(FieldError(str(field), "value is not numeric", value))
                continue
            numeric = float(value)
            if numeric < float(bounds[0]) or numeric > float(bounds[1]):
                errors.append(FieldError(str(field), "value is outside the declared range", value))

    if isinstance(formats, Mapping):
        for field, declared_format in formats.items():
            if field in record and not _check_format(record[field], declared_format):
                errors.append(
                    FieldError(
                        str(field), "value does not match the declared format", record[field]
                    )
                )

    reviewers = record.get("reviewers")
    if reviewers is not None:
        if not isinstance(reviewers, list):
            errors.append(FieldError("reviewers", "reviewers must be a structured list", reviewers))
        else:
            for index, reviewer in enumerate(reviewers):
                if not isinstance(reviewer, Mapping):
                    errors.append(
                        FieldError(f"reviewers.{index}", "reviewer must be an object", reviewer)
                    )
                    continue
                reviewer_id = reviewer.get("reviewer_id")
                if not isinstance(reviewer_id, str) or not reviewer_id:
                    errors.append(
                        FieldError(f"reviewers.{index}.reviewer_id", "reviewer ID is required")
                    )
                elif _registry_community(registry, reviewer_id) is None:
                    errors.append(
                        FieldError(
                            f"reviewers.{index}.reviewer_id", "unknown reviewer ID", reviewer_id
                        )
                    )

    tasks = _corpus_tasks(corpus)
    task_id = record.get("task_id")
    if kind in {"expressibility_judgment", "equivalence_sign_off"} and (
        not isinstance(task_id, str) or task_id not in tasks
    ):
        errors.append(FieldError("task_id", "unknown Task reference", task_id))

    classification = record.get("classification")
    if kind == "expressibility_judgment" and classification in {
        "partial",
        "partially_expressible",
        "partially expressible",
    }:
        omitted = record.get("omitted_clauses")
        if (
            not isinstance(omitted, list)
            or not omitted
            or not all(isinstance(item, str) and item.strip() for item in omitted)
        ):
            errors.append(
                FieldError(
                    "omitted_clauses",
                    "partially expressible judgments require a structured non-empty clause list",
                    omitted,
                )
            )

    if kind == "equivalence_sign_off" and isinstance(task_id, str) and task_id in tasks:
        tools = _task_translation_tools(tasks[task_id])
        if len(tools) == 1:
            confirmation = record.get("single_tool_not_expressible_confirmation")
            missing_tool = ({"spark", "verus"} - tools).pop()
            reviewer_id = (
                confirmation.get("reviewer_id") if isinstance(confirmation, Mapping) else None
            )
            if not isinstance(reviewer_id, str):
                errors.append(
                    FieldError(
                        "single_tool_not_expressible_confirmation",
                        "single-Tool Task requires a reviewer confirmation",
                    )
                )
            elif _registry_community(registry, reviewer_id) != missing_tool:
                errors.append(
                    FieldError(
                        "single_tool_not_expressible_confirmation.reviewer_id",
                        f"reviewer must belong to the {missing_tool} Tool_Community",
                        reviewer_id,
                    )
                )

    supplied_version = record.get("field_definition_version")
    if supplied_version is not None and supplied_version != version:
        errors.append(
            FieldError(
                "field_definition_version",
                "does not match the applied field-definition version",
                supplied_version,
            )
        )
    return errors
