"""Task 23 fixture catalog completeness and semantic controls."""

from __future__ import annotations

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent / "fixtures" / "tasks"


def _catalog() -> dict[str, object]:
    return tomllib.loads((ROOT / "catalog.toml").read_text(encoding="utf-8"))


def test_fixture_catalog_covers_every_required_case_and_corpus_part() -> None:
    value = _catalog()
    fixtures = value["fixtures"]
    assert isinstance(fixtures, list)
    identifiers = {str(item["id"]) for item in fixtures}
    required = {
        "trivially-provable",
        "known-unproved",
        "runtime-failure",
        "track7-shared-counter",
        "analysis-coverage",
        "ada-overload",
        "verus-body-one",
        "verus-body-two",
        "spark-semantic-controls",
        "elaboration-object-initializer",
        "elaboration-constrained-constant",
        "elaboration-body-statements",
        "elaboration-nested-package",
        "spark-two-unit-ownership-error",
        "spark-data-flow-contracts",
        "verus-runtime-obligations",
        "verus-module-items",
        "spark-tool-error",
        "verus-tool-error",
    }
    assert required <= identifiers
    candidates = {str(item["candidate"]) for item in fixtures if "candidate" in item}
    assert candidates == {
        "pragma Assume",
        "pragma Annotate GNATprove False_Positive",
        "pragma Annotate GNATprove Intentional",
        "SPARK_Mode Off region",
        "GNATprove Skip_Proof annotation",
        "GNATprove Skip_Flow_And_Proof annotation",
        "imported subprogram with contract and no body",
        "assume",
        "admit",
        "verifier external_body",
        "verifier external",
        "assume_specification",
        "external_fn_specification",
        "external_type_specification",
        "exec_allows_no_decreases_clause",
    }
    for fixture in fixtures:
        assert (ROOT / str(fixture["spark_source"])).is_file()
        assert (ROOT / str(fixture["verus_source"])).is_file()
    shared = value["shared"]
    assert isinstance(shared, dict)
    paths = [
        shared["neutral_specification"],
        *shared["spark_build_files"],
        *shared["verus_build_files"],
        shared["spark_test_driver"],
        shared["verus_test_driver"],
        *shared["test_vectors"],
    ]
    assert all((ROOT / str(path)).is_file() for path in paths)


def test_semantic_change_and_comment_control_sources_are_distinct() -> None:
    one = (ROOT / "sources/spec_one.rs").read_text()
    two = (ROOT / "sources/spec_two.rs").read_text()
    assert "{ 1 }" in one and "{ 2 }" in two
    spark = (ROOT / "sources/semantic.ads").read_text()
    assert "function Value" in spark
    assert "Dynamic_Predicate" in spark
    assert "Pre =>" in spark and "Post =>" in spark
