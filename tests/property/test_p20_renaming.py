"""Property 20: identifier renaming is invertible and binding-preserving."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from hypothesis import given
from hypothesis import strategies as st

from harness.mutation import SourceSolution, inverse_rename, mutate_rename
from harness.mutation.common import MutationNotRun
from harness.parsers.protocols import ParserBinding
from harness.spec.elements import SourceSpan

# Feature: spark-verus-e2e-benchmark, Property 20: Identifier renaming is invertible and binding-preserving  # noqa: E501
# **Validates: Requirements 28.2, 27.14**


class FixtureResolver:
    """Resolve the generated local binding exactly as an in-image helper does."""

    def bindings(self, tool: str, files: Mapping[str, bytes]) -> Sequence[ParserBinding]:
        del tool
        content = files["src/lib.rs"].decode()
        match = re.search(r"let\s+([A-Za-z_][A-Za-z0-9_]*)\s*=", content)
        assert match is not None
        name = match.group(1)
        result: list[ParserBinding] = []
        declaration_seen = False
        for line_number, line in enumerate(content.splitlines(), start=1):
            for occurrence in re.finditer(rf"\b{re.escape(name)}\b", line):
                role = "declaration" if not declaration_seen else "reference"
                declaration_seen = True
                result.append(
                    ParserBinding(
                        "crate::f::local",
                        name,
                        role,
                        SourceSpan("src/lib.rs", line_number, line_number),
                        "crate::f::local",
                        occurrence.start() + 1,
                        occurrence.end() + 1,
                    )
                )
        return tuple(result)


@st.composite
def fixture_sources(draw: st.DrawFn) -> tuple[bytes, int]:
    value = draw(st.integers(min_value=-1_000_000, max_value=1_000_000))
    seed = draw(st.integers(min_value=-(2**31), max_value=2**31 - 1))
    source = (
        f"fn f() -> i64 {{\n    let local_value = {value};\n    local_value + local_value\n}}\n"
    ).encode()
    return source, seed


@given(fixture_sources())
def test_identifier_renaming_is_invertible_and_binding_preserving(
    generated: tuple[bytes, int],
) -> None:
    source, seed = generated
    resolver = FixtureResolver()
    original = SourceSolution("verus", {"src/lib.rs": source})
    before = resolver.bindings("verus", original.files)

    mutant = mutate_rename(original, resolver, seed)
    assert not isinstance(mutant, MutationNotRun)
    after = resolver.bindings("verus", mutant.files)

    assert inverse_rename(mutant, resolver, "verus") == original.files
    assert [(item.binding_id, item.role) for item in after] == [
        (item.binding_id, item.role) for item in before
    ]
    old, new = next(iter(mutant.rename_map.items()))
    assert old.encode() not in mutant.files["src/lib.rs"]
    assert sum(item.name == new for item in after) == len(before)
