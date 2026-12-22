"""Run the GNATprove confirmation fixtures inside the scored SPARK image."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path

PROJECT = """project Fixture is
   for Source_Dirs use (\"src\");
   for Object_Dir use \"obj\";
   for Create_Missing_Dirs use \"True\";
   package Compiler is
      for Default_Switches (\"Ada\") use (\"-gnat2022\", \"-gnata\");
   end Compiler;
end Fixture;
"""

SPEC = """package Probe with SPARK_Mode is
   State : Integer := 0;
   subtype Small is Integer range 0 .. 10;
   Seed : Integer := 1;
   Spec_Value : Small := Small (Seed);

   procedure Good (Value : in out Integer)
     with Global => null,
          Depends => (Value => Value),
          Pre => Value < Integer'Last,
          Post => Value = Value'Old + 1;

   procedure Bad (Value : in out Integer)
     with Global => null,
          Depends => (Value => Value),
          Post => Value = Value'Old + 2;

   procedure Touch_State (Value : Integer)
     with Global => (Output => State),
          Depends => (State => Value);
end Probe;
"""

BODY = """package body Probe with SPARK_Mode is
   Body_Value : Small := Small (Seed);

   procedure Good (Value : in out Integer) is
   begin
      Value := Value + 1;
   end Good;

   procedure Bad (Value : in out Integer) is
   begin
      Value := Value + 1;
   end Bad;

   procedure Touch_State (Value : Integer) is
   begin
      State := Value;
   end Touch_State;
begin
   Body_Value := Small (Seed);
end Probe;
"""

PROVERS = ("altergo", "colibri2", "cvc5", "z3")
COMMON = (
    "-Pfixture.gpr",
    "-U",
    "-f",
    "-k",
    "--mode=all",
    "--steps=100000",
    "--timeout=10",
    "--memlimit=1024",
    "--proof=per_check:lazy",
    "--counterexamples=off",
    "--proof-warnings=off",
    "-j6",
    "--output-header",
)
_QUERY_NAME = re.compile(
    r"^(?P<file>.+\.(?:adb|ads))_(?P<line>[0-9]+)_(?P<column>[0-9]+)_"
    r"(?P<kind>[a-z_]+?)(?P<ordinal>[0-9]*)_1$"
)


def _run(root: Path, name: str, extra: Sequence[str]) -> dict[str, object]:
    run_root = root / name
    shutil.copytree(root / "fixture", run_root)
    command = ("gnatprove", *COMMON, *extra)
    completed = subprocess.run(command, cwd=run_root, check=False, capture_output=True)
    return {
        "name": name,
        "command": list(command),
        "returncode": completed.returncode,
        "stdout": completed.stdout.decode("utf-8", errors="replace"),
        "stderr": completed.stderr.decode("utf-8", errors="replace"),
        "root": run_root,
    }


def _attempt_result(spark: Mapping[str, object], query: Path, prover: str) -> str:
    match = _QUERY_NAME.fullmatch(query.stem)
    if match is None:
        raise RuntimeError(f"saved query has an unknown name format: {query.name}")
    ordinal = int(match.group("ordinal") or "1")
    wanted_prover = {
        "altergo": "altergo",
        "colibri2": "colibri2",
        "cvc5": "cvc5",
        "z3": "z3",
    }[prover]
    proof = spark.get("proof")
    if not isinstance(proof, list):
        raise RuntimeError(".spark proof field is unavailable")
    for raw in proof:
        if not isinstance(raw, Mapping):
            continue
        rule = str(raw.get("rule", "")).casefold().removeprefix("vc_")
        if (
            str(raw.get("check_file")) != match.group("file")
            or raw.get("check_line") != int(match.group("line"))
            or raw.get("check_col") != int(match.group("column"))
            or rule != match.group("kind")
        ):
            continue
        tree = raw.get("check_tree")
        if not isinstance(tree, list) or ordinal > len(tree):
            break
        node = tree[len(tree) - ordinal]
        attempts = node.get("proof_attempts") if isinstance(node, Mapping) else None
        if not isinstance(attempts, Mapping):
            break
        for name, attempt in attempts.items():
            if str(name).casefold() != wanted_prover or not isinstance(attempt, Mapping):
                continue
            result = str(attempt.get("result", ""))
            if result.startswith("Valid"):
                return "Valid"
            if "(sat)" in result:
                return "Invalid"
            if result.startswith("Unknown"):
                return "Unknown"
            return result
    raise RuntimeError(f"no .spark proof attempt maps to {query.name}")


def _normalize_solver_result(stdout: str, stderr: str) -> str:
    combined = f"{stdout}\n{stderr}".casefold()
    if re.search(r"(^|\s)(unsat|valid)(\s|$)", combined):
        return "Valid"
    if re.search(r"(^|\s)(sat|invalid)(\s|$)", combined):
        return "Invalid"
    if "unknown" in combined or "timeout" in combined or "steps limit" in combined:
        return "Unknown"
    return "Failure"


def _replay_queries(run: Mapping[str, object], prover: str) -> list[dict[str, object]]:
    run_root = run.get("root")
    if not isinstance(run_root, Path):
        raise RuntimeError("replay run root is unavailable")
    proof_root = run_root / "obj/gnatprove"
    spark = json.loads((proof_root / "probe.spark").read_text(encoding="utf-8"))
    extension = ".psmt2" if prover in {"altergo", "colibri2"} else ".smt2"
    records: list[dict[str, object]] = []
    for query in sorted(proof_root.glob(f"*{extension}")):
        command: tuple[str, ...]
        if prover == "altergo":
            command = (
                "alt-ergo",
                "--steps-bound",
                "100000",
                "--max-split",
                "5",
                "--disable-weaks",
                str(query),
            )
        elif prover == "colibri2":
            command = ("colibri2", "--max-steps", "100000", str(query))
        elif prover == "cvc5":
            command = (
                "cvc5",
                "--rlimit=100000",
                "--prenex-quant=none",
                "--stats-internal",
                str(query),
            )
        else:
            command = (
                "z3",
                "rlimit=100000",
                "-smt2",
                "-st",
                "smt.arith.solver=6",
                str(query),
            )
        completed = subprocess.run(
            command, cwd=run_root, check=False, capture_output=True, timeout=10
        )
        stdout = completed.stdout.decode("utf-8", errors="replace")
        stderr = completed.stderr.decode("utf-8", errors="replace")
        expected = _attempt_result(spark, query, prover)
        actual = _normalize_solver_result(stdout, stderr)
        records.append(
            {
                "query": query.relative_to(run_root).as_posix(),
                "format": "polymorphic-smtlib2" if extension == ".psmt2" else "smtlib2",
                "command": [*command[:-1], "%f"],
                "returncode": completed.returncode,
                "expected": expected,
                "actual": actual,
                "matches": actual == expected,
                "stdout": stdout,
                "stderr": stderr,
            }
        )
    if not records:
        raise RuntimeError(f"GNATprove emitted no saved queries for {prover}")
    return records


def _verus_z3_configuration(source: Path, destination: Path) -> None:
    if not source.is_file():
        raise RuntimeError("GNATprove did not emit its base Why3 configuration")
    content = """
[prover]
command = "/opt/verus-z3/bin/verus-z3 -smt2 -st smt.arith.solver=6 %f"
command_steps = "/opt/verus-z3/bin/verus-z3 rlimit=%S -smt2 -st smt.arith.solver=6 %f"
driver = "z3_gnatprove"
name = "Verus_Z3"
shortcut = "verus_z3"
version = "4.16.0"
"""
    destination.write_text(content, encoding="utf-8")


def _artifacts(root: Path) -> dict[str, dict[str, object]]:
    result: dict[str, dict[str, object]] = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.name.endswith((".ali", ".o")):
            continue
        data = path.read_bytes()
        relative = path.relative_to(root).as_posix()
        result[relative] = {
            "sha256": hashlib.sha256(data).hexdigest(),
            "size": len(data),
            "base64": base64.b64encode(data).decode("ascii"),
        }
    return result


def run_suite() -> dict[str, object]:
    with tempfile.TemporaryDirectory(prefix="task24-gnatprove-") as directory:
        root = Path(directory)
        fixture = root / "fixture" / "src"
        fixture.mkdir(parents=True)
        (fixture.parent / "fixture.gpr").write_text(PROJECT, encoding="utf-8")
        (fixture / "probe.ads").write_text(SPEC, encoding="utf-8")
        (fixture / "probe.adb").write_text(BODY, encoding="utf-8")

        runs = [
            _run(
                root,
                "invocation-no-check-errors",
                ("--prover=cvc5,z3,altergo", "--checks-as-errors=off", "--report=provers"),
            ),
            _run(
                root,
                "invocation-check-errors",
                ("--prover=cvc5,z3,altergo", "--checks-as-errors=on", "--report=provers"),
            ),
            _run(
                root,
                "statistics",
                (
                    "--prover=cvc5,z3,altergo",
                    "--checks-as-errors=on",
                    "--report=statistics",
                    "--debug-save-vcs",
                    "--debug",
                ),
            ),
        ]
        statistics_root = runs[-1]["root"]
        if not isinstance(statistics_root, Path):
            raise RuntimeError("statistics run root is unavailable")
        verus_z3_conf = root / "verus-z3.conf"
        _verus_z3_configuration(statistics_root / "obj/gnatprove/why3.conf", verus_z3_conf)
        runs.extend(
            (
                _run(
                    root,
                    "verus-z3-proved",
                    (
                        f"--why3-conf={verus_z3_conf}",
                        "--prover=verus_z3",
                        "--limit-name=Good",
                        "--checks-as-errors=on",
                        "--report=statistics",
                    ),
                ),
                _run(
                    root,
                    "verus-z3-unproved",
                    (
                        f"--why3-conf={verus_z3_conf}",
                        "--prover=verus_z3",
                        "--limit-name=Bad",
                        "--checks-as-errors=on",
                        "--report=statistics",
                    ),
                ),
            )
        )
        for index in range(5):
            runs.append(
                _run(
                    root,
                    f"parallel-{index + 1}",
                    (
                        "--prover=cvc5,z3,altergo",
                        "--checks-as-errors=on",
                        "--report=provers",
                    ),
                )
            )
        for prover in PROVERS:
            run = _run(
                root,
                f"replay-{prover}",
                (
                    f"--prover={prover}",
                    "--checks-as-errors=on",
                    "--report=statistics",
                    "--debug-save-vcs",
                    "--debug",
                ),
            )
            run["replay"] = _replay_queries(run, prover)
            runs.append(run)
        serializable = [{key: value for key, value in run.items() if key != "root"} for run in runs]
        return {
            "schema_version": 1,
            "architecture": os.uname().machine,
            "tool_versions": {
                "gnatprove": subprocess.check_output(("gnatprove", "--version"), text=True),
                "gcc": subprocess.check_output(("gcc", "--version"), text=True).splitlines()[0],
                "gprbuild": subprocess.check_output(
                    ("gprbuild", "--version"), text=True
                ).splitlines()[0],
                "gnatformat": subprocess.check_output(("gnatformat", "--version"), text=True),
                "colibri": subprocess.check_output(("colibri2", "--version"), text=True),
                "verus_z3": subprocess.check_output(("verus-z3", "--version"), text=True),
            },
            "runs": serializable,
            "artifacts": _artifacts(root),
        }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args(argv)
    json.dump(run_suite(), fp=sys.stdout, sort_keys=True, separators=(",", ":"))
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
