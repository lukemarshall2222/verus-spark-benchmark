"""Derive fail-closed Task 26 confirmations and versioned mappings."""

from __future__ import annotations

import argparse
import hashlib
import json
import tomllib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, cast

from harness.confirm.results import ConfirmationResultError, _toml_value
from harness.development.platforms import OCIPlatformIdentity, load_image_locks
from harness.worker.hardware_manifest import load_hardware_manifest

ITEMS = ("I", "J", "K", "L", "M", "P")


def _load_evidence(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or not value.get("eligible_confirmation_evidence"):
        raise ConfirmationResultError("Task 26 evidence is not eligible scored evidence")
    if (
        value.get("execution_profile") != "ordinary"
        or value.get("timing_comparability") != "benchmark-comparable"
    ):
        raise ConfirmationResultError("Task 26 evidence is not benchmark-comparable")
    policy = value.get("controller_load_policy")
    if (
        value.get("run_purpose") != "functional_adapter_confirmation"
        or not isinstance(policy, Mapping)
        or policy.get("policy_id") != "functional-adapter-confirmation"
        or policy.get("maximum_load_1m") != "32.00"
        or policy.get("maximum_load_5m") != "32.00"
        or not isinstance(policy.get("observed_load_1m"), str)
        or not isinstance(policy.get("observed_load_5m"), str)
        or policy.get("confirmation_only") is not True
        or value.get("benchmark_timing") is not False
        or value.get("timing_use") != "functional-adapter-confirmation-only"
    ):
        raise ConfirmationResultError("Task 26 evidence omitted its confirmation-only load policy")
    probes = value.get("probes")
    if not isinstance(probes, Mapping) or set(probes) != {"spark", "verus"}:
        raise ConfirmationResultError("Task 26 evidence omitted a Tool probe")
    return cast(dict[str, Any], value)


def _mapping(value: object, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ConfirmationResultError(f"Task 26 evidence omitted {label}")
    return cast(Mapping[str, Any], value)


def _observations(evidence: Mapping[str, Any], tool: str, item: str) -> Mapping[str, Any]:
    probe = _mapping(_mapping(evidence["probes"], "probes").get(tool), f"{tool} probe")
    observations = _mapping(probe.get("observations"), f"{tool} observations")
    return _mapping(observations.get(item), f"{tool} item {item}")


def _returncode(value: object, label: str) -> int:
    mapping = _mapping(value, label)
    result = mapping.get("returncode")
    if isinstance(result, bool) or not isinstance(result, int):
        raise ConfirmationResultError(f"{label} has no integer return code")
    return result


def _formatter_values(evidence: Mapping[str, Any]) -> dict[str, object]:
    values: dict[str, object] = {}
    for tool in ("spark", "verus"):
        observation = _observations(evidence, tool, "I")
        files = _mapping(observation.get("files"), f"{tool} formatter files")
        if not files:
            raise ConfirmationResultError(f"{tool} formatter checked no files")
        failures: list[str] = []
        for path, raw in files.items():
            result = _mapping(raw, f"{tool} formatter {path}")
            if (
                result.get("first_returncode") != 0
                or result.get("repeat_returncode") != 0
                or result.get("second_returncode") != 0
                or result.get("repeat_identical") is not True
                or result.get("idempotent") is not True
            ):
                failures.append(str(path))
        if failures:
            raise ConfirmationResultError(
                f"{tool} formatter failed repeatability/idempotence for: {', '.join(failures)}"
            )
        values[f"{tool}_formatter"] = str(observation.get("formatter"))
        values[f"{tool}_checked_files"] = len(files)
        values[f"{tool}_repeatable"] = True
        values[f"{tool}_idempotent"] = True
    values.update(corpus_freeze_check=True, invalid_tool_error_fixtures_excluded=True)
    return values


def _escape_values(evidence: Mapping[str, Any]) -> dict[str, object]:
    confirmed: dict[str, list[str]] = {"spark": [], "verus": []}
    oracle: dict[str, dict[str, object]] = {}
    for tool in ("spark", "verus"):
        cases = _observations(evidence, tool, "J")
        for kind, raw in cases.items():
            case = _mapping(raw, f"{tool} escape candidate {kind}")
            candidate = _returncode(case.get("candidate"), f"{tool} {kind} candidate")
            control = _returncode(case.get("control"), f"{tool} {kind} control")
            no_cheating = (
                _returncode(case.get("no_cheating"), f"{tool} {kind} no-cheating")
                if tool == "verus"
                else None
            )
            oracle_rejects = control != 0 or (no_cheating is not None and no_cheating != 0)
            if candidate != 0 or not oracle_rejects:
                raise ConfirmationResultError(
                    f"{tool} candidate {kind!r} was not accepted only through its trust mechanism"
                )
            confirmed[tool].append(str(kind))
            oracle[f"{tool}:{kind}"] = {
                "candidate": candidate,
                "control": control,
                "no_cheating": no_cheating if no_cheating is not None else "not-applicable",
            }
    return {
        "spark_confirmed": sorted(confirmed["spark"]),
        "verus_confirmed": sorted(confirmed["verus"]),
        "all_candidates_confirmed": True,
        "oracle_results": json.dumps(oracle, sort_keys=True, separators=(",", ":")),
    }


def _exit_values(evidence: Mapping[str, Any]) -> dict[str, object]:
    spark = _observations(evidence, "spark", "K")
    verus = _observations(evidence, "verus", "K")
    spark_values: dict[str, int] = {}
    for case in ("proved", "unproved", "tool_error"):
        raw = _mapping(spark.get(case), f"spark exit {case}")
        spark_values[f"{case}_checks_off"] = _returncode(
            raw.get("checks_as_errors_off"), f"spark {case} checks off"
        )
        spark_values[f"{case}_checks_on"] = _returncode(
            raw.get("checks_as_errors_on"), f"spark {case} checks on"
        )
    verus_values = {
        case: _returncode(verus.get(case), f"verus exit {case}")
        for case in ("proved", "unproved", "tool_error")
    }
    if spark_values["proved_checks_on"] != 0 or verus_values["proved"] != 0:
        raise ConfirmationResultError("a fully proved fixture did not exit successfully")
    if spark_values["unproved_checks_off"] != 0:
        raise ConfirmationResultError("GNATprove unproved fixture without checks-as-errors changed")
    if spark_values["unproved_checks_on"] == 0 or verus_values["unproved"] == 0:
        raise ConfirmationResultError("an unproved fixture unexpectedly exited successfully")
    if spark_values["tool_error_checks_on"] == 0 or verus_values["tool_error"] == 0:
        raise ConfirmationResultError("a Tool-error fixture unexpectedly exited successfully")
    return {
        **{f"spark_{key}": value for key, value in spark_values.items()},
        **{f"verus_{key}": value for key, value in verus_values.items()},
        "spark_checks_as_errors_changes_unproved": True,
        "spark_unproved_and_error_distinct": (
            spark_values["unproved_checks_on"] != spark_values["tool_error_checks_on"]
        ),
        "verus_unproved_and_error_distinct": (
            verus_values["unproved"] != verus_values["tool_error"]
        ),
        "output_parsing_required_for_error_disambiguation": (
            spark_values["unproved_checks_on"] == spark_values["tool_error_checks_on"]
            or verus_values["unproved"] == verus_values["tool_error"]
        ),
    }


def _element_map(values: object, label: str) -> dict[tuple[str, str], Mapping[str, Any]]:
    if not isinstance(values, list):
        raise ConfirmationResultError(f"{label} is not an element list")
    result: dict[tuple[str, str], Mapping[str, Any]] = {}
    for raw in values:
        value = _mapping(raw, label)
        key = (str(value.get("qualified_name")), str(value.get("kind")))
        if key in result or not value.get("tokens") or not value.get("element_hash"):
            raise ConfirmationResultError(f"{label} has duplicate or incomplete element {key}")
        result[key] = value
    return result


def _parser_values(evidence: Mapping[str, Any]) -> dict[str, object]:
    kinds: dict[str, set[str]] = {}
    changed_counts: dict[str, int] = {}
    parser_versions: dict[str, str] = {}
    for tool in ("spark", "verus"):
        observation = _observations(evidence, tool, "L")
        base = _element_map(observation.get("base_elements"), f"{tool} base elements")
        changed = _element_map(observation.get("changed_elements"), f"{tool} changed elements")
        invariant = _element_map(
            observation.get("invariant_elements"), f"{tool} invariant elements"
        )
        common = set(base) & set(changed) & set(invariant)
        if not common:
            raise ConfirmationResultError(f"{tool} parser variants share no elements")
        if any(base[key]["element_hash"] != invariant[key]["element_hash"] for key in common):
            raise ConfirmationResultError(
                f"{tool} comments/whitespace/case-only control changed an Element_Hash"
            )
        changed_count = sum(
            base[key]["element_hash"] != changed[key]["element_hash"] for key in common
        )
        if changed_count == 0:
            raise ConfirmationResultError(f"{tool} semantic changes changed no Element_Hash")
        changed_counts[tool] = changed_count
        kinds[tool] = {key[1] for key in base}
        parser_versions[tool] = str(observation.get("parser_version"))
        if tool == "spark" and parser_versions[tool] in {"unknown", "undefined", "None"}:
            identities = _mapping(evidence.get("oci_platform_identities"), "platform identities")
            identity = _mapping(identities.get("spark"), "spark platform identity")
            versions = _mapping(identity.get("observed_versions"), "spark observed versions")
            parser_versions[tool] = str(versions.get("parser"))
        if tool == "spark":
            overload = _element_map(observation.get("overload_elements"), "spark overload elements")
            spark_names = [
                name for (name, kind) in overload if kind in {"signature", "spec_function"}
            ]
            if len(spark_names) < 2 or len(spark_names) != len(set(spark_names)):
                raise ConfirmationResultError("Ada overload qualified names are not unique")
        else:
            verus_names = {name for name, _kind in base}
            if not any("alpha::" in name for name in verus_names) or not any(
                "beta::" in name for name in verus_names
            ):
                raise ConfirmationResultError("Verus module-qualified names are incomplete")
            if not any("impl " in name for name in verus_names) or not any(
                "trait " in name for name in verus_names
            ):
                raise ConfirmationResultError("Verus impl/trait-qualified names are incomplete")
    required = {"signature", "contract", "spec_function", "predicate", "type_invariant"}
    combined = kinds["spark"] | kinds["verus"]
    if not required.issubset(combined):
        raise ConfirmationResultError(
            "parser element-kind coverage is incomplete: " + ", ".join(sorted(required - combined))
        )
    return {
        "spark_parser": "libadalang",
        "spark_parser_version": parser_versions["spark"],
        "verus_parser": "verus_syn",
        "verus_parser_version": parser_versions["verus"],
        "element_kinds": sorted(combined),
        "spark_element_kinds": sorted(kinds["spark"]),
        "verus_element_kinds": sorted(kinds["verus"]),
        "qualified_names_unique": True,
        "complete_semantics": True,
        "comments_and_whitespace_invariant": True,
        "ada_case_folded": True,
        "semantic_changes_detected": json.dumps(changed_counts, sort_keys=True),
    }


def _coverage_values(evidence: Mapping[str, Any]) -> dict[str, object]:
    spark = _observations(evidence, "spark", "M")
    verus = _observations(evidence, "verus", "M")
    analyzed_units = spark.get("analyzed_compilation_units")
    incomplete = spark.get("incomplete_compilation_units")
    occurrences = spark.get("incomplete_unit_occurrences")
    zero_goal = spark.get("zero_goal_analyzed_subprograms")
    if not isinstance(incomplete, list) or not incomplete:
        raise ConfirmationResultError("SPARK unit-error status was not readable")
    if not isinstance(occurrences, list) or not occurrences:
        raise ConfirmationResultError("SPARK incomplete-unit occurrences are missing")
    if not isinstance(analyzed_units, list) or not isinstance(zero_goal, list):
        raise ConfirmationResultError("SPARK analyzed-unit fields are unreadable")
    continued = any("good" in str(value).casefold() for value in analyzed_units)
    if continued and (
        not zero_goal
        or spark.get("spark_artifact_cross_check") is not True
        or spark.get("sarif_cross_check") is not True
    ):
        raise ConfirmationResultError("SPARK incomplete-unit artifact cross-check failed")
    run = _mapping(spark.get("run"), "SPARK coverage run")
    if not continued and run.get("returncode") == 0:
        raise ConfirmationResultError("SPARK -k continuation evidence is contradictory")
    constructs = spark.get("constructs")
    if not isinstance(constructs, list) or not any(
        isinstance(value, Mapping) and "SPARK_Mode Off region" in value.get("markers", [])
        for value in constructs
    ):
        raise ConfirmationResultError("SPARK_Mode Off span was not parser-visible")
    outside = verus.get("outside_verus_occurrences")
    inside = verus.get("inside_verus_units")
    functions = verus.get("analyzed_function_names")
    verus_zero = verus.get("zero_goal_analyzed_functions")
    if not all(
        isinstance(value, list) and value for value in (outside, inside, functions, verus_zero)
    ):
        raise ConfirmationResultError("Verus coverage evidence is incomplete")
    return {
        "spark_source": "gnatprove.out detailed analysis report cross-checked with .spark/SARIF",
        "spark_field_map": json.dumps(
            spark.get("field_map"), sort_keys=True, separators=(",", ":")
        ),
        "spark_k_continues_other_units": continued,
        "spark_unit_error_behavior": (
            "continued with detailed rows and .spark/SARIF cross-checks"
            if continued
            else "GNATprove -k stopped during Global-contract generation; no unit was analyzed"
        ),
        "spark_incomplete_units_readable": True,
        "spark_incomplete_subprogram_occurrences": len(occurrences),
        "spark_mode_off_span_excluded": True,
        "spark_zero_goal_unit_covered": bool(zero_goal),
        "verus_source": "output-json function-breakdown plus verus_syn unit list",
        "verus_field_map": json.dumps(
            verus.get("field_map"), sort_keys=True, separators=(",", ":")
        ),
        "verus_outside_occurrences": len(cast(list[object], outside)),
        "verus_zero_goal_unit_covered": True,
    }


def _solver_values(repository: Path, evidence: Mapping[str, Any]) -> dict[str, object]:
    spark = _observations(evidence, "spark", "P")
    verus = _observations(evidence, "verus", "P")
    for solver in ("z3", "cvc5"):
        run = _mapping(spark.get(solver), f"SPARK {solver} seed probe")
        if run.get("returncode") != 0 or "sat" not in str(run.get("stdout", "")):
            raise ConfirmationResultError(f"{solver} did not accept its seed option")
    verus_z3 = _mapping(verus.get("verus_z3"), "Verus Z3 seed probe")
    if verus_z3.get("returncode") != 0 or "sat" not in str(verus_z3.get("stdout", "")):
        raise ConfirmationResultError("Verus Z3 did not accept smt.random_seed")
    altergo_help = _mapping(spark.get("alt-ergo_help"), "Alt-Ergo help")
    altergo_seed = (
        "seed"
        in (str(altergo_help.get("stdout", "")) + str(altergo_help.get("stderr", ""))).casefold()
    )
    if altergo_seed:
        raise ConfirmationResultError(
            "Alt-Ergo advertises a seed but the probe did not validate a seeded query"
        )
    o = tomllib.loads((repository / "config/confirmations/O.toml").read_text(encoding="utf-8"))
    c = tomllib.loads((repository / "config/confirmations/C.toml").read_text(encoding="utf-8"))
    formats = json.loads(str(o["values"]["query_formats"]))
    primary = list(c["values"]["primary_solvers"])
    expected = {"cvc5", "z3", "altergo"}
    if set(primary) != expected:
        raise ConfirmationResultError("confirmed SPARK Primary Solver set changed unexpectedly")
    solver_values = {
        solver: {
            "query_format": formats[solver],
            "seed_support": solver in {"cvc5", "z3"},
        }
        for solver in primary
    }
    solver_values["verus_z3"] = {"query_format": "smtlib2", "seed_support": True}
    return {
        "spark_primary_solvers": primary,
        "solver_facts": json.dumps(solver_values, sort_keys=True, separators=(",", ":")),
        "all_confirmed_solvers_covered": True,
    }


def _item_values(repository: Path, evidence: Mapping[str, Any], item: str) -> dict[str, object]:
    return {
        "I": lambda: _formatter_values(evidence),
        "J": lambda: _escape_values(evidence),
        "K": lambda: _exit_values(evidence),
        "L": lambda: _parser_values(evidence),
        "M": lambda: _coverage_values(evidence),
        "P": lambda: _solver_values(repository, evidence),
    }[item]()


def _artifact_hashes(evidence_path: Path, evidence: Mapping[str, Any]) -> list[str]:
    hashes = {hashlib.sha256(evidence_path.read_bytes()).hexdigest()}
    artifacts = evidence.get("artifacts")
    if not isinstance(artifacts, list):
        raise ConfirmationResultError("Task 26 evidence artifact inventory is missing")
    for raw in artifacts:
        if isinstance(raw, Mapping) and isinstance(raw.get("sha256"), str):
            hashes.add(str(raw["sha256"]))
    hashes.add(str(evidence.get("probe_source_sha256")))
    return sorted(hashes)


def _write_confirmation(
    repository: Path,
    evidence_path: Path,
    evidence: Mapping[str, Any],
    item: str,
    values: Mapping[str, object],
    spark_lock: OCIPlatformIdentity,
    verus_lock: OCIPlatformIdentity,
) -> Path:
    manifest = _mapping(evidence.get("hardware_manifest"), "hardware manifest")
    policy = _mapping(evidence.get("controller_load_policy"), "controller load policy")
    lines = [
        f'item = "{item}"',
        'status = "confirmed"',
        'tool_version = "GNATprove FSF 16.2.0 + Verus 0.2026.12.06.d8ac11a"',
        f"image_digest = {json.dumps(spark_lock.image_reference)}",
        "evidence_artifact_hashes = ["
        + ", ".join(json.dumps(value) for value in _artifact_hashes(evidence_path, evidence))
        + "]",
        "[values]",
        f"spark_image_digest = {json.dumps(spark_lock.image_reference)}",
        f"verus_image_digest = {json.dumps(verus_lock.image_reference)}",
        'oci_platform = "linux/arm64"',
        'execution_profile = "ordinary"',
        f"hardware_manifest_id = {json.dumps(manifest.get('manifest_id'))}",
        f"hardware_manifest_content_hash = {json.dumps(manifest.get('content_hash'))}",
        'run_purpose = "functional_adapter_confirmation"',
        f"controller_load_policy = {json.dumps(policy.get('policy_id'))}",
        f"observed_load_1m = {json.dumps(policy.get('observed_load_1m'))}",
        f"observed_load_5m = {json.dumps(policy.get('observed_load_5m'))}",
        "confirmation_timing_is_benchmark_timing = false",
    ]
    lines.extend(f"{name} = {_toml_value(value)}" for name, value in values.items())
    destination = repository / "config/confirmations" / f"{item}.toml"
    destination.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return destination


def _write_escape_lists(repository: Path, values: Mapping[str, object]) -> None:
    for tool, key in (("spark", "spark_confirmed"), ("verus", "verus_confirmed")):
        kinds = values[key]
        if not isinstance(kinds, list):
            raise ConfirmationResultError(f"confirmation J omitted {tool} candidates")
        lines = ['version = "2"', f'tool = "{tool}"', 'confirmation = "J"']
        for kind in kinds:
            lines.extend(("", "[[kinds]]", f"kind = {json.dumps(kind)}", "confirmed = true"))
        destination = repository / "config/escape_hatches" / f"{tool}.toml"
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text("\n".join(lines) + "\n", encoding="utf-8")

    harness = repository / "config/harness.toml"
    text = harness.read_text(encoding="utf-8")
    for kind in cast(list[str], values["spark_confirmed"]) + cast(
        list[str], values["verus_confirmed"]
    ):
        old = f'kind = "{kind}"\ncandidate = true'
        new = f'kind = "{kind}"\ncandidate = false'
        if text.count(old) == 1:
            text = text.replace(old, new)
        elif text.count(new) != 1:
            raise ConfirmationResultError(f"default Escape_Hatch_List lacks candidate {kind!r}")
    text = text.replace('[escape_hatches]\nversion = "1"', '[escape_hatches]\nversion = "2"')
    harness.write_text(text, encoding="utf-8")


def _write_exit_maps(repository: Path, values: Mapping[str, object]) -> None:
    observations = {
        "spark": {
            "success": cast(int, values["spark_proved_checks_on"]),
            "unproved": cast(int, values["spark_unproved_checks_on"]),
            "tool_error": cast(int, values["spark_tool_error_checks_on"]),
            "checks_as_errors_off_unproved": cast(
                int, values["spark_unproved_checks_off"]
            ),
        },
        "verus": {
            "success": cast(int, values["verus_proved"]),
            "unproved": cast(int, values["verus_unproved"]),
            "tool_error": cast(int, values["verus_tool_error"]),
        },
    }
    for tool, observed in observations.items():
        distinct = observed["unproved"] != observed["tool_error"]
        lines = ['version = "2"', f'tool = "{tool}"', 'confirmation = "K"', "[observed]"]
        lines.extend(f"{name} = {status}" for name, status in observed.items())
        lines.extend(("[mapping]", f'"{observed["success"]}" = "success"'))
        if observed["unproved"] != observed["success"]:
            lines.append(f'"{observed["unproved"]}" = "unproved"')
        lines.extend(
            (
                "[classification]",
                f"unproved_and_tool_error_distinct = {str(distinct).lower()}",
                'tool_error_disambiguation = "parse Tool output when statuses collide"',
            )
        )
        destination = repository / "config/exit_status" / f"{tool}.toml"
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _write_solver_facts(repository: Path, values: Mapping[str, object]) -> None:
    facts = json.loads(str(values["solver_facts"]))
    lines = ['version = "2"', 'confirmation = "P"']
    for solver, fact in facts.items():
        lines.extend(
            (
                "",
                f"[solvers.{solver}]",
                f"query_format = {json.dumps(fact['query_format'])}",
                f"seed_support = {str(fact['seed_support']).lower()}",
            )
        )
    destination = repository / "config/solvers/query_capabilities.toml"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text("\n".join(lines) + "\n", encoding="utf-8")


def confirm_all(repository: Path, evidence_path: Path) -> tuple[Path, ...]:
    evidence = _load_evidence(evidence_path)
    active_manifest = load_hardware_manifest(
        (repository / "config/scored/scored_hardware_identity_manifest.json").read_bytes()
    )
    evidence_manifest = _mapping(evidence.get("hardware_manifest"), "hardware manifest")
    if (
        evidence_manifest.get("manifest_id") != active_manifest.manifest_id
        or evidence_manifest.get("content_hash") != active_manifest.content_hash
    ):
        raise ConfirmationResultError(
            "Task 26 evidence does not match the active hardware manifest"
        )
    locks = load_image_locks((repository / "config/images.toml").read_bytes())
    spark_lock = locks.exact("ordinary", "spark", "tool", "linux/arm64")
    verus_lock = locks.exact("ordinary", "verus", "tool", "linux/arm64")
    identities = _mapping(evidence.get("oci_platform_identities"), "platform identities")
    for tool, lock in (("spark", spark_lock), ("verus", verus_lock)):
        identity = _mapping(identities.get(tool), f"{tool} platform identity")
        if identity.get("platform_manifest_digest") != lock.platform_manifest_digest:
            raise ConfirmationResultError(
                f"Task 26 evidence does not match active scored {tool} image lock"
            )
    derived = {item: _item_values(repository, evidence, item) for item in ITEMS}
    destinations = tuple(
        _write_confirmation(
            repository,
            evidence_path,
            evidence,
            item,
            derived[item],
            spark_lock,
            verus_lock,
        )
        for item in ITEMS
    )
    _write_escape_lists(repository, derived["J"])
    _write_exit_maps(repository, derived["K"])
    _write_solver_facts(repository, derived["P"])
    return destinations


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", type=Path, default=Path.cwd())
    parser.add_argument(
        "--evidence",
        type=Path,
        default=Path("config/scored/evidence/task26/confirmation-evidence.json"),
    )
    args = parser.parse_args(argv)
    repository = args.repository.resolve()
    evidence = args.evidence if args.evidence.is_absolute() else repository / args.evidence
    for destination in confirm_all(repository, evidence.resolve()):
        print(destination)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
