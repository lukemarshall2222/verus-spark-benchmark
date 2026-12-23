"""Run Task 24 GNATprove confirmations on the approved scored worker."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any, cast

from harness.development.platforms import load_image_locks
from harness.worker.comparability import classify_scored
from harness.worker.hardware_manifest import (
    FUNCTIONAL_ADAPTER_CONFIRMATION,
    load_hardware_manifest,
)
from harness.worker.provider import ScoredWorkerProvider


class ConfirmationError(RuntimeError):
    """Raised when scored confirmation preconditions or evidence fail closed."""


def _decode_artifacts(output: Path, artifacts: Mapping[str, object]) -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    raw_root = output / "raw"
    for name, value in sorted(artifacts.items()):
        relative = PurePosixPath(name)
        if relative.is_absolute() or ".." in relative.parts or not relative.parts:
            raise ConfirmationError(f"unsafe confirmation artifact path {name!r}")
        if not isinstance(value, Mapping):
            raise ConfirmationError(f"malformed confirmation artifact {name!r}")
        encoded = value.get("base64")
        expected = value.get("sha256")
        size = value.get("size")
        if (
            not isinstance(encoded, str)
            or not isinstance(expected, str)
            or not isinstance(size, int)
        ):
            raise ConfirmationError(f"incomplete confirmation artifact {name!r}")
        try:
            data = base64.b64decode(encoded, validate=True)
        except ValueError as error:
            message = f"invalid base64 for confirmation artifact {name!r}"
            raise ConfirmationError(message) from error
        actual = hashlib.sha256(data).hexdigest()
        if actual != expected or len(data) != size:
            raise ConfirmationError(f"confirmation artifact integrity mismatch for {name!r}")
        destination = raw_root.joinpath(*relative.parts)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
        records.append(
            {"path": destination.relative_to(output).as_posix(), "sha256": actual, "size": size}
        )
    return records


def run_confirmations(
    repository: Path,
    output: Path,
    *,
    machine_name: str = "scbench-study",
) -> Path:
    """Execute the complete GNATprove probe after exact scored classification."""

    manifest_path = repository / "config/scored/scored_hardware_identity_manifest.json"
    image_path = repository / "config/images.toml"
    manifest = load_hardware_manifest(manifest_path.read_bytes())
    locks = load_image_locks(image_path.read_bytes())
    lock = locks.exact("ordinary", "spark", "tool", "linux/arm64")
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
        mismatch = [item.as_dict() for item in classification.mismatches]
        raise ConfirmationError(
            "scored Hardware_Class precondition failed: "
            + json.dumps(
                {"missing": classification.missing_facts, "mismatches": mismatch},
                sort_keys=True,
            )
        )
    cpuset = manifest.cpusets.get("verification")
    if not isinstance(cpuset, str) or not cpuset:
        raise ConfirmationError("approved manifest has no verification cpuset")
    job_id = "task24-gnatprove-confirmations"
    provider.configure_measurement_exclusivity()
    provider.reserve_measurement_job(job_id)
    try:
        raw = provider.execute_in_image(
            lock,
            ("python3", "/opt/harness/src/harness/confirm/spark_probe.py"),
            cpuset,
        )
    finally:
        provider.release_measurement_job(job_id)
    if raw.returncode != 0:
        raise ConfirmationError(
            "GNATprove confirmation probe failed: "
            + raw.stderr.decode("utf-8", errors="replace").strip()
        )
    try:
        probe = json.loads(raw.stdout)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ConfirmationError("GNATprove confirmation probe emitted malformed JSON") from error
    if not isinstance(probe, Mapping):
        raise ConfirmationError("GNATprove confirmation probe result is not an object")
    artifact_value = probe.get("artifacts")
    if not isinstance(artifact_value, Mapping):
        raise ConfirmationError("GNATprove confirmation probe omitted artifacts")
    output.mkdir(parents=True, exist_ok=True)
    artifact_records = _decode_artifacts(output, cast(Mapping[str, object], artifact_value))
    result: dict[str, Any] = {
        "schema_version": 1,
        "task": "24.4-24.10",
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
