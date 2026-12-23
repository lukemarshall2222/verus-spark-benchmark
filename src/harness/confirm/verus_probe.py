"""Run Task 25 Verus confirmation fixtures inside the scored Verus image."""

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
import time
from collections.abc import Mapping, Sequence
from pathlib import Path

from harness.smtlib import split_incremental_script

FIXTURE = Path("/opt/harness/fixtures/verus_confirmation.rs")
ENTRY_POINTS = (
    "verus_confirmation::entry_increment",
    "verus_confirmation::entry_uses_helper",
)
RLIMIT = 10
RLIMIT_PER_SECOND_Z3 = 3_000_000
SEED = 7
MULTIPLE_ERRORS = 8


def _as_int(value: object, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise RuntimeError(f"{field} is not an integer")
    return value


def _cpu_fixture(functions: int = 240) -> str:
    proofs = "\n".join(
        f"pub proof fn load_{index:03}(x: int) ensures x + {index} == {index} + x {{}}"
        for index in range(functions)
    )
    return f"use vstd::prelude::*;\nverus! {{\n{proofs}\n}}\nfn main() {{}}\n"


def _children(pid: int) -> tuple[int, ...]:
    path = Path(f"/proc/{pid}/task/{pid}/children")
    try:
        return tuple(int(value) for value in path.read_text(encoding="ascii").split())
    except (FileNotFoundError, PermissionError, ValueError):
        return ()


def _process_sample(pid: int) -> dict[str, object] | None:
    try:
        stat_text = Path(f"/proc/{pid}/stat").read_text(encoding="ascii")
        fields = stat_text[stat_text.rfind(")") + 2 :].split()
        executable = os.readlink(f"/proc/{pid}/exe")
        return {
            "pid": pid,
            "executable": executable,
            "user_ticks": int(fields[11]),
            "system_ticks": int(fields[12]),
        }
    except (FileNotFoundError, PermissionError, OSError, ValueError, IndexError):
        return None


def _run(
    root: Path,
    name: str,
    source: Path,
    *,
    threads: int,
    logging: bool = False,
    solver_version_change: bool = False,
    measure_z3: bool = False,
) -> dict[str, object]:
    run_root = root / name
    run_root.mkdir()
    copied_source = run_root / source.name
    shutil.copy2(source, copied_source)
    command = [
        "verus",
        copied_source.name,
        "--num-threads",
        str(threads),
        "--rlimit",
        str(RLIMIT),
        "--multiple-errors",
        str(MULTIPLE_ERRORS),
        "--no-auto-recommends-check",
        "--time",
        "--output-json",
        "--smt-option",
        f"smt.random_seed={SEED}",
    ]
    if logging:
        command.extend(
            (
                "--log",
                "smt",
                "--log",
                "smt-transcript",
                "--log-dir",
                "verus-logs",
            )
        )
    if solver_version_change:
        command.extend(("-V", "no-solver-version-check"))
    environment = None
    accounting_path = run_root / "z3-accounting.jsonl"
    if measure_z3:
        wrapper = run_root / "z3-wrapper.py"
        wrapper.write_text(
            "#!/usr/bin/python3\n"
            "import json, os, sys\n"
            "pid = os.fork()\n"
            "if pid == 0:\n"
            "    os.execv('/opt/verus/z3', ['z3', *sys.argv[1:]])\n"
            "waited, status, usage = os.wait4(pid, 0)\n"
            "record = {'pid': waited, 'argv': sys.argv[1:], "
            "'user_us': int(usage.ru_utime * 1000000), "
            "'system_us': int(usage.ru_stime * 1000000)}\n"
            "line = (json.dumps(record, sort_keys=True, separators=(',', ':')) + '\\n').encode()\n"
            "fd = os.open(os.environ['VERUS_Z3_ACCOUNTING'], "
            "os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)\n"
            "os.write(fd, line)\n"
            "os.close(fd)\n"
            "raise SystemExit(os.waitstatus_to_exitcode(status))\n",
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
        environment = {
            **os.environ,
            "VERUS_Z3_PATH": str(wrapper),
            "VERUS_Z3_ACCOUNTING": str(accounting_path),
        }
    stdout_path = run_root / "stdout.json"
    stderr_path = run_root / "stderr.txt"
    samples: dict[int, dict[str, object]] = {}
    observed_children: set[int] = set()
    with stdout_path.open("wb") as stdout, stderr_path.open("wb") as stderr:
        started = time.monotonic_ns()
        process = subprocess.Popen(
            command, cwd=run_root, stdout=stdout, stderr=stderr, env=environment
        )
        active = {process.pid}
        while process.poll() is None:
            frontier = list(active)
            while frontier:
                parent = frontier.pop()
                for child in _children(parent):
                    if child not in active:
                        active.add(child)
                        observed_children.add(child)
                        frontier.append(child)
            for pid in active:
                sample = _process_sample(pid)
                if sample is not None:
                    previous = samples.get(pid)
                    ticks = _as_int(sample["user_ticks"], "user_ticks") + _as_int(
                        sample["system_ticks"], "system_ticks"
                    )
                    previous_ticks = (
                        _as_int(previous["user_ticks"], "user_ticks")
                        + _as_int(previous["system_ticks"], "system_ticks")
                        if previous is not None
                        else -1
                    )
                    if ticks >= previous_ticks:
                        samples[pid] = sample
            time.sleep(0.001)
        returncode = process.wait()
        wall_ms = (time.monotonic_ns() - started) // 1_000_000
    structured = json.loads(stdout_path.read_text(encoding="utf-8"))
    if not isinstance(structured, Mapping):
        raise RuntimeError(f"{name} emitted non-object JSON")
    clock_ticks = os.sysconf("SC_CLK_TCK")
    z3_samples = [
        sample for sample in samples.values() if Path(str(sample["executable"])).name == "z3"
    ]
    accounting_records: list[Mapping[str, object]] = []
    if accounting_path.is_file():
        for line in accounting_path.read_text(encoding="utf-8").splitlines():
            value = json.loads(line)
            if isinstance(value, Mapping):
                accounting_records.append(value)
    if accounting_records:
        z3_cpu_us = sum(
            _as_int(value["user_us"], "user_us")
            + _as_int(value["system_us"], "system_us")
            for value in accounting_records
        )
        z3_process_count = len(accounting_records)
        cpu_source = "os_wait4_wrapper"
    else:
        z3_cpu_us = sum(
            (
                _as_int(sample["user_ticks"], "user_ticks")
                + _as_int(sample["system_ticks"], "system_ticks")
            )
            * 1_000_000
            // clock_ticks
            for sample in z3_samples
        )
        z3_process_count = len(z3_samples)
        cpu_source = "proc_process_tree"
    times = structured.get("times-ms")
    smt = times.get("smt") if isinstance(times, Mapping) else None
    reported_smt_ms = smt.get("total") if isinstance(smt, Mapping) else None
    return {
        "name": name,
        "command": command,
        "returncode": returncode,
        "wall_ms": wall_ms,
        "structured_output": structured,
        "process_observation": {
            "clock_ticks_per_second": clock_ticks,
            "observed_descendant_pids": sorted(observed_children),
            "samples": sorted(
                samples.values(), key=lambda value: _as_int(value["pid"], "pid")
            ),
            "accounting_records": accounting_records,
            "z3_process_count": z3_process_count,
            "z3_cpu_us": z3_cpu_us,
            "z3_cpu_source": cpu_source,
            "verus_reported_smt_ms": reported_smt_ms,
            "reported_minus_os_cpu_us": (
                int(reported_smt_ms) * 1000 - z3_cpu_us
                if isinstance(reported_smt_ms, int)
                else None
            ),
        },
    }


def _transcript_results(content: bytes) -> tuple[str, ...]:
    return tuple(
        line.strip()
        for line in content.decode("utf-8", errors="strict").splitlines()
        if line.strip() in {"sat", "unsat", "unknown"}
    )


def _replay(root: Path, run: Mapping[str, object]) -> list[dict[str, object]]:
    run_root = root / str(run["name"])
    smt_logs = sorted((run_root / "verus-logs").glob("*.smt2"))
    transcripts = sorted((run_root / "verus-logs").glob("*.smt_transcript"))
    if len(smt_logs) != 1 or len(transcripts) != 1:
        raise RuntimeError("Verus confirmation expected one SMT log and one transcript")
    queries = split_incremental_script(smt_logs[0].read_bytes())
    expected = _transcript_results(transcripts[0].read_bytes())
    if len(queries) != len(expected):
        raise RuntimeError(
            f"split query count {len(queries)} differs from transcript result count {len(expected)}"
        )
    records: list[dict[str, object]] = []
    split_root = run_root / "standalone-queries"
    split_root.mkdir()
    replay_root = run_root / "replay"
    replay_root.mkdir()
    for index, (query, expected_result) in enumerate(zip(queries, expected, strict=True), start=1):
        query_path = split_root / f"query-{index:03}.smt2"
        query_path.write_bytes(query)
        completed = subprocess.run(
            ("/opt/verus/z3", "-smt2", "-in"),
            input=query,
            capture_output=True,
            check=False,
            timeout=30,
        )
        actual = next(
            (
                line.strip()
                for line in completed.stdout.decode("utf-8", errors="replace").splitlines()
                if line.strip() in {"sat", "unsat", "unknown"}
            ),
            "error",
        )
        (replay_root / f"query-{index:03}.stdout").write_bytes(completed.stdout)
        (replay_root / f"query-{index:03}.stderr").write_bytes(completed.stderr)
        records.append(
            {
                "query": query_path.relative_to(run_root).as_posix(),
                "key": f"{smt_logs[0].stem}#{index}",
                "command": ["/opt/verus/z3", "-smt2", "-in"],
                "expected": expected_result,
                "actual": actual,
                "returncode": completed.returncode,
                "matches": completed.returncode == 0 and actual == expected_result,
                "sha256": hashlib.sha256(query).hexdigest(),
            }
        )
    return records


def _schema(value: object) -> object:
    if isinstance(value, Mapping):
        return {str(key): _schema(item) for key, item in sorted(value.items())}
    if isinstance(value, list):
        return [_schema(value[0])] if value else []
    if value is None:
        return "null"
    return type(value).__name__


def _artifacts(root: Path) -> dict[str, dict[str, object]]:
    result: dict[str, dict[str, object]] = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file():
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
    if not FIXTURE.is_file():
        raise RuntimeError(f"Verus confirmation fixture is missing: {FIXTURE}")
    with tempfile.TemporaryDirectory(prefix="task25-verus-") as directory:
        root = Path(directory)
        fixture = root / "verus_confirmation.rs"
        shutil.copy2(FIXTURE, fixture)
        cpu_fixture = root / "verus_cpu_probe.rs"
        cpu_fixture.write_text(_cpu_fixture(), encoding="utf-8")
        invocation = _run(root, "invocation", fixture, threads=1, logging=True)
        version_change = _run(
            root,
            "solver-version-change",
            fixture,
            threads=1,
            solver_version_change=True,
        )
        cpu_runs = [
            _run(root, "cpu-thread-1-a", cpu_fixture, threads=1, measure_z3=True),
            _run(root, "cpu-thread-1-b", cpu_fixture, threads=1, measure_z3=True),
            _run(root, "cpu-thread-6-a", cpu_fixture, threads=6, measure_z3=True),
            _run(root, "cpu-thread-6-b", cpu_fixture, threads=6, measure_z3=True),
        ]
        invocation["replay"] = _replay(root, invocation)
        structured = invocation["structured_output"]
        assert isinstance(structured, Mapping)
        smt_log = (root / "invocation/verus-logs/root.smt2").read_text(encoding="utf-8")
        rlimits = [int(value) for value in re.findall(r"\(set-option :rlimit (\d+)\)", smt_log)]
        nonzero_rlimits = sorted({value for value in rlimits if value})
        if nonzero_rlimits != [RLIMIT * RLIMIT_PER_SECOND_Z3]:
            raise RuntimeError(f"unexpected Verus rlimit scaling: {nonzero_rlimits}")
        function_breakdown = (
            structured["times-ms"]["smt"]["smt-run-module-times"][0]["function-breakdown"]
        )
        if not isinstance(function_breakdown, list):
            raise RuntimeError("Verus function breakdown is unavailable")
        breakdown_names = {
            str(item.get("function")) for item in function_breakdown if isinstance(item, Mapping)
        }
        if not set(ENTRY_POINTS).issubset(breakdown_names):
            raise RuntimeError("declared Entry_Point inputs are absent from function breakdown")
        replay = invocation["replay"]
        if (
            not isinstance(replay, list)
            or not replay
            or not all(item["matches"] for item in replay)
        ):
            raise RuntimeError("not every standalone Verus query replayed with the base result")
        return {
            "schema_version": 1,
            "architecture": os.uname().machine,
            "tool_versions": {
                "verus": subprocess.check_output(("verus", "--version"), text=True),
                "verusfmt": subprocess.check_output(("verusfmt", "--version"), text=True),
                "rustc": subprocess.check_output(("rustc", "--version"), text=True),
                "cargo": subprocess.check_output(("cargo", "--version"), text=True),
                "z3": subprocess.check_output(("z3", "--version"), text=True),
                "parser": subprocess.check_output(
                    ("verus-syn-helper", "--version"), text=True
                ),
            },
            "invocation": invocation,
            "solver_version_change": version_change,
            "cpu_runs": cpu_runs,
            "entry_points": list(ENTRY_POINTS),
            "json_schema": _schema(structured),
            "rlimit_scale": RLIMIT_PER_SECOND_Z3,
            "rlimit_values": nonzero_rlimits,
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
