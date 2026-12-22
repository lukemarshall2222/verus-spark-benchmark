"""Property 30: Change-Request goal matching is one-to-one.

**Validates: Requirements 11.9, 11.10, 11.11, 11.12**
"""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from harness.metrics.cr_matching import match_across_cr
from harness.metrics.goals import GoalOutcome, MappedGoal
from harness.metrics.patch import parse_patch


def _goal(line: int, ordinal: int) -> MappedGoal:
    return MappedGoal(
        "spark",
        "valid",
        "p.adb",
        line,
        "P.F",
        "assert",
        ordinal,
        GoalOutcome.PROVED,
        None,
    )


@given(
    deleted=st.integers(min_value=0, max_value=8),
    added=st.integers(min_value=0, max_value=8),
    pre_multiplicity=st.integers(min_value=0, max_value=3),
    post_multiplicity=st.integers(min_value=0, max_value=3),
)
def test_cross_change_request_matching_consumes_each_goal_at_most_once(
    deleted: int, added: int, pre_multiplicity: int, post_multiplicity: int
) -> None:
    # Feature: spark-verus-e2e-benchmark, Property 30: Change-Request goal matching
    # is one-to-one.
    body = [" context-before"]
    body.extend(f"-old-{index}" for index in range(deleted))
    body.extend(f"+new-{index}" for index in range(added))
    body.append(" context-after")
    patch = parse_patch(
        "\n".join(
            [
                "diff --git a/p.adb b/p.adb",
                "--- a/p.adb",
                "+++ b/p.adb",
                f"@@ -1,{deleted + 2} +1,{added + 2} @@",
                *body,
            ]
        )
    )
    pre: list[MappedGoal] = []
    post: list[MappedGoal] = []
    ordinal = 1
    for line in range(2, deleted + 2):
        for _ in range(pre_multiplicity):
            pre.append(_goal(line, ordinal))
            ordinal += 1
    ordinal = 1
    for line in range(2, added + 2):
        for _ in range(post_multiplicity):
            post.append(_goal(line, ordinal))
            ordinal += 1
    # Context goals exercise exact mapped-line matching around insertions/deletions.
    pre.extend((_goal(1, ordinal), _goal(deleted + 2, ordinal + 1)))
    post.extend((_goal(1, ordinal), _goal(added + 2, ordinal + 1)))

    result = match_across_cr(pre, post, patch)
    pre_indices = [match.pre_index for match in result.matched]
    post_indices = [match.post_index for match in result.matched]

    assert len(pre_indices) == len(set(pre_indices))
    assert len(post_indices) == len(set(post_indices))
    assert len(result.matched) + len(result.removed) == len(pre)
    assert len(result.matched) + len(result.added) == len(post)
