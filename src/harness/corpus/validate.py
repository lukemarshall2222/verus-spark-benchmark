"""Commit-pinned Task definition validation."""

from __future__ import annotations

import json
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from importlib.resources import files
from typing import Any, Protocol, cast

from jsonschema import Draft202012Validator, FormatChecker

from harness.config.loader import ConfigError, validate_prover_settings
from harness.config.model import Config
from harness.corpus.judgments import (
    ApplicableJudgment,
    JudgmentStore,
    JudgmentTask,
    applicable_judgment,
)
from harness.hashing import sha256_hex

_TOOLS = ("spark", "verus")
_DECIMAL = re.compile(r"^-?(?:0|[1-9][0-9]*)$")
_HEX = re.compile(r"^(?:[0-9a-fA-F]{2})+$")
_REQUIRED_LEVELS = {
    1: {"functional_correctness"},
    2: {"functional_correctness"},
    3: {"absence_of_runtime_errors", "functional_correctness"},
    4: {"absence_of_runtime_errors"},
}
_TOPICS = {
    1: {"sorting", "searching", "heaps", "numeric routines"},
    2: {
        "in-place linked-list reversal",
        "binary search tree insertion through a mutable borrow",
        "mutation while iterating",
        "doubly linked list",
    },
    3: {
        "field-element carry and normalization",
        "SHA-256 round",
        "ChaCha20 quarter-round",
        "bounded integer parsing",
    },
    4: {"message decoder", "ring buffer"},
    7: {"bounded producer/consumer queue", "shared counter"},
}
_REALISM = {"taken from a maintained, used code base", "implements a published protocol"}
_DEFAULT_ESCAPE_HATCHES = {
    "spark": {
        "pragma Assume",
        "pragma Annotate GNATprove False_Positive",
        "pragma Annotate GNATprove Intentional",
        "SPARK_Mode Off region",
        "unanalyzed unit",
    },
    "verus": {
        "assume",
        "admit",
        "verifier external_body",
        "verifier external",
        "code outside verus!",
    },
}


class CommitReader(Protocol):
    def read_file(self, commit: str, path: str) -> bytes: ...
    def read_tree(self, commit: str, directory: str) -> dict[str, bytes]: ...


@dataclass(frozen=True, slots=True)
class FieldError:
    field: str
    message: str
    value: object | None = None
    file: str | None = None
    line: int | None = None

    def __str__(self) -> str:
        location = self.field
        if self.file is not None:
            location = f"{self.file}:{self.line or 1}"
        return f"{location}: {self.message}"


@dataclass(frozen=True, slots=True)
class ValidationContext:
    repo: CommitReader
    commit: str
    config: Config
    store: object | None = None
    reviewer_registry: Mapping[str, str] | None = None
    existing_task_ids: frozenset[str] = frozenset()
    current_task_id: str | None = None


def _error_path(error: Any) -> str:
    path = ".".join(str(part) for part in error.absolute_path)
    if error.validator == "required":
        missing = str(error.message).split("'")[1]
        return f"{path}.{missing}" if path else missing
    return path or "<root>"


def _schema_errors(defn: Mapping[str, Any]) -> list[FieldError]:
    schema = cast(
        dict[str, Any],
        json.loads(files("harness.schemas").joinpath("task_definition.schema.json").read_text()),
    )
    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    return [
        FieldError(_error_path(error), error.message, error.instance)
        for error in sorted(
            validator.iter_errors(defn), key=lambda item: tuple(str(p) for p in item.path)
        )
    ]


def _read(ctx: ValidationContext, task_id: str, relative: str) -> bytes | None:
    path = f"corpus/tasks/{task_id}/{relative}"
    try:
        return ctx.repo.read_file(ctx.commit, path)
    except Exception:
        return None


def _judgment(
    ctx: ValidationContext, task_id: str, neutral_hash: str, tool: str
) -> ApplicableJudgment | None:
    if ctx.store is None:
        return None
    candidate = cast(
        JudgmentTask,
        type(
            "Candidate", (), {"task_id": task_id, "neutral_spec_hash": neutral_hash, "track": 0}
        )(),
    )
    return applicable_judgment(
        candidate,
        tool,
        cast(JudgmentStore, ctx.store),
        reviewer_registry=ctx.reviewer_registry,
    )


def _neutral_candidate_hash(ctx: ValidationContext, task_id: str, paths: list[str]) -> str:
    from harness.spec.elements import neutral_spec_hash

    values = {path: content for path in paths if (content := _read(ctx, task_id, path)) is not None}
    return neutral_spec_hash(values) if values else ""


def _language_value(value: object) -> bool:
    return isinstance(value, str) and bool(_DECIMAL.fullmatch(value) or _HEX.fullmatch(value))


def _scan_floats(
    ctx: ValidationContext, task_id: str, defn: Mapping[str, Any], errors: list[FieldError]
) -> None:
    configured = cast(Mapping[str, list[str]], ctx.config.raw["floating_point_types"])
    path_groups: dict[str, list[str]] = {}
    for tool, paths in cast(Mapping[str, list[str]], defn.get("translations", {})).items():
        path_groups.setdefault(tool, []).extend(paths)
    for name, driver in cast(Mapping[str, Mapping[str, str]], defn.get("test_drivers", {})).items():
        language = "rust" if name == "rust" else "c" if name == "c" else name
        path_groups.setdefault(language, []).append(driver["path"])
    for language, paths in path_groups.items():
        names = configured.get(language, [])
        if not names:
            continue
        pattern = re.compile(
            r"(?<![A-Za-z0-9_])(?:"
            + "|".join(re.escape(name) for name in names)
            + r")(?![A-Za-z0-9_])",
            re.IGNORECASE if language == "spark" else 0,
        )
        for path in paths:
            content = _read(ctx, task_id, path)
            if content is None:
                continue
            for line_number, line in enumerate(
                content.decode("utf-8", errors="replace").splitlines(), 1
            ):
                if pattern.search(line):
                    errors.append(
                        FieldError(
                            "floating_point_type",
                            f"floating-point type is forbidden for {language}",
                            file=path,
                            line=line_number,
                        )
                    )


def validate_task(defn: Mapping[str, Any], ctx: ValidationContext) -> list[FieldError]:
    """Return every independently detectable Task validation error."""

    errors = _schema_errors(defn)
    task_id_value = defn.get("task_id")
    if not isinstance(task_id_value, str) or not task_id_value:
        return errors
    task_id = task_id_value
    if task_id in ctx.existing_task_ids and task_id != ctx.current_task_id:
        errors.append(FieldError("task_id", "Task identifier is already used", task_id))

    neutral_paths = cast(list[str], defn.get("neutral_specification", []))
    neutral_hash = _neutral_candidate_hash(ctx, task_id, neutral_paths)
    translations = cast(Mapping[str, list[str]], defn.get("translations", {}))
    judgments = {tool: _judgment(ctx, task_id, neutral_hash, tool) for tool in _TOOLS}
    for tool in _TOOLS:
        judgment = judgments[tool]
        if tool not in translations:
            if judgment is None or judgment.classification != "not_expressible":
                errors.append(
                    FieldError(
                        f"translations.{tool}",
                        "missing Translation without an applicable not-expressible judgment",
                    )
                )
        elif judgment is not None and judgment.classification == "not_expressible":
            errors.append(
                FieldError(
                    f"translations.{tool}",
                    f"Translation conflicts with not-expressible judgment {judgment.record_id}",
                    translations[tool],
                )
            )

    for index, vector in enumerate(cast(list[Mapping[str, Any]], defn.get("test_vectors", []))):
        for side in ("input", "expected_output"):
            values = vector.get(side, [])
            if not isinstance(values, list) or not all(_language_value(value) for value in values):
                errors.append(
                    FieldError(
                        f"test_vectors.{index}.{side}",
                        "value is not a decimal integer string or hexadecimal byte string",
                        values,
                    )
                )

    levels = set(cast(list[str], defn.get("property_levels", [])))
    track = defn.get("track")
    required = _REQUIRED_LEVELS.get(track) if isinstance(track, int) else None
    if track == 7 and len(levels) != 1:
        errors.append(
            FieldError(
                "property_levels", "Track 7 requires exactly one Property_Level", sorted(levels)
            )
        )
    elif required is not None and levels != required:
        errors.append(
            FieldError(
                "property_levels", f"Track {track} requires {sorted(required)}", sorted(levels)
            )
        )
    if isinstance(track, int):
        unknown_topics = set(cast(list[str], defn.get("topics", []))) - _TOPICS.get(track, set())
        if unknown_topics:
            errors.append(
                FieldError(
                    "topics", f"topics do not belong to Track {track}", sorted(unknown_topics)
                )
            )

    provenance = cast(Mapping[str, Any], defn.get("provenance", {}))
    collection = provenance.get("source_collection")
    original = provenance.get("original_tool")
    port = provenance.get("port")
    if collection in {"SPARK by Example", "AlgoVeri"}:
        for field in (
            "source_item_identifier",
            "source_repository_url",
            "source_repository_commit",
        ):
            if not provenance.get(field):
                errors.append(
                    FieldError(f"provenance.{field}", "seeded Task provenance field is required")
                )
    if (collection == "SPARK by Example" and original != "SPARK") or (
        collection == "AlgoVeri" and original != "Verus"
    ):
        errors.append(
            FieldError(
                "provenance",
                "source collection and original Tool are inconsistent",
                dict(provenance),
            )
        )
    if original == "independent" and port != "none":
        errors.append(FieldError("provenance.port", "independent Translations have no port", port))
    if collection in {"SPARK by Example", "AlgoVeri"} and len(translations) == 2 and port == "none":
        errors.append(
            FieldError(
                "provenance.port", "seeded Task with both Translations must name its port", port
            )
        )
    if port in _TOOLS and port not in translations:
        errors.append(FieldError("provenance.port", "port names a missing Translation", port))

    if defn.get("runtime_depends_on_input_size"):
        labels = [
            item.get("size_label")
            for item in cast(list[Mapping[str, Any]], defn.get("performance_inputs", []))
        ]
        if len(labels) != 3 or len(set(labels)) != 3 or any(not label for label in labels):
            errors.append(
                FieldError(
                    "performance_inputs",
                    "size-dependent Task requires three distinctly labelled Performance_Inputs",
                    labels,
                )
            )

    if track == 3:
        for tool, paths in translations.items():
            for level in _REQUIRED_LEVELS[3]:
                if not any(level in path for path in paths):
                    errors.append(
                        FieldError(
                            f"translations.{tool}",
                            f"Track 3 requires a Translation for {level}",
                            paths,
                        )
                    )
    if track == 4:
        starting = cast(Mapping[str, list[str]], defn.get("starting_code", {}))
        for tool in translations:
            if not starting.get(tool):
                errors.append(
                    FieldError(f"starting_code.{tool}", "Track 4 Starting_Code is required")
                )
        for field in ("track4_source_url", "track4_licence", "track4_basis_of_realism"):
            if not defn.get(field):
                errors.append(FieldError(field, "Track 4 realism field is required"))
        basis = defn.get("track4_basis_of_realism")
        if basis is not None and basis not in _REALISM:
            errors.append(FieldError("track4_basis_of_realism", "invalid basis of realism", basis))
    if track == 7 and not defn.get("stress_tests"):
        errors.append(FieldError("stress_tests", "Track 7 requires at least one Stress_Test"))

    if defn.get("track6_selected") and not defn.get("change_request_series"):
        errors.append(
            FieldError(
                "change_request_series", "Track 6 selection requires a Change_Request_Series"
            )
        )
    if defn.get("track5_selected") or defn.get("track6_selected"):
        for tool in _TOOLS:
            judgment = judgments[tool]
            if tool not in translations or (
                judgment is not None and judgment.classification != "expressible"
            ):
                classification = "not judged" if judgment is None else judgment.classification
                errors.append(
                    FieldError(
                        f"{tool}.expressibility",
                        "Track 5/6 requires both complete Translations and expressibility",
                        classification,
                    )
                )

    baselines = cast(Mapping[str, str], defn.get("unverified_baselines", {}))
    if isinstance(track, int):
        required_baselines = cast(Mapping[str, list[str]], ctx.config.raw["baselines"]).get(
            f"track{track}", []
        )
        for language in required_baselines:
            if not baselines.get(language):
                errors.append(
                    FieldError(
                        f"unverified_baselines.{language}", "required baseline revision is missing"
                    )
                )

    build_files = cast(Mapping[str, list[Mapping[str, str]]], defn.get("build_files", {}))
    drivers = cast(Mapping[str, Mapping[str, str]], defn.get("test_drivers", {}))
    settings = cast(Mapping[str, Mapping[str, str]], defn.get("prover_settings", {}))
    caps = cast(Mapping[str, Mapping[str, int]], defn.get("in_source_limit_caps", {}))
    policies = cast(Mapping[str, Mapping[str, Any]], defn.get("escape_hatch_policy", {}))
    escape_cfg = cast(Mapping[str, Any], ctx.config.raw["escape_hatches"])
    limit_cfg = cast(Mapping[str, Any], ctx.config.raw["in_source_limits"])
    for tool in translations:
        if tool not in build_files:
            errors.append(FieldError(f"build_files.{tool}", "Build_Files are required"))
        if tool not in drivers:
            errors.append(FieldError(f"test_drivers.{tool}", "Test_Driver is required"))
        if tool not in policies:
            errors.append(
                FieldError(f"escape_hatch_policy.{tool}", "Escape_Hatch_Policy is required")
            )
        for kind in cast(list[str], limit_cfg[tool]):
            if kind not in caps.get(tool, {}):
                errors.append(FieldError(f"in_source_limit_caps.{tool}.{kind}", "cap is required"))
        required_conditions = {"primary", "z3_only"} if tool == "spark" else {"primary"}
        for condition in required_conditions:
            path = settings.get(tool, {}).get(condition)
            if not path:
                errors.append(
                    FieldError(
                        f"prover_settings.{tool}.{condition}", "Prover_Settings file is required"
                    )
                )
                continue
            content = _read(ctx, task_id, path)
            if content is None:
                errors.append(
                    FieldError(
                        f"prover_settings.{tool}.{condition}",
                        "Prover_Settings file is missing",
                        path,
                    )
                )
                continue
            try:
                parsed = tomllib.loads(content.decode())
                validate_prover_settings(tool, parsed, path)
            except (UnicodeDecodeError, tomllib.TOMLDecodeError, ConfigError) as error:
                errors.append(FieldError(f"prover_settings.{tool}.{condition}", str(error), path))
        allowed = {item["kind"] for item in cast(list[Mapping[str, Any]], escape_cfg[tool])}
        for permission in cast(
            list[Mapping[str, Any]], policies.get(tool, {}).get("permitted", [])
        ):
            if permission.get("kind") not in allowed:
                errors.append(
                    FieldError(
                        f"escape_hatch_policy.{tool}",
                        "permitted kind is absent from the configured Escape_Hatch_List",
                        permission.get("kind"),
                    )
                )

    if "spark" in translations:
        spark_paths = {item.get("path", "") for item in build_files.get("spark", [])}
        adc = next((path for path in spark_paths if path.endswith("gnat.adc")), None)
        gpr = next((path for path in spark_paths if path.endswith(".gpr")), None)
        adc_content = _read(ctx, task_id, adc) if adc else None
        gpr_content = _read(ctx, task_id, gpr) if gpr else None
        adc_text = adc_content.decode(errors="replace") if adc_content is not None else ""
        gpr_text = gpr_content.decode(errors="replace") if gpr_content is not None else ""
        if "SPARK_Mode (On)" not in adc_text:
            errors.append(
                FieldError("build_files.spark.gnat.adc", "must apply pragma SPARK_Mode (On)")
            )
        if "Global_Configuration_Pragmas" not in gpr_text or (
            adc and adc not in gpr_text and "gnat.adc" not in gpr_text
        ):
            errors.append(
                FieldError(
                    "build_files.spark.gpr",
                    "must reference gnat.adc as Global_Configuration_Pragmas",
                )
            )
    if "verus" in translations:
        verus_paths = {item.get("path", "") for item in build_files.get("verus", [])}
        cargo_config = next(
            (path for path in verus_paths if path.endswith(".cargo/config.toml")), None
        )
        config_content = _read(ctx, task_id, cargo_config) if cargo_config else None
        config_text = config_content.decode(errors="replace") if config_content is not None else ""
        if "replace-with" not in config_text or "vendor" not in config_text:
            errors.append(
                FieldError(
                    "build_files.verus..cargo/config.toml",
                    "must replace registry sources with vendored crates",
                )
            )

    for group_name, group in (
        ("build_files", build_files),
        ("test_drivers", {name: [value] for name, value in drivers.items()}),
    ):
        for name, entries in group.items():
            for entry in entries:
                path = entry.get("path", "")
                content = _read(ctx, task_id, path)
                if content is None:
                    errors.append(
                        FieldError(f"{group_name}.{name}", "referenced file is missing", path)
                    )
                elif entry.get("sha256") != sha256_hex(content):
                    errors.append(
                        FieldError(f"{group_name}.{name}", "content hash does not match", path)
                    )

    _scan_floats(ctx, task_id, defn, errors)
    return errors


__all__ = ["_DEFAULT_ESCAPE_HATCHES", "FieldError", "ValidationContext", "validate_task"]
