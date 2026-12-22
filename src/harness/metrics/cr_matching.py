"""One-to-one Proof_Goal matching across a Change_Request patch."""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Sequence
from dataclasses import dataclass

from harness.canonical import NOT_AVAILABLE
from harness.metrics.goals import MappedGoal
from harness.metrics.patch import LineMap


@dataclass(frozen=True, slots=True)
class GoalMatch:
    pre_index: int
    post_index: int
    pre_goal: MappedGoal
    post_goal: MappedGoal


@dataclass(frozen=True, slots=True)
class GoalMatches:
    matched: tuple[GoalMatch, ...]
    removed: tuple[MappedGoal, ...]
    added: tuple[MappedGoal, ...]


def _known(goal: MappedGoal) -> bool:
    return (
        goal.file != NOT_AVAILABLE
        and isinstance(goal.line, int)
        and goal.enclosing_unit != NOT_AVAILABLE
        and goal.check_kind != NOT_AVAILABLE
    )


def _position_key(item: tuple[int, MappedGoal]) -> tuple[int, int, int]:
    index, goal = item
    ordinal = goal.position_ordinal if isinstance(goal.position_ordinal, int) else 2**31
    line = goal.line if isinstance(goal.line, int) else 2**31
    return ordinal, line, index


def match_across_cr(
    pre: Sequence[MappedGoal], post: Sequence[MappedGoal], patch: LineMap
) -> GoalMatches:
    """Match pre- and post-change goals through *patch* exactly once."""

    available_post = set(range(len(post)))
    matches: list[GoalMatch] = []

    # Unchanged pre-change lines match exact mapped locations. Queues pair
    # duplicate goals in position order while consuming each post goal once.
    outside_post: dict[tuple[str, str, str, str, int], deque[int]] = defaultdict(deque)
    for index, goal in sorted(enumerate(post), key=_position_key):
        if not _known(goal):
            continue
        assert isinstance(goal.line, int)
        exact_key = (goal.tool, goal.file, goal.enclosing_unit, goal.check_kind, goal.line)
        outside_post[exact_key].append(index)

    inside_pre: list[tuple[int, MappedGoal]] = []
    for pre_index, goal in sorted(enumerate(pre), key=_position_key):
        if not _known(goal):
            continue
        assert isinstance(goal.line, int)
        mapped_file = patch.map_file(goal.file)
        if mapped_file is None:
            continue
        if patch.pre_changed(goal.file, goal.line):
            inside_pre.append((pre_index, goal))
            continue
        mapped_line = patch.map_line(goal.file, goal.line)
        if mapped_line is None:
            continue
        exact_key = (goal.tool, mapped_file, goal.enclosing_unit, goal.check_kind, mapped_line)
        candidates = outside_post.get(exact_key)
        while candidates and candidates[0] not in available_post:
            candidates.popleft()
        if candidates:
            post_index = candidates.popleft()
            available_post.remove(post_index)
            matches.append(GoalMatch(pre_index, post_index, goal, post[post_index]))

    # Changed lines use source-order ordinals, separately for each Tool,
    # mapped file, enclosing unit, and check kind on each side.
    pre_groups: dict[tuple[str, str, str, str], list[tuple[int, MappedGoal]]] = defaultdict(list)
    for pre_index, goal in inside_pre:
        mapped_file = patch.map_file(goal.file)
        assert mapped_file is not None
        pre_groups[(goal.tool, mapped_file, goal.enclosing_unit, goal.check_kind)].append(
            (pre_index, goal)
        )

    post_groups: dict[tuple[str, str, str, str], list[tuple[int, MappedGoal]]] = defaultdict(list)
    for post_index, goal in enumerate(post):
        if post_index not in available_post or not _known(goal):
            continue
        assert isinstance(goal.line, int)
        if not patch.post_added(goal.file, goal.line):
            continue
        post_groups[(goal.tool, goal.file, goal.enclosing_unit, goal.check_kind)].append(
            (post_index, goal)
        )

    for group_key, pre_group in pre_groups.items():
        pre_group.sort(key=lambda item: (int(item[1].line), _position_key(item)))
        post_group = sorted(
            post_groups.get(group_key, ()),
            key=lambda item: (int(item[1].line), _position_key(item)),
        )
        for (pre_index, pre_goal), (post_index, post_goal) in zip(
            pre_group, post_group, strict=False
        ):
            if post_index not in available_post:
                continue
            available_post.remove(post_index)
            matches.append(GoalMatch(pre_index, post_index, pre_goal, post_goal))

    matches.sort(key=lambda match: match.pre_index)
    matched_pre = {match.pre_index for match in matches}
    removed = tuple(goal for index, goal in enumerate(pre) if index not in matched_pre)
    added = tuple(goal for index, goal in enumerate(post) if index in available_post)
    return GoalMatches(tuple(matches), removed, added)
