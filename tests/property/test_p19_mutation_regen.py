"""Property 19: mutation regeneration determinism."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from hypothesis import given
from hypothesis import strategies as st

from harness.adapters.base import QueryFile
from harness.mutation import (
    QueryMutation,
    QueryMutationKind,
    SavedQuery,
    SolverMutationFact,
    SourceSolution,
    mutate_queries,
    mutate_rename,
)
from harness.mutation.common import MutationNotRun, encode_files
from harness.mutation.query import encode_queries
from harness.parsers.protocols import ParserBinding
from harness.spec.elements import SourceSpan

# Feature: spark-verus-e2e-benchmark, Property 19: Mutation regeneration determinism
# **Validates: Requirements 27.14**


class Resolver:
    def bindings(self, tool: str, files: Mapping[str, bytes]) -> Sequence[ParserBinding]:
        del tool
        result: list[ParserBinding] = []
        for line_number, line in enumerate(files["main.rs"].decode().splitlines(), start=1):
            for match in re.finditer(r"\b(value|mutant_[A-Fa-f0-9_]+)\b", line):
                result.append(
                    ParserBinding(
                        "main::value",
                        match.group(),
                        "declaration" if not result else "reference",
                        SourceSpan("main.rs", line_number, line_number),
                        "main::value",
                        match.start() + 1,
                    )
                )
        return tuple(result)


@given(st.integers(min_value=-(2**31), max_value=2**31 - 1))
def test_source_and_query_regenerate_byte_identically(seed: int) -> None:
    source = SourceSolution(
        "verus",
        {"main.rs": b"fn f() {\n    let value = 1;\n    assert(value == value);\n}\n"},
    )
    first_source = mutate_rename(source, Resolver(), seed)
    second_source = mutate_rename(source, Resolver(), seed)
    assert not isinstance(first_source, MutationNotRun)
    assert not isinstance(second_source, MutationNotRun)
    assert first_source.rename_map == second_source.rename_map
    assert encode_files(first_source.files) == encode_files(second_source.files)

    saved = (
        SavedQuery(
            "goal-1",
            QueryFile(
                "goal-1:z3",
                "z3",
                b"(declare-const x Int)\n(assert (> x 0))\n(assert (< x 10))\n(check-sat)\n",
            ),
        ),
    )
    facts = {"z3": SolverMutationFact("smtlib2", True)}
    first_query = mutate_queries(
        saved,
        QueryMutationKind.SYMBOL_RENAMING,
        seed=seed,
        solver_set=("z3",),
        facts=facts,
    )
    second_query = mutate_queries(
        saved,
        QueryMutationKind.SYMBOL_RENAMING,
        seed=seed,
        solver_set=("z3",),
        facts=facts,
    )
    assert isinstance(first_query, QueryMutation)
    assert isinstance(second_query, QueryMutation)
    assert encode_queries(first_query.queries) == encode_queries(second_query.queries)
