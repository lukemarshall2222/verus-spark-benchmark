"""Run Task 25 Verus confirmations on the approved scored worker."""

from __future__ import annotations

import argparse
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, cast

from harness.confirm.scored import ConfirmationError, _decode_artifacts
from harness.development.platforms import load_image_locks
from harness.worker.comparability import classify_scored
from harness.worker.hardware_manifest import (
    FUNCTIONAL_ADAPTER_CONFIRMATION,
    load_hardware_manifest,
)
from harness.worker.provider import ScoredWorkerProvider


def run_confirmations(
    repository: Path,
    output: Path,
    *,
    machine_name: str = "scbench-study",
) -> Path:
    """Execute the complete Verus probe after exact scored classification."""

    manifest = load_hardware_manifest(
        (repository / "config/scored/scored_hardware_identity_manifest.json").read_bytes()
    )
    locks = load_image_locks((repository / "config/images.toml").read_bytes())
    lock = locks.exact("ordinary", "verus", "tool", "linux/arm64")
    provider = ScoredWorkerProvider(machine_name)
    controller = provider.inspect_controller()
    guest = provider.inspect_guest()
    classification = classify_scored(
        controller,
        guest,
        manifest,
        lock,
        run_purpose=FUNCTIONAL_ADAPTER_CONFIRMATION,
    )
    if not classification.exact_match:
        raise ConfirmationError(
            "scored Hardware_Class precondition failed: "
            + json.dumps(
                {
                    "missing": classification.missing_facts,
                    "mismatches": [item.as_dict() for item in classification.mismatches],
                },
                sort_keys=True,
            )
        )
    cpuset = manifest.cpusets.get("verification")
    if not isinstance(cpuset, str) or not cpuset:
        raise ConfirmationError("approved manifest has no verification cpuset")
    job_id = "task25-verus-confirmations"
    provider.configure_measurement_exclusivity()
    provider.reserve_measurement_job(job_id)
    try:
        raw = provider.execute_in_image(
            lock,
            ("python3", "/opt/harness/src/harness/confirm/verus_probe.py"),
            cpuset,
        )
    finally:
        provider.release_measurement_job(job_id)
    if raw.returncode != 0:
        raise ConfirmationError(
            "Verus confirmation probe failed: "
            + raw.stderr.decode("utf-8", errors="replace").strip()
        )
    try:
        probe = json.loads(raw.stdout)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ConfirmationError("Verus confirmation probe emitted malformed JSON") from error
    if not isinstance(probe, Mapping):
        raise ConfirmationError("Verus confirmation probe result is not an object")
    artifact_value = probe.get("artifacts")
    if not isinstance(artifact_value, Mapping):
        raise ConfirmationError("Verus confirmation probe omitted artifacts")
    output.mkdir(parents=True, exist_ok=True)
    artifact_records = _decode_artifacts(output, cast(Mapping[str, object], artifact_value))
    result: dict[str, Any] = {
        "schema_version": 1,
        "task": "25.1-25.5",
        "execution_profile": "ordinary",
        "timing_comparability": "benchmark-comparable",
        "eligible_confirmation_evidence": True,
        "hardware_manifest": {
            "manifest_id": manifest.manifest_id,
            "content_hash": manifest.content_hash,
            "reviewed_by": list(manifest.reviewed_by),
        },
        "controller": controller.run_fields(),
        "worker": guest.worker_run_fields(),
        "oci_platform_identity": {
            "platform": lock.platform,
            "platform_manifest_digest": lock.platform_manifest_digest,
            "index_digest": lock.index_digest or "not-applicable",
            "local_image_id_non_execution": lock.local_image_id_non_execution,
            "base_platform_manifest_digest": lock.base_platform_manifest_digest,
            "input_closure_hash": lock.input_closure_hash,
            "observed_versions": dict(lock.observed_versions),
        },
        "probe": {key: value for key, value in probe.items() if key != "artifacts"},
        "artifacts": artifact_records,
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
