"""Selection rules for isolated development-confirmation reporting."""

from __future__ import annotations

from collections.abc import Iterable, Mapping


def benchmark_records(records: Iterable[Mapping[str, object]]) -> tuple[Mapping[str, object], ...]:
    """Filter development evidence before any benchmark table or statistic."""
    return tuple(record for record in records if record.get("execution_profile") == "ordinary")


def headline_records(records: Iterable[Mapping[str, object]]) -> tuple[Mapping[str, object], ...]:
    """Select only eligible exact-match ordinary records for Headline_Results."""

    selected: list[Mapping[str, object]] = []
    for record in benchmark_records(records):
        if record.get("timing_comparability") != "benchmark-comparable":
            continue
        if record.get("eligible") is not True:
            continue
        identity = record.get("oci_platform_identity")
        if not isinstance(identity, Mapping) or identity.get("platform") != "linux/arm64":
            continue
        environment = record.get("environment_check")
        if not isinstance(environment, Mapping):
            gate = record.get("current_gate_decision")
            checks = gate.get("checks") if isinstance(gate, Mapping) else None
            environment = checks.get("environment") if isinstance(checks, Mapping) else None
        if not isinstance(environment, Mapping) or environment.get("result") != "passed":
            continue
        if environment.get("scored_hardware_exact_match") is not True:
            continue
        selected.append(record)
    return tuple(selected)


def pilot_records(records: Iterable[Mapping[str, object]]) -> tuple[Mapping[str, object], ...]:
    return tuple(
        record for record in benchmark_records(records) if record.get("study_phase") == "pilot"
    )


def development_confirmation_report(
    records: Iterable[Mapping[str, object]],
) -> dict[str, object]:
    selected = tuple(
        record
        for record in records
        if record.get("execution_profile") == "development_confirmation"
    )
    rows = []
    for record in selected:
        rows.append(
            {
                "item": record.get("item", record.get("run_record_id")),
                "functional_outcome": record.get("task_outcome", record.get("returncode")),
                "provenance": {
                    "controller": record.get("controller"),
                    "worker": record.get("worker"),
                    "oci_platform_identity": record.get("oci_platform_identity"),
                },
                "artifact_references": record.get("artifact_references", []),
                "timing": record.get("times", {"wall_clock_ms": record.get("wall_clock_ms")}),
                "timing_comparability": "development-noncomparable",
                "external_prerequisite": record.get("external_prerequisite"),
            }
        )
    return {
        "report_kind": "development-confirmation",
        "benchmark_statistics": "not-applicable",
        "rows": rows,
    }
