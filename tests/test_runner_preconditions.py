from __future__ import annotations

import copy
import json
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest

from harness.config.model import Config
from harness.corpus.accept import Accepted, accept_task
from harness.corpus.loader import load_corpus
from harness.development.platforms import ImageLockSet, OCIPlatformIdentity
from harness.runner.hardware import (
    HardwareAttributeCheck,
    HardwareCheckResult,
    HardwareProbe,
    check_host,
)
from harness.runner.network import (
    LinuxNamespaceNetworkProbe,
    NetworkIsolationResult,
    NetworkSnapshot,
    verify_isolation,
)
from harness.runner.podman import (
    CommandResult,
    Container,
    ImageStatus,
    Mount,
    PodmanError,
    PodmanExecutor,
)
from harness.runner.preconditions import (
    PreconditionProbes,
    RefusalReason,
    RunRequest,
    check,
    refuse,
)
from harness.worker.hardware_manifest import (
    ScoredHardwareIdentityManifest,
    approve_hardware_manifest,
)
from tests.task6_support import Extractor, Formatter, config_for, valid_task


class FakeCommandRunner:
    def __init__(self, responses: list[CommandResult]) -> None:
        self.responses = responses
        self.calls: list[tuple[tuple[str, ...], bytes | None, int | None]] = []

    def __call__(
        self,
        argv: Sequence[str],
        stdin: bytes | None = None,
        timeout_seconds: int | None = None,
    ) -> CommandResult:
        self.calls.append((tuple(argv), stdin, timeout_seconds))
        return self.responses.pop(0)


def test_podman_run_is_digest_pinned_networkless_and_rootful_for_measurements(
    tmp_path: Path,
) -> None:
    runner = FakeCommandRunner([CommandResult(0, b"ok")])
    executor = PodmanExecutor(runner=runner, rootful=True, effective_uid=lambda: 0)
    image = "registry.invalid/tool@sha256:" + "a" * 64

    result = executor.run(
        image,
        ("tool", "--version"),
        (Mount(tmp_path, "/work", read_only=True),),
        (1, 3),
        environment={"LANG": "C"},
        platform="linux/arm64",
        measurement_host=True,
    )

    assert result.stdout == b"ok"
    command = runner.calls[0][0]
    assert command[:3] == ("podman", "run", "--rm")
    assert "--network=none" in command
    assert command[command.index("--cpuset-cpus") + 1] == "1,3"
    assert image in command
    assert "ro=true" in command[command.index("--mount") + 1]


def test_podman_rejects_mutable_images_and_non_rootful_measurement_mode() -> None:
    executor = PodmanExecutor(
        runner=FakeCommandRunner([]), rootful=False, effective_uid=lambda: 501
    )
    with pytest.raises(ValueError, match="name@sha256"):
        executor.run("tool:latest", ("true",))
    image = "tool@sha256:" + "b" * 64
    with pytest.raises(PodmanError, match="rootful"):
        executor.run(image, ("true",), measurement_host=True)


def test_podman_image_presence_requires_exact_repo_digest() -> None:
    expected = "tool@sha256:" + "c" * 64
    other = "tool@sha256:" + "d" * 64
    runner = FakeCommandRunner(
        [
            CommandResult(0, json.dumps([other]).encode()),
            CommandResult(0, json.dumps([expected]).encode()),
        ]
    )
    executor = PodmanExecutor(runner=runner)

    first = executor.image_status(expected)
    second = executor.image_status(expected)

    assert not first.present
    assert first.actual_references == (other,)
    assert second.present


def test_podman_create_exec_and_cgroup_discovery(tmp_path: Path) -> None:
    image = "tool@sha256:" + "e" * 64
    runner = FakeCommandRunner(
        [
            CommandResult(0, b"container-id\n"),
            CommandResult(0, b"container-id\n"),
            CommandResult(0, b"done"),
            CommandResult(0, b"42\n"),
        ]
    )
    proc = tmp_path / "42"
    proc.mkdir()
    (proc / "cgroup").write_text("0::/machine.slice/libpod-x.scope\n")
    executor = PodmanExecutor(runner=runner, proc_root=tmp_path)

    container = executor.create(image)
    executed = executor.exec(container, ("verus", "x.rs"))
    cgroup = executor.cgroup_path(container)

    assert container == Container("container-id", image)
    assert executed.stdout == b"done"
    assert "--network=none" in runner.calls[0][0]
    assert runner.calls[2][0] == ("podman", "exec", "container-id", "verus", "x.rs")
    assert cgroup == Path("/sys/fs/cgroup/machine.slice/libpod-x.scope")


class SnapshotProbe:
    def __init__(self, snapshot: NetworkSnapshot) -> None:
        self.value = snapshot

    def snapshot(self, _container: Container | str) -> NetworkSnapshot:
        return self.value


@pytest.mark.parametrize(
    "snapshot",
    [
        NetworkSnapshot(("default via 10.0.0.1 dev eth0",), ()),
        NetworkSnapshot((), ("10.0.0.0/24 dev eth0",)),
        NetworkSnapshot((), (), ("ip command unavailable",)),
    ],
)
def test_network_isolation_fails_closed(snapshot: NetworkSnapshot) -> None:
    result = verify_isolation("container", SnapshotProbe(snapshot))
    assert not result.isolated
    assert result.refusal_message == "network could not be disabled"


def test_network_isolation_accepts_only_loopback_namespace() -> None:
    assert verify_isolation("container", SnapshotProbe(NetworkSnapshot((), ()))).isolated


def test_linux_network_probe_detects_specific_routes_and_global_addresses() -> None:
    responses = [
        CommandResult(
            0,
            json.dumps(
                [
                    {"dst": "127.0.0.0/8", "dev": "lo", "type": "local"},
                    {"dst": "10.2.0.0/16", "dev": "eth0", "type": "unicast"},
                ]
            ).encode(),
        ),
        CommandResult(
            0,
            json.dumps(
                [
                    {"ifname": "lo", "addr_info": [{"local": "127.0.0.1"}]},
                    {
                        "ifname": "eth0",
                        "addr_info": [{"local": "10.2.0.3", "scope": "global"}],
                    },
                ]
            ).encode(),
        ),
    ]
    command_runner = FakeCommandRunner(responses)
    probe = LinuxNamespaceNetworkProbe(lambda _container: 123, command_runner)

    snapshot = probe.snapshot("container")

    assert snapshot.default_routes == ()
    assert "10.2.0.0/16 dev eth0" in snapshot.reachable_non_loopback
    assert "address 10.2.0.3 on eth0" in snapshot.reachable_non_loopback
    assert command_runner.calls[0][0][:6] == (
        "nsenter",
        "--target",
        "123",
        "--net",
        "ip",
        "--json",
    )


class FakeHardwareProbe(HardwareProbe):
    def __init__(
        self,
        *,
        hardware_id: str | None = "host-a",
        cpu_model: str | None = "Example CPU",
        core_count: int | None = 8,
        governor: str | None = "performance",
        smt: bool | None = False,
    ) -> None:
        self._hardware_id = hardware_id
        self._cpu_model = cpu_model
        self._core_count = core_count
        self._governor = governor
        self._smt = smt

    def hardware_id(self) -> str | None:
        return self._hardware_id

    def cpu_model(self) -> str | None:
        return self._cpu_model

    def core_count(self) -> int | None:
        return self._core_count

    def frequency_governor(self) -> str | None:
        return self._governor

    def smt_enabled(self) -> bool | None:
        return self._smt


def configured_corpus() -> tuple[Config, Any, Any]:
    _task, repo = valid_task()
    accepted = accept_task(repo, repo.commit, Extractor(), Formatter())
    assert isinstance(accepted, Accepted)
    config = config_for(repo)

    def digest(character: str) -> str:
        return "sha256:" + character * 64

    lock = OCIPlatformIdentity(
        execution_profile="ordinary",
        tool="spark",
        image_role="tool",
        platform="linux/arm64",
        image_reference=f"spark@{digest('1')}",
        platform_manifest_digest=digest("1"),
        index_digest=None,
        local_image_id_non_execution=digest("2"),
        base_platform_manifest_digest=digest("3"),
        input_closure_hash=digest("4"),
        observed_versions={"tool": "fixture"},
    )
    candidate = ScoredHardwareIdentityManifest(
        1,
        "fixture-manifest",
        {
            "mac_model": "Mac",
            "soc": "Apple",
            "architecture": "arm64",
            "macos_version": "15",
            "macos_build": "build",
            "frequency_governor": "not-applicable",
            "smt": "not-applicable",
        },
        {
            "client_version": "1",
            "server_version": "1",
            "provider": "libkrun",
            "provider_version": "1",
        },
        {
            "vm_id": "vm",
            "machine_id": "guest",
            "kernel": "1",
            "operating_system": "linux",
            "architecture": "arm64",
            "virtualization_mode": "krun",
            "emulation_mode": "none",
        },
        {"cpu_count": 8, "memory_bytes": 8 * 1024**3},
        {"version": "v2", "mode": "rootful", "delegated_enforcement_confirmed": False},
        {"verification": "0-7", "performance": "0", "track7": "0-7"},
        {
            "ac_power_required": True,
            "power_mode": "automatic",
            "allowed_thermal_states": ["normal"],
            "maximum_load_1m": "1.00",
            "maximum_load_5m": "1.00",
        },
        "linux/arm64",
        {
            "platform_manifest_digest": digest("1"),
            "index_digest": "not-applicable",
            "base_platform_manifest_digest": digest("3"),
            "input_closure_hash": digest("4"),
            "observed_versions": {"tool": "fixture"},
        },
        (),
        "",
    )
    manifest, _ = approve_hardware_manifest(candidate, ("fixture-reviewer",))
    lock = replace(
        lock,
        hardware_manifest_id=manifest.manifest_id,
        hardware_manifest_content_hash=manifest.content_hash,
    )
    return (
        replace(
            config,
            image_locks=ImageLockSet(2, (*config.image_locks.locks, lock)),
            scored_manifest_status="approved",
            scored_hardware_manifest=manifest,
        ),
        load_corpus(repo, repo.commit),
        repo,
    )


def config_with(config: Config, mutate: Any) -> Config:
    raw = copy.deepcopy(dict(config.raw))
    mutate(raw)
    return replace(config, raw=MappingProxyType(raw))


def test_hardware_check_fails_closed_without_approved_scored_manifest() -> None:
    _task, repo = valid_task()
    config = replace(
        config_for(repo),
        scored_manifest_status="pending-approval",
        scored_hardware_manifest=None,
    )

    result = check_host(config, FakeHardwareProbe())

    assert not result.passed
    assert {item.name for item in result.failures} == {"scored_hardware_manifest"}


class ImageProbeFake:
    def __init__(self, present: bool = True, actual: tuple[str, ...] = ()) -> None:
        self.present = present
        self.actual = actual
        self.calls: list[str] = []

    def image_status(self, image: str) -> ImageStatus:
        self.calls.append(image)
        actual = self.actual or ((image,) if self.present else ())
        return ImageStatus(image, self.present, actual)


class RepoProbeFake:
    def __init__(self, changes: dict[str, tuple[str, ...]] | None = None) -> None:
        self.changes = changes or {}

    def uncommitted_changes(self, directory: str) -> tuple[str, ...]:
        return self.changes.get(directory, ())


def passing_hardware(_config: Config) -> HardwareCheckResult:
    return HardwareCheckResult(
        "test-class",
        "host-a",
        (HardwareAttributeCheck("hardware_id", ("host-a",), "host-a", True),),
    )


def base_request(repo: RepoProbeFake | None = None) -> RunRequest:
    return RunRequest(
        run_kind="verification_run",
        tool="spark",
        task_id="binary-search",
        task_version=1,
        requested_at_ms=100,
        repository=repo or RepoProbeFake(),
    )


def base_probes(image: ImageProbeFake | None = None) -> PreconditionProbes:
    return PreconditionProbes(images=image or ImageProbeFake(), hardware=passing_hardware)


def reason_codes(reasons: list[RefusalReason]) -> set[str]:
    return {reason.code for reason in reasons}


def test_valid_preconditions_have_no_refusal_reasons() -> None:
    config, corpus, _repo = configured_corpus()
    assert check(base_request(), config, corpus, probes=base_probes()) == []


def test_preconditions_report_missing_or_mismatched_image_digest() -> None:
    config, corpus, _repo = configured_corpus()
    missing_pin = replace(
        config,
        image_locks=ImageLockSet(
            2,
            tuple(
                lock
                for lock in config.image_locks.locks
                if lock.key != ("ordinary", "spark", "tool", "linux/arm64")
            ),
            config.image_locks.external_prerequisites,
        ),
    )
    assert "scored_image_lock" in reason_codes(
        check(base_request(), missing_pin, corpus, probes=base_probes())
    )

    actual = "spark@sha256:" + "9" * 64
    reasons = check(
        base_request(),
        config,
        corpus,
        probes=base_probes(ImageProbeFake(False, (actual,))),
    )
    assert reason_codes(reasons) == {"image_unavailable"}
    assert actual in reasons[0].message


def test_preconditions_report_hardware_count_and_each_mismatch() -> None:
    config, corpus, _repo = configured_corpus()
    no_class = config_with(config, lambda raw: raw.pop("hardware_class"))
    reasons = check(base_request(), no_class, corpus, probes=base_probes())
    assert "hardware_class_count" in reason_codes(reasons)

    failed = HardwareCheckResult(
        "declared-class",
        "host-x",
        (
            HardwareAttributeCheck("cpu_model", "A", "B", False),
            HardwareAttributeCheck("smt_enabled", False, True, False),
        ),
    )
    reasons = check(
        base_request(),
        config,
        corpus,
        probes=PreconditionProbes(images=ImageProbeFake(), hardware=lambda _cfg: failed),
    )
    assert reason_codes(reasons) == {"hardware_class_mismatch"}
    assert "cpu_model" in reasons[0].message
    assert "smt_enabled" in reasons[0].message


def test_reproduction_records_hardware_elsewhere_but_is_not_refused_for_it() -> None:
    config, corpus, _repo = configured_corpus()
    image = "recorded@sha256:" + "8" * 64
    request = replace(base_request(), reproduction=True, recorded_image=image)
    calls = 0

    def hardware(_cfg: Config) -> HardwareCheckResult:
        nonlocal calls
        calls += 1
        raise AssertionError("preconditions must not refuse a reproduction on hardware")

    reasons = check(
        request,
        config,
        corpus,
        probes=PreconditionProbes(images=ImageProbeFake(), hardware=hardware),
    )
    assert reasons == []
    assert calls == 0


def test_participant_invocation_skips_hardware_but_checks_limit_and_digest() -> None:
    config, corpus, _repo = configured_corpus()
    configured = config_with(
        config,
        lambda raw: (
            raw["runtime_limits"].pop("participant_invocation_ms"),
            raw["study_phases"]["participants"].update({"p1": "pilot"}),
        ),
    )
    request = replace(
        base_request(),
        participant_invocation=True,
        participant_id="p1",
    )
    image_probe = ImageProbeFake(False)
    reasons = check(
        request,
        configured,
        corpus,
        probes=PreconditionProbes(
            images=image_probe,
            hardware=lambda _cfg: (_ for _ in ()).throw(AssertionError("hardware probe called")),
        ),
    )
    assert reason_codes(reasons) == {"image_unavailable", "wall_clock_limit"}


def test_preconditions_report_limits_dirty_trees_and_supplied_settings() -> None:
    config, corpus, _repo = configured_corpus()
    configured = config_with(config, lambda raw: raw["runtime_limits"].pop("verification_run_ms"))
    request = replace(
        base_request(RepoProbeFake({"corpus": (" M corpus/x",), "config": ("?? config/y",)})),
        supplied_prover_settings={"steps": 10, "timeout": 3},
    )
    reasons = check(request, configured, corpus, probes=base_probes())

    assert reason_codes(reasons) == {
        "wall_clock_limit",
        "supplied_prover_settings",
        "uncommitted_changes",
    }
    assert sum(reason.code == "uncommitted_changes" for reason in reasons) == 2


def test_preconditions_report_missing_settings_solver_set_and_bad_z3_only() -> None:
    config, corpus, _repo = configured_corpus()
    task = corpus.current["binary-search"]
    definition = replace(
        task.definition,
        prover_settings={"spark": {"primary": "settings.toml"}},
    )
    corpus_without_settings = replace(
        corpus,
        versions={"binary-search": (replace(task, definition=definition),)},
    )
    no_solver = config_with(config, lambda raw: raw["solver_sets"]["spark"].pop("z3_only"))
    request = replace(base_request(), condition="z3_only")
    reasons = check(request, no_solver, corpus_without_settings, probes=base_probes())
    assert {"prover_settings_missing", "solver_set_missing"} <= reason_codes(reasons)

    bad_solver = config_with(
        config,
        lambda raw: raw["solver_sets"]["spark"].update({"z3_only": ["z3", "cvc5"]}),
    )
    reasons = check(request, bad_solver, corpus, probes=base_probes())
    assert reason_codes(reasons) == {"z3_only_solver_set"}


def test_preconditions_require_exactly_one_study_phase() -> None:
    config, corpus, _repo = configured_corpus()
    participant = replace(base_request(), participant_id="missing")
    reasons = check(participant, config, corpus, probes=base_probes())
    assert reason_codes(reasons) == {"study_phase"}
    assert "missing" in reasons[0].message

    overlapping = config_with(
        config,
        lambda raw: raw["study_phases"].update(
            {
                "ownerless_periods": [
                    {"start_ms": 0, "end_ms": 200, "phase": "pilot"},
                    {"start_ms": 50, "end_ms": 300, "phase": "main"},
                ]
            }
        ),
    )
    reasons = check(base_request(), overlapping, corpus, probes=base_probes())
    assert reason_codes(reasons) == {"study_phase"}
    assert "more than one period" in reasons[0].message


def test_network_failure_is_a_precondition_refusal() -> None:
    config, corpus, _repo = configured_corpus()
    request = replace(base_request(), network_container="container")
    probes = PreconditionProbes(
        images=ImageProbeFake(),
        hardware=passing_hardware,
        network=lambda _container: NetworkIsolationResult(
            False,
            default_routes=("default via 10.0.0.1",),
        ),
    )
    reasons = check(request, config, corpus, probes=probes)
    assert reason_codes(reasons) == {"network_isolation"}
    assert reasons[0].message == "network could not be disabled"


class CapturingStore:
    def __init__(self) -> None:
        self.records: list[dict[str, object]] = []

    def append(self, record: Any) -> str:
        self.records.append(dict(record))
        return str(record["record_id"])


def test_multi_reason_refusal_appends_one_entry_and_no_run_record() -> None:
    config, corpus, _repo = configured_corpus()
    request = replace(
        base_request(RepoProbeFake({"corpus": (" M corpus/task.toml",)})),
        supplied_prover_settings={"steps": 1},
        participant_id="unknown",
        network_container="container",
    )
    probes = PreconditionProbes(
        images=ImageProbeFake(False),
        hardware=lambda _cfg: HardwareCheckResult(
            "class", "bad-host", (HardwareAttributeCheck("core_count", 8, 4, False),)
        ),
        network=lambda _container: NetworkIsolationResult(False, errors=("probe failed",)),
    )
    reasons = check(request, config, corpus, probes=probes)
    store = CapturingStore()

    entry = refuse(request, reasons, store, now_ms=1234)

    assert len(reasons) >= 5
    assert entry.RECORD_TYPE == "refusal_entry"
    assert len(store.records) == 1
    assert store.records[0]["record_type"] == "refusal_entry"
    assert store.records[0]["refusal_time"] == 1234
    assert len(store.records[0]["reasons"]) == len(reasons)  # type: ignore[arg-type]
    assert all(record["record_type"] != "run_record" for record in store.records)
