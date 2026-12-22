from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from types import MappingProxyType
from typing import Any, cast

import pytest

from harness.adapters.base import ToolRunResult, VersionInfo
from harness.canonical import CanonicalValue
from harness.config.model import Config
from harness.corpus.accept import Accepted, accept_task
from harness.corpus.loader import load_corpus
from harness.corpus.model import AcceptedTaskVersion
from harness.development.platforms import ImageLockSet, OCIPlatformIdentity
from harness.metrics.collect import SolutionInputs
from harness.records import InvocationRecord, RunRecord
from harness.runner.assemble import (
    TerminationFacts,
    goal_results_state,
    termination_cause,
)
from harness.runner.conditions import (
    EligibleRun,
    ExpressibilityState,
    HardwareClassApproval,
    PairedConditionRequest,
    rerun_for_hardware_change,
    run_paired_z3_only,
    track7_single_tool,
)
from harness.runner.execution import PreparedRun, VerificationExecution
from harness.runner.hardware import HardwareAttributeCheck, HardwareCheckResult
from harness.runner.invocation import (
    ParticipantInvocationServices,
    run_participant_invocation,
)
from harness.runner.journal import StartedRun, StartedRunJournal, recover_started_runs
from harness.runner.podman import ImageStatus
from harness.runner.preconditions import PreconditionProbes
from harness.runner.test_vectors import (
    BuildExecution,
    ProgramExecution,
    run_test_vectors,
)
from harness.runner.test_vectors import StressTestCase as RunnerStressTestCase
from harness.runner.test_vectors import TestVectorCase as RunnerTestVectorCase
from harness.runner.test_vectors import TestVectorServices as RunnerTestVectorServices
from harness.runner.test_vectors import TestVectorTarget as RunnerTestVectorTarget
from harness.runner.verification import VerificationRunServices, run_verification
from harness.store.errors import DuplicateRecordError
from harness.worker.hardware_manifest import (
    ScoredHardwareIdentityManifest,
    approve_hardware_manifest,
)
from tests.task6_support import Extractor, Formatter, MemoryRepo, config_for, valid_task


class Repository(MemoryRepo):
    def uncommitted_changes(self, directory: str) -> tuple[str, ...]:
        del directory
        return ()


class Store:
    def __init__(self) -> None:
        self.records: list[dict[str, object]] = []

    def append(self, record: Mapping[str, object]) -> str:
        value = dict(record)
        self.records.append(value)
        return str(value["record_id"])


class Archive:
    def __init__(self, expected: tuple[str, ...] = ()) -> None:
        self.expected = expected
        self.values: list[tuple[str, str, bytes]] = []

    def store(self, run_id: str, kind: str, data: bytes) -> object:
        self.values.append((run_id, kind, data))
        return object()

    def missing_expected_kinds(
        self, tool: str, run_kind: str, stored: Sequence[str]
    ) -> tuple[str, ...]:
        del tool, run_kind
        return tuple(item for item in self.expected if item not in stored)


class Environment:
    def __init__(self, *, isolated: bool = True, empty: bool = True) -> None:
        self.isolated = isolated
        self.empty = empty
        self.closed = 0

    def prepare(self, **kwargs: object) -> PreparedRun:
        return PreparedRun(
            "/work",
            str(kwargs["image_digest"]),
            self.isolated,
            self.empty,
            project_file="project.gpr",
            source_file="main.rs",
        )

    def close(self, prepared: PreparedRun) -> None:
        del prepared
        self.closed += 1


class Clock:
    def __init__(self, *values: int) -> None:
        self.values = list(values)
        self.last = values[-1] if values else 0

    def now_ms(self) -> int:
        if self.values:
            self.last = self.values.pop(0)
        else:
            self.last += 1
        return self.last


class ImageProbe:
    def image_status(self, image: str) -> ImageStatus:
        return ImageStatus(image, True, (image,))


def passing_hardware(_config: Config) -> HardwareCheckResult:
    return HardwareCheckResult(
        "class",
        "host",
        (HardwareAttributeCheck("hardware_id", ("host",), "host", True),),
    )


def probes() -> PreconditionProbes:
    return PreconditionProbes(images=ImageProbe(), hardware=passing_hardware)


def scored_config(config: Config) -> Config:
    def digest(character: str) -> str:
        return "sha256:" + character * 64

    lock = OCIPlatformIdentity(
        "ordinary",
        "spark",
        "tool",
        "linux/arm64",
        f"spark@{digest('1')}",
        digest("1"),
        None,
        digest("2"),
        digest("3"),
        digest("4"),
        {"tool": "fixture"},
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
    return replace(
        config,
        image_locks=ImageLockSet(2, (*config.image_locks.locks, lock)),
        scored_manifest_status="approved",
        scored_hardware_manifest=manifest,
    )


def fixture() -> tuple[Config, Any, AcceptedTaskVersion, Repository]:
    _task, original = valid_task()
    repo = Repository()
    repo.files = dict(original.files)
    repo.tags = dict(original.tags)
    repo.commit = original.commit
    accepted = accept_task(repo, repo.commit, Extractor(), Formatter())
    assert isinstance(accepted, Accepted)
    corpus = load_corpus(repo, repo.commit)
    config = scored_config(config_for(repo))
    raw = copy.deepcopy(dict(config.raw))
    raw["study_phases"]["participants"]["p1"] = "pilot"
    config = replace(config, raw=MappingProxyType(raw))
    loaded_task = corpus.current[accepted.task_id]
    return config, corpus, loaded_task, repo


class VerificationBackend:
    def __init__(
        self,
        *,
        goal_count: int | None = 1,
        exit_class: str = "success",
        timed_out: bool = False,
        artifacts: Mapping[str, bytes | Sequence[bytes]] | None = None,
    ) -> None:
        self.goal_count = goal_count
        self.exit_class = exit_class
        self.timed_out = timed_out
        self.artifacts = artifacts or {
            "gnatprove.out": b"summary",
            "spark_files": (b"{}",),
            "tool_log": b"log",
        }
        self.calls = 0

    def execute(self, **kwargs: object) -> VerificationExecution:
        self.calls += 1
        del kwargs
        result = ToolRunResult(
            "spark",
            ("gnatprove",),
            b"stdout",
            b"stderr",
            0 if self.exit_class == "success" else 2,
            self.exit_class,
            self.artifacts,
        )
        return VerificationExecution(
            result,
            self.goal_count,
            wall_clock_exceeded=self.timed_out,
            raw_timing=b"{}",
        )

    def effective_settings(self, workdir: str) -> Mapping[str, object]:
        del workdir
        return {"steps": 100}

    def versions(self, image: str) -> VersionInfo:
        del image
        return VersionInfo("spark", "1", {"gnat": "1"}, {"z3": "1"})

    def captured_queries(self, result: ToolRunResult) -> Mapping[str, bytes | Sequence[bytes]]:
        del result
        return {}


def metrics(
    artifacts: Mapping[str, bytes | Sequence[bytes]],
    solution: SolutionInputs,
    config: object,
    tool: str,
    cause: str,
    solver_set: tuple[str, ...],
) -> Mapping[str, CanonicalValue]:
    del artifacts, solution, config, tool, cause, solver_set
    return {
        "task_outcome": {"outcome": "fully_verified", "zero_goal_attention": False},
        "markers": {
            "outcome": [],
            "timing": [],
            "line_count": [],
            "escape_hatch": [],
            "environment": [],
            "artifact": [],
        },
        "metric_collector_version": "test",
    }


def test_verification_archives_collects_and_appends_once_after_artifact_marker(
    tmp_path: Path,
) -> None:
    config, corpus, accepted, repo = fixture()
    store = Store()
    archive = Archive(expected=("gnatprove.out", "missing-kind"))
    journal = StartedRunJournal(tmp_path / "journal")
    backend = VerificationBackend()
    paired: list[str] = []
    services = VerificationRunServices(
        config,
        corpus,
        repo,
        store,
        archive,
        journal,
        Environment(),
        backend,
        metrics,
        {"main.adb": b"procedure Main is begin null; end Main;"},
        SolutionInputs({"main.adb": b"procedure Main is begin null; end Main;"}),
        participant_id="p1",
        precondition_probes=probes(),
        clock=Clock(10, 20, 30),
        paired_condition_callback=lambda run: paired.append(run.record_id),
    )

    record = run_verification(
        accepted,
        "spark",
        "primary",
        "solution-commit",
        repo.commit,
        repo.commit,
        "pilot",
        services=services,
    )

    assert isinstance(record, RunRecord)
    assert backend.calls == 1
    assert paired == [record.record_id]
    assert len(store.records) == 1
    assert store.records[0]["record_type"] == "run_record"
    assert store.records[0]["goal_results_state"] == "has_results"
    assert store.records[0]["incompleteness_markers"] == [
        {"kind": "artifact-incomplete", "details": ["missing-kind"]}
    ]
    assert journal.entries() == ()
    assert {item[1] for item in archive.values} >= {
        "gnatprove.out",
        "spark_files",
        "tool_log",
        "stdout",
        "stderr",
        "raw_timing",
    }


@pytest.mark.parametrize(
    ("facts", "expected"),
    [
        (TerminationFacts(True, True, 9, 2, "error"), "runner_interruption"),
        (TerminationFacts(False, True, 9, 2, "error"), "wall_clock_limit_exceeded"),
        (TerminationFacts(False, False, 9, 0, "success"), "abnormal_termination"),
        (TerminationFacts(False, False, None, 2, "error"), "abnormal_termination"),
        (TerminationFacts(False, False, None, 0, "success"), "completed"),
        (TerminationFacts(False, False, None, 1, "unproved"), "completed"),
    ],
)
def test_termination_cause_priority(facts: TerminationFacts, expected: str) -> None:
    assert termination_cause(facts) == expected


def test_goal_state_distinguishes_no_results_zero_goals_and_partial_results() -> None:
    assert goal_results_state(None, "completed") == "no_results"
    assert goal_results_state(0, "completed") == "has_results"
    assert goal_results_state(2, "wall_clock_limit_exceeded") == "partial"
    assert goal_results_state(0, "wall_clock_limit_exceeded") == "has_results"


def test_started_run_recovery_appends_interruption_once_and_clears_journal(
    tmp_path: Path,
) -> None:
    journal = StartedRunJournal(tmp_path / "journal")
    journal.start(
        StartedRun(
            "018f0000-0000-7000-8000-000000000001",
            "verification",
            10,
            {"task_id": "t", "start_timestamp": 10},
        )
    )
    store = Store()

    assert recover_started_runs(journal, store) == ("018f0000-0000-7000-8000-000000000001",)
    assert store.records[0]["end_timestamp"] == "not available"
    assert store.records[0]["termination_cause"] == "runner_interruption"
    assert journal.entries() == ()


class DuplicateStore(Store):
    def append(self, record: Mapping[str, object]) -> str:
        del record
        raise DuplicateRecordError("already present")


def test_recovery_clears_journal_when_store_rejects_duplicate(tmp_path: Path) -> None:
    journal = StartedRunJournal(tmp_path / "journal")
    entry = StartedRun(
        "018f0000-0000-7000-8000-000000000002",
        "verification",
        10,
        {"task_id": "t", "start_timestamp": 10},
    )
    journal.start(entry)
    assert recover_started_runs(journal, DuplicateStore()) == ()
    assert journal.entries() == ()


class InvocationBackend:
    def execute_invocation(self, **kwargs: object) -> VerificationExecution:
        del kwargs
        result = ToolRunResult(
            "spark",
            ("gnatprove",),
            b"0123456789",
            b"stderr",
            0,
            "success",
            {"must-not-be-archived": b"raw"},
        )
        return VerificationExecution(result, 1)


def test_participant_invocation_records_only_bounded_summary_and_no_artifacts() -> None:
    config, corpus, accepted, repo = fixture()
    raw = copy.deepcopy(dict(config.raw))
    raw["participant_invocations"] = {"output_summary_max_chars": 5}
    config = replace(config, raw=MappingProxyType(raw))
    store = Store()
    services = ParticipantInvocationServices(
        config,
        corpus,
        repo,
        store,
        InvocationBackend(),
        {"main.adb": b"content"},
        precondition_probes=probes(),
        clock=Clock(100, 125, 150),
    )

    record = run_participant_invocation("p1", accepted, "spark", "/work", services=services)

    assert isinstance(record, InvocationRecord)
    assert len(store.records) == 1
    assert store.records[0]["output_summary"] == "01234"
    assert store.records[0]["wall_clock_ms"] == 25
    assert "artifacts" not in store.records[0]


class FakeTestBackend:
    def __init__(self, compile_succeeded: bool = True) -> None:
        self.compile_succeeded = compile_succeeded
        self.vector_calls: list[str] = []
        self.stress_calls: list[tuple[str, int]] = []

    def compile(self, **kwargs: object) -> BuildExecution:
        flags = cast(tuple[str, ...], kwargs["compiler_flags"])
        return BuildExecution(
            self.compile_succeeded,
            b"compiler output",
            "compiler 1",
            flags,
            "program" if self.compile_succeeded else None,
        )

    def run_vector(
        self,
        build: BuildExecution,
        vector: RunnerTestVectorCase,
        *,
        time_limit_ms: int,
    ) -> ProgramExecution:
        del build, time_limit_ms
        self.vector_calls.append(vector.vector_id)
        if vector.vector_id == "bad":
            return ProgramExecution(b"wrong")
        return ProgramExecution(vector.expected_output)

    def run_stress_schedule(
        self,
        build: BuildExecution,
        stress: RunnerStressTestCase,
        *,
        seed: int,
        time_limit_ms: int,
    ) -> ProgramExecution:
        del build, time_limit_ms
        self.stress_calls.append((stress.stress_test_id, seed))
        return ProgramExecution()


def test_test_vectors_run_independently_and_record_condition_not_applicable(
    tmp_path: Path,
) -> None:
    config, corpus, accepted, repo = fixture()
    backend = FakeTestBackend()
    store = Store()
    target = RunnerTestVectorTarget(
        accepted,
        "spark",
        {"main.adb": b"source"},
        (
            RunnerTestVectorCase("bad", b"input", b"expected"),
            RunnerTestVectorCase("good", b"input", b"ok"),
        ),
        solution_commit="solution",
        referenced_verification_run="verification-run",
        participant_id="p1",
    )
    services = RunnerTestVectorServices(
        config,
        corpus,
        repo,
        store,
        Archive(),
        StartedRunJournal(tmp_path / "journal"),
        Environment(),
        backend,
        precondition_probes=probes(),
        clock=Clock(10, 11, 12, 13, 14, 20),
    )

    record = run_test_vectors(target, services=services)

    assert isinstance(record, RunRecord)
    assert backend.vector_calls == ["bad", "good"]
    assert store.records[0]["condition"] == "not applicable"
    outcomes = cast(list[dict[str, object]], store.records[0]["test_vector_results"])
    assert {item["test_id"]: item["outcome"] for item in outcomes} == {
        "bad": "fail",
        "good": "pass",
    }


def test_compile_failure_marks_all_tests_not_run_without_executing_them(
    tmp_path: Path,
) -> None:
    config, corpus, accepted, repo = fixture()
    backend = FakeTestBackend(compile_succeeded=False)
    store = Store()
    target = RunnerTestVectorTarget(
        accepted,
        "spark",
        {"main.adb": b"source"},
        (RunnerTestVectorCase("one", b"input", b"output"),),
        solution_commit="solution",
        referenced_verification_run="verification-run",
        participant_id="p1",
    )
    services = RunnerTestVectorServices(
        config,
        corpus,
        repo,
        store,
        Archive(),
        StartedRunJournal(tmp_path / "journal"),
        Environment(),
        backend,
        precondition_probes=probes(),
        clock=Clock(10, 11, 20),
    )

    run_test_vectors(target, services=services)

    assert backend.vector_calls == []
    outcome = cast(list[dict[str, object]], store.records[0]["test_vector_results"])[0]
    assert outcome["outcome"] == "not_run"
    assert outcome["reason"] == "compile_failure"


def test_conditions_pair_spark_task_runs_and_tag_track7() -> None:
    request = PairedConditionRequest(object(), "s", "c", "cfg", "pilot")
    calls: list[str] = []

    def paired(_request: PairedConditionRequest, condition: str) -> str:
        calls.append(condition)
        return "paired"

    result = run_paired_z3_only(
        request,
        tool="spark",
        work_period_kind="task",
        run=paired,
    )

    assert result == "paired"
    assert calls == ["z3_only"]
    assert (
        run_paired_z3_only(
            request,
            tool="verus",
            work_period_kind="task",
            run=lambda _request, condition: condition,
        )
        is None
    )
    assert track7_single_tool(7, ExpressibilityState("expressible", "partial"))
    assert not track7_single_tool(7, ExpressibilityState("expressible", "expressible"))


def test_hardware_change_reruns_only_affected_kinds_and_appends_supersessions() -> None:
    store = Store()
    eligible = (
        EligibleRun("v1", "verification", {}),
        EligibleRun("tv1", "test_vector", {}),
        EligibleRun("p1", "performance", {}),
    )
    replacement_ids = iter(("v2", "p2"))

    def rerun(_earlier: EligibleRun, _approval: HardwareClassApproval) -> RunRecord:
        identifier = next(replacement_ids)
        return RunRecord(
            record_id=identifier,
            run_record_id=identifier,
            run_kind="verification",
            created_at=1,
        )

    records = rerun_for_hardware_change(
        HardwareClassApproval("old", {"cpu": "A"}),
        HardwareClassApproval("new", {"cpu": "B"}),
        eligible,
        rerun=rerun,
        store=store,
        clock=Clock(10, 20),
    )

    assert len(records) == 2
    assert [record.payload["earlier_run"] for record in records if record.payload] == [
        "v1",
        "p1",
    ]
    assert all(item["record_type"] == "supersession_record" for item in store.records)
