"""Unit tests for deterministic mutation generation and execution."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import cast

from harness.adapters.base import QueryFile, SolverResult
from harness.mutation import (
    CandidateBaseRun,
    MutationNotRun,
    MutationRunServices,
    QueryMutation,
    QueryMutationKind,
    SavedQuery,
    SolverMutationFact,
    SourceMutationKind,
    SourceSemanticsResult,
    SourceSolution,
    VerificationMutationResult,
    execute_source_mutation,
    mutate_queries,
    mutate_rename,
    mutate_reorder,
    run_query_mutation,
    run_seed_batch,
)
from harness.mutation.common import MutatedSources
from harness.parsers.protocols import ParserBinding, ParserRegion
from harness.records import RunRecord
from harness.spec.elements import SourceSpan


class StaticBindings:
    def __init__(self, values: Sequence[ParserBinding]) -> None:
        self.values = tuple(values)

    def bindings(self, tool: str, files: Mapping[str, bytes]) -> Sequence[ParserBinding]:
        del tool, files
        return self.values


class StaticRegions:
    def __init__(self, values: Sequence[ParserRegion]) -> None:
        self.values = tuple(values)

    def regions(self, tool: str, files: Mapping[str, bytes]) -> Sequence[ParserRegion]:
        del tool, files
        return self.values


class Store:
    def __init__(self) -> None:
        self.records: list[Mapping[str, object]] = []

    def append(self, record: Mapping[str, object]) -> str:
        self.records.append(record)
        return cast(str, record["record_id"])


class Archive:
    def __init__(self) -> None:
        self.values: list[tuple[str, str, bytes]] = []

    def store(self, run_id: str, kind: str, data: bytes) -> object:
        self.values.append((run_id, kind, data))
        return object()

    def missing_expected_kinds(
        self, tool: str, run_kind: str, stored: Sequence[str]
    ) -> tuple[str, ...]:
        del tool, run_kind, stored
        return ()


class Clock:
    def __init__(self) -> None:
        self.value = 1_000

    def now_ms(self) -> int:
        self.value += 10
        return self.value


class SourceBackend:
    def __init__(self, semantics: SourceSemanticsResult) -> None:
        self.semantics = semantics
        self.verify_calls = 0

    def compile_and_test(
        self, base: CandidateBaseRun, files: Mapping[str, bytes]
    ) -> SourceSemanticsResult:
        del base, files
        return self.semantics

    def verify(
        self,
        base: CandidateBaseRun,
        files: Mapping[str, bytes],
        *,
        image_digest: str,
        solver_versions: Mapping[str, str],
    ) -> VerificationMutationResult:
        del base, files, image_digest, solver_versions
        self.verify_calls += 1
        return VerificationMutationResult(
            "fully_verified",
            artifacts={"tool_log": b"proved"},
            wall_clock_ms=12,
            total_cpu_ms=9,
        )


class QueryBackend:
    def __init__(self) -> None:
        self.calls: list[QueryFile] = []

    def replay_query(
        self, query: QueryFile, solver: str, limits: Mapping[str, int]
    ) -> SolverResult:
        del limits
        self.calls.append(query)
        return SolverResult(solver, f"{solver}-1", "unsat", 3, 0)


def _binding(
    binding_id: str,
    name: str,
    role: str,
    line: int,
    column: int,
    *,
    qualified: str | None = None,
    protection: str | None = None,
) -> ParserBinding:
    return ParserBinding(
        binding_id,
        name,
        role,
        SourceSpan("demo.adb", line, line),
        qualified or binding_id,
        column,
        protection_reason=protection,
    )


def _base() -> CandidateBaseRun:
    query = QueryFile(
        "goal-1:z3",
        "z3",
        b"(declare-const x Int)\n(assert (> x 0))\n(assert (< x 3))\n(check-sat)\n",
        limits={"timeout_seconds": 5},
    )
    return CandidateBaseRun(
        "base-1",
        "task-1",
        "v1",
        "verus",
        "commit-1",
        "primary",
        "fully_verified",
        True,
        "gate-1",
        SourceSolution("verus", {"src/lib.rs": b"fn f() {}\n"}),
        (SavedQuery("goal-1", query),),
        {"rlimit": 100},
        ("z3",),
        {"z3": "4.13"},
        "verus@sha256:abc",
        10_000,
        provenance={
            "execution_profile": "ordinary",
            "timing_comparability": "benchmark-comparable",
        },
    )


def test_ada_rename_is_binding_aware_case_insensitive_and_boundary_safe() -> None:
    source = (
        b"package body Demo is\n   Value : Integer := 1;\n   Other : Integer := Value;\nend Demo;\n"
    )
    bindings = StaticBindings(
        (
            _binding("Demo", "Demo", "declaration", 1, 14),
            _binding("Demo", "Demo", "reference", 4, 5),
            _binding("Demo.Value", "Value", "declaration", 2, 4),
            _binding("Demo.Value", "Value", "reference", 3, 23),
            _binding(
                "Library.Override",
                "Other",
                "declaration",
                3,
                4,
                protection="Ada overriding of a primitive",
            ),
        )
    )
    mutant = mutate_rename(
        SourceSolution("spark", {"demo.adb": source}, immutable_names=frozenset({"Driver_API"})),
        bindings,
        7,
    )
    assert isinstance(mutant, MutatedSources)
    assert mutant.rename_map.keys() == {"Value"}
    new_name = mutant.rename_map["Value"]
    assert new_name.casefold() != "demo"
    assert mutant.files["demo.adb"].count(new_name.encode()) == 2
    assert b"Other" in mutant.files["demo.adb"]


def test_rename_with_only_file_bound_or_immutable_names_is_not_run() -> None:
    source = b"package Demo is end Demo;\n"
    result = mutate_rename(
        SourceSolution("spark", {"demo.ads": source}),
        StaticBindings(
            (
                ParserBinding(
                    "Demo", "Demo", "declaration", SourceSpan("demo.ads", 1, 1), "Demo", 9
                ),
                ParserBinding(
                    "Demo", "Demo", "reference", SourceSpan("demo.ads", 1, 1), "Demo", 21
                ),
            )
        ),
        1,
    )
    assert result == MutationNotRun("no renamable declaration")


def test_reorder_draws_only_topological_orders_and_records_permutation() -> None:
    source = b"A : Integer := 1;\nB : Integer := 2;\nC : Integer := A;\n"

    def span(line: int) -> SourceSpan:
        return SourceSpan("unit.ads", line, line)

    region = ParserRegion(
        "unit:1:3",
        SourceSpan("unit.ads", 1, 3),
        ("A", "B", "C"),
        (("C", "A"),),
        declaration_spans={"A": span(1), "B": span(2), "C": span(3)},
    )
    result = mutate_reorder(
        SourceSolution("spark", {"unit.ads": source}), StaticRegions((region,)), 3
    )
    assert isinstance(result, MutatedSources)
    order = result.permutation["unit:1:3"]
    assert order != ("A", "B", "C")
    assert order.index("A") < order.index("C")
    assert sorted(result.files["unit.ads"].splitlines()) == sorted(source.splitlines())


def test_reorder_preserves_macro_fixed_slots_and_reports_no_second_order() -> None:
    def span(line: int) -> SourceSpan:
        return SourceSpan("lib.rs", line, line)

    fixed = ParserRegion(
        "module",
        SourceSpan("lib.rs", 1, 3),
        ("a", "macro_rules!m", "c"),
        (("macro_rules!m", "a"), ("c", "macro_rules!m")),
        ("macro_rules!m",),
        {"a": span(1), "macro_rules!m": span(2), "c": span(3)},
    )
    result = mutate_reorder(
        SourceSolution("verus", {"lib.rs": b"fn a() {}\nmacro_rules! m {}\nfn c() {}\n"}),
        StaticRegions((fixed,)),
        4,
    )
    assert result == MutationNotRun("no second legal order")


def test_query_mutation_records_excluded_and_missing_query_solvers() -> None:
    saved = (
        SavedQuery(
            "g1",
            QueryFile(
                "g1:z3",
                "z3",
                b"(declare-const x Int)\n(assert (> x 0))\n(check-sat)\n",
            ),
        ),
        SavedQuery(
            "g1",
            QueryFile("g1:altergo", "altergo", b"(check-sat)\n", "polymorphic-smtlib2"),
        ),
    )
    result = mutate_queries(
        saved,
        QueryMutationKind.SYMBOL_RENAMING,
        seed=11,
        solver_set=("z3", "cvc5", "altergo"),
        facts={
            "z3": SolverMutationFact("smtlib2", True),
            "cvc5": SolverMutationFact("smtlib2", True),
            "altergo": SolverMutationFact("polymorphic-smtlib2", False),
        },
    )
    assert isinstance(result, QueryMutation)
    assert result.excluded_solvers_per_goal == {"g1": ("altergo",)}
    assert result.solvers_without_saved_query == {"g1": ("cvc5",)}
    assert [(item.proof_goal, item.solver) for item in result.queries] == [("g1", "z3")]


def test_query_mutation_refuses_missing_confirmation_and_no_query() -> None:
    saved = (SavedQuery("g", QueryFile("g:z3", "z3", b"(check-sat)\n")),)
    missing = mutate_queries(
        saved,
        QueryMutationKind.SOLVER_SEED_CHANGE,
        seed=1,
        solver_seed=2,
        solver_set=("z3", "cvc5"),
        facts={"z3": SolverMutationFact("smtlib2", True)},
    )
    assert isinstance(missing, MutationNotRun)
    assert "cvc5" in missing.reason
    no_queries = mutate_queries(
        (),
        QueryMutationKind.SYMBOL_RENAMING,
        seed=1,
        solver_set=("z3",),
        facts={"z3": SolverMutationFact("smtlib2", True)},
    )
    assert no_queries == MutationNotRun("missing saved queries")


def test_source_discard_stops_before_tool_and_is_not_mutation_not_run() -> None:
    store, archive = Store(), Archive()
    backend = SourceBackend(SourceSemanticsResult(False, compiler_output=b"compile error"))
    services = MutationRunServices(store, archive, source_backend=backend, clock=Clock())
    mutant = MutatedSources(
        {"src/lib.rs": b"broken"}, SourceMutationKind.IDENTIFIER_RENAMING, 1, {"f": "g"}
    )
    from harness.mutation import run_source_mutation

    record = run_source_mutation(_base(), mutant, services=services)
    assert isinstance(record, RunRecord)
    assert backend.verify_calls == 0
    assert record.payload is not None
    assert record.payload["discarded"] is True
    mutation = cast(Mapping[str, object], record.payload["mutation"])
    assert mutation["discarded"] == {"kind": "compile_failure"}
    assert store.records[0]["record_type"] == "run_record"


def test_no_possible_source_mutation_appends_not_run_not_discard() -> None:
    store, archive = Store(), Archive()
    services = MutationRunServices(
        store, archive, source_backend=SourceBackend(SourceSemanticsResult(True))
    )
    result = execute_source_mutation(
        _base(), SourceMutationKind.IDENTIFIER_RENAMING, 1, StaticBindings(()), services=services
    )
    assert result.RECORD_TYPE == "mutation_not_run_record"
    assert store.records[0]["reason"] == "no renamable declaration"
    assert store.records[0]["discarded"] is False


def test_seed_batch_default_rerun_uses_exact_same_solver_assignments() -> None:
    store, archive, backend = Store(), Archive(), QueryBackend()
    services = MutationRunServices(store, archive, query_backend=backend, clock=Clock())
    changed, default = run_seed_batch(
        _base(),
        seed=5,
        solver_seed=19,
        facts={"z3": SolverMutationFact("smtlib2", True)},
        services=services,
    )
    assert isinstance(changed, RunRecord)
    assert isinstance(default, RunRecord)
    assert len(backend.calls) == 2
    assert backend.calls[0].solver == backend.calls[1].solver == "z3"
    assert b"random-seed 19" in backend.calls[0].content
    assert b"random-seed 19" not in backend.calls[1].content
    assert changed.payload is not None and default.payload is not None
    assert changed.payload["solver_set"] == default.payload["solver_set"] == ["z3"]


def test_ineligible_base_records_mutation_not_run() -> None:
    store, archive = Store(), Archive()
    backend = QueryBackend()
    services = MutationRunServices(store, archive, query_backend=backend)
    mutation = mutate_queries(
        _base().saved_queries,
        QueryMutationKind.ASSERTION_SHUFFLING,
        seed=1,
        solver_set=("z3",),
        facts={"z3": SolverMutationFact("smtlib2", True)},
    )
    result = run_query_mutation(replace(_base(), eligible=False), mutation, services=services)
    assert result.RECORD_TYPE == "mutation_not_run_record"
    assert not backend.calls
    assert "not Eligible" in cast(str, store.records[0]["reason"])


def test_query_unsat_is_recorded_as_passing_with_per_goal_mapping() -> None:
    store, archive = Store(), Archive()
    services = MutationRunServices(store, archive, query_backend=QueryBackend(), clock=Clock())
    mutation = mutate_queries(
        _base().saved_queries,
        QueryMutationKind.ASSERTION_SHUFFLING,
        seed=2,
        solver_set=("z3",),
        facts={"z3": SolverMutationFact("smtlib2", True)},
    )
    result = run_query_mutation(_base(), mutation, services=services)
    assert isinstance(result, RunRecord)
    assert result.payload is not None and result.payload["passed"] is True
    payload = cast(Mapping[str, object], result.payload["mutation"])
    assert payload["per_goal_results"] == [{"proof_goal": "goal-1", "status": "passing"}]
