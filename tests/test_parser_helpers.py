"""Unit and native-runtime tests for Task 16 parser helpers and bridges."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest
from scripts.pin_images import DEFINITIONS, render_config

from harness.parsers.ada_lal import process as process_ada
from harness.parsers.bridge import (
    LalBridge,
    VerusSynBridge,
    local_helper_exec,
    podman_helper_exec,
)
from harness.parsers.protocols import ParseError
from harness.spec.elements import SpecElement, specification_hash


def _span(file: str = "x.adb") -> dict[str, object]:
    return {"file": file, "first_line": 1, "last_line": 2}


def _response(mode: str) -> dict[str, object]:
    common: dict[str, object] = {
        "parser": "test-parser",
        "parser_version": "1",
        "mode": mode,
        "files": ["x.adb"],
        "errors": [],
    }
    if mode == "elements":
        common["elements"] = [
            {
                "qualified_name": "P.F(Integer)",
                "kind": "signature",
                "tokens": ["function", "f"],
                "span": _span(),
                "semantics_complete": True,
            }
        ]
    elif mode == "units":
        common["units"] = [
            {
                "qualified_name": "P.F(Integer)",
                "kind": "subprogram_body",
                "span": _span(),
                "compilation_unit": "P",
                "inside_verus": None,
            }
        ]
    elif mode == "callgraph":
        common.update(
            nodes=["P.F(Integer)", "P.Lemma(Integer)"],
            edges=[
                {
                    "caller": "P.F(Integer)",
                    "callee": "P.Lemma(Integer)",
                    "kind": "lemma_use",
                }
            ],
            packages=[
                {
                    "qualified_name": "P",
                    "spec_file": "p.ads",
                    "body_file": "p.adb",
                    "spec_callees": [],
                    "body_callees": ["P.F(Integer)"],
                    "enclosing_node": None,
                }
            ],
        )
    elif mode == "tokens":
        common["tokens"] = [
            {
                "text": "F",
                "kind": "identifier",
                "file": "x.adb",
                "line": 1,
                "column": 1,
                "enclosing_unit": "P.F(Integer)",
                "literal": False,
            }
        ]
    elif mode == "constructs":
        common["constructs"] = [
            {
                "kind": "executable",
                "span": _span(),
                "enclosing_unit": "P.F(Integer)",
                "markers": [],
            }
        ]
    elif mode == "bindings":
        common["bindings"] = [
            {
                "binding_id": "decl:1",
                "name": "F",
                "role": "declaration",
                "span": _span(),
                "qualified_name": "P.F(Integer)",
            },
            {
                "binding_id": "decl:1",
                "name": "F",
                "role": "reference",
                "span": _span(),
                "qualified_name": "P.F(Integer)",
            },
        ]
    elif mode == "regions":
        common["regions"] = [
            {
                "region_id": "P:decls",
                "span": _span(),
                "declarations": ["P.F(Integer)", "P.Lemma(Integer)"],
                "dependencies": [{"declaration": "P.F(Integer)", "depends_on": "P.Lemma(Integer)"}],
                "fixed_positions": [],
            }
        ]
    return common


def _fake_exec(_image: str, argv: Sequence[str], _files: Mapping[str, bytes]) -> bytes:
    mode = argv[argv.index("--mode") + 1]
    return json.dumps(_response(mode)).encode()


def test_lal_bridge_implements_every_parser_protocol() -> None:
    bridge = LalBridge("spark@sha256:" + "1" * 64, _fake_exec)
    files = {"x.adb": b"procedure X is begin null; end X;"}
    elements = bridge.extract("spark", files, include_frame_conditions=False)
    assert elements[0].qualified_name == "P.F(Integer)"
    assert bridge.units("spark", files)[0].compilation_unit == "P"
    assert bridge.call_graph("spark", files)["P.F(Integer)"] == ("P.Lemma(Integer)",)
    assert bridge.package_elaboration("spark", files)[0]["qualified_name"] == "P"
    assert bridge.tokens("spark", "x.adb", files["x.adb"]) == ("F",)
    assert bridge.spans("spark", files)["x.adb"][0].kind == "executable"
    assert bridge.resolve("spark", files, "F") == "P.F(Integer)"
    assert bridge.regions("spark", files)[0].dependencies == (("P.F(Integer)", "P.Lemma(Integer)"),)


def test_bridge_reports_schema_and_parser_errors_with_file_and_message() -> None:
    def invalid(_image: str, _argv: Sequence[str], _files: Mapping[str, bytes]) -> bytes:
        return b'{"not":"helper output"}'

    bridge = LalBridge("image", invalid)
    with pytest.raises(ParseError) as caught:
        bridge.extract("spark", {"broken.adb": b"?"}, include_frame_conditions=False)
    assert caught.value.file == "broken.adb"
    assert "invalid helper output" in caught.value.message

    def parser_error(_image: str, argv: Sequence[str], _files: Mapping[str, bytes]) -> bytes:
        mode = argv[argv.index("--mode") + 1]
        value = _response(mode)
        value["errors"] = [{"kind": "parse_error", "file": "bad.rs", "message": "expected item"}]
        return json.dumps(value).encode()

    verus = VerusSynBridge("image", parser_error)
    with pytest.raises(ParseError) as caught:
        verus.extract("verus", {"bad.rs": b"?"}, include_frame_conditions=False)
    assert str(caught.value) == "bad.rs: expected item"


def test_image_config_is_rendered_only_with_all_content_digests() -> None:
    images = {
        definition.key: f"localhost/{definition.name}@sha256:{index:064x}"
        for index, definition in enumerate(DEFINITIONS, start=1)
    }
    rendered = render_config(images)
    assert rendered.count("@sha256:") == len(DEFINITIONS) - 1
    assert 'status = "pinned"' in rendered
    with pytest.raises(ValueError, match="missing built image"):
        render_config({})


@pytest.mark.libadalang
def test_libadalang_distinguishes_overloads_and_attributes_package_elaboration(
    tmp_path: Path,
) -> None:
    source = """package body P is
   function F (X : Integer) return Integer is (X);
   function F (X : Boolean) return Boolean is (X);
   V : Integer := F (1);
begin
   V := F (V);
end P;
"""
    path = tmp_path / "p.adb"
    path.write_text(source)
    element_output = process_ada("elements", [str(path)])
    elements = element_output["elements"]
    assert isinstance(elements, list)
    overloads = {
        str(item["qualified_name"])
        for item in elements
        if isinstance(item, dict) and "F" in str(item.get("qualified_name"))
    }
    assert len(overloads) == 2
    graph = process_ada("callgraph", [str(path)])
    packages = graph["packages"]
    assert isinstance(packages, list)
    assert any(
        isinstance(package, dict)
        and str(package.get("qualified_name", "")).endswith("P")
        and package.get("body_file") == str(path)
        for package in packages
    )


def _verus_bridge() -> VerusSynBridge:
    image = os.getenv("VERUS_SYN_IMAGE")
    if image:
        return VerusSynBridge(image, podman_helper_exec, ("verus-syn-helper",))
    helper = os.getenv(
        "VERUS_SYN_HELPER",
        str(Path("tools/verus_syn_helper/target/debug/verus-syn-helper").resolve()),
    )
    return VerusSynBridge("local", local_helper_exec, (helper,))


@pytest.mark.verus_helper
def test_verus_helper_lists_items_outside_verus() -> None:
    bridge = _verus_bridge()
    source = b"fn outside() {} verus! { exec fn inside() {} }"
    units = bridge.units("verus", {"sample.rs": source})
    by_name = {unit.qualified_name: unit for unit in units}
    assert by_name["outside"].inside_verus is False
    assert by_name["inside"].inside_verus is True


@pytest.mark.verus_helper
def test_verus_spec_function_stream_includes_complete_body_regression() -> None:
    bridge = _verus_bridge()

    def extract(source: bytes) -> tuple[SpecElement, ...]:
        return tuple(bridge.extract("verus", {"x.rs": source}, include_frame_conditions=False))

    one = extract(b"verus! { spec fn limit() -> int { 1 } }")
    two = extract(b"verus! { spec fn limit() -> int { 2 } }")
    decorated = extract(b"// comment\nverus! { spec   fn limit() -> int { 1 } }")
    one_element = next(element for element in one if element.kind == "spec_function")
    two_element = next(element for element in two if element.kind == "spec_function")
    decorated_element = next(element for element in decorated if element.kind == "spec_function")
    assert one_element.tokens != two_element.tokens
    assert one_element.hash != two_element.hash
    assert one_element.tokens == decorated_element.tokens
    assert one_element.hash == decorated_element.hash
    assert specification_hash(one) != specification_hash(two)
    assert "{" in one_element.tokens and "1" in one_element.tokens and "}" in one_element.tokens


def test_bridge_rejects_signature_only_semantics_and_preserves_incomplete_element() -> None:
    def signature_only(_image: str, _argv: Sequence[str], _files: Mapping[str, bytes]) -> bytes:
        value = _response("elements")
        element = value["elements"]
        assert isinstance(element, list)
        element[0] = {
            "qualified_name": "limit",
            "kind": "spec_function",
            "tokens": ["spec", "fn", "limit", "(", ")"],
            "span": _span("bad.rs"),
            "semantics_complete": True,
        }
        return json.dumps(value).encode()

    bridge = VerusSynBridge("image", signature_only)
    with pytest.raises(ParseError, match="invalid helper output"):
        bridge.extract("verus", {"bad.rs": b"?"}, include_frame_conditions=False)

    def incomplete(_image: str, _argv: Sequence[str], _files: Mapping[str, bytes]) -> bytes:
        value = _response("elements")
        value["elements"] = []
        value["errors"] = [
            {
                "kind": "incomplete_semantics",
                "file": "bad.rs",
                "element": "m::limit",
                "message": "complete body unavailable",
            }
        ]
        return json.dumps(value).encode()

    bridge = VerusSynBridge("image", incomplete)
    with pytest.raises(ParseError) as caught:
        bridge.extract("verus", {"bad.rs": b"?"}, include_frame_conditions=False)
    assert caught.value.file == "bad.rs"
    assert caught.value.element == "m::limit"
    assert caught.value.message == "complete body unavailable"


def test_containerfile_definitions_are_complete_and_offline_buildable() -> None:
    root = Path(__file__).resolve().parents[1]
    assert {definition.key for definition in DEFINITIONS} == {
        "spark",
        "verus",
        "verus_parser",
        "alternate_solver_spark",
        "alternate_solver_verus",
        "baseline_c",
        "statistics_r",
    }
    for definition in DEFINITIONS:
        containerfile = root / definition.containerfile
        text = containerfile.read_text(encoding="utf-8")
        assert "FROM ${" in text
        for argument in definition.required_args:
            assert argument in text
    script = (root / "scripts/pin_images.py").read_text(encoding="utf-8")
    assert '"--pull=never"' in script
    assert '"--network=none"' in script
    assert "temporary.replace(path)" in script
