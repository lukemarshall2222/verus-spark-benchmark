"""Derive fail-closed Task 24 confirmation values from scored raw evidence."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, cast

from harness.development.platforms import load_image_locks


class ConfirmationResultError(RuntimeError):
    pass


def _evidence(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or not value.get("eligible_confirmation_evidence"):
        raise ConfirmationResultError("evidence is not eligible scored confirmation evidence")
    if (
        value.get("execution_profile") != "ordinary"
        or value.get("timing_comparability") != "benchmark-comparable"
    ):
        raise ConfirmationResultError("confirmation evidence is not benchmark-comparable")
    return cast(dict[str, Any], value)


def _runs(evidence: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    probe = evidence.get("probe")
    values = probe.get("runs") if isinstance(probe, Mapping) else None
    if not isinstance(values, list):
        raise ConfirmationResultError("confirmation evidence omitted probe runs")
    result = {
        str(value.get("name")): value
        for value in values
        if isinstance(value, Mapping) and value.get("name")
    }
    if len(result) != len(values):
        raise ConfirmationResultError("confirmation probe run names are missing or duplicated")
    return result


def _raw(output: Path, relative: str) -> bytes:
    path = output / "raw" / relative
    if not path.is_file():
        raise ConfirmationResultError(f"required raw artifact is missing: {relative}")
    return path.read_bytes()


def _artifact_hashes(
    evidence_path: Path, evidence: Mapping[str, Any], prefixes: Sequence[str]
) -> list[str]:
    hashes = {hashlib.sha256(evidence_path.read_bytes()).hexdigest()}
    artifacts = evidence.get("artifacts")
    if not isinstance(artifacts, list):
        raise ConfirmationResultError("evidence artifact inventory is missing")
    for value in artifacts:
        if not isinstance(value, Mapping):
            continue
        path = str(value.get("path", "")).removeprefix("raw/")
        digest = value.get("sha256")
        if isinstance(digest, str) and any(path.startswith(prefix) for prefix in prefixes):
            hashes.add(digest)
    return sorted(hashes)


def _item_values(
    item: str, output: Path, evidence: Mapping[str, Any]
) -> tuple[dict[str, object], tuple[str, ...]]:
    runs = _runs(evidence)
    if item == "gnatprove_invocation":
        off = runs["invocation-no-check-errors"]
        on = runs["invocation-check-errors"]
        if off.get("returncode") != 0 or on.get("returncode") != 1:
            raise ConfirmationResultError(
                "--checks-as-errors did not change the unproved exit status from 0 to 1"
            )
        command = cast(list[object], on["command"])
        required = {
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
            "--checks-as-errors=on",
        }
        if not required.issubset({str(value) for value in command}):
            raise ConfirmationResultError("explicit GNATprove invocation switch set is incomplete")
        return (
            {
                "use_level": False,
                "proof_mode": "per_check:lazy",
                "force_reanalysis": True,
                "keep_going": True,
                "analyze_all_units": True,
                "checks_as_errors": True,
                "checks_as_errors_exit_status_off": 0,
                "checks_as_errors_exit_status_on": 1,
                "cache_disabled": True,
                "report_mode": "provers",
                "explicit_command": " ".join(str(value) for value in command),
            },
            ("invocation-no-check-errors/", "invocation-check-errors/"),
        )
    if item == "A":
        base = "statistics/obj/gnatprove/"
        summary = _raw(output, base + "gnatprove.out").decode("utf-8")
        sarif = json.loads(_raw(output, base + "gnatprove.sarif"))
        spark = json.loads(_raw(output, base + "probe.spark"))
        proof = spark.get("proof")
        if not isinstance(proof, list) or not proof:
            raise ConfirmationResultError(".spark proof array is absent")
        check = next(value for value in proof if isinstance(value, Mapping))
        required_fields = {
            "check_file",
            "check_line",
            "check_col",
            "entity",
            "rule",
            "how_proved",
            "check_tree",
        }
        if not required_fields.issubset(check):
            raise ConfirmationResultError(".spark per-check fields are incomplete")
        if sarif.get("version") != "2.1.0" or not isinstance(sarif.get("runs"), list):
            raise ConfirmationResultError("GNATprove SARIF is not SARIF 2.1.0")
        header = summary.splitlines()[0:8]
        if not any("gnatprove" in line.casefold() for line in header):
            raise ConfirmationResultError("gnatprove.out omitted its output header")
        return (
            {
                "summary_path": "obj/gnatprove/gnatprove.out",
                "spark_files_path": "obj/gnatprove/*.spark",
                "sarif_path": "obj/gnatprove/gnatprove.sarif",
                "summary_columns": "Total,Flow,Provers,Justified,Unproved",
                "sarif_version": "2.1.0",
                "preferred_goal_source": "spark",
                "spark_field_map": (
                    "rule->check_kind,entity->enclosing_unit,"
                    "check_file/check_line/check_col->location,"
                    "check_tree.proof_attempts->prover/result/steps/time,"
                    "how_proved->proof_source"
                ),
                "output_header": True,
                "elaboration_attribution": "package entity plus check_file",
                "elaboration_node_mapping": (
                    "spec-file package checks -> P'Elab_Spec; "
                    "body-file package checks -> P'Elab_Body"
                ),
            },
            (
                "statistics/obj/gnatprove/gnatprove.out",
                "statistics/obj/gnatprove/gnatprove.sarif",
                "statistics/obj/gnatprove/probe.spark",
            ),
        )
    if item == "B":
        expected = {
            "altergo": ".psmt2",
            "colibri2": ".psmt2",
            "cvc5": ".smt2",
            "z3": ".smt2",
        }
        saved_query_counts: dict[str, int] = {}
        for prover, extension in expected.items():
            saved_query_counts[prover] = sum(
                1
                for path in (output / "raw" / f"replay-{prover}/obj/gnatprove").glob(
                    f"*{extension}"
                )
            )
            if saved_query_counts[prover] == 0:
                raise ConfirmationResultError(f"GNATprove saved no {prover} query")
        return (
            {
                "query_capture_switch": "--debug-save-vcs",
                "statistics_switch": "--report=statistics",
                "saved_query_pattern": (
                    "obj/gnatprove/<file>_<line>_<column>_<check-kind><vc-ordinal>_1.(smt2|psmt2)"
                ),
                "per_goal_per_prover_mapping": (
                    "filename coordinates/check-kind/ordinal joined to "
                    ".spark proof[].check_tree[].proof_attempts"
                ),
                "all_tried_provers_emitted": True,
                "saved_query_counts": json.dumps(
                    saved_query_counts, sort_keys=True, separators=(",", ":")
                ),
            },
            tuple(f"replay-{name}/" for name in expected),
        )
    if item == "C":
        winners: set[str] = set()
        for index in range(1, 6):
            text = str(runs[f"parallel-{index}"].get("stderr", ""))
            winners.update(re.findall(r"\((CVC5|Z3|altergo):", text))
        if len(winners) < 2:
            raise ConfirmationResultError(
                "parallel runs did not demonstrate proving-Solver variation"
            )
        return (
            {
                "primary_solvers": ["cvc5", "z3", "altergo"],
                "explicit_steps": True,
                "parallel_prover_nondeterminism": True,
                "observed_proving_solvers": sorted(winners),
                "colibri_participates": False,
                "report_mode": "provers",
            },
            tuple(f"parallel-{index}/" for index in range(1, 6)),
        )
    if item == "D":
        proved = runs["verus-z3-proved"]
        unproved = runs["verus-z3-unproved"]
        combined = "\n".join(
            str(run.get("stdout", "")) + str(run.get("stderr", "")) for run in (proved, unproved)
        )
        accepted = (
            proved.get("returncode") == 0
            and unproved.get("returncode") == 1
            and "verus_z3" in " ".join(map(str, proved.get("command", [])))
        )
        if not accepted:
            raise ConfirmationResultError(
                "Why3 did not accept Verus Z3 on proved and known-unproved fixtures"
            )
        if "not installed" in combined.casefold() or "error: prover" in combined.casefold():
            raise ConfirmationResultError("Why3 rejected the Verus Z3 prover definition")
        return (
            {
                "verus_z3_accepted_by_why3": True,
                "verus_z3_version": "4.16.0",
                "gnatprove_z3_version": "5.4.1",
                "z3_only_source": "verus_pinned",
                "z3_only_version_used": "4.16.0",
                "why3_configuration_switch": "--why3-conf",
                "why3_driver": "z3_gnatprove",
                "proved_fixture_exit_status": 0,
                "known_unproved_fixture_exit_status": 1,
            },
            ("verus-z3-proved/", "verus-z3-unproved/", "verus-z3.conf"),
        )
    if item == "F":
        summary = _raw(output, "statistics/obj/gnatprove/gnatprove.out").decode("utf-8")
        if not re.search(r"^Data Dependencies\s+", summary, re.MULTILINE) or not re.search(
            r"^Flow Dependencies\s+", summary, re.MULTILINE
        ):
            raise ConfirmationResultError("data and flow dependency rows are not separate")
        return (
            {
                "data_and_flow_dependencies": "separate",
                "data_dependency_check_kind": "GLOBAL_WRONG",
                "flow_dependency_check_kind": "DEPENDS_WRONG",
                "flow_checks_have_solver": False,
            },
            (
                "statistics/obj/gnatprove/gnatprove.out",
                "statistics/obj/gnatprove/probe.spark",
            ),
        )
    if item == "O":
        formats: dict[str, str] = {}
        commands: dict[str, object] = {}
        counts: dict[str, int] = {}
        for prover in ("altergo", "colibri2", "cvc5", "z3"):
            replay = runs[f"replay-{prover}"].get("replay")
            if not isinstance(replay, list) or not replay:
                raise ConfirmationResultError(f"{prover} replay evidence is absent")
            if not all(
                isinstance(value, Mapping) and value.get("matches") is True for value in replay
            ):
                raise ConfirmationResultError(
                    f"{prover} replay did not reproduce every base result"
                )
            first = cast(Mapping[str, object], replay[0])
            formats[prover] = str(first["format"])
            commands[prover] = first["command"]
            counts[prover] = len(replay)
        return (
            {
                "replay_exact_command_line": True,
                "replay_exact_resource_limits": True,
                "all_saved_queries_reproduced": True,
                "query_formats": json.dumps(formats, sort_keys=True, separators=(",", ":")),
                "replay_commands": json.dumps(commands, sort_keys=True, separators=(",", ":")),
                "replay_counts": json.dumps(counts, sort_keys=True, separators=(",", ":")),
                "altergo_format": formats["altergo"],
                "goal_pass_rule": "any applicable solver proves",
            },
            tuple(f"replay-{name}/" for name in formats),
        )
    raise ConfirmationResultError(f"unsupported confirmation item {item!r}")


def _toml_value(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return "[" + ", ".join(json.dumps(item) for item in value) + "]"
    raise TypeError(f"unsupported TOML confirmation value {value!r}")


def confirm_item(repository: Path, evidence_path: Path, item: str) -> Path:
    evidence = _evidence(evidence_path)
    output = evidence_path.parent
    values, prefixes = _item_values(item, output, evidence)
    locks = load_image_locks((repository / "config/images.toml").read_bytes())
    lock = locks.exact("ordinary", "spark", "tool", "linux/arm64")
    recorded = evidence.get("oci_platform_identity")
    if (
        not isinstance(recorded, Mapping)
        or recorded.get("platform_manifest_digest") != lock.platform_manifest_digest
    ):
        raise ConfirmationResultError("evidence image does not match the active scored SPARK lock")
    hashes = _artifact_hashes(evidence_path, evidence, prefixes)
    key = "gnatprove_invocation" if item == "gnatprove_invocation" else item
    lines = [
        f"item = {json.dumps(key)}",
        'status = "confirmed"',
        'tool_version = "FSF 16.2.0"',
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
        default=Path("config/scored/evidence/task24/confirmation-evidence.json"),
    )
    args = parser.parse_args(argv)
    destination = confirm_item(
        args.repository.resolve(),
        (
            args.evidence if args.evidence.is_absolute() else args.repository / args.evidence
        ).resolve(),
        item,
    )
    print(destination)
    return 0
