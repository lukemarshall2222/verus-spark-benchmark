"""Run Task 26 cross-Tool confirmations on the approved scored worker."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, cast

from harness.confirm.scored import ConfirmationError, _decode_artifacts
from harness.development.platforms import OCIPlatformIdentity, load_image_locks
from harness.worker.comparability import classify_scored
from harness.worker.hardware_manifest import (
    FUNCTIONAL_ADAPTER_CONFIRMATION,
    load_hardware_manifest,
)
from harness.worker.provider import ScoredWorkerProvider


def _fixture_files(repository: Path) -> dict[str, str]:
    roots = (repository / "tests/fixtures/tasks/sources", repository / "corpus/tasks")
    result: dict[str, str] = {}
    for root in roots:
        if not root.exists():
            continue
        for path in sorted(root.rglob("*")):
            if path.is_file() and path.suffix in {".adb", ".ads", ".rs"}:
                result[path.relative_to(repository).as_posix()] = path.read_text(encoding="utf-8")
    if not result:
        raise ConfirmationError("Task 26 found no formatter/parser fixture inputs")
    return result


def _probe_script(repository: Path) -> tuple[bytes, str]:
    path = repository / "src/harness/confirm/cross_tool_probe.py"
    source = path.read_text(encoding="utf-8")
    fixture_marker = 'FIXTURE_FILES: dict[str, str] = globals().get("FIXTURE_FILES", {})'
    helper_marker = 'ADA_HELPER_SOURCE: str = globals().get("ADA_HELPER_SOURCE", "")'
    if source.count(fixture_marker) != 1 or source.count(helper_marker) != 1:
        raise ConfirmationError("Task 26 probe injection marker is missing or duplicated")
    payload = json.dumps(_fixture_files(repository), sort_keys=True, separators=(",", ":"))
    helper_source = (repository / "src/harness/parsers/ada_lal.py").read_text(encoding="utf-8")
    script = source.replace(
        fixture_marker, f"FIXTURE_FILES: dict[str, str] = json.loads({payload!r})"
    ).replace(helper_marker, f"ADA_HELPER_SOURCE: str = {helper_source!r}")
    data = script.encode("utf-8")
    return data, hashlib.sha256(data).hexdigest()


def _run_probe(
    provider: ScoredWorkerProvider,
    lock: OCIPlatformIdentity,
    cpuset: str,
    script: bytes,
    tool: str,
) -> Mapping[str, object]:
    bootstrap = (
        "import sys; code=sys.stdin.buffer.read(); "
        "scope={'__name__':'__main__'}; "
        "exec(compile(code,'cross_tool_probe.py','exec'),scope)"
    )
    raw = provider.execute_in_image(
        lock,
        ("python3", "-c", bootstrap, tool),
        cpuset,
        stdin=script,
    )
    if raw.returncode != 0:
        raise ConfirmationError(
            f"Task 26 {tool} probe failed: " + raw.stderr.decode("utf-8", errors="replace").strip()
        )
    try:
        value = json.loads(raw.stdout)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ConfirmationError(f"Task 26 {tool} probe emitted malformed JSON") from error
    if not isinstance(value, Mapping):
        raise ConfirmationError(f"Task 26 {tool} probe result is not an object")
    if value.get("tool") != tool or value.get("architecture") not in {"aarch64", "arm64"}:
        raise ConfirmationError(f"Task 26 {tool} probe has contradictory identity")
    return cast(Mapping[str, object], value)


def _identity(lock: OCIPlatformIdentity) -> dict[str, object]:
    return {
        "platform": lock.platform,
        "platform_manifest_digest": lock.platform_manifest_digest,
        "index_digest": lock.index_digest or "not-applicable",
        "local_image_id_non_execution": lock.local_image_id_non_execution,
        "base_platform_manifest_digest": lock.base_platform_manifest_digest,
        "input_closure_hash": lock.input_closure_hash,
        "observed_versions": dict(lock.observed_versions),
    }


def run_confirmations(
    repository: Path,
    output: Path,
    *,
    machine_name: str = "scbench-study",
) -> Path:
    """Execute all I/J/K/L/M/P probes after exact cross-Tool classification."""

    manifest = load_hardware_manifest(
        (repository / "config/scored/scored_hardware_identity_manifest.json").read_bytes()
    )
    locks = load_image_locks((repository / "config/images.toml").read_bytes())
    selected = {
        tool: locks.exact("ordinary", tool, "tool", "linux/arm64") for tool in ("spark", "verus")
    }
    provider = ScoredWorkerProvider(machine_name)
    controller = provider.inspect_controller()
    guest = provider.inspect_guest()
    failures: dict[str, object] = {}
    for tool, lock in selected.items():
        classification = classify_scored(
            controller,
            guest,
            manifest,
            lock,
            run_purpose=FUNCTIONAL_ADAPTER_CONFIRMATION,
        )
        if not classification.exact_match:
            failures[tool] = {
                "missing": classification.missing_facts,
                "mismatches": [item.as_dict() for item in classification.mismatches],
            }
    if failures:
        raise ConfirmationError(
            "Task 26 scored Hardware_Class precondition failed: "
            + json.dumps(failures, sort_keys=True)
        )
    cpuset = manifest.cpusets.get("verification")
    if not isinstance(cpuset, str) or not cpuset:
        raise ConfirmationError("approved manifest has no verification cpuset")
    script, script_hash = _probe_script(repository)
    provider.configure_measurement_exclusivity()
    job_id = "task26-cross-tool-confirmations"
    provider.reserve_measurement_job(job_id)
    try:
        probes = {
            tool: _run_probe(provider, lock, cpuset, script, tool)
            for tool, lock in selected.items()
        }
    finally:
        provider.release_measurement_job(job_id)

    output.mkdir(parents=True, exist_ok=True)
    artifact_records: list[dict[str, object]] = []
    for tool, probe in probes.items():
        artifacts = probe.get("artifacts")
        if not isinstance(artifacts, Mapping):
            raise ConfirmationError(f"Task 26 {tool} probe omitted artifacts")
        prefixed = {f"{tool}/{name}": value for name, value in artifacts.items()}
        artifact_records.extend(_decode_artifacts(output, cast(Mapping[str, object], prefixed)))
    load_policy_id, load_policy = manifest.load_policy(FUNCTIONAL_ADAPTER_CONFIRMATION)
    result: dict[str, Any] = {
        "schema_version": 2,
        "task": "26.1-26.6",
        "execution_profile": "ordinary",
        "run_purpose": FUNCTIONAL_ADAPTER_CONFIRMATION,
        "controller_load_policy": {
            "policy_id": load_policy_id,
            "maximum_load_1m": load_policy["maximum_load_1m"],
            "maximum_load_5m": load_policy["maximum_load_5m"],
            "observed_load_1m": controller.load_1m,
            "observed_load_5m": controller.load_5m,
            "confirmation_only": True,
        },
        "timing_comparability": "benchmark-comparable",
        "timing_use": "functional-adapter-confirmation-only",
        "benchmark_timing": False,
        "eligible_confirmation_evidence": True,
        "probe_source_sha256": script_hash,
        "hardware_manifest": {
            "manifest_id": manifest.manifest_id,
            "content_hash": manifest.content_hash,
            "reviewed_by": list(manifest.reviewed_by),
        },
        "controller": controller.run_fields(),
        "worker": guest.worker_run_fields(),
        "oci_platform_identities": {tool: _identity(lock) for tool, lock in selected.items()},
        "probes": {
            tool: {key: value for key, value in probe.items() if key != "artifacts"}
            for tool, probe in probes.items()
        },
        "artifacts": sorted(artifact_records, key=lambda value: str(value["path"])),
    }
    destination = output / "confirmation-evidence.json"
    destination.write_text(
        json.dumps(result, sort_keys=True, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    return destination


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", type=Path, default=Path.cwd())
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--machine", default="scbench-study")
    args = parser.parse_args(argv)
    destination = run_confirmations(
        args.repository.resolve(), args.output.resolve(), machine_name=args.machine
    )
    print(destination)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
