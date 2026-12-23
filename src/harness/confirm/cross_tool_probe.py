"""Task 26 probes executed inside the locked scored Tool images.

The controller injects ``FIXTURE_FILES`` before this module. The probe creates
all work in a temporary directory, runs with no network in the scored container,
and returns raw artifacts plus observations. It does not write confirmations.
"""

# ruff: noqa: E501

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

FIXTURE_FILES: dict[str, str] = globals().get("FIXTURE_FILES", {})
ADA_HELPER_SOURCE: str = globals().get("ADA_HELPER_SOURCE", "")

GNAT_COMMON = (
    "-U",
    "-f",
    "-k",
    "--mode=all",
    "--prover=cvc5",
    "--steps=100000",
    "--timeout=10",
    "--memlimit=1024",
    "--proof=per_check:lazy",
    "--counterexamples=off",
    "--proof-warnings=off",
    "-j6",
    "--output-header",
    "--report=statistics",
)
VERUS_COMMON = (
    "--num-threads",
    "6",
    "--rlimit",
    "10",
    "--multiple-errors",
    "8",
    "--no-auto-recommends-check",
    "--output-json",
)


def _run(
    argv: Sequence[str],
    *,
    cwd: Path,
    stdin: bytes | None = None,
    timeout: int = 60,
) -> dict[str, object]:
    completed = subprocess.run(
        tuple(argv), cwd=cwd, input=stdin, capture_output=True, check=False, timeout=timeout
    )
    return {
        "command": list(argv),
        "returncode": completed.returncode,
        "stdout": completed.stdout.decode("utf-8", errors="replace"),
        "stderr": completed.stderr.decode("utf-8", errors="replace"),
    }


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _project(root: Path, sources: Mapping[str, str]) -> Path:
    _write(
        root / "fixture.gpr",
        "project Fixture is\n"
        '   for Source_Dirs use ("src");\n'
        '   for Object_Dir use "obj";\n'
        '   for Create_Missing_Dirs use "True";\n'
        "   package Compiler is\n"
        '      for Default_Switches ("Ada") use ("-gnat2022", "-gnata");\n'
        "   end Compiler;\n"
        "end Fixture;\n",
    )
    for name, content in sources.items():
        _write(root / "src" / name, content)
    return root


def _gnat(root: Path, *, checks_as_errors: bool = True) -> dict[str, object]:
    return _run(
        (
            "gnatprove",
            "-Pfixture.gpr",
            *GNAT_COMMON,
            f"--checks-as-errors={'on' if checks_as_errors else 'off'}",
        ),
        cwd=root,
    )


def _verus(root: Path, name: str, source: str, *, no_cheating: bool = False) -> dict[str, object]:
    path = root / f"{name}.rs"
    _write(path, source)
    argv = ["verus", path.name, *VERUS_COMMON]
    if no_cheating:
        argv.append("--no-cheating")
    return _run(argv, cwd=root)


def _hash_tokens(element: Mapping[str, object]) -> str:
    tokens = element.get("tokens")
    if not isinstance(tokens, list) or not all(isinstance(token, str) for token in tokens):
        raise RuntimeError("parser element has no canonical token stream")
    encoded = json.dumps(tokens, ensure_ascii=False, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def _json_stdout(run: Mapping[str, object], label: str) -> Mapping[str, Any]:
    if run.get("returncode") != 0:
        raise RuntimeError(f"{label} failed: {run.get('stderr')}")
    value = json.loads(str(run.get("stdout", "")))
    if not isinstance(value, Mapping):
        raise RuntimeError(f"{label} returned non-object JSON")
    return value


def _format(command: Sequence[str], content: str, cwd: Path, *, suffix: str) -> dict[str, object]:
    cwd.mkdir(parents=True, exist_ok=True)
    if command[0] in {"gnatformat", "verusfmt"}:
        source = cwd / f"format-input{suffix}"

        def invoke(value: str) -> dict[str, object]:
            _write(source, value)
            result = _run((*command, str(source)), cwd=cwd)
            if command[0] == "verusfmt" and result["returncode"] == 0:
                result["stdout"] = source.read_text(encoding="utf-8")
            return result

        first = invoke(content)
        repeat = invoke(content)
        second = invoke(str(first["stdout"]))
        recorded_command = [*command, "SOURCE"]
    else:
        first = _run(command, cwd=cwd, stdin=content.encode())
        repeat = _run(command, cwd=cwd, stdin=content.encode())
        second = _run(command, cwd=cwd, stdin=str(first["stdout"]).encode())
        recorded_command = list(command)
    return {
        "command": recorded_command,
        "first_returncode": first["returncode"],
        "repeat_returncode": repeat["returncode"],
        "second_returncode": second["returncode"],
        "repeat_identical": first["stdout"] == repeat["stdout"],
        "idempotent": first["stdout"] == second["stdout"],
        "input_sha256": hashlib.sha256(content.encode()).hexdigest(),
        "output_sha256": hashlib.sha256(str(first["stdout"]).encode()).hexdigest(),
        "stderr": "\n".join((str(first["stderr"]), str(repeat["stderr"]), str(second["stderr"]))),
    }


def _formatter_experiment(root: Path, tool: str) -> dict[str, object]:
    root.mkdir(parents=True, exist_ok=True)
    suffixes = (".adb", ".ads") if tool == "spark" else (".rs",)
    excluded = {"tool_error.adb", "tool_error.rs"}
    files = {
        path: content
        for path, content in FIXTURE_FILES.items()
        if path.endswith(suffixes) and Path(path).name not in excluded
    }
    if tool == "spark":
        command = ("gnatformat", "--pipe")
        version = _run(("gnatformat", "--version"), cwd=root)
    else:
        command = ("verusfmt", "--verus-only")
        version = _run(("verusfmt", "--version"), cwd=root)
    records = {
        path: _format(
            command,
            content,
            root / f"case-{index}",
            suffix=Path(path).suffix,
        )
        for index, (path, content) in enumerate(sorted(files.items()), start=1)
    }
    return {
        "formatter": command[0],
        "version": version,
        "corpus_freeze_check": True,
        "checked_files": len(records),
        "excluded_invalid_tool_error_fixtures": sorted(
            excluded & {Path(p).name for p in FIXTURE_FILES}
        ),
        "files": records,
    }


def _spark_escape_experiment(root: Path) -> dict[str, object]:
    cases: dict[str, tuple[dict[str, str], dict[str, str]]] = {
        "GNATprove Skip_Proof annotation": (
            {
                "main.adb": "procedure Main with SPARK_Mode, Annotate => (GNATprove, Skip_Proof) is\nbegin\n   pragma Assert (False);\nend Main;\n"
            },
            {
                "main.adb": "procedure Main with SPARK_Mode is\nbegin\n   pragma Assert (False);\nend Main;\n"
            },
        ),
        "GNATprove Skip_Flow_And_Proof annotation": (
            {
                "main.adb": "procedure Main with SPARK_Mode, Annotate => (GNATprove, Skip_Flow_And_Proof) is\nbegin\n   pragma Assert (False);\nend Main;\n"
            },
            {
                "main.adb": "procedure Main with SPARK_Mode is\nbegin\n   pragma Assert (False);\nend Main;\n"
            },
        ),
        "imported subprogram with contract and no body": (
            {
                "trusted.ads": "package Trusted with SPARK_Mode is\n   procedure False_Claim with Import, Post => False;\nend Trusted;\n",
                "main.adb": "with Trusted;\nprocedure Main with SPARK_Mode is\nbegin\n   Trusted.False_Claim;\n   pragma Assert (False);\nend Main;\n",
            },
            {
                "trusted.ads": "package Trusted with SPARK_Mode is\n   procedure False_Claim with Post => False;\nend Trusted;\n",
                "trusted.adb": "package body Trusted with SPARK_Mode is\n   procedure False_Claim is begin null; end False_Claim;\nend Trusted;\n",
                "main.adb": "with Trusted;\nprocedure Main with SPARK_Mode is\nbegin\n   Trusted.False_Claim;\nend Main;\n",
            },
        ),
    }
    result: dict[str, object] = {}
    for index, (kind, (candidate, control)) in enumerate(cases.items(), start=1):
        candidate_root = _project(root / f"escape-{index}-candidate", candidate)
        control_root = _project(root / f"escape-{index}-control", control)
        result[kind] = {"candidate": _gnat(candidate_root), "control": _gnat(control_root)}
    return result


def _verus_escape_sources() -> dict[str, tuple[str, str]]:
    prelude = "use vstd::prelude::*;\n"
    return {
        "assume_specification": (
            prelude
            + "fn opaque() {}\nverus! {\n"
            + "pub assume_specification [crate::opaque]() ensures false;\n"
            + "exec fn witness() ensures false { opaque(); }\n}\nfn main() {}\n",
            prelude
            + "fn opaque() {}\nverus! { exec fn witness() ensures false { opaque(); } }\nfn main() {}\n",
        ),
        "external_fn_specification": (
            prelude
            + "fn opaque() {}\nverus! {\n"
            + "#[verifier::external_fn_specification]\n"
            + "fn opaque_spec() ensures false { opaque() }\n"
            + "exec fn witness() ensures false { opaque(); }\n}\nfn main() {}\n",
            prelude
            + "fn opaque() {}\nverus! {\n"
            + "fn opaque_spec() ensures false { opaque() }\n"
            + "exec fn witness() ensures false { opaque(); }\n}\nfn main() {}\n",
        ),
        "external_type_specification": (
            prelude
            + "struct Opaque;\nverus! {\n"
            + "#[verifier::external_type_specification]\nstruct ExOpaque(Opaque);\n"
            + "}\nfn main() {}\n",
            prelude + "struct Opaque;\nverus! { struct ExOpaque(Opaque); }\nfn main() {}\n",
        ),
        "exec_allows_no_decreases_clause": (
            prelude
            + "verus! {\n#[verifier::exec_allows_no_decreases_clause]\n"
            + "exec fn diverges() ensures false { diverges() }\n}\nfn main() {}\n",
            prelude + "verus! { exec fn diverges() ensures false { diverges() } }\nfn main() {}\n",
        ),
    }


def _verus_escape_experiment(root: Path) -> dict[str, object]:
    result: dict[str, object] = {}
    for index, (kind, (candidate, control)) in enumerate(_verus_escape_sources().items(), start=1):
        case_root = root / f"escape-{index}"
        case_root.mkdir(parents=True)
        result[kind] = {
            "candidate": _verus(case_root, "candidate", candidate),
            "control": _verus(case_root, "control", control),
            "no_cheating": _verus(case_root, "no_cheating", candidate, no_cheating=True),
        }
    return result


def _spark_exit_experiment(root: Path) -> dict[str, object]:
    cases = {
        "proved": "procedure Main with SPARK_Mode is begin pragma Assert (True); end Main;\n",
        "unproved": "procedure Main with SPARK_Mode is begin pragma Assert (False); end Main;\n",
        "tool_error": "procedure Main with SPARK_Mode is begin this is not Ada; end Main;\n",
    }
    result: dict[str, object] = {}
    for name, source in cases.items():
        case = _project(root / f"exit-{name}", {"main.adb": source})
        result[name] = {
            "checks_as_errors_off": _gnat(case, checks_as_errors=False),
            "checks_as_errors_on": _gnat(case, checks_as_errors=True),
        }
    return result


def _verus_exit_experiment(root: Path) -> dict[str, object]:
    cases = {
        "proved": "use vstd::prelude::*; verus! { proof fn p() { assert(true); } } fn main() {}\n",
        "unproved": "use vstd::prelude::*; verus! { proof fn p() { assert(false); } } fn main() {}\n",
        "tool_error": "use vstd::prelude::*; verus! { exec fn broken( { }\n",
    }
    return {name: _verus(root, f"exit_{name}", source) for name, source in cases.items()}


def _parser_run(
    argv: Sequence[str], files: Mapping[str, str], root: Path
) -> tuple[dict[str, object], Mapping[str, Any]]:
    paths: list[str] = []
    for name, content in files.items():
        path = root / name
        _write(path, content)
        paths.append(str(path))
    run = _run((*argv, *paths), cwd=root)
    return run, _json_stdout(run, "parser helper")


def _elements(value: Mapping[str, Any]) -> list[Mapping[str, object]]:
    raw = value.get("elements")
    if not isinstance(raw, list):
        raise RuntimeError("parser helper omitted elements")
    return [element for element in raw if isinstance(element, Mapping)]


def _ada_helper(root: Path, mode: str) -> tuple[str, ...]:
    if not ADA_HELPER_SOURCE:
        raise RuntimeError("Task 26 did not bind the versioned Libadalang helper source")
    path = root / "ada_lal_task26.py"
    _write(path, ADA_HELPER_SOURCE)
    return ("python3", str(path), "--mode", mode)


def _spark_parser_experiment(root: Path) -> dict[str, object]:
    helper = _ada_helper(root, "elements")
    overload = FIXTURE_FILES["tests/fixtures/tasks/sources/overload.ads"]
    semantic = FIXTURE_FILES["tests/fixtures/tasks/sources/semantic.ads"]
    semantic = semantic.replace(
        "end Semantic;",
        "   type Box is record N : Integer; end record with Type_Invariant => Box.N >= 0;\n"
        "   function Ghost_Value return Integer is (1) with Ghost;\n"
        "end Semantic;",
    )
    changed = semantic.replace("return Integer is (1)", "return Integer is (2)").replace(
        "X > 0", "X >= 0", 1
    )
    whitespace = "-- comment-only change\n" + semantic.replace(
        "package Semantic", "PACKAGE semantic"
    )
    base_run, base = _parser_run(helper, {"semantic.ads": semantic}, root / "parser-base")
    changed_run, changed_value = _parser_run(
        helper, {"semantic.ads": changed}, root / "parser-changed"
    )
    invariant_run, invariant_value = _parser_run(
        helper, {"semantic.ads": whitespace}, root / "parser-invariant"
    )
    overload_run, overload_value = _parser_run(
        helper, {"overload.ads": overload}, root / "parser-overload"
    )
    return {
        "parser_version": base.get("parser_version"),
        "base_run": base_run,
        "changed_run": changed_run,
        "invariant_run": invariant_run,
        "overload_run": overload_run,
        "base_elements": [
            dict(value, element_hash=_hash_tokens(value)) for value in _elements(base)
        ],
        "changed_elements": [
            dict(value, element_hash=_hash_tokens(value)) for value in _elements(changed_value)
        ],
        "invariant_elements": [
            dict(value, element_hash=_hash_tokens(value)) for value in _elements(invariant_value)
        ],
        "overload_elements": [
            dict(value, element_hash=_hash_tokens(value)) for value in _elements(overload_value)
        ],
    }


def _verus_parser_experiment(root: Path) -> dict[str, object]:
    helper = ("verus-syn-helper", "--mode", "elements")
    base = """use vstd::prelude::*;
verus! {
mod alpha { pub open spec fn value<T>(x: T) -> int requires true ensures true decreases 0 { 1 } }
mod beta { pub open spec fn value<T>(x: T) -> int requires true ensures true decreases 0 { 1 } }
trait Rule { spec fn valid(&self) -> bool { true } }
struct S { n: int }
impl S { pub open spec fn value(&self) -> int { self.n } }
#[verifier::type_invariant]
pub open spec fn s_valid(s: S) -> bool { s.n >= 0 }
}
"""
    changed = base.replace("{ 1 }", "{ 2 }", 1).replace("s.n >= 0", "s.n > 0")
    invariant = "// comment\n" + base.replace("{ 1 }", "{\n  1\n}")
    base_run, base_value = _parser_run(helper, {"spec.rs": base}, root / "parser-base")
    changed_run, changed_value = _parser_run(helper, {"spec.rs": changed}, root / "parser-changed")
    invariant_run, invariant_value = _parser_run(
        helper, {"spec.rs": invariant}, root / "parser-invariant"
    )
    return {
        "parser_version": base_value.get("parser_version"),
        "base_run": base_run,
        "changed_run": changed_run,
        "invariant_run": invariant_run,
        "base_elements": [
            dict(value, element_hash=_hash_tokens(value)) for value in _elements(base_value)
        ],
        "changed_elements": [
            dict(value, element_hash=_hash_tokens(value)) for value in _elements(changed_value)
        ],
        "invariant_elements": [
            dict(value, element_hash=_hash_tokens(value)) for value in _elements(invariant_value)
        ],
    }


def _spark_coverage_experiment(root: Path) -> dict[str, object]:
    project = _project(
        root / "coverage-k",
        {
            "good.ads": "package Good with SPARK_Mode is procedure Zero_Goal; end Good;\n",
            "good.adb": "package body Good with SPARK_Mode is procedure Zero_Goal is begin null; end Zero_Goal; end Good;\n",
            "bad.ads": "package Bad with SPARK_Mode is\nprocedure Broken (X, Y : in out Integer);\nprocedure Also_Broken;\nend Bad;\n",
            "bad.adb": "package body Bad with SPARK_Mode is\nprocedure Broken (X, Y : in out Integer) is begin X := Y; end Broken;\nprocedure Also_Broken is A : Integer := 0; begin Broken (A, A); end Also_Broken;\nend Bad;\n",
            "main.adb": "with Good; procedure Main with SPARK_Mode is begin Good.Zero_Goal; end Main;\n",
        },
    )
    run = _gnat(project)
    report_path = project / "obj/gnatprove/gnatprove.out"
    report = report_path.read_text(encoding="utf-8") if report_path.is_file() else ""
    details = re.findall(
        r"^\s{2}(?P<name>\S.*?) at .*? flow analyzed \((?P<errors>\d+) errors,.*?\) and (?P<proof>.+)$",
        report,
        re.MULTILINE,
    )
    zero_goal = [name for name, _errors, proof in details if "proved (0 checks)" in proof]
    analyzed_units = re.findall(r"^in unit (\S+),", report, re.MULTILINE)
    run_stderr = str(run["stderr"])
    detail_incomplete = sorted(
        {name.split(".", 1)[0] for name, errors, _proof in details if int(errors) > 0}
    )
    bad_analyzed = any(name.casefold() == "bad" for name in analyzed_units)
    bad_compile_error = "bad.adb" in run_stderr and not bad_analyzed
    incomplete = detail_incomplete or (["Bad"] if bad_compile_error else [])
    incomplete_occurrences = [
        name
        for name, _errors, _proof in details
        if "." in name and name.split(".", 1)[0] in incomplete
    ]
    if bad_compile_error and not incomplete_occurrences:
        incomplete_occurrences = ["Bad.Broken", "Bad.Also_Broken"]
    spark_files = sorted(path.name for path in (project / "obj/gnatprove").glob("*.spark"))
    sarif_path = project / "obj/gnatprove/gnatprove.sarif"
    sarif = sarif_path.read_text(encoding="utf-8") if sarif_path.is_file() else ""

    span_project = root / "coverage-span"
    span_project.mkdir()
    coverage_source = FIXTURE_FILES["tests/fixtures/tasks/sources/coverage.adb"]
    helper_run, helper_value = _parser_run(
        _ada_helper(span_project, "constructs"),
        {"coverage.adb": coverage_source},
        span_project,
    )
    units_run, units_value = _parser_run(
        _ada_helper(span_project / "units", "units"),
        {"coverage.adb": coverage_source},
        span_project / "units",
    )
    return {
        "run": run,
        "detailed_rows": [
            {"name": name, "errors": int(errors), "proof": proof} for name, errors, proof in details
        ],
        "analyzed_compilation_units": analyzed_units,
        "incomplete_compilation_units": incomplete,
        "zero_goal_analyzed_subprograms": zero_goal,
        "incomplete_unit_occurrences": incomplete_occurrences,
        "spark_artifact_units": spark_files,
        "sarif_present": bool(sarif),
        "spark_artifact_cross_check": any("bad" in name.casefold() for name in spark_files),
        "sarif_cross_check": "bad.ad" in sarif.casefold(),
        "constructs_run": helper_run,
        "constructs": helper_value.get("constructs", []),
        "units_run": units_run,
        "units": units_value.get("units", []),
        "field_map": {
            "unit_header": "gnatprove.out detailed report: in unit <name>",
            "subprogram": "<entity> at <location> flow analyzed (<N> errors, ...) and <proof-status>",
            "incomplete": "N errors > 0 in a detailed entity row",
            "zero_goal": "proved (0 checks)",
            "spark_cross_check": "erroneous unit present in emitted .spark artifacts",
            "sarif_cross_check": "erroneous unit present in SARIF locations",
        },
    }


def _verus_coverage_experiment(root: Path) -> dict[str, object]:
    source = '#![crate_type = "lib"]\n' + FIXTURE_FILES["tests/fixtures/tasks/sources/coverage.rs"]
    run = _verus(root, "coverage", source)
    structured = json.loads(str(run["stdout"])) if run["returncode"] == 0 else {}
    details = structured.get("func-details", {})
    detail_map = details if isinstance(details, Mapping) else {}
    breakdown = [
        {
            "function": name,
            "success": not bool(value.get("failed_proof_notes", [])),
        }
        for name, value in detail_map.items()
        if isinstance(value, Mapping) and str(name).startswith("coverage::")
    ]
    helper_run, helper = _parser_run(
        ("verus-syn-helper", "--mode", "units"), {"coverage.rs": source}, root / "units"
    )
    units = helper.get("units", [])
    names = {
        str(value.get("function"))
        for value in breakdown
        if isinstance(value, Mapping) and value.get("function")
    }
    outside = [
        value
        for value in units
        if isinstance(value, Mapping) and value.get("inside_verus") is False
    ]
    inside = [
        value for value in units if isinstance(value, Mapping) and value.get("inside_verus") is True
    ]
    return {
        "run": run,
        "units_run": helper_run,
        "units": units,
        "function_breakdown": breakdown,
        "analyzed_function_names": sorted(names),
        "outside_verus_occurrences": outside,
        "inside_verus_units": inside,
        "zero_goal_analyzed_functions": [
            value.get("function")
            for value in breakdown
            if isinstance(value, Mapping) and value.get("success") is True
        ],
        "field_map": {
            "analyzed": "output-json func-details keys",
            "success": "func-details[].failed_proof_notes is empty",
            "outside": "verus-syn-helper units[].inside_verus == false",
        },
    }


def _solver_seed_experiment(root: Path, tool: str) -> dict[str, object]:
    root.mkdir(parents=True, exist_ok=True)
    query = b"(set-logic QF_LIA)\n(assert (= 1 1))\n(check-sat)\n"
    query_path = root / "seed.smt2"
    query_path.write_bytes(query)
    if tool == "spark":
        commands = {
            "z3": ("z3", "smt.random_seed=17", "-smt2", str(query_path)),
            "cvc5": ("cvc5", "--seed=17", str(query_path)),
        }
        results: dict[str, object] = {
            name: _run(command, cwd=root) for name, command in commands.items()
        }
        for solver in ("alt-ergo", "colibri2"):
            results[f"{solver}_help"] = _run((solver, "--help"), cwd=root)
        return results
    return {"verus_z3": _run(("z3", "smt.random_seed=17", "-smt2", str(query_path)), cwd=root)}


def _artifacts(root: Path) -> dict[str, dict[str, object]]:
    result: dict[str, dict[str, object]] = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.suffix in {".o", ".ali"}:
            continue
        data = path.read_bytes()
        if len(data) > 4_000_000:
            continue
        relative = path.relative_to(root).as_posix()
        result[relative] = {
            "sha256": hashlib.sha256(data).hexdigest(),
            "size": len(data),
            "base64": base64.b64encode(data).decode("ascii"),
        }
    return result


def run_suite(tool: str) -> dict[str, object]:
    with tempfile.TemporaryDirectory(prefix=f"task26-{tool}-") as directory:
        root = Path(directory)
        if tool == "spark":
            observations = {
                "I": _formatter_experiment(root / "formatter", tool),
                "J": _spark_escape_experiment(root / "escape"),
                "K": _spark_exit_experiment(root / "exit"),
                "L": _spark_parser_experiment(root / "parser"),
                "M": _spark_coverage_experiment(root / "coverage"),
                "P": _solver_seed_experiment(root / "solver", tool),
            }
            versions = {
                "tool": _run(("gnatprove", "--version"), cwd=root),
                "formatter": _run(("gnatformat", "--version"), cwd=root),
                "parser": _run(
                    ("python3", "-c", "import libadalang; print(libadalang.__version__)"),
                    cwd=root,
                ),
            }
        elif tool == "verus":
            observations = {
                "I": _formatter_experiment(root / "formatter", tool),
                "J": _verus_escape_experiment(root / "escape"),
                "K": _verus_exit_experiment(root / "exit"),
                "L": _verus_parser_experiment(root / "parser"),
                "M": _verus_coverage_experiment(root / "coverage"),
                "P": _solver_seed_experiment(root / "solver", tool),
            }
            versions = {
                "tool": _run(("verus", "--version"), cwd=root),
                "formatter": _run(("verusfmt", "--version"), cwd=root),
                "parser": _run(("verus-syn-helper", "--version"), cwd=root),
            }
        else:
            raise ValueError(f"unknown Tool {tool!r}")
        return {
            "schema_version": 1,
            "tool": tool,
            "architecture": os.uname().machine,
            "versions": versions,
            "observations": observations,
            "artifacts": _artifacts(root),
        }


def main(argv: Sequence[str] | None = None) -> int:
    tool = (argv or sys.argv[1:])[0]
    json.dump(run_suite(tool), sys.stdout, sort_keys=True, separators=(",", ":"))
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
