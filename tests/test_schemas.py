"""Unit tests for Task and auxiliary configuration schemas."""

from __future__ import annotations

import json
from importlib.resources import files
from typing import Any, cast

import pytest
from jsonschema import Draft202012Validator, ValidationError


def _schema(name: str) -> dict[str, Any]:
    return cast(
        dict[str, Any],
        json.loads(files("harness.schemas").joinpath(name).read_text(encoding="utf-8")),
    )


def _valid_task() -> dict[str, Any]:
    digest = "0" * 64
    return {
        "task_id": "binary-search",
        "track": 1,
        "property_levels": ["functional_correctness"],
        "integer_semantics": "mathematical",
        "track5_selected": True,
        "track6_selected": False,
        "provenance": {
            "source_collection": "newly written",
            "original_tool": "independent",
            "port": "none",
        },
        "topics": ["searching"],
        "runtime_depends_on_input_size": True,
        "frame_condition_opt_in": False,
        "test_vector_time_limit_ms": 1000,
        "matched_task_set": "A",
        "neutral_specification": ["neutral_spec/spec.md"],
        "translations": {
            "spark": ["translations/spark/main.ads"],
            "verus": ["translations/verus/main.rs"],
        },
        "prover_settings": {
            "spark": {"primary": "prover_settings/spark/primary.toml"},
            "verus": {"primary": "prover_settings/verus/primary.toml"},
        },
        "build_files": {
            "spark": [{"path": "build_files/spark/p.gpr", "sha256": digest}],
            "verus": [{"path": "build_files/verus/Cargo.toml", "sha256": digest}],
        },
        "test_drivers": {
            "spark": {"path": "test_drivers/spark/main.adb", "sha256": digest},
            "verus": {"path": "test_drivers/verus/main.rs", "sha256": digest},
        },
        "test_vectors": [
            {"path": "test_vectors/basic.io", "input": ["1"], "expected_output": ["0"]}
        ],
        "performance_inputs": [
            {
                "path": "performance_inputs/small.perf",
                "size_label": "small",
                "expected_output_checksum": digest,
                "inner_loop_count": 10,
                "per_repetition_time_limit_ms": 1000,
            }
        ],
        "in_source_limit_caps": {"spark": {"proof steps": 0}, "verus": {"verifier rlimit": 0}},
        "escape_hatch_policy": {"spark": {"forbid_all": True}, "verus": {"forbid_all": True}},
        "unverified_baselines": {"c": "revision-1", "rust": "revision-1"},
    }


def test_task_definition_schema_accepts_complete_task() -> None:
    Draft202012Validator(_schema("task_definition.schema.json")).validate(_valid_task())


def test_task_definition_schema_rejects_missing_test_vectors() -> None:
    task = _valid_task()
    del task["test_vectors"]

    with pytest.raises(ValidationError, match="test_vectors"):
        Draft202012Validator(_schema("task_definition.schema.json")).validate(task)


def test_change_request_schema_requires_per_tool_patches() -> None:
    request = {
        "identifier": "binary-search-001",
        "task_id": "binary-search",
        "position": 1,
        "description": "Return the first matching index",
        "changes_neutral_specification": True,
        "tool_patches": {"spark": "spark.patch", "verus": "verus.patch"},
        "changed_specification_parts": ["postcondition"],
        "added_test_vectors": ["duplicates.io"],
        "reference_repaired_versions": {"spark": "abc", "verus": "def"},
    }

    Draft202012Validator(_schema("change_request.schema.json")).validate(request)
    del request["tool_patches"]
    with pytest.raises(ValidationError, match="tool_patches"):
        Draft202012Validator(_schema("change_request.schema.json")).validate(request)
