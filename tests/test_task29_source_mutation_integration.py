"""Scored-resource integration checks for Source_Mutation sequencing.

These tests use the injected execution boundary so they can assert that no Tool
process is launched after a failed semantics check. Sites enabling the markers
can replace the backend with their confirmed scored-image adapter fixture.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import pytest

from harness.mutation import (
    CandidateBaseRun,
    MutationRunServices,
    SourceMutationKind,
    SourceSemanticsResult,
    SourceSolution,
    execute_source_mutation,
)
from harness.parsers.protocols import ParserBinding
from harness.spec.elements import SourceSpan
from tests.test_mutation_engine import Archive, Clock, SourceBackend, Store

pytestmark = [pytest.mark.container, pytest.mark.hardware_class]


class OverloadResolver:
    """Resolver fixture with two Ada overloads and one local mutable binding."""

    def bindings(self, tool: str, files: Mapping[str, bytes]) -> Sequence[ParserBinding]:
        del tool, files
        return (
            ParserBinding(
                "Overload.Compute(Integer)",
                "Compute",
                "declaration",
                SourceSpan("overload.adb", 2, 2),
                "Overload.Compute(Integer)",
                13,
                protection_reason="immutable Test_Driver reference",
            ),
            ParserBinding(
                "Overload.Compute(Float)",
                "Compute",
                "declaration",
                SourceSpan("overload.adb", 6, 6),
                "Overload.Compute(Float)",
                13,
                protection_reason="immutable Test_Driver reference",
            ),
            ParserBinding(
                "Overload.Compute(Integer).Result",
                "Result",
                "declaration",
                SourceSpan("overload.adb", 3, 3),
                "Overload.Compute(Integer).Result",
                4,
            ),
            ParserBinding(
                "Overload.Compute(Integer).Result",
                "Result",
                "reference",
                SourceSpan("overload.adb", 4, 4),
                "Overload.Compute(Integer).Result",
                11,
            ),
        )


def _base() -> CandidateBaseRun:
    source = (
        b"package body Overload is\n"
        b"   function Compute (X : Integer) return Integer is\n"
        b"   Result : Integer := X;\n"
        b"   begin return Result; end Compute;\n"
        b"\n"
        b"   function Compute (X : Float) return Float is (X);\n"
        b"end Overload;\n"
    )
    return CandidateBaseRun(
        "base",
        "overload",
        "v1",
        "spark",
        "commit",
        "primary",
        "fully_verified",
        True,
        "gate",
        SourceSolution("spark", {"overload.adb": source}, immutable_names=frozenset({"Compute"})),
        (),
        {"steps": 1000},
        ("z3",),
        {"z3": "4.13"},
        "spark@sha256:confirmed",
        1000,
        provenance={
            "execution_profile": "ordinary",
            "timing_comparability": "benchmark-comparable",
        },
    )


def test_overloaded_ada_source_mutation_compiles_tests_then_verifies() -> None:
    backend = SourceBackend(SourceSemanticsResult(True))
    store, archive = Store(), Archive()
    result = execute_source_mutation(
        _base(),
        SourceMutationKind.IDENTIFIER_RENAMING,
        7,
        OverloadResolver(),
        services=MutationRunServices(store, archive, source_backend=backend, clock=Clock()),
    )
    assert result.RECORD_TYPE == "run_record"
    assert backend.verify_calls == 1
    assert any(kind == "mutated_sources" for _run, kind, _data in archive.values)


def test_broken_source_mutant_is_discarded_without_tool_execution() -> None:
    backend = SourceBackend(
        SourceSemanticsResult(True, failing_test_vectors=("edge-case",), compiler_output=b"ok")
    )
    store, archive = Store(), Archive()
    result = execute_source_mutation(
        _base(),
        SourceMutationKind.IDENTIFIER_RENAMING,
        9,
        OverloadResolver(),
        services=MutationRunServices(store, archive, source_backend=backend, clock=Clock()),
    )
    assert result.RECORD_TYPE == "run_record"
    assert backend.verify_calls == 0
    assert result.payload is not None and result.payload["discarded"] is True
