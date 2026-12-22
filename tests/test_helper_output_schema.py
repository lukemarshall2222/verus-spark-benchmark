from __future__ import annotations

import json
from importlib.resources import files

from jsonschema import Draft202012Validator


def test_parser_helper_output_schema_accepts_spec_elements() -> None:
    schema = json.loads(files("harness.schemas").joinpath("helper_output.schema.json").read_text())
    Draft202012Validator(schema).validate(
        {
            "parser": "verus_syn",
            "parser_version": "1",
            "mode": "elements",
            "files": ["main.rs"],
            "errors": [],
            "elements": [
                {
                    "qualified_name": "m::f",
                    "kind": "contract",
                    "tokens": ["requires", "true"],
                    "span": {"file": "main.rs", "first_line": 1, "last_line": 2},
                    "semantics_complete": True,
                }
            ],
        }
    )
