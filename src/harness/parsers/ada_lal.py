"""Libadalang parser helper executed inside the pinned SPARK image.

The module intentionally imports Libadalang at runtime. This keeps the Harness
installable on hosts without the native Ada runtime while making every parser
operation use the image's pinned Libadalang build.
"""

from __future__ import annotations

import argparse
import importlib
import json
import re
import sys
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_MODES = ("elements", "units", "callgraph", "tokens", "constructs", "bindings", "regions")
_WORD = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
_LITERAL_PREFIXES = ('"', "'")
_PROOF_NAMES = {
    "annotate",
    "assert",
    "assert_and_cut",
    "loop_invariant",
    "loop_variant",
    "proof_timeout",
    "proof_steps",
}
_FLOW_NAMES = {"global", "depends"}
_CONTRACT_NAMES = {
    "pre",
    "pre_class",
    "post",
    "post_class",
    "contract_cases",
    "refined_post",
    "type_invariant",
    "dynamic_predicate",
    "static_predicate",
}


@dataclass(frozen=True)
class _Node:
    file: str
    value: Any


def _lal() -> Any:
    try:
        return importlib.import_module("libadalang")
    except ImportError as error:  # pragma: no cover - native image path
        raise RuntimeError("Libadalang Python bindings are unavailable") from error


def _line(value: Any, name: str, default: int = 1) -> int:
    location = getattr(getattr(value, "sloc_range", None), name, None)
    raw = getattr(location, "line", default)
    return int(raw or default)


def _column(value: Any) -> int:
    raw = getattr(getattr(getattr(value, "sloc_range", None), "start", None), "column", 1)
    return int(raw or 1)


def _end_column(value: Any) -> int:
    raw = getattr(getattr(getattr(value, "sloc_range", None), "end", None), "column", 1)
    return int(raw or 1)


def _span(file: str, value: Any) -> dict[str, object]:
    return {
        "file": file,
        "first_line": _line(value, "start"),
        "last_line": _line(value, "end"),
    }


def _walk(root: Any, lal: Any) -> Iterator[Any]:
    try:
        yield from root.findall(lal.AdaNode)
        return
    except (AttributeError, TypeError):
        pass
    pending = [root]
    while pending:
        node = pending.pop()
        yield node
        children = getattr(node, "children", ())
        pending.extend(reversed([child for child in children if child is not None]))


def _tokens(unit: Any) -> Iterator[Any]:
    iterator = getattr(unit, "iter_tokens", None)
    if callable(iterator):
        yield from iterator()
        return
    token = getattr(unit, "first_token", None)
    last = getattr(unit, "last_token", None)
    while token is not None:
        yield token
        if token == last:
            return
        token = getattr(token, "next", None)


def _text(value: Any) -> str:
    return str(getattr(value, "text", ""))


def _class_name(value: Any) -> str:
    return type(value).__name__


def _is_comment(token: Any) -> bool:
    kind = str(getattr(token, "kind", "")).casefold()
    text = _text(token).lstrip()
    return "comment" in kind or text.startswith("--")


def _is_literal(token: Any) -> bool:
    kind = str(getattr(token, "kind", "")).casefold()
    text = _text(token)
    return "literal" in kind or text.startswith(_LITERAL_PREFIXES)


def _canonical_token(token: Any) -> str:
    text = _text(token)
    return text if _is_literal(token) or not _WORD.match(text) else text.casefold()


def _node_tokens(file: str, node: Any, token_map: dict[str, tuple[Any, ...]]) -> tuple[str, ...]:
    first = _line(node, "start")
    last = _line(node, "end")
    values: list[str] = []
    suppress_until_separator = False
    for token in token_map[file]:
        line = _line(token, "start")
        if line < first or line > last or _is_comment(token):
            continue
        canonical = _canonical_token(token)
        folded = canonical.casefold()
        if folded in _PROOF_NAMES:
            suppress_until_separator = True
        if suppress_until_separator:
            if canonical in {",", ";"}:
                suppress_until_separator = False
            continue
        values.append(canonical)
    return tuple(values)


def _property(value: Any, *names: str) -> Any | None:
    for name in names:
        try:
            result = getattr(value, name)
            if callable(result):
                result = result()
            if result is not None:
                return result
        except Exception:
            continue
    return None


def _qualified_name(node: Any) -> str:
    for candidate in (node, _property(node, "p_designated_subp", "p_basic_decl")):
        if candidate is None:
            continue
        value = _property(candidate, "p_unique_identifying_name", "p_fully_qualified_name")
        if value:
            return str(value)
    name = _property(node, "f_subp_spec", "f_name", "f_id")
    if name is not None:
        nested = _property(name, "p_unique_identifying_name", "p_fully_qualified_name")
        return str(nested or _text(name))
    return f"<anonymous@{_line(node, 'start')}>"


def _nearest(node: Any, predicate: Any) -> Any | None:
    current = getattr(node, "parent", None)
    while current is not None:
        if predicate(current):
            return current
        current = getattr(current, "parent", None)
    return None


def _is_subprogram(node: Any) -> bool:
    name = _class_name(node)
    return any(part in name for part in ("SubpDecl", "SubpBody", "ExprFunction", "EntryDecl"))


def _is_body(node: Any) -> bool:
    name = _class_name(node)
    return "SubpBody" in name or "ExprFunction" in name


def _is_package(node: Any) -> bool:
    return "Package" in _class_name(node) and any(
        part in _class_name(node) for part in ("Decl", "Body")
    )


def _aspect_name(node: Any) -> str:
    value = _property(node, "f_id", "f_name")
    return _text(value).casefold() if value is not None else ""


def _compilation_unit(root: Any, file: str) -> str:
    declaration = _property(root, "f_body", "f_decl")
    return _qualified_name(declaration) if declaration is not None else Path(file).stem


def _parse(files: Sequence[str]) -> tuple[Any, list[_Node], dict[str, Any], list[dict[str, str]]]:
    lal = _lal()
    context = lal.AnalysisContext()
    nodes: list[_Node] = []
    units: dict[str, Any] = {}
    errors: list[dict[str, str]] = []
    for file in files:
        try:
            unit = context.get_from_file(file)
            units[file] = unit
            diagnostics = tuple(getattr(unit, "diagnostics", ()))
            if diagnostics:
                errors.extend(
                    {"kind": "parse_error", "file": file, "message": str(item)}
                    for item in diagnostics
                )
                continue
            root = getattr(unit, "root", None)
            if root is None:
                errors.append(
                    {
                        "kind": "parse_error",
                        "file": file,
                        "message": "parser produced no root node",
                    }
                )
                continue
            nodes.extend(_Node(file, node) for node in _walk(root, lal))
        except Exception as error:
            errors.append({"kind": "parse_error", "file": file, "message": str(error)})
    return lal, nodes, units, errors


def _token_records(nodes: Sequence[_Node], units: dict[str, Any]) -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    for file, unit in units.items():
        file_nodes = [item.value for item in nodes if item.file == file]
        for token in _tokens(unit):
            if _is_comment(token):
                continue
            owner = next(
                (
                    node
                    for node in reversed(file_nodes)
                    if _is_subprogram(node)
                    and _line(node, "start") <= _line(token, "start") <= _line(node, "end")
                ),
                None,
            )
            records.append(
                {
                    "text": _text(token),
                    "kind": str(getattr(token, "kind", "token")),
                    "file": file,
                    "line": _line(token, "start"),
                    "column": _column(token),
                    "enclosing_unit": _qualified_name(owner) if owner is not None else "",
                    "literal": _is_literal(token),
                }
            )
    return records


def _elements(
    nodes: Sequence[_Node], units: dict[str, Any], include_frame_conditions: bool
) -> list[dict[str, object]]:
    token_map = {file: tuple(_tokens(unit)) for file, unit in units.items()}
    result: dict[tuple[str, str], dict[str, object]] = {}
    for item in nodes:
        node = item.value
        class_name = _class_name(node)
        if _is_subprogram(node):
            qualified = _qualified_name(node)
            lowered = _text(node).casefold()
            if "function" in lowered and (
                "ghost" in lowered or "exprfunction" in class_name.casefold()
            ):
                kind = "spec_function"
            else:
                kind = "signature"
            spec_node = _property(node, "f_subp_spec")
            signature_node = node if kind == "spec_function" or spec_node is None else spec_node
            result[(qualified, kind)] = {
                "qualified_name": qualified,
                "kind": kind,
                "tokens": list(_node_tokens(item.file, signature_node, token_map)),
                "span": _span(item.file, signature_node),
                "semantics_complete": True,
            }
        elif "AspectAssoc" in class_name or "PragmaNode" in class_name:
            name = _aspect_name(node)
            if not name:
                text = _text(node).casefold()
                name = next(
                    (candidate for candidate in _CONTRACT_NAMES | _FLOW_NAMES if candidate in text),
                    "",
                )
            if name in _PROOF_NAMES or (name in _FLOW_NAMES and not include_frame_conditions):
                continue
            if name not in _CONTRACT_NAMES and name not in _FLOW_NAMES:
                continue
            owner = _nearest(
                node, lambda value: _is_subprogram(value) or "TypeDecl" in _class_name(value)
            )
            qualified = (
                f"{_qualified_name(owner) if owner is not None else Path(item.file).stem}::{name}"
            )
            kind = (
                "type_invariant"
                if name == "type_invariant"
                else "predicate"
                if "predicate" in name
                else "contract"
            )
            result[(qualified, kind)] = {
                "qualified_name": qualified,
                "kind": kind,
                "tokens": list(_node_tokens(item.file, node, token_map)),
                "span": _span(item.file, node),
                "semantics_complete": True,
            }
    return [result[key] for key in sorted(result)]


def _units(nodes: Sequence[_Node], roots: dict[str, Any]) -> list[dict[str, object]]:
    result: list[dict[str, object]] = []
    for item in nodes:
        if not _is_body(item.value):
            continue
        root = getattr(roots[item.file], "root", None)
        result.append(
            {
                "qualified_name": _qualified_name(item.value),
                "kind": "expression_function"
                if "ExprFunction" in _class_name(item.value)
                else "subprogram_body",
                "span": _span(item.file, item.value),
                "compilation_unit": _compilation_unit(root, item.file),
                "inside_verus": None,
            }
        )
    return sorted(result, key=lambda value: (str(value["qualified_name"]), str(value["kind"])))


def _referenced_decl(node: Any) -> Any | None:
    return _property(node, "p_referenced_decl", "p_called_subp_spec", "p_designated_subp")


def _callgraph(
    nodes: Sequence[_Node],
) -> tuple[list[str], list[dict[str, str]], list[dict[str, object]]]:
    graph_nodes = {_qualified_name(item.value) for item in nodes if _is_subprogram(item.value)}
    edges: set[tuple[str, str, str]] = set()
    packages: dict[str, dict[str, object]] = {}
    for item in nodes:
        node = item.value
        package = _nearest(node, _is_package)
        if _is_package(node):
            package = node
        if package is not None:
            name = _qualified_name(package)
            entry = packages.setdefault(
                name,
                {
                    "qualified_name": name,
                    "spec_file": item.file,
                    "body_file": None,
                    "spec_callees": [],
                    "body_callees": [],
                    "enclosing_node": None,
                },
            )
            if "Body" in _class_name(package):
                entry["body_file"] = item.file
            enclosing = _nearest(package, _is_subprogram)
            if enclosing is not None:
                entry["enclosing_node"] = _qualified_name(enclosing)
        if not any(part in _class_name(node) for part in ("Call", "Name", "Identifier")):
            continue
        declaration = _referenced_decl(node)
        if declaration is None:
            continue
        callee = _qualified_name(declaration)
        if callee not in graph_nodes:
            continue
        caller_node = _nearest(node, _is_subprogram)
        if caller_node is not None:
            caller = _qualified_name(caller_node)
            if caller in graph_nodes and caller != callee:
                proof = _nearest(
                    node,
                    lambda value: "Pragma" in _class_name(value) or "Ghost" in _class_name(value),
                )
                edges.add((caller, callee, "lemma_use" if proof is not None else "call"))
        elif package is not None:
            entry = packages[_qualified_name(package)]
            key = "body_callees" if "Body" in _class_name(package) else "spec_callees"
            cast_list = entry[key]
            if isinstance(cast_list, list) and callee not in cast_list:
                cast_list.append(callee)
    package_values = sorted(packages.values(), key=lambda value: str(value["qualified_name"]))
    for value in package_values:
        value["spec_callees"] = sorted(
            value["spec_callees"] if isinstance(value["spec_callees"], list) else []
        )
        value["body_callees"] = sorted(
            value["body_callees"] if isinstance(value["body_callees"], list) else []
        )
    return (
        sorted(graph_nodes),
        [
            {"caller": caller, "callee": callee, "kind": kind}
            for caller, callee, kind in sorted(edges)
        ],
        package_values,
    )


def _construct_kind(node: Any) -> tuple[str, tuple[str, ...]]:
    name = _class_name(node)
    text = _text(node).casefold()
    markers: list[str] = []
    if "Comment" in name:
        return "comment", ()
    if any(value in text for value in ("spark_mode => off", "spark_mode (off")):
        markers.append("SPARK_Mode Off region")
        return "trusted_escape_hatch", tuple(markers)
    if any(value in text for value in ("skip_proof", "skip_flow_and_proof")):
        markers.append(
            "GNATprove Skip_Proof annotation"
            if "skip_proof" in text
            else "GNATprove Skip_Flow_And_Proof annotation"
        )
        return "proof_annotation", tuple(markers)
    if any(value in text for value in _PROOF_NAMES):
        return "proof_annotation", tuple(markers)
    if any(value in text for value in _FLOW_NAMES):
        return "flow_contract", tuple(markers)
    if any(value in text for value in _CONTRACT_NAMES) or "AspectAssoc" in name:
        return "specification", tuple(markers)
    return "executable", tuple(markers)


def _constructs(nodes: Sequence[_Node]) -> list[dict[str, object]]:
    result: list[dict[str, object]] = []
    for item in nodes:
        node = item.value
        name = _class_name(node)
        if not any(
            part in name for part in ("Stmt", "Decl", "Body", "Aspect", "Pragma", "ExprFunction")
        ):
            continue
        kind, markers = _construct_kind(node)
        owner = node if _is_subprogram(node) else _nearest(node, _is_subprogram)
        result.append(
            {
                "kind": kind,
                "span": _span(item.file, node),
                "enclosing_unit": _qualified_name(owner) if owner is not None else "",
                "markers": list(markers),
            }
        )
    return result


def _bindings(nodes: Sequence[_Node]) -> list[dict[str, object]]:
    result: list[dict[str, object]] = []
    for item in nodes:
        node = item.value
        class_name = _class_name(node)
        role = "declaration" if "Defining" in class_name else "reference"
        declaration = node if role == "declaration" else _referenced_decl(node)
        if declaration is None or not any(value in class_name for value in ("Name", "Identifier")):
            continue
        qualified = _qualified_name(declaration)
        name = _text(node)
        if not name:
            continue
        protection_reason: str | None = None
        owner = _nearest(
            node, lambda value: any(part in _class_name(value) for part in ("Decl", "Body"))
        )
        if owner is not None and "overriding" in _text(owner).casefold():
            protection_reason = "Ada overriding of a primitive"
        record: dict[str, object] = {
            "binding_id": qualified,
            "name": name,
            "role": role,
            "span": _span(item.file, node),
            "qualified_name": qualified,
            "first_column": _column(node),
            "last_column": _end_column(node),
        }
        if protection_reason is not None:
            record["protection_reason"] = protection_reason
        result.append(record)
    return result


def _is_region_node(node: Any) -> bool:
    return any(
        part in _class_name(node) for part in ("DeclarativePart", "PublicPart", "PrivatePart")
    )


def _declaration_owner(node: Any) -> Any | None:
    current = node
    while current is not None:
        class_name = _class_name(current)
        if any(
            part in class_name
            for part in (
                "BasicDecl",
                "SubpDecl",
                "TypeDecl",
                "ObjectDecl",
                "PackageDecl",
                "ExprFunction",
            )
        ):
            return current
        current = getattr(current, "parent", None)
    return None


def _regions(nodes: Sequence[_Node]) -> list[dict[str, object]]:
    result: list[dict[str, object]] = []
    for item in nodes:
        region = item.value
        if not _is_region_node(region):
            continue
        owners: dict[str, Any] = {}
        for candidate in nodes:
            if candidate.file != item.file:
                continue
            owner = _declaration_owner(candidate.value)
            if owner is None or _nearest(owner, _is_region_node) is not region:
                continue
            name = _qualified_name(owner)
            owners.setdefault(name, owner)
        declarations = tuple(
            name
            for name, _owner in sorted(
                owners.items(), key=lambda value: (_line(value[1], "start"), _column(value[1]))
            )
        )
        if not declarations:
            continue
        owner_names = {id(owner): name for name, owner in owners.items()}
        dependencies: set[tuple[str, str]] = set()
        for candidate in nodes:
            if candidate.file != item.file:
                continue
            owner = _declaration_owner(candidate.value)
            declaration = owner_names.get(id(owner)) if owner is not None else None
            if declaration is None:
                continue
            referenced = _referenced_decl(candidate.value)
            referenced_owner = _declaration_owner(referenced) if referenced is not None else None
            depends_on = (
                owner_names.get(id(referenced_owner)) if referenced_owner is not None else None
            )
            if depends_on is not None and depends_on != declaration:
                dependencies.add((declaration, depends_on))
        result.append(
            {
                "region_id": f"{item.file}:{_line(region, 'start')}:{_line(region, 'end')}",
                "span": _span(item.file, region),
                "declarations": list(declarations),
                "dependencies": [
                    {"declaration": declaration, "depends_on": depends_on}
                    for declaration, depends_on in sorted(dependencies)
                ],
                "fixed_positions": [],
                "declaration_spans": {
                    name: _span(item.file, owners[name]) for name in declarations
                },
            }
        )
    return result


def process(
    mode: str,
    files: Sequence[str],
    *,
    include_frame_conditions: bool = False,
) -> dict[str, object]:
    """Parse files and return one schema-valid helper response."""

    lal, nodes, units, errors = _parse(files)
    result: dict[str, object] = {
        "parser": "libadalang",
        "parser_version": str(getattr(lal, "__version__", "unknown")),
        "mode": mode,
        "files": sorted(files),
        "errors": errors,
    }
    if errors:
        result[
            {
                "elements": "elements",
                "units": "units",
                "callgraph": "nodes",
                "tokens": "tokens",
                "constructs": "constructs",
                "bindings": "bindings",
                "regions": "regions",
            }[mode]
        ] = []
        if mode == "callgraph":
            result.update(edges=[], packages=[])
        return result
    if mode == "elements":
        elements = _elements(nodes, units, include_frame_conditions)
        incomplete = [
            element
            for element in elements
            if element["kind"] in {"spec_function", "predicate", "type_invariant", "contract"}
            and not element["tokens"]
        ]
        for element in incomplete:
            span = element["span"]
            errors.append(
                {
                    "kind": "incomplete_semantics",
                    "file": str(span["file"]) if isinstance(span, dict) else files[0],
                    "element": str(element["qualified_name"]),
                    "message": "complete defining or contract expression is unavailable",
                }
            )
        result["elements"] = [] if incomplete else elements
    elif mode == "units":
        result["units"] = _units(nodes, units)
    elif mode == "callgraph":
        graph_nodes, edges, packages = _callgraph(nodes)
        result.update(nodes=graph_nodes, edges=edges, packages=packages)
    elif mode == "tokens":
        result["tokens"] = _token_records(nodes, units)
    elif mode == "constructs":
        result["constructs"] = _constructs(nodes)
    elif mode == "bindings":
        result["bindings"] = _bindings(nodes)
    elif mode == "regions":
        result["regions"] = _regions(nodes)
    else:  # pragma: no cover - argparse and bridge constrain this
        raise ValueError(f"unknown mode {mode}")
    return result


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", required=True, choices=_MODES)
    parser.add_argument("--include-frame-conditions", action="store_true")
    parser.add_argument("files", nargs="+")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    arguments = _parser().parse_args(argv)
    try:
        output = process(
            arguments.mode,
            arguments.files,
            include_frame_conditions=arguments.include_frame_conditions,
        )
    except Exception as error:
        output = {
            "parser": "libadalang",
            "parser_version": "unavailable",
            "mode": arguments.mode,
            "files": sorted(arguments.files),
            "errors": [
                {
                    "kind": "parse_error",
                    "file": arguments.files[0],
                    "message": str(error),
                }
            ],
        }
        key = {"callgraph": "nodes"}.get(arguments.mode, arguments.mode)
        output[key] = []
        if arguments.mode == "callgraph":
            output.update(edges=[], packages=[])
    json.dump(output, sys.stdout, sort_keys=True, separators=(",", ":"))
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI entry point
    raise SystemExit(main())
