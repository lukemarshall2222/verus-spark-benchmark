"""Task 23 development-profile provenance, locks, security, and reports."""

from __future__ import annotations

import hashlib
import io
import json
import tarfile
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from harness.confirm.runner import (
    DevelopmentConfirmationRunner,
    DevelopmentRefusal,
    DevelopmentRequest,
    require_final_confirmation_evidence,
)
from harness.development.comparability import classify
from harness.development.inputs import (
    InputValidationError,
    validate_runtime_closure,
    validate_tar_archive,
    verify_secret_input,
)
from harness.development.platforms import (
    ImageLockError,
    ImageLockSet,
    OCIPlatformIdentity,
    load_image_locks,
    render_image_locks,
    select_platform_manifest,
)
from harness.development.provider import ControllerObservation, RawRun, WorkerInspection
from harness.gate.environment import EnvironmentDeclaration
from harness.gate.environment import check as check_environment
from harness.report.development import (
    benchmark_records,
    development_confirmation_report,
    pilot_records,
)


def _digest(character: str) -> str:
    return "sha256:" + character * 64


def _lock(
    *,
    profile: str = "development_confirmation",
    platform: str = "linux/arm64",
    role: str = "tool",
    tool: str = "verus",
) -> OCIPlatformIdentity:
    return OCIPlatformIdentity(
        execution_profile=profile,
        tool=tool,
        image_role=role,
        platform=platform,
        image_reference=f"localhost/{tool}-{role}@{_digest('1')}",
        platform_manifest_digest=_digest("1"),
        index_digest=_digest("2"),
        local_image_id_non_execution=_digest("3"),
        base_platform_manifest_digest=_digest("4"),
        input_closure_hash=_digest("5"),
        observed_versions={"parser": "verus_syn fixture"},
        hardware_manifest_id="fixture-manifest" if profile == "ordinary" else None,
        hardware_manifest_content_hash="a" * 64 if profile == "ordinary" else None,
    )


def _worker(
    *, platforms: frozenset[str] = frozenset({"linux/arm64"}), emulation: str = "none"
) -> WorkerInspection:
    return WorkerInspection(
        provider="podman-machine",
        provider_version="6.2.1",
        guest_kernel="7.2.11",
        guest_os="fedora 45",
        guest_architecture="arm64",
        virtualization_mode="libkrun",
        emulation_mode=emulation,
        allocated_cpu_count=6,
        allocated_memory_bytes=12_493_799_424,
        cgroup_version="v2",
        supported_oci_platforms=platforms,
    )


def test_image_lock_round_trip_keeps_every_identity_field_distinct() -> None:
    development = _lock()
    scored = _lock(profile="ordinary", platform="linux/arm64")
    alternate = _lock(role="alternate_solver", tool="spark")
    original = ImageLockSet(2, (development, scored, alternate))
    restored = load_image_locks(render_image_locks(original).encode())
    assert {lock.key: lock for lock in restored.locks} == {
        lock.key: lock for lock in original.locks
    }
    assert restored.exact("development_confirmation", "verus", "tool", "linux/arm64") == development
    assert restored.exact("ordinary", "verus", "tool", "linux/arm64") == scored
    replacement = _lock(role="parser")
    updated = original.with_lock(replacement)
    assert scored in updated.locks
    assert replacement in updated.locks


def test_lock_rejects_config_id_fallback_and_profile_platform_mismatch() -> None:
    with pytest.raises(ImageLockError, match="local image ID"):
        OCIPlatformIdentity(
            execution_profile="development_confirmation",
            tool="verus",
            image_role="parser",
            platform="linux/arm64",
            image_reference=f"localhost/parser@{_digest('1')}",
            platform_manifest_digest=_digest("1"),
            index_digest=None,
            local_image_id_non_execution=_digest("1"),
            base_platform_manifest_digest=_digest("2"),
            input_closure_hash=_digest("3"),
            observed_versions={"parser": "1"},
        )
    locks = ImageLockSet(2, (_lock(),))
    with pytest.raises(ImageLockError, match="no exact image lock"):
        locks.exact("ordinary", "verus", "tool", "linux/amd64")


def test_raw_descriptor_selects_exact_platform_and_rejects_bad_descriptors() -> None:
    arm = _digest("a")
    amd = _digest("b")
    raw = json.dumps(
        {
            "mediaType": "application/vnd.oci.image.index.v1+json",
            "manifests": [
                {"digest": arm, "platform": {"os": "linux", "architecture": "arm64"}},
                {"digest": amd, "platform": {"os": "linux", "architecture": "amd64"}},
            ],
        },
        separators=(",", ":"),
    ).encode()
    selected, index = select_platform_manifest(raw, "linux/arm64")
    assert selected == arm
    assert index == "sha256:" + hashlib.sha256(raw).hexdigest()
    with pytest.raises(ImageLockError, match="malformed"):
        select_platform_manifest(b"not-json", "linux/arm64")
    with pytest.raises(ImageLockError, match="0 matching"):
        select_platform_manifest(raw, "linux/s390x")


def test_comparability_is_always_noncomparable_and_fails_closed() -> None:
    controller = ControllerObservation("darwin", "arm64")
    native = classify(
        controller, _worker(), _lock(), observed_versions={"parser": "verus_syn fixture"}
    )
    assert native.timing_comparability == "development-noncomparable"
    assert native.unscored and not native.eligible and not native.invalid
    emulated_lock = _lock(platform="linux/amd64")
    emulated = classify(
        controller,
        _worker(platforms=frozenset({"linux/arm64", "linux/amd64"}), emulation="qemu"),
        emulated_lock,
        observed_versions={"parser": "verus_syn fixture"},
    )
    assert emulated.timing_comparability == "development-noncomparable"
    missing = classify(controller, _worker(), _lock(), observed_versions={})
    assert missing.invalid
    assert "observed_versions.parser" in missing.missing_facts


class _Provider:
    def __init__(self) -> None:
        self.started = 0

    def inspect(self) -> WorkerInspection:
        return _worker()

    def connect(self) -> str:
        return "test-linux-worker"

    def execute_in_image(
        self, lock: OCIPlatformIdentity, argv: Sequence[str], *, stdin: bytes | None = None
    ) -> RawRun:
        self.started += 1
        assert lock.platform == "linux/arm64"
        return RawRun(("podman", *argv), 0, b"functional output", b"")


def test_restricted_harness_refuses_before_start_and_never_confirms() -> None:
    provider = _Provider()
    runner = DevelopmentConfirmationRunner(
        provider,
        ImageLockSet(2, (_lock(),)),
        controller=ControllerObservation("darwin", "arm64"),
    )
    with pytest.raises(DevelopmentRefusal, match="prohibited"):
        runner.run_experiment(
            DevelopmentRequest("bad", "performance", "verus", "tool", "linux/arm64", ("true",)),
            observed_versions={"parser": "verus_syn fixture"},
        )
    assert provider.started == 0
    result = runner.run_experiment(
        DevelopmentRequest("parser", "parser_suite", "verus", "tool", "linux/arm64", ("true",)),
        observed_versions={"parser": "verus_syn fixture"},
    )
    assert result.evidence is not None
    assert result.evidence.confirmation_status == "unconfirmed"
    assert not result.evidence.eligible
    assert result.evidence.as_record()["gate_reasons"] == [
        {"class": "unscored", "code": "development-noncomparable"}
    ]
    with pytest.raises(ValueError, match="cannot confirm"):
        require_final_confirmation_evidence(result.evidence.as_record())


def _tar(path: Path, members: list[tuple[str, bytes, str]]) -> None:
    with tarfile.open(path, "w") as archive:
        for name, content, kind in members:
            info = tarfile.TarInfo(name)
            info.size = len(content)
            if kind == "symlink":
                info.type = tarfile.SYMTYPE
                info.linkname = "target"
                info.size = 0
            archive.addfile(info, io.BytesIO(content))


def test_secret_hash_archive_and_runtime_closure_validation(tmp_path: Path) -> None:
    secret = tmp_path / "secret.tar"
    payload = b"proprietary payload"
    _tar(secret, [("bin/tool", payload, "file")])
    verified = verify_secret_input(secret, hashlib.sha256(secret.read_bytes()).hexdigest())
    assert verified.size == secret.stat().st_size
    with pytest.raises(InputValidationError, match="hash mismatch"):
        verify_secret_input(secret, "0" * 64)
    closure = validate_tar_archive(secret, {"bin/tool": hashlib.sha256(payload).hexdigest()})
    extracted = tmp_path / "runtime"
    (extracted / "bin").mkdir(parents=True)
    (extracted / "bin/tool").write_bytes(payload)
    validate_runtime_closure(extracted, closure)
    (extracted / "bin/unexpected").write_bytes(b"x")
    with pytest.raises(InputValidationError, match="unexpected runtime closure"):
        validate_runtime_closure(extracted, closure)

    unsafe = tmp_path / "unsafe.tar"
    _tar(unsafe, [("../escape", b"x", "file")])
    with pytest.raises(InputValidationError, match="unsafe archive"):
        validate_tar_archive(unsafe, {})
    linked = tmp_path / "linked.tar"
    _tar(linked, [("bin/link", b"", "symlink")])
    with pytest.raises(InputValidationError, match="not a regular"):
        validate_tar_archive(linked, {"bin/link": hashlib.sha256(b"").hexdigest()})


def test_environment_gate_compares_development_lock_without_hardware_class() -> None:
    lock = _lock()
    run = {
        "execution_profile": "development_confirmation",
        "timing_comparability": "development-noncomparable",
        "run_kind": "test_vector",
        "controller": {"operating_system": "darwin", "architecture": "arm64"},
        "worker": {
            "provider": "podman-machine",
            "provider_version": "6.2.1",
            "guest_kernel": "7.2.11",
            "guest_os": "fedora 45",
            "guest_architecture": "arm64",
            "virtualization_mode": "libkrun",
            "emulation_mode": "none",
            "allocated_cpu_count": 6,
            "allocated_memory_bytes": 12_493_799_424,
            "cgroup_version": "v2",
        },
        "oci_platform_identity": {
            "platform": lock.platform,
            "platform_manifest_digest": lock.platform_manifest_digest,
            "index_digest": lock.index_digest,
            "local_image_id_non_execution": lock.local_image_id_non_execution,
            "base_platform_manifest_digest": lock.base_platform_manifest_digest,
            "input_closure_hash": lock.input_closure_hash,
        },
        "observed_versions": dict(lock.observed_versions),
        "compiler_flags": [],
        "corpus_commit": "corpus",
        "config_commit": "config",
    }
    declaration = EnvironmentDeclaration(
        image_digest="legacy@" + _digest("9"),
        prover_settings={},
        solver_set=(),
        compiler_flags=(),
        hardware_class="scored-only",
        hardware_ids=frozenset(),
        corpus_commit="corpus",
        config_commit="config",
        in_source_limit_caps={},
        development_lock=lock,
    )
    assert check_environment(run, declaration).result == "passed"
    broken = dict(run)
    broken["timing_comparability"] = "benchmark-comparable"
    result = check_environment(broken, declaration)
    assert result.result == "failed"
    assert any(reason.code == "development_provenance" for reason in result.reasons)


def test_development_records_never_enter_benchmark_or_pilot_statistics() -> None:
    records: list[Mapping[str, object]] = [
        {"run_record_id": "ordinary-main", "execution_profile": "ordinary", "study_phase": "main"},
        {
            "run_record_id": "ordinary-pilot",
            "execution_profile": "ordinary",
            "study_phase": "pilot",
        },
        {
            "run_record_id": "development",
            "execution_profile": "development_confirmation",
            "study_phase": "pilot",
            "wall_clock_ms": 12,
            "task_outcome": "fully_verified",
            "controller": {},
            "worker": {},
            "oci_platform_identity": {},
        },
    ]
    assert [item["run_record_id"] for item in benchmark_records(records)] == [
        "ordinary-main",
        "ordinary-pilot",
    ]
    assert [item["run_record_id"] for item in pilot_records(records)] == ["ordinary-pilot"]
    report = development_confirmation_report(records)
    assert report["benchmark_statistics"] == "not-applicable"
    rows = report["rows"]
    assert isinstance(rows, list) and rows[0]["timing_comparability"] == "development-noncomparable"
