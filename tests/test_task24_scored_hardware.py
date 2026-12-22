"""Task 24.1 scored Apple Silicon controller and Podman ARM64 worker tests."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import replace

import pytest

from harness.cpu.cgroup import CgroupCpuError, verify_scored_capability, write_samples
from harness.development.platforms import OCIPlatformIdentity
from harness.gate.environment import EnvironmentDeclaration
from harness.gate.environment import check as environment_check
from harness.report.development import headline_records
from harness.reproduce.timing import compare_reproduction_timing
from harness.worker.comparability import classify_scored
from harness.worker.controller_probe import CommandOutput, ControllerObservation, ControllerProbe
from harness.worker.guest_probe import GuestCommandOutput, GuestObservation, GuestProbe
from harness.worker.hardware_manifest import (
    HardwareManifestError,
    PowerThermalLoadPolicy,
    ScoredHardwareIdentityManifest,
    approve_hardware_manifest,
    build_hardware_manifest,
    verify_manifest_hash,
)
from harness.worker.provider import (
    ProviderCommandOutput,
    ScoredProviderError,
    ScoredWorkerProvider,
)


def _digest(character: str) -> str:
    return "sha256:" + character * 64


def _lock() -> OCIPlatformIdentity:
    return OCIPlatformIdentity(
        execution_profile="ordinary",
        tool="verus",
        image_role="tool",
        platform="linux/arm64",
        image_reference=f"localhost/verus@{_digest('1')}",
        platform_manifest_digest=_digest("1"),
        index_digest=None,
        local_image_id_non_execution=_digest("2"),
        base_platform_manifest_digest=_digest("3"),
        input_closure_hash=_digest("4"),
        observed_versions={"tool": "verus 1", "solver": "z3 1"},
    )


def _controller(**changes: object) -> ControllerObservation:
    values: dict[str, object] = {
        "mac_model": "Mac14,7",
        "soc": "Apple M2",
        "architecture": "arm64",
        "macos_version": "15.7",
        "macos_build": "24G1",
        "ac_power": True,
        "power_mode": "automatic",
        "thermal_state": "normal",
        "load_1m": "0.25",
        "load_5m": "0.30",
        "load_15m": "0.40",
    }
    values.update(changes)
    return ControllerObservation(**values)  # type: ignore[arg-type]


def _guest(**changes: object) -> GuestObservation:
    values: dict[str, object] = {
        "podman_client_version": "5.5.0",
        "podman_server_version": "5.5.0",
        "provider": "podman-machine-libkrun",
        "provider_version": "libkrun 1.12",
        "vm_id": "scored-arm64",
        "guest_machine_id": "guest-id",
        "guest_kernel": "6.12.0",
        "guest_os": "fedora 42",
        "guest_architecture": "arm64",
        "virtualization_mode": "krun",
        "emulation_mode": "none",
        "allocated_cpu_count": 4,
        "allocated_memory_bytes": 8 * 1024**3,
        "cgroup_version": "v2",
        "cgroup_mode": "rootful",
        "delegated_cgroup_confirmed": False,
        "effective_cpuset": "0",
        "measurement_job_exclusive": True,
        "supported_oci_platforms": frozenset({"linux/arm64"}),
    }
    values.update(changes)
    return GuestObservation(**values)  # type: ignore[arg-type]


def _manifest() -> ScoredHardwareIdentityManifest:
    built = build_hardware_manifest(
        "apple-m2-podman-v1",
        _controller(),
        _guest(),
        PowerThermalLoadPolicy(True, "automatic", ("normal",), "1.00", "1.00"),
        _lock(),
        verification_cpuset=(0,),
        performance_cpuset=(0,),
        track7_cpuset=(0, 1),
    )
    approved, reference = approve_hardware_manifest(built, ("reviewer-a",))
    assert reference.content_hash == approved.content_hash
    return approved


def _bound_lock(manifest: ScoredHardwareIdentityManifest) -> OCIPlatformIdentity:
    return replace(
        _lock(),
        hardware_manifest_id=manifest.manifest_id,
        hardware_manifest_content_hash=manifest.content_hash,
    )


def _run_record() -> dict[str, object]:
    manifest = _manifest()
    lock = _bound_lock(manifest)
    return {
        "execution_profile": "ordinary",
        "timing_comparability": "benchmark-comparable",
        "hardware_manifest": {
            "manifest_id": manifest.manifest_id,
            "content_hash": manifest.content_hash,
            "review_ids": list(manifest.reviewed_by),
        },
        "controller": _controller().run_fields(),
        "worker": _guest().worker_run_fields(),
        "oci_platform_identity": {
            "platform": lock.platform,
            "platform_manifest_digest": lock.platform_manifest_digest,
            "index_digest": "not-applicable",
            "local_image_id_non_execution": lock.local_image_id_non_execution,
            "base_platform_manifest_digest": lock.base_platform_manifest_digest,
            "input_closure_hash": lock.input_closure_hash,
            "observed_versions": dict(lock.observed_versions),
        },
        "benchmark_process_os": "linux",
        "cpuset_role": "verification",
        "hardware_id": "Mac14,7/scored-arm64/guest-id",
        "run_kind": "test_vector",
        "compiler_flags": [],
        "corpus_commit": "corpus",
        "config_commit": "config",
    }


class _ControllerRunner:
    def __call__(self, argv: Sequence[str]) -> CommandOutput:
        key = tuple(argv)
        outputs = {
            ("system_profiler", "SPHardwareDataType", "-json"): json.dumps(
                {"SPHardwareDataType": [{"machine_model": "Mac14,7", "chip_type": "Apple M2"}]}
            ),
            ("sw_vers", "-productVersion"): "15.7",
            ("sw_vers", "-buildVersion"): "24G1",
            ("pmset", "-g", "batt"): "Now drawing from 'AC Power'",
            ("pmset", "-g", "custom"): " lowpowermode 0",
            ("pmset", "-g", "therm"): (
                "Note: No thermal warning level has been recorded\n"
                "Note: No performance warning level has been recorded"
            ),
        }
        return CommandOutput(0, outputs[key])


def test_controller_probe_uses_macos_sources_and_records_not_applicable_fields() -> None:
    observed = ControllerProbe(
        _ControllerRunner(), architecture=lambda: "arm64", load_average=lambda: (0.1, 0.2, 0.3)
    ).probe()
    assert observed.mac_model == "Mac14,7"
    assert observed.ac_power
    assert observed.frequency_governor == observed.smt == "not-applicable"


class _GuestRunner:
    def run_guest(self, argv: Sequence[str]) -> GuestCommandOutput:
        outputs = {
            ("uname", "-r"): "6.12.0",
            ("uname", "-m"): "aarch64",
            ("cat", "/etc/os-release"): 'ID="fedora"\nVERSION_ID="42"',
            ("cat", "/etc/machine-id"): "guest-id",
            ("getconf", "_NPROCESSORS_ONLN"): "4",
            ("cat", "/proc/meminfo"): "MemTotal:       8388608 kB",
            ("stat", "-fc", "%T", "/sys/fs/cgroup"): "cgroup2fs",
            ("podman", "info", "--format", "json"): json.dumps(
                {"host": {"cgroupVersion": "v2", "security": {"rootless": False}}}
            ),
            ("cat", "/sys/fs/cgroup/cpuset.cpus.effective"): "0",
            ("systemd-detect-virt",): "krun",
            (
                "sh",
                "-c",
                (
                    "test -d /run/harness-measurements && "
                    "find /run/harness-measurements -mindepth 1 -maxdepth 1 "
                    "-type d | wc -l || echo 0"
                ),
            ): "0",
        }
        return GuestCommandOutput(0, outputs[tuple(argv)])

    def guest_podman_info(self) -> GuestCommandOutput:
        return GuestCommandOutput(
            0,
            json.dumps({"host": {"cgroupVersion": "v2", "security": {"rootless": False}}}),
        )

    def podman_versions(self) -> tuple[str, str]:
        return "5.5.0", "5.5.0"

    def machine_identity(self) -> tuple[str, str]:
        return "scored-arm64", "libkrun 1.12"


def test_guest_probe_reads_linux_facts_through_provider_not_controller_proc() -> None:
    observed = GuestProbe(_GuestRunner()).probe()
    assert observed.guest_architecture == "arm64"
    assert observed.cgroup_version == "v2"
    assert observed.cgroup_mode == "rootful"
    assert observed.measurement_job_exclusive


def test_manifest_hash_and_approval_detect_changes_and_require_review() -> None:
    approved = _manifest()
    assert approved.approved and verify_manifest_hash(approved)
    assert approved.cpusets["track7"] == "0-1"
    changed = replace(approved, allocation={"cpu_count": 8, "memory_bytes": 8 * 1024**3})
    assert not verify_manifest_hash(changed)
    with pytest.raises(HardwareManifestError, match="reviewers"):
        approve_hardware_manifest(replace(approved, reviewed_by=(), content_hash=""), ())


def test_scored_comparability_is_exact_and_rejects_macos_process_or_emulation() -> None:
    manifest = _manifest()
    lock = _bound_lock(manifest)
    exact = classify_scored(_controller(), _guest(), manifest, lock)
    assert exact.exact_match
    macos = classify_scored(_controller(), _guest(), manifest, lock, benchmark_process_os="macos")
    assert not macos.exact_match
    assert {item.field for item in macos.mismatches} == {"benchmark_process_os"}
    emulated = classify_scored(_controller(), _guest(emulation_mode="qemu"), manifest, lock)
    assert not emulated.exact_match
    assert any(item.field == "guest.emulation_mode" for item in emulated.mismatches)


def test_environment_gate_fails_closed_and_headline_filter_requires_exact_match() -> None:
    manifest = _manifest()
    lock = _bound_lock(manifest)
    run = _run_record()
    declared = EnvironmentDeclaration(
        image_digest=lock.image_reference,
        prover_settings={},
        solver_set=(),
        compiler_flags=(),
        hardware_class="apple-silicon-podman-arm64",
        hardware_ids=frozenset(),
        corpus_commit="corpus",
        config_commit="config",
        in_source_limit_caps={},
        scored_manifest=manifest,
        scored_lock=lock,
    )
    result = environment_check(run, declared)
    assert result.result == "passed" and result.scored_hardware_exact_match
    eligible = {
        **run,
        "eligible": True,
        "environment_check": result.as_record(),
    }
    assert headline_records((eligible,)) == (eligible,)

    broken = dict(run)
    broken["benchmark_process_os"] = "macos"
    failed = environment_check(broken, declared)
    assert failed.result == "failed"
    assert any(reason.code == "scored_hardware_identity_mismatch" for reason in failed.reasons)
    assert (
        headline_records(({**eligible, "timing_comparability": "development-noncomparable"},)) == ()
    )


def test_guest_cgroup_accounting_requires_verified_cpuset_and_records_provenance() -> None:
    verify_scored_capability(
        cgroup_version="v2",
        cgroup_mode="rootful",
        delegated_enforcement_confirmed=False,
        effective_cpuset="0",
        declared_cpuset="0",
    )
    raw: dict[str, object] = {}
    write_samples(
        raw,
        1_000,
        2_000,
        guest_cgroup_id="/harness/run-1",
        fixed_cpuset="0",
        scored=True,
    )
    assert raw["cpu_accounting_method"] == "guest_cgroup_v2"
    assert raw["guest_cgroup_id"] == "/harness/run-1"
    with pytest.raises(CgroupCpuError, match="unconfirmed"):
        verify_scored_capability(
            cgroup_version="v2",
            cgroup_mode="delegated",
            delegated_enforcement_confirmed=False,
            effective_cpuset="0",
            declared_cpuset="0",
        )


def test_off_class_reproduction_keeps_delta_but_marks_timing_noncomparable() -> None:
    original = {**_run_record(), "wall_clock_ms": 100}
    reproduction = {**_run_record(), "wall_clock_ms": 105, "benchmark_process_os": "macos"}
    result = compare_reproduction_timing(
        original,
        reproduction,
        field="wall_clock_ms",
        tolerance_percent=10,
        manifest=_manifest(),
        lock=_lock(),
    )
    assert result.delta_ms == 5
    assert result.within_tolerance is None
    assert not result.comparable
    assert result.classification == "outside-hardware-class-noncomparable"
    assert "benchmark_process_os" in result.mismatch_fields


class _ProviderRunner:
    def __init__(self) -> None:
        self.reservation: str | None = None

    def __call__(self, argv: Sequence[str], stdin: bytes | None = None) -> ProviderCommandOutput:
        del stdin
        command = tuple(argv)
        if command == ("podman", "machine", "inspect", "scbench-study"):
            return ProviderCommandOutput(
                0,
                json.dumps(
                    [
                        {
                            "Name": "scbench-study",
                            "Resources": {"CPUs": 6, "Memory": 12288},
                            "State": "running",
                            "Rootful": False,
                        }
                    ]
                ).encode(),
            )
        if command == ("brew", "list", "--versions", "libkrun"):
            return ProviderCommandOutput(0, b"libkrun 1.19.8\n")
        if command[:5] == (
            "podman",
            "machine",
            "ssh",
            "scbench-study",
            "--",
        ):
            guest = command[5:]
            if guest[:2] == ("sudo", "install"):
                return ProviderCommandOutput(0)
            if guest == ("sudo", "mkdir", "/run/harness-measurements/active"):
                if self.reservation is not None:
                    return ProviderCommandOutput(1, stderr=b"File exists")
                self.reservation = "pending"
                return ProviderCommandOutput(0)
            if guest[:2] == ("sudo", "touch"):
                self.reservation = guest[-1].rsplit("/", 1)[-1]
                return ProviderCommandOutput(0)
            if guest[:3] == ("sudo", "test", "-f"):
                requested = guest[-1].rsplit("/", 1)[-1]
                return ProviderCommandOutput(0 if self.reservation == requested else 1)
            if guest[:2] == ("sudo", "rm"):
                return ProviderCommandOutput(0)
            if guest == ("sudo", "rmdir", "/run/harness-measurements/active"):
                self.reservation = None
                return ProviderCommandOutput(0)
        return ProviderCommandOutput(1, stderr=b"unexpected command")


def test_provider_reads_podman_6_machine_json_and_enforces_one_reservation() -> None:
    runner = _ProviderRunner()
    provider = ScoredWorkerProvider("scbench-study", runner=runner)
    inspection = provider.inspect_vm()
    assert inspection.cpus == 6
    assert inspection.memory_mib == 12288
    assert inspection.provider_version == "libkrun 1.19.8"

    provider.configure_measurement_exclusivity()
    provider.reserve_measurement_job("task-24.2-probe")
    with pytest.raises(ScoredProviderError, match="already reserves"):
        provider.reserve_measurement_job("second-probe")
    with pytest.raises(ScoredProviderError, match="owned by another"):
        provider.release_measurement_job("wrong-probe")
    provider.release_measurement_job("task-24.2-probe")
