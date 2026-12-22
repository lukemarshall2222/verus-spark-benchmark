"""Property 6: Element and specification hash invariance and sensitivity.

**Validates: Requirements 1.16, 1.17, 21.2, 21.5, 21.7**
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from harness.parsers.ada_lal import process as process_ada
from harness.parsers.bridge import VerusSynBridge, local_helper_exec, podman_helper_exec
from harness.spec.elements import SourceSpan, SpecElement, specification_hash


def _elements(raw: dict[str, object]) -> tuple[SpecElement, ...]:
    values = raw["elements"]
    assert isinstance(values, list)
    result = []
    for value in values:
        assert isinstance(value, dict)
        span = value["span"]
        assert isinstance(span, dict)
        tokens = value["tokens"]
        assert isinstance(tokens, list)
        result.append(
            SpecElement(
                str(value["qualified_name"]),
                str(value["kind"]),
                tuple(str(token) for token in tokens),
                SourceSpan(str(span["file"]), int(span["first_line"]), int(span["last_line"])),
            )
        )
    return tuple(result)


def _by_key(elements: tuple[SpecElement, ...]) -> dict[tuple[str, str], str]:
    return {(element.qualified_name, element.kind): element.hash for element in elements}


@pytest.mark.libadalang
@given(bound=st.integers(min_value=1, max_value=10_000))
def test_ada_hashes_ignore_comments_and_whitespace_but_detect_token_edits(
    tmp_path: Path, bound: int
) -> None:
    # Feature: spark-verus-e2e-benchmark, Property 6: Element_Hash invariance and sensitivity
    source = f"""package Limits is
   function Keep (X : Integer) return Integer
     with Pre => X > {bound}, Post => Keep'Result = X;
end Limits;
"""
    decorated = source.replace("function", "-- before declaration\n\n   function").replace(
        "return Integer", "return    Integer"
    )
    changed = source.replace(f"X > {bound}", f"X >= {bound}")
    original_path = tmp_path / "limits.ads"
    decorated_path = tmp_path / "decorated.ads"
    changed_path = tmp_path / "changed.ads"
    original_path.write_text(source)
    decorated_path.write_text(decorated)
    changed_path.write_text(changed)

    original = _elements(process_ada("elements", [str(original_path)]))
    invariant = _elements(process_ada("elements", [str(decorated_path)]))
    sensitive = _elements(process_ada("elements", [str(changed_path)]))
    original_hashes = sorted(element.hash for element in original)
    invariant_hashes = sorted(element.hash for element in invariant)
    assert original_hashes == invariant_hashes
    assert specification_hash(original) == specification_hash(invariant)
    assert _by_key(original) != _by_key(sensitive)


def _verus_bridge() -> VerusSynBridge:
    image = os.getenv("VERUS_SYN_IMAGE")
    if image:
        return VerusSynBridge(image, podman_helper_exec, ("verus-syn-helper",))
    helper = os.getenv(
        "VERUS_SYN_HELPER",
        str(Path("tools/verus_syn_helper/target/debug/verus-syn-helper").resolve()),
    )
    return VerusSynBridge("local", local_helper_exec, (helper,))


def _verus_elements(source: str) -> tuple[SpecElement, ...]:
    return tuple(
        _verus_bridge().extract("verus", {"x.rs": source.encode()}, include_frame_conditions=False)
    )


@pytest.mark.verus_helper
@given(bound=st.integers(min_value=1, max_value=10_000))
def test_verus_hashes_ignore_comments_and_whitespace_and_added_elements(
    bound: int,
) -> None:
    # Feature: spark-verus-e2e-benchmark, Property 6:
    # Complete Element_Hash invariance and sensitivity
    source = f"verus! {{ spec fn limit() -> int {{ {bound} }} }}\n"
    decorated = f"// comment\nverus! {{\n\n spec   fn limit() -> int {{ {bound} }}\n}}\n"
    changed = source.replace(str(bound), str(bound + 1))
    extended = source + "verus! { spec fn participant_helper() -> int { 0 } }\n"

    original = _verus_elements(source)
    invariant = _verus_elements(decorated)
    sensitive = _verus_elements(changed)
    added = _verus_elements(extended)
    assert _by_key(original) == {
        key: value for key, value in _by_key(invariant).items() if key in _by_key(original)
    }
    assert specification_hash(original) == specification_hash(invariant)
    assert _by_key(original) != _by_key(sensitive)
    assert specification_hash(original) != specification_hash(sensitive)
    assert all(_by_key(added)[key] == digest for key, digest in _by_key(original).items())
    assert len(added) > len(original)


_SEMANTIC_EDITS = {
    "body": (
        "verus! { spec fn value() -> int { 1 } }",
        "verus! { spec fn value() -> int { 2 } }",
    ),
    "predicate": (
        "verus! { spec fn valid(x: int) -> bool { x > 1 } }",
        "verus! { spec fn valid(x: int) -> bool { x >= 1 } }",
    ),
    "type_invariant": (
        "verus! { #[verifier::type_invariant] spec fn inv(x: int) -> bool { x > 1 } }",
        "verus! { #[verifier::type_invariant] spec fn inv(x: int) -> bool { x >= 1 } }",
    ),
    "requires": (
        "verus! { spec fn value(x: int) -> int requires x > 0, { x } }",
        "verus! { spec fn value(x: int) -> int requires x >= 0, { x } }",
    ),
    "ensures": (
        "verus! { spec fn value(x: int) -> int ensures |r: int| r > x, { x + 1 } }",
        "verus! { spec fn value(x: int) -> int ensures |r: int| r >= x, { x + 1 } }",
    ),
    "decreases": (
        "verus! { spec fn value(x: nat) -> nat decreases x { x } }",
        "verus! { spec fn value(x: nat) -> nat decreases x + 1 { x } }",
    ),
    "generic": (
        "verus! { spec fn identity<T>(x: T) -> T { x } }",
        "verus! { spec fn identity<T: Copy>(x: T) -> T { x } }",
    ),
    "parameter_type": (
        "verus! { spec fn value(x: int) -> int { x } }",
        "verus! { spec fn value(x: nat) -> int { x as int } }",
    ),
    "result_type": (
        "verus! { spec fn value() -> int { 0 } }",
        "verus! { spec fn value() -> nat { 0 } }",
    ),
    "modifier": (
        "verus! { pub open spec fn value() -> int { 0 } }",
        "verus! { pub closed spec fn value() -> int { 0 } }",
    ),
}


@pytest.mark.verus_helper
@given(edit=st.sampled_from(sorted(_SEMANTIC_EDITS)))
@example(edit="body")
def test_verus_complete_stream_detects_every_required_semantic_edit(edit: str) -> None:
    # Feature: spark-verus-e2e-benchmark, Property 6:
    # Complete Element_Hash invariance and sensitivity
    original_source, changed_source = _SEMANTIC_EDITS[edit]
    original = _verus_elements(original_source)
    changed = _verus_elements(changed_source)
    common = set(_by_key(original)) & set(_by_key(changed))
    assert common, f"semantic edit {edit} produced no comparable frozen element"
    assert any(_by_key(original)[key] != _by_key(changed)[key] for key in common)
    assert specification_hash(original) != specification_hash(changed)
    for element in (*original, *changed):
        if element.kind in {"spec_function", "predicate", "type_invariant"}:
            assert "{" in element.tokens and "}" in element.tokens
