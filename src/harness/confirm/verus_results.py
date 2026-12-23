"""Derive fail-closed Task 25 confirmation values from scored raw evidence."""

from __future__ import annotations

import argparse
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, cast

from harness.confirm.results import (
    ConfirmationResultError,
    _artifact_hashes,
    _evidence,
    _toml_value,
)
from harness.development.platforms import load_image_locks


def _probe(evidence: Mapping[str, Any]) -> Mapping[str, Any]:
    probe = evidence.get("probe")
    if not isinstance(probe, Mapping):
        raise ConfirmationResultError("confirmation evidence omitted the Verus probe")
    return cast(Mapping[str, Any], probe)


def _mapping(value: object, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ConfirmationResultError(f"Verus evidence omitted {label}")
    return cast(Mapping[str, Any], value)


def _breakdown(structured: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    try:
        values = structured["times-ms"]["smt"]["smt-run-module-times"]
    except (KeyError, TypeError) as error:
        raise ConfirmationResultError("Verus JSON omitted SMT module timing") from error
    if not isinstance(values, list):
        raise ConfirmationResultError("Verus SMT module timing is not an array")
    result: list[Mapping[str, Any]] = []
    for module in values:
        breakdown = module.get("function-breakdown") if isinstance(module, Mapping) else None
        if isinstance(breakdown, list):
            result.extend(cast(list[Mapping[str, Any]], breakdown))
    if not result:
        raise ConfirmationResultError("Verus JSON omitted the function breakdown")
    return result


def _item_values(
    item: str, evidence: Mapping[str, Any]
) -> tuple[dict[str, object], tuple[str, ...]]:
    probe = _probe(evidence)
    invocation = _mapping(probe.get("invocation"), "invocation run")
    structured = _mapping(invocation.get("structured_output"), "invocation structured output")
    command = [str(value) for value in cast(Sequence[object], invocation.get("command", ()))]
    if item == "verus_invocation":
        required = {
            "--num-threads",
            "--rlimit",
            "--multiple-errors",
            "--no-auto-recommends-check",
            "--time",
            "--output-json",
            "--smt-option",
        }
        if not required.issubset(command):
            raise ConfirmationResultError("explicit Verus invocation switch set is incomplete")
        version_change = _mapping(probe.get("solver_version_change"), "version-change run")
        version_command = [
            str(value) for value in cast(Sequence[object], version_change.get("command", ()))
        ]
        if not {"-V", "no-solver-version-check"}.issubset(version_command):
            raise ConfirmationResultError("Solver_Version_Change omitted version-check handling")
        if probe.get("rlimit_scale") != 3_000_000 or probe.get("rlimit_values") != [30_000_000]:
            raise ConfirmationResultError("pinned Verus did not scale rlimit by 3,000,000")
        cpu_runs = probe.get("cpu_runs")
        if not isinstance(cpu_runs, list) or len(cpu_runs) != 4:
            raise ConfirmationResultError("thread timing comparison is incomplete")
        return (
            {
                "thread_switch": "--num-threads",
                "declared_confirmation_threads": 1,
                "rlimit_switch": "--rlimit",
                "rlimit_per_second_z3": 3_000_000,
                "multiple_errors": 8,
                "auto_recommends_check": False,
                "timing_switch": "--time",
                "structured_output_switch": "--output-json",
                "seed_switch": "--smt-option smt.random_seed=N",
                "solver_version_change_switch": "-V no-solver-version-check",
                "num_threads_1_required_for_aggregate_solver_cpu": False,
                "aggregate_solver_cpu_reason": "OS executable accounting sums every Z3 child",
                "explicit_command": " ".join(command),
                "json_top_level_keys": sorted(str(key) for key in structured),
            },
            ("invocation/", "solver-version-change/", "cpu-thread-"),
        )
    if item == "E":
        breakdown = _breakdown(structured)
        names = {str(value.get("function")) for value in breakdown}
        entry_points = probe.get("entry_points")
        if not isinstance(entry_points, list) or not set(map(str, entry_points)).issubset(names):
            raise ConfirmationResultError("Entry_Point inputs do not map to Verus functions")
        if not all(isinstance(value.get("success"), bool) for value in breakdown):
            raise ConfirmationResultError("Verus function success mapping is incomplete")
        verification = _mapping(structured.get("verification-results"), "verification results")
        successes = sum(value.get("success") is True for value in breakdown)
        failures = sum(value.get("success") is False for value in breakdown)
        if successes != verification.get("verified") or failures != verification.get("errors"):
            raise ConfirmationResultError(
                "function success totals disagree with verification totals"
            )
        func_details = _mapping(structured.get("func-details"), "func-details")
        if not names.issubset({str(name) for name in func_details}):
            raise ConfirmationResultError("function breakdown names are absent from func-details")
        return (
            {
                "summary_line": (
                    "not emitted with --output-json; verification-results is authoritative"
                ),
                "structured_output": True,
                "function_details": True,
                "function_success_source": (
                    "times-ms.smt.smt-run-module-times[].function-breakdown[]"
                ),
                "function_path_form": "crate::module::function; impl paths use impl&%N::item",
                "goal_attribution": (
                    "function-breakdown function plus source-span enclosing function"
                ),
                "module_level_node_required": False,
                "module_level_obligations_outside_functions": False,
                "module_constant_attribution": "function-breakdown spec item",
                "entry_points": [str(value) for value in entry_points],
                "verified_functions": successes,
                "error_functions": failures,
            },
            ("invocation/stdout.json", "invocation/stderr.txt", "invocation/verus_confirmation.rs"),
        )
    if item == "G":
        cpu_runs = probe.get("cpu_runs")
        if not isinstance(cpu_runs, list) or not cpu_runs:
            raise ConfirmationResultError("Verus CPU runs are absent")
        observations = [
            _mapping(_mapping(run, "CPU run").get("process_observation"), "process observation")
            for run in cpu_runs
        ]
        if not all(int(value.get("z3_process_count", 0)) >= 1 for value in observations):
            raise ConfirmationResultError("OS observation did not find every Z3 child")
        if not all(int(value.get("z3_cpu_us", 0)) > 0 for value in observations):
            raise ConfirmationResultError("OS observation did not measure positive Z3 CPU")
        return (
            {
                "z3_separate_process": True,
                "solver_cpu_available": True,
                "chosen_cpu_source": "cgroup-scoped OS executable accumulator",
                "cross_check_source": "times-ms.smt.total",
                "observed_z3_process_counts": [
                    str(value["z3_process_count"]) for value in observations
                ],
                "os_z3_cpu_us": [str(value["z3_cpu_us"]) for value in observations],
                "verus_reported_smt_ms": [
                    str(value["verus_reported_smt_ms"]) for value in observations
                ],
                "comparison": (
                    "OS CPU and Verus SMT wall time are distinct measures; both were available"
                ),
            },
            ("cpu-thread-",),
        )
    if item == "H":
        func_details = _mapping(structured.get("func-details"), "func-details")
        runtime_functions = {
            "verus_confirmation::overflow_probe",
            "verus_confirmation::bounds_probe",
            "verus_confirmation::unwrap_probe",
        }
        if not runtime_functions.issubset({str(name) for name in func_details}):
            raise ConfirmationResultError("runtime-check fixture functions are missing")
        details_have_inventory = any(
            isinstance(value, Mapping)
            and any(key in value for key in ("obligations", "assertions", "results"))
            for name, value in func_details.items()
            if str(name) in runtime_functions
        )
        runtime_failures = {
            str(value.get("function"))
            for value in _breakdown(structured)
            if value.get("success") is False
        }
        if not runtime_functions.issubset(runtime_failures):
            raise ConfirmationResultError("overflow, bounds, and unwrap did not all fail")
        if details_have_inventory:
            raise ConfirmationResultError("fixture unexpectedly exposed a per-assertion inventory")
        return (
            {
                "per_assertion_results": False,
                "runtime_check_counts_available": False,
                "tested_runtime_checks": ["overflow", "bounds", "unwrap"],
                "multiple_errors": 8,
                "observed_function_level_failures": sorted(runtime_functions),
                "proved_assertion_inventory": False,
                "fallback": "fully_proved_function_rate",
            },
            ("invocation/stdout.json", "invocation/stderr.txt"),
        )
    if item == "N":
        replay = invocation.get("replay")
        if not isinstance(replay, list) or not replay:
            raise ConfirmationResultError("Verus query replay evidence is absent")
        if not all(isinstance(value, Mapping) and value.get("matches") is True for value in replay):
            raise ConfirmationResultError(
                "not every split Verus query reproduced its transcript result"
            )
        return (
            {
                "query_log_switch": "--log smt",
                "transcript_switch": "--log smt-transcript",
                "use_log_all": False,
                "incremental_script": True,
                "split_per_check_sat": True,
                "split_rule": (
                    "active prelude/options/assertions from base and push frames plus "
                    "one check-sat and exit"
                ),
                "query_key_form": "<log-stem>#<1-based-check-sat-index>",
                "solver_command": "/opt/verus/z3 -smt2 -in",
                "rlimit_scaling": "Verus rlimit * 3000000",
                "rlimit_per_second_z3": 3_000_000,
                "smt_options_preserved": True,
                "replayed_query_count": len(replay),
                "all_replays_match": True,
                "replay_results": [str(value.get("actual")) for value in replay],
            },
            ("invocation/verus-logs/", "invocation/standalone-queries/", "invocation/replay/"),
        )
    raise ConfirmationResultError(f"unsupported Verus confirmation item {item!r}")


def confirm_item(repository: Path, evidence_path: Path, item: str) -> Path:
    evidence = _evidence(evidence_path)
    values, prefixes = _item_values(item, evidence)
    locks = load_image_locks((repository / "config/images.toml").read_bytes())
    lock = locks.exact("ordinary", "verus", "tool", "linux/arm64")
    recorded = evidence.get("oci_platform_identity")
    if (
        not isinstance(recorded, Mapping)
        or recorded.get("platform_manifest_digest") != lock.platform_manifest_digest
    ):
        raise ConfirmationResultError("evidence image does not match the active scored Verus lock")
    hashes = _artifact_hashes(evidence_path, evidence, prefixes)
    key = "verus_invocation" if item == "verus_invocation" else item
    lines = [
        f"item = {json.dumps(key)}",
        'status = "confirmed"',
        'tool_version = "0.2026.12.06.d8ac11a"',
        f"image_digest = {json.dumps(lock.image_reference)}",
        "evidence_artifact_hashes = [" + ", ".join(json.dumps(value) for value in hashes) + "]",
        "[values]",
    ]
    lines.extend(f"{name} = {_toml_value(value)}" for name, value in values.items())
    destination = repository / "config/confirmations" / f"{key}.toml"
    destination.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return destination


def item_main(item: str, argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repository", type=Path, default=Path.cwd())
    parser.add_argument(
        "--evidence",
        type=Path,
        default=Path("config/scored/evidence/task25/confirmation-evidence.json"),
    )
    args = parser.parse_args(argv)
    evidence = args.evidence if args.evidence.is_absolute() else args.repository / args.evidence
    destination = confirm_item(args.repository.resolve(), evidence.resolve(), item)
    print(destination)
    return 0
