"""Deterministic Mariposa-style SMT query mutations."""

from __future__ import annotations

import hashlib
import json
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from harness.adapters.base import QueryFile
from harness.config.model import Config, UnconfirmedError
from harness.mutation.common import MutationNotRun, QueryMutationKind
from harness.smtlib import commands

_SMTLIB_FORMATS = frozenset({"smtlib", "smt-lib", "smt2", "smtlib2"})
_DECLARATIONS = frozenset(
    {
        b"declare-const",
        b"declare-fun",
        b"declare-sort",
        b"define-const",
        b"define-fun",
        b"define-fun-rec",
        b"define-sort",
    }
)


@dataclass(frozen=True, slots=True)
class SolverMutationFact:
    query_format: str
    seed_support: bool


@dataclass(frozen=True, slots=True)
class SavedQuery:
    proof_goal: str
    query: QueryFile


@dataclass(frozen=True, slots=True)
class MutatedQuery:
    proof_goal: str
    original_key: str
    solver: str
    content: bytes
    rename_map: Mapping[str, str] = field(default_factory=dict)
    solver_seed: int | None = None


@dataclass(frozen=True, slots=True)
class QueryMutation:
    kind: QueryMutationKind
    seed: int
    queries: tuple[MutatedQuery, ...]
    applied_solver_set: tuple[str, ...]
    excluded_solvers_per_goal: Mapping[str, tuple[str, ...]]
    solvers_without_saved_query: Mapping[str, tuple[str, ...]]


@dataclass(frozen=True, slots=True)
class _Token:
    start: int
    end: int
    value: bytes
    atom: bool


def _tokens(script: bytes) -> tuple[_Token, ...]:
    result: list[_Token] = []
    index = 0
    while index < len(script):
        byte = script[index]
        if byte in b" \t\r\n":
            index += 1
            continue
        if byte == ord(";"):
            end = script.find(b"\n", index)
            index = len(script) if end < 0 else end + 1
            continue
        if byte == ord('"'):
            start = index
            index += 1
            while index < len(script):
                if script[index] == ord('"'):
                    if index + 1 < len(script) and script[index + 1] == ord('"'):
                        index += 2
                        continue
                    index += 1
                    break
                index += 1
            result.append(_Token(start, index, script[start:index], False))
            continue
        if byte == ord("|"):
            start = index
            index += 1
            while index < len(script):
                if script[index] == ord("\\") and index + 1 < len(script):
                    index += 2
                    continue
                if script[index] == ord("|"):
                    index += 1
                    break
                index += 1
            result.append(_Token(start, index, script[start:index], True))
            continue
        if byte in b"()":
            result.append(_Token(index, index + 1, script[index : index + 1], False))
            index += 1
            continue
        start = index
        while index < len(script) and script[index] not in b"() \t\r\n;":
            index += 1
        result.append(_Token(start, index, script[start:index], True))
    return tuple(result)


def _command_atoms(command: bytes) -> tuple[bytes, ...]:
    return tuple(token.value for token in _tokens(command) if token.atom)


def _derived_seed(seed: int, query: SavedQuery) -> int:
    digest = hashlib.sha256()
    digest.update(seed.to_bytes(16, "big", signed=True))
    digest.update(query.proof_goal.encode())
    digest.update(b"\x00")
    digest.update(query.query.key.encode())
    digest.update(b"\x00")
    digest.update(query.query.solver.encode())
    return int.from_bytes(digest.digest()[:8], "big")


def _declared_symbols(script: bytes) -> tuple[bytes, ...]:
    result: list[bytes] = []
    for command in commands(script):
        atoms = _command_atoms(command)
        if len(atoms) >= 2 and atoms[0].lower() in _DECLARATIONS:
            symbol = atoms[1]
            if symbol not in result:
                result.append(symbol)
    return tuple(result)


def _replace_atoms(script: bytes, replacements: Mapping[bytes, bytes]) -> bytes:
    output = bytearray()
    previous = 0
    for token in _tokens(script):
        replacement = replacements.get(token.value) if token.atom else None
        if replacement is None:
            continue
        output.extend(script[previous : token.start])
        output.extend(replacement)
        previous = token.end
    output.extend(script[previous:])
    return bytes(output)


def _rename_symbols(script: bytes, seed: int) -> tuple[bytes, dict[str, str]] | None:
    symbols = _declared_symbols(script)
    if not symbols:
        return None
    rng = random.Random(seed)
    used = {token.value for token in _tokens(script) if token.atom}
    replacements: dict[bytes, bytes] = {}
    for index, symbol in enumerate(symbols):
        while True:
            candidate = f"|mariposa_{rng.getrandbits(64):016x}_{index}|".encode()
            if candidate not in used:
                break
        replacements[symbol] = candidate
        used.add(candidate)
    return (
        _replace_atoms(script, replacements),
        {
            key.decode(errors="strict"): value.decode(errors="strict")
            for key, value in replacements.items()
        },
    )


def _shuffle_assertions(script: bytes, seed: int) -> bytes | None:
    values = list(commands(script))
    positions = [
        index
        for index, command in enumerate(values)
        if _command_atoms(command) and _command_atoms(command)[0].lower() == b"assert"
    ]
    if len(positions) < 2:
        return None
    assertions = [values[index] for index in positions]
    shuffled = list(assertions)
    random.Random(seed).shuffle(shuffled)
    if shuffled == assertions:
        shuffled = assertions[1:] + assertions[:1]
    for index, command in zip(positions, shuffled, strict=True):
        values[index] = command
    return b"\n".join(values) + b"\n"


def _change_seed(script: bytes, solver_seed: int) -> bytes:
    option = f"(set-option :random-seed {solver_seed})".encode()
    values = list(commands(script))
    replaced = False
    for index, command in enumerate(values):
        atoms = _command_atoms(command)
        if (
            len(atoms) >= 2
            and atoms[0].lower() == b"set-option"
            and atoms[1].lower() in {b":random-seed", b":smt.random_seed", b":seed"}
        ):
            values[index] = option
            replaced = True
    if not replaced:
        values.insert(0, option)
    return b"\n".join(values) + b"\n"


def solver_facts(config: Config, tool: str) -> Mapping[str, SolverMutationFact]:
    """Read confirmed query formats and seed support without inventing applicability."""

    try:
        confirmation_p = config.confirmation("P")
        raw_facts = confirmation_p.values.get("solver_facts")
        if not isinstance(raw_facts, str):
            raise UnconfirmedError("confirmation 'P' has no solver_facts")
        parsed = json.loads(raw_facts)
        if not isinstance(parsed, dict):
            raise ValueError("solver_facts must decode to an object")
        if tool.lower() == "spark":
            confirmation_o = config.confirmation("O")
            raw_formats = confirmation_o.values.get("query_formats")
            if not isinstance(raw_formats, str):
                raise UnconfirmedError("confirmation 'O' has no query_formats")
            formats = json.loads(raw_formats)
            if not isinstance(formats, dict):
                raise ValueError("query_formats must decode to an object")
        else:
            formats = {}
    except (json.JSONDecodeError, TypeError) as error:
        raise UnconfirmedError(f"invalid confirmed Solver applicability: {error}") from error

    facts: dict[str, SolverMutationFact] = {}
    for solver, raw in parsed.items():
        if not isinstance(raw, dict):
            continue
        name = str(solver)
        if tool.lower() == "verus" and name == "verus_z3":
            name = "z3"
        query_format = raw.get("query_format")
        seed_support = raw.get("seed_support")
        if not isinstance(query_format, str) or not isinstance(seed_support, bool):
            continue
        if tool.lower() == "spark" and name in formats:
            confirmed_format = formats[name]
            if not isinstance(confirmed_format, str) or confirmed_format != query_format:
                raise UnconfirmedError(f"confirmations O and P disagree for Solver {name}")
        facts[name] = SolverMutationFact(query_format, seed_support)
    return facts


def _applicable(kind: QueryMutationKind, fact: SolverMutationFact) -> bool:
    if kind in {QueryMutationKind.SYMBOL_RENAMING, QueryMutationKind.ASSERTION_SHUFFLING}:
        return fact.query_format.lower() in _SMTLIB_FORMATS
    if kind in {QueryMutationKind.SOLVER_SEED_CHANGE, QueryMutationKind.DEFAULT_SEED_RERUN}:
        return fact.seed_support


def mutate_queries(
    saved_queries: Sequence[SavedQuery],
    kind: QueryMutationKind,
    *,
    seed: int,
    solver_set: Sequence[str],
    facts: Mapping[str, SolverMutationFact],
    solver_seed: int | None = None,
) -> QueryMutation | MutationNotRun:
    """Apply one mutation to every saved query for every applicable Solver."""

    solvers = tuple(dict.fromkeys(str(item) for item in solver_set))
    missing_facts = [solver for solver in solvers if solver not in facts]
    if missing_facts:
        return MutationNotRun(
            "missing confirmed applicability for Solver(s): " + ", ".join(missing_facts)
        )
    if not saved_queries:
        return MutationNotRun("missing saved queries")
    if kind is QueryMutationKind.SOLVER_SEED_CHANGE and solver_seed is None:
        return MutationNotRun("Solver seed change has no recorded seed")

    goals = tuple(dict.fromkeys(item.proof_goal for item in saved_queries))
    excluded = {
        goal: tuple(solver for solver in solvers if not _applicable(kind, facts[solver]))
        for goal in goals
    }
    applicable_solvers = tuple(solver for solver in solvers if _applicable(kind, facts[solver]))
    if not applicable_solvers:
        return MutationNotRun("no applicable Solver for query mutation")
    by_goal_solver = {(item.proof_goal, item.query.solver): item for item in saved_queries}
    without = {
        goal: tuple(solver for solver in applicable_solvers if (goal, solver) not in by_goal_solver)
        for goal in goals
    }

    output: list[MutatedQuery] = []
    changed = False
    for item in saved_queries:
        if item.query.solver not in applicable_solvers:
            continue
        query_seed = _derived_seed(seed, item)
        rename_map: Mapping[str, str] = {}
        query_solver_seed: int | None = None
        if kind is QueryMutationKind.SYMBOL_RENAMING:
            renamed = _rename_symbols(item.query.content, query_seed)
            if renamed is None:
                content = item.query.content
            else:
                content, rename_map = renamed
                changed = True
        elif kind is QueryMutationKind.ASSERTION_SHUFFLING:
            shuffled = _shuffle_assertions(item.query.content, query_seed)
            content = item.query.content if shuffled is None else shuffled
            changed = changed or shuffled is not None
        elif kind is QueryMutationKind.SOLVER_SEED_CHANGE:
            assert solver_seed is not None
            content = _change_seed(item.query.content, solver_seed)
            query_solver_seed = solver_seed
            changed = changed or content != item.query.content
        elif kind is QueryMutationKind.DEFAULT_SEED_RERUN:
            content = item.query.content
        else:  # pragma: no cover - closed enum
            raise ValueError(f"unsupported query mutation {kind}")
        output.append(
            MutatedQuery(
                item.proof_goal,
                item.query.key,
                item.query.solver,
                content,
                rename_map,
                query_solver_seed,
            )
        )
    if not output:
        return MutationNotRun("missing saved queries for applicable Solvers")
    if (
        kind in {QueryMutationKind.SYMBOL_RENAMING, QueryMutationKind.ASSERTION_SHUFFLING}
        and not changed
    ):
        reason = (
            "no renamable query symbol"
            if kind is QueryMutationKind.SYMBOL_RENAMING
            else "no second legal assertion order"
        )
        return MutationNotRun(reason)
    return QueryMutation(kind, seed, tuple(output), solvers, excluded, without)


_QUERY_MAGIC = b"HARNESS-MUTATED-QUERIES\x00\x01"


def encode_queries(queries: Sequence[MutatedQuery]) -> bytes:
    """Encode query identity and bytes into one deterministic archive artifact."""

    output = bytearray(_QUERY_MAGIC)
    ordered = sorted(queries, key=lambda item: (item.proof_goal, item.solver, item.original_key))
    output.extend(len(ordered).to_bytes(8, "big"))
    for query in ordered:
        for value in (
            query.proof_goal.encode(),
            query.original_key.encode(),
            query.solver.encode(),
            query.content,
        ):
            output.extend(len(value).to_bytes(8, "big"))
            output.extend(value)
    return bytes(output)
