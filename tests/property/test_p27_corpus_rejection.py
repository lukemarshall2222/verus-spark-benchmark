"""Property 27: Corpus rejection leaves the Corpus unchanged.

**Validates: Requirements 1.20, 1.23, 1.26, 2.8, 3.17**
"""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st
from tests.task6_support import Extractor, Formatter, valid_task

from harness.corpus.accept import Rejected, accept_task


@given(st.sampled_from(("missing", "disallowed", "parse")))
def test_rejection_is_atomic_and_reports_each_failure(defect: str) -> None:
    # Feature: spark-verus-e2e-benchmark, Property 27: Corpus rejection leaves the Corpus unchanged
    task, repo = valid_task()
    extractor = Extractor(fail=defect == "parse")
    expected = "translations"
    if defect == "missing":
        del task["integer_semantics"]
        expected = "integer_semantics"
        repo.install_task(task)
    elif defect == "disallowed":
        task["track"] = 6
        expected = "track"
        repo.install_task(task)
    before_tags = dict(repo.tags)
    before_files = dict(repo.files)

    result = accept_task(repo, repo.commit, extractor, Formatter())

    assert isinstance(result, Rejected)
    assert repo.tags == before_tags
    assert repo.files == before_files
    assert any(expected in error.field for error in result.errors)
