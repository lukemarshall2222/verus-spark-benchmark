"""Task 24.3 scored native ARM64 image closure and lock tests."""

from __future__ import annotations

import hashlib
import io
import json
import tarfile
from pathlib import Path

import pytest
from scripts.pin_images import _secret_input, _validated_secret_mounts, main

from harness.development.platforms import (
    ExternalPrerequisite,
    ImageLockError,
    ImageLockSet,
    OCIPlatformIdentity,
    load_image_locks,
    render_image_locks,
)
from harness.worker.platforms import select_scored_image_lock


def _digest(character: str) -> str:
    return "sha256:" + character * 64


def _scored_lock() -> OCIPlatformIdentity:
    return OCIPlatformIdentity(
        execution_profile="ordinary",
        tool="verus",
        image_role="parser",
        platform="linux/arm64",
        image_reference=f"localhost/verus-parser@{_digest('1')}",
        platform_manifest_digest=_digest("1"),
        index_digest=None,
        local_image_id_non_execution=_digest("2"),
        base_platform_manifest_digest=_digest("3"),
        input_closure_hash=_digest("4"),
        observed_versions={
            "compiler": "rustc fixture",
            "parser": "verus-syn-helper fixture",
        },
        hardware_manifest_id="scored-hardware-v1",
        hardware_manifest_content_hash="5" * 64,
    )


def _blocked() -> ExternalPrerequisite:
    return ExternalPrerequisite(
        case_id="task24.3-verus-tool-linux-arm64",
        execution_profile="ordinary",
        image_role="tool",
        tool="verus",
        platform="linux/arm64",
        closure="Verus verifier, formatter, Rust compiler, parser helper, and pinned Z3",
        prerequisite="A hash-declared native ARM64 Verus distribution is unavailable",
        required_inputs=(
            "VERUS_BASE platform-manifest digest",
            "Verus distribution SHA-256",
            "verus/verusfmt/rustc/Z3 version declarations",
        ),
        sources=("researcher-supplied verified Verus release archive",),
        hardware_manifest_id="scored-hardware-v1",
        hardware_manifest_content_hash="5" * 64,
    )


def test_scored_lock_round_trip_preserves_manifest_and_identity_fields() -> None:
    original = ImageLockSet(2, (_scored_lock(),), (_blocked(),))
    restored = load_image_locks(render_image_locks(original).encode())
    assert restored == original
    selected = select_scored_image_lock(restored, "verus", "parser")
    assert selected.platform_manifest_digest == _digest("1")
    assert selected.local_image_id_non_execution == _digest("2")
    assert selected.hardware_manifest_id == "scored-hardware-v1"


def test_materialized_lock_removes_matching_external_prerequisite() -> None:
    candidate = _scored_lock()
    blocker = ExternalPrerequisite(
        case_id="task24.3-verus-parser-linux-arm64",
        execution_profile="ordinary",
        image_role="parser",
        tool="verus",
        platform="linux/arm64",
        closure="Verus parser closure",
        prerequisite="verified release input unavailable",
        required_inputs=("archive SHA-256",),
        sources=("verified public release",),
        hardware_manifest_id="scored-hardware-v1",
        hardware_manifest_content_hash="5" * 64,
    )
    updated = ImageLockSet(2, (), (blocker,)).with_lock(candidate)
    assert updated.locks == (candidate,)
    assert updated.external_prerequisites == ()


def test_scored_lock_and_blocker_require_approved_hardware_reference() -> None:
    missing_reference = OCIPlatformIdentity(
        execution_profile="ordinary",
        tool="verus",
        image_role="parser",
        platform="linux/arm64",
        image_reference=f"localhost/verus-parser@{_digest('1')}",
        platform_manifest_digest=_digest("1"),
        index_digest=None,
        local_image_id_non_execution=_digest("2"),
        base_platform_manifest_digest=_digest("3"),
        input_closure_hash=_digest("4"),
        observed_versions={"parser": "fixture"},
    )
    with pytest.raises(ImageLockError, match="hardware_manifest_id"):
        ImageLockSet(2, (missing_reference,))
    with pytest.raises(ImageLockError, match="sources"):
        ExternalPrerequisite(
            case_id="blocked",
            execution_profile="ordinary",
            image_role="tool",
            tool="spark",
            platform="linux/arm64",
            closure="SPARK closure",
            prerequisite="licensed input unavailable",
            required_inputs=("archive SHA-256",),
            sources=(),
            hardware_manifest_id="scored-hardware-v1",
            hardware_manifest_content_hash="5" * 64,
        )


def test_ordinary_cli_requires_native_arm64_and_approved_manifest() -> None:
    with pytest.raises(SystemExit, match="native linux/arm64"):
        main(
            [
                "--profile",
                "ordinary",
                "--platform",
                "linux/amd64",
                "--image",
                "verus_parser",
            ]
        )
    with pytest.raises(SystemExit, match="--hardware-manifest"):
        main(
            [
                "--profile",
                "ordinary",
                "--platform",
                "linux/arm64",
                "--image",
                "verus_parser",
            ]
        )


def test_secret_input_is_hash_verified_and_archive_validated_before_mount(
    tmp_path: Path,
) -> None:
    archive_path = tmp_path / "input.tar"
    payload = b"verified proprietary input"
    with tarfile.open(archive_path, "w") as archive:
        info = tarfile.TarInfo("bin/tool")
        info.size = len(payload)
        archive.addfile(info, io.BytesIO(payload))
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(
        json.dumps({"bin/tool": hashlib.sha256(payload).hexdigest()}), encoding="utf-8"
    )
    archive_hash = hashlib.sha256(archive_path.read_bytes()).hexdigest()
    spec = _secret_input(f"spark_payload={archive_path},{archive_hash},{manifest_path}")
    assert _validated_secret_mounts((spec,), root=tmp_path) == (
        ("--secret", f"id=spark_payload,src={archive_path}"),
    )

    unsafe_manifest = tmp_path / "unsafe.json"
    unsafe_manifest.write_text(json.dumps({"../escape": "0" * 64}), encoding="utf-8")
    unsafe = _secret_input(f"spark_payload={archive_path},{archive_hash},{unsafe_manifest}")
    with pytest.raises(ValueError, match="unsafe or duplicate"):
        _validated_secret_mounts((unsafe,), root=tmp_path)
