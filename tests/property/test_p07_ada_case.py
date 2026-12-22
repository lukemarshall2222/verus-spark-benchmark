"""Property 7: Ada Element_Hash is invariant under identifier case changes.

**Validates: Requirements 1.16**
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from harness.parsers.ada_lal import process as process_ada
from harness.spec.elements import element_hash

_WORD = re.compile(r"[A-Za-z][A-Za-z0-9_]*|\"(?:[^\"]|\"\")*\"|'(?:[^']|'')*'")


def _case_edit(source: str, choices: list[bool]) -> str:
    index = 0

    def replace(match: re.Match[str]) -> str:
        nonlocal index
        value = match.group(0)
        if value.startswith(('"', "'")):
            return value
        choice = choices[index % len(choices)]
        index += 1
        return value.upper() if choice else value.lower()

    return _WORD.sub(replace, source)


def _hashes(raw: dict[str, object]) -> list[str]:
    elements = raw["elements"]
    assert isinstance(elements, list)
    return sorted(
        element_hash(tuple(str(token) for token in element["tokens"]))
        for element in elements
        if isinstance(element, dict) and isinstance(element.get("tokens"), list)
    )


@pytest.mark.libadalang
@given(choices=st.lists(st.booleans(), min_size=1, max_size=50))
def test_ada_identifier_and_reserved_word_case_does_not_change_hash(
    tmp_path: Path, choices: list[bool]
) -> None:
    # Feature: spark-verus-e2e-benchmark, Property 7: Ada identifier case invariance
    source = """package Literals is
   function Echo
     (C : Character := 'A'; S : String := "MiXeD") return Boolean;
end Literals;
"""
    changed = _case_edit(source, choices)
    assert "'A'" in changed
    assert '"MiXeD"' in changed
    original_path = tmp_path / "literals.ads"
    changed_path = tmp_path / "changed.ads"
    original_path.write_text(source)
    changed_path.write_text(changed)
    assert _hashes(process_ada("elements", [str(original_path)])) == _hashes(
        process_ada("elements", [str(changed_path)])
    )
