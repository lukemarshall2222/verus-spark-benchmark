# Feature: spark-verus-e2e-benchmark, Property 21: Metric re-derivation determinism
# **Validates: Requirements 40.1, 40.5**

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from pathlib import Path

from hypothesis import given
from hypothesis import strategies as st

from harness.archive.archive import ArtifactEntry, IntegrityError, RetrievedArtifact
from harness.canonical import CanonicalValue, encode
from harness.metrics.callgraph import CallGraph
from harness.metrics.collect import (
    CollectionRun,
    PreparedSolution,
    SolutionInputs,
    collect_metrics,
)
from harness.metrics.coverage import ExecutableUnit
from harness.metrics.effort import EffortRecordHistory
from harness.metrics.escape import ItemSpan, ScannedToken
from harness.metrics.lines import ConstructSpan, SourceToken
from harness.metrics.rederive import ReDerivationContext, rederive

GOLDEN = Path(__file__).parents[1] / "fixtures" / "golden" / "task17"


class FakeHelpers:
    def __init__(self, prepared: PreparedSolution) -> None:
        self.prepared = prepared

    def prepare(self, tool: str, files: Mapping[str, bytes]) -> PreparedSolution:
        del tool, files
        return self.prepared


class MemoryStore:
    def __init__(self, record: Mapping[str, object]) -> None:
        self.records: dict[str, Mapping[str, object]] = {str(record["record_id"]): record}
        self.appended: list[Mapping[str, object]] = []

    def get(self, record_id: str) -> Mapping[str, object]:
        return self.records[record_id]

    def append(self, record: Mapping[str, object]) -> str:
        identifier = str(record["record_id"])
        self.records[identifier] = record
        self.appended.append(record)
        return identifier


class MemoryArchive:
    def __init__(self, run_id: str, artifacts: Mapping[str, bytes]) -> None:
        self.contents = dict(artifacts)
        self._entries = tuple(
            ArtifactEntry(
                f"artifact-{index}",
                run_id,
                kind,
                hashlib.sha256(content).hexdigest(),
            )
            for index, (kind, content) in enumerate(artifacts.items())
        )

    def entries(self, run_id: str) -> tuple[ArtifactEntry, ...]:
        assert all(entry.run_record_id == run_id for entry in self._entries)
        return self._entries

    def retrieve(self, entry: ArtifactEntry) -> RetrievedArtifact:
        content = self.contents[entry.kind]
        if hashlib.sha256(content).hexdigest() != entry.content_hash:
            raise IntegrityError(entry, "content hash mismatch")
        return RetrievedArtifact(entry, content)


class Inputs:
    def __init__(
        self,
        solution: SolutionInputs,
        cfg: Mapping[str, object],
        run: CollectionRun,
        helpers: FakeHelpers,
    ) -> None:
        self._solution = solution
        self._cfg = cfg
        self._run = run
        self._helpers = helpers

    def solution(self, record: Mapping[str, CanonicalValue]) -> SolutionInputs:
        del record
        return self._solution

    def config(
        self, record: Mapping[str, CanonicalValue], metric_collector_version: str
    ) -> Mapping[str, object]:
        del record, metric_collector_version
        return self._cfg

    def run(self, record: Mapping[str, CanonicalValue]) -> CollectionRun:
        del record
        return self._run

    def helpers(self, record: Mapping[str, CanonicalValue]) -> FakeHelpers:
        del record
        return self._helpers

    def effort_history(self, record: Mapping[str, CanonicalValue]) -> EffortRecordHistory:
        del record
        raise AssertionError("run re-derivation must not request effort history")


def _config() -> dict[str, object]:
    raw = {
        "goal_status_maps": {
            "version": "goal-v1",
            "spark": {"valid": "proved", "invalid": "unproved"},
            "verus": {"verified": "proved", "error": "unproved"},
        },
        "goal_categories": {
            "version": "category-v1",
            "spark": {
                "categories": ["runtime_checks"],
                "check_kind_map": {"range_check": "runtime_checks"},
            },
            "verus": {
                "categories": ["error", "verified"],
                "check_kind_map": {"assertion": "error", "overflow": "verified"},
            },
        },
        "line_classification": {
            "version": "line-v1",
            "spark": {
                "category_by_construct": {"executable": "executable"},
                "precedence": [
                    "trusted_escape_hatch",
                    "proof_annotation",
                    "specification",
                    "flow_contract",
                    "executable",
                ],
            },
            "verus": {
                "category_by_construct": {"executable": "executable"},
                "precedence": [
                    "trusted_escape_hatch",
                    "proof_annotation",
                    "specification",
                    "flow_contract",
                    "executable",
                ],
            },
        },
        "escape_hatches": {
            "version": "escape-v1",
            "spark": [{"kind": "unanalyzed unit"}],
            "verus": [{"kind": "code outside verus!"}],
        },
        "in_source_limits": {"version": "limit-v1", "spark": [], "verus": []},
        "call_graph": {"extraction_version": "graph-v1"},
    }
    return {
        "raw": raw,
        "verification_core_count": 1,
        "confirmations": {
            "A": {"values": {"preferred_goal_source": "sarif"}},
            "E": {"values": {"function_details": True}},
            "F": {"values": {"separate_categories": True}},
            "G": {"values": {"z3_separate_process": True}},
            "H": {"values": {"per_assertion_results": True}},
            "M": {"values": {}},
        },
    }


def _prepared(tool: str) -> tuple[SolutionInputs, FakeHelpers]:
    if tool == "spark":
        path, unit, source = "src/p.adb", "P.F", b"procedure F is begin null; end F;\n"
    else:
        path, unit, source = "src/main.rs", "crate::good", b"fn good() { }\n"
    prepared = PreparedSolution(
        formatted_files={path: source},
        construct_spans=(
            ConstructSpan(
                path,
                1,
                1,
                "executable",
                (SourceToken(path, 1, "fn", "executable"),),
            ),
        ),
        token_streams={path: (ScannedToken("body", 1, enclosing_unit=unit),)},
        item_spans=(ItemSpan(path, 1, 1, unit),),
        executable_units=(ExecutableUnit(unit, path, 1, 1, path),),
        call_graph=CallGraph((unit,)),
    )
    solution = SolutionInputs(
        {path: source},
        prepared,
        entry_points=(unit,),
        required_vectors=({"id": "basic", "expected_output": "ok"},),
    )
    return solution, FakeHelpers(prepared)


def _artifacts(tool: str, proved: bool) -> dict[str, bytes]:
    timing = json.dumps(
        {
            "tool": tool,
            "tool_start_us": 1000,
            "tool_exit_us": 6000,
            "container_startup_us": 1000,
            "cgroup_usage_before_us": 100,
            "cgroup_usage_after_us": 4100,
            "cores": 1,
            "per_executable_cpu_us": {"z3": 2000},
            "solver_executables": {"z3": ["z3"]},
        }
    ).encode()
    test_output = json.dumps(
        {"vector_executions": [{"id": "basic", "observed_output": "ok"}]}
    ).encode()
    common = {
        "raw_timing": timing,
        "test_vector_output": test_output,
        ".spark": (GOLDEN / "sample.spark").read_bytes(),
        "gnatprove.out": b"Command line: gnatprove --report=statistics\n",
        "verus.json": (GOLDEN / "verus.json").read_bytes(),
    }
    if tool == "spark":
        sarif = {
            "version": "2.1.0",
            "runs": [
                {
                    "results": [
                        {
                            "ruleId": "range_check",
                            "locations": [
                                {
                                    "physicalLocation": {
                                        "artifactLocation": {"uri": "src/p.adb"},
                                        "region": {"startLine": 1},
                                    }
                                }
                            ],
                            "properties": {
                                "status": "valid" if proved else "invalid",
                                "enclosing_unit": "P.F",
                                "prover": "z3",
                                "time_ms": 2,
                            },
                        }
                    ]
                }
            ],
        }
        common["sarif"] = json.dumps(sarif).encode()
    else:
        status = "verified" if proved else "error"
        verus = {
            "verification-results": {
                "verified": 1 if proved else 0,
                "errors": 0 if proved else 1,
            },
            "func-details": {
                "crate::good": {
                    "verified": 1 if proved else 0,
                    "errors": 0 if proved else 1,
                    "times-ms": {"smt": 2},
                    "obligations": [
                        {
                            "status": status,
                            "file": "src/main.rs",
                            "line": 1,
                            "check_kind": "overflow" if proved else "assertion",
                        }
                    ],
                }
            },
        }
        common["structured_output"] = json.dumps(verus).encode()
        common["stdout"] = (
            f"verification results:: {1 if proved else 0} verified, {0 if proved else 1} errors\n"
        ).encode()
    return common


@given(tool=st.sampled_from(["spark", "verus"]), proved=st.booleans())
def test_metric_rederivation_is_byte_identical(tool: str, proved: bool) -> None:
    cfg = _config()
    solution, helpers = _prepared(tool)
    run = CollectionRun(tool, "verification", "completed", "has_results", solver_set=("z3",))
    artifacts = _artifacts(tool, proved)
    metrics = collect_metrics(
        artifacts,
        solution,
        cfg,
        helpers,
        run=run,
        collector_version="mc-v1",
    )
    record = {
        "record_id": "run-1",
        "record_type": "run_record",
        "run_record_id": "run-1",
        "run_kind": "verification",
        "metric_collector_version": "mc-v1",
        "metrics": metrics.to_mapping(),
    }
    store = MemoryStore(record)
    archive = MemoryArchive("run-1", artifacts)
    context = ReDerivationContext(
        store,
        archive,
        Inputs(solution, cfg, run, helpers),
        now_ms=123,
    )

    result = rederive("run-1", "mc-v1", context=context)

    assert result.status == "matched"
    assert result.differences == ()
    assert result.metrics is not None
    assert encode(result.metrics) == encode(record["metrics"])
    assert len(store.appended) == 1
    assert store.appended[0]["record_type"] == "audit_record"
    assert store.appended[0]["detail"] == {
        "metric_collector_version": "mc-v1",
        "matched": True,
        "differences": [],
    }
