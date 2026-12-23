"""Validated bridges to the in-image Libadalang and ``verus_syn`` helpers."""

from __future__ import annotations

import json
import subprocess
import tempfile
from collections.abc import Callable, Mapping, Sequence
from importlib.resources import files as resource_files
from pathlib import Path
from typing import Any, cast

from jsonschema import Draft202012Validator

from harness.parsers.protocols import (
    ParseError,
    ParserBinding,
    ParserConstruct,
    ParserRegion,
    ParserUnit,
)
from harness.spec.elements import SourceSpan, SpecElement

HelperExec = Callable[[str, Sequence[str], Mapping[str, bytes]], bytes]


def local_helper_exec(image: str, argv: Sequence[str], files: Mapping[str, bytes]) -> bytes:
    """Run a helper locally with source files materialized in a temporary directory.

    ``image`` is deliberately ignored. Production injects the Podman executor;
    this implementation exists for native-runtime tests and developer checks.
    """

    del image
    with tempfile.TemporaryDirectory(prefix="harness-parser-") as directory:
        root = Path(directory)
        for name, content in files.items():
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        completed = subprocess.run(
            list(argv),
            cwd=root,
            check=False,
            capture_output=True,
        )
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(detail or f"parser helper exited with status {completed.returncode}")
    return completed.stdout


def podman_helper_exec(image: str, argv: Sequence[str], files: Mapping[str, bytes]) -> bytes:
    """Run a parser helper only inside a digest-pinned, networkless Linux image."""
    with tempfile.TemporaryDirectory(prefix="harness-parser-") as directory:
        root = Path(directory)
        for name, content in files.items():
            relative = Path(name)
            if relative.is_absolute() or ".." in relative.parts:
                raise ValueError(f"unsafe parser source path {name!r}")
            target = root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        completed = subprocess.run(
            [
                "podman",
                "run",
                "--rm",
                "--network=none",
                "--workdir",
                "/work",
                "--mount",
                f"type=bind,src={root},dst=/work,ro=true",
                image,
                *argv,
            ],
            check=False,
            capture_output=True,
        )
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(detail or f"parser helper exited with status {completed.returncode}")
    return completed.stdout


def _schema() -> Mapping[str, Any]:
    resource = resource_files("harness.schemas").joinpath("helper_output.schema.json")
    return cast(Mapping[str, Any], json.loads(resource.read_text(encoding="utf-8")))


_VALIDATOR = Draft202012Validator(_schema())


def _span(raw: Mapping[str, object]) -> SourceSpan:
    return SourceSpan(
        str(raw["file"]),
        cast(int, raw["first_line"]),
        cast(int, raw["last_line"]),
    )


class _Bridge:
    tool: str

    def __init__(
        self,
        image: str,
        exec_fn: HelperExec,
        command: Sequence[str],
    ) -> None:
        if not image:
            raise ValueError("parser helper image must be non-empty")
        if not command:
            raise ValueError("parser helper command must be non-empty")
        self.image = image
        self.exec_fn = exec_fn
        self.command = tuple(command)

    def _check_tool(self, tool: str) -> None:
        if tool.casefold() != self.tool:
            raise ValueError(f"{type(self).__name__} supports only {self.tool}, not {tool}")

    def _run(
        self,
        mode: str,
        source_files: Mapping[str, bytes],
        *,
        include_frame_conditions: bool = False,
    ) -> Mapping[str, Any]:
        paths = tuple(sorted(source_files))
        argv = [*self.command, "--mode", mode]
        if include_frame_conditions:
            argv.append("--include-frame-conditions")
        argv.extend(paths)
        try:
            output = self.exec_fn(self.image, argv, source_files)
        except ParseError:
            raise
        except Exception as error:
            file = paths[0] if paths else "<input>"
            raise ParseError(file, str(error)) from error
        try:
            raw = json.loads(output)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            file = paths[0] if paths else "<input>"
            raise ParseError(file, f"parser returned invalid JSON: {error}") from error
        errors = sorted(
            _VALIDATOR.iter_errors(raw), key=lambda error: tuple(str(p) for p in error.path)
        )
        if errors:
            path = ".".join(str(part) for part in errors[0].absolute_path) or "<root>"
            file = paths[0] if paths else "<input>"
            raise ParseError(file, f"invalid helper output at {path}: {errors[0].message}")
        result = cast(Mapping[str, Any], raw)
        reported_errors = cast(Sequence[Mapping[str, object]], result["errors"])
        if reported_errors:
            first = reported_errors[0]
            element = first.get("element")
            raise ParseError(
                str(first["file"]),
                str(first["message"]),
                str(element) if element is not None else None,
            )
        if result["mode"] != mode:
            file = paths[0] if paths else "<input>"
            raise ParseError(file, f"helper returned mode {result['mode']!r}, expected {mode!r}")
        return result

    def extract(
        self,
        tool: str,
        source_files: Mapping[str, bytes],
        *,
        include_frame_conditions: bool,
    ) -> Sequence[SpecElement]:
        self._check_tool(tool)
        raw = self._run(
            "elements",
            source_files,
            include_frame_conditions=include_frame_conditions,
        )
        result: list[SpecElement] = []
        for value in cast(Sequence[Mapping[str, object]], raw["elements"]):
            result.append(
                SpecElement(
                    str(value["qualified_name"]),
                    str(value["kind"]),
                    tuple(str(token) for token in cast(Sequence[object], value["tokens"])),
                    _span(cast(Mapping[str, object], value["span"])),
                )
            )
        return tuple(result)

    def units(self, tool: str, source_files: Mapping[str, bytes]) -> Sequence[ParserUnit]:
        self._check_tool(tool)
        raw = self._run("units", source_files)
        return tuple(
            ParserUnit(
                str(value["qualified_name"]),
                str(value["kind"]),
                _span(cast(Mapping[str, object], value["span"])),
                str(value["compilation_unit"]),
                cast(bool | None, value["inside_verus"]),
            )
            for value in cast(Sequence[Mapping[str, object]], raw["units"])
        )

    def call_graph(
        self, tool: str, source_files: Mapping[str, bytes]
    ) -> Mapping[str, Sequence[str]]:
        self._check_tool(tool)
        raw = self._run("callgraph", source_files)
        graph: dict[str, list[str]] = {
            str(node): [] for node in cast(Sequence[object], raw["nodes"])
        }
        for edge in cast(Sequence[Mapping[str, object]], raw["edges"]):
            caller = str(edge["caller"])
            callee = str(edge["callee"])
            graph.setdefault(caller, []).append(callee)
            graph.setdefault(callee, [])
        return {node: tuple(sorted(set(targets))) for node, targets in sorted(graph.items())}

    def package_elaboration(
        self, tool: str, source_files: Mapping[str, bytes]
    ) -> Sequence[Mapping[str, object]]:
        """Return helper package metadata used to add implicit elaboration nodes."""

        self._check_tool(tool)
        raw = self._run("callgraph", source_files)
        return tuple(cast(Sequence[Mapping[str, object]], raw["packages"]))

    def tokens(self, tool: str, file: str, content: bytes) -> Sequence[str]:
        self._check_tool(tool)
        raw = self._run("tokens", {file: content})
        return tuple(
            str(token["text"])
            for token in cast(Sequence[Mapping[str, object]], raw["tokens"])
            if token["file"] == file
        )

    def spans(
        self, tool: str, source_files: Mapping[str, bytes]
    ) -> Mapping[str, Sequence[ParserConstruct]]:
        self._check_tool(tool)
        raw = self._run("constructs", source_files)
        result: dict[str, list[ParserConstruct]] = {path: [] for path in source_files}
        for value in cast(Sequence[Mapping[str, object]], raw["constructs"]):
            span = _span(cast(Mapping[str, object], value["span"]))
            result.setdefault(span.file, []).append(
                ParserConstruct(
                    str(value["kind"]),
                    span,
                    str(value["enclosing_unit"]),
                    tuple(str(item) for item in cast(Sequence[object], value["markers"])),
                )
            )
        return {path: tuple(values) for path, values in sorted(result.items())}

    def bindings(self, tool: str, source_files: Mapping[str, bytes]) -> Sequence[ParserBinding]:
        self._check_tool(tool)
        raw = self._run("bindings", source_files)
        return tuple(
            ParserBinding(
                str(value["binding_id"]),
                str(value["name"]),
                str(value["role"]),
                _span(cast(Mapping[str, object], value["span"])),
                str(value["qualified_name"]),
                cast(int | None, value.get("first_column")),
                cast(int | None, value.get("last_column")),
                cast(str | None, value.get("protection_reason")),
            )
            for value in cast(Sequence[Mapping[str, object]], raw["bindings"])
        )

    def resolve(self, tool: str, source_files: Mapping[str, bytes], name: str) -> str:
        matches = {
            binding.qualified_name
            for binding in self.bindings(tool, source_files)
            if binding.name == name
        }
        if len(matches) != 1:
            file = sorted(source_files)[0] if source_files else "<input>"
            detail = "not found" if not matches else "ambiguous"
            raise ParseError(file, f"name {name!r} is {detail}")
        return next(iter(matches))

    def regions(self, tool: str, source_files: Mapping[str, bytes]) -> Sequence[ParserRegion]:
        self._check_tool(tool)
        raw = self._run("regions", source_files)
        return tuple(
            ParserRegion(
                str(value["region_id"]),
                _span(cast(Mapping[str, object], value["span"])),
                tuple(str(item) for item in cast(Sequence[object], value["declarations"])),
                tuple(
                    (str(edge["declaration"]), str(edge["depends_on"]))
                    for edge in cast(Sequence[Mapping[str, object]], value["dependencies"])
                ),
                tuple(str(item) for item in cast(Sequence[object], value["fixed_positions"])),
                {
                    str(name): _span(span)
                    for name, span in cast(
                        Mapping[str, Mapping[str, object]],
                        value.get("declaration_spans", {}),
                    ).items()
                },
            )
            for value in cast(Sequence[Mapping[str, object]], raw["regions"])
        )


class LalBridge(_Bridge):
    """Bridge to the standalone Libadalang helper in the SPARK image."""

    tool = "spark"

    def __init__(
        self,
        image: str,
        exec_fn: HelperExec,
        command: Sequence[str] = (
            "python3",
            "/opt/harness/src/harness/parsers/ada_lal.py",
        ),
    ) -> None:
        super().__init__(image, exec_fn, command)


class VerusSynBridge(_Bridge):
    """Bridge to the ``verus-syn-helper`` binary in the Verus image."""

    tool = "verus"

    def __init__(
        self,
        image: str,
        exec_fn: HelperExec,
        command: Sequence[str] = ("verus-syn-helper",),
    ) -> None:
        super().__init__(image, exec_fn, command)
