from __future__ import annotations

import copy
import hashlib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from harness.config.loader import load_config
from harness.config.model import Config
from harness.spec.elements import SourceSpan, SpecElement

ROOT = Path(__file__).resolve().parents[1]


def _toml_key(value: str) -> str:
    import re

    return value if re.fullmatch(r"[A-Za-z0-9_-]+", value) else __import__("json").dumps(value)


def _toml_value(value: Any) -> str:
    import json

    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, int):
        return str(value)
    if value is None:
        raise ValueError("TOML has no null")
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    raise TypeError(type(value))


def _toml_dumps(value: dict[str, Any]) -> str:
    lines: list[str] = []

    def emit(table: dict[str, Any], path: tuple[str, ...], *, header: bool) -> None:
        if header:
            lines.append("[" + ".".join(_toml_key(item) for item in path) + "]")
        for key, item in table.items():
            if (
                not isinstance(item, dict)
                and not (isinstance(item, list) and item and isinstance(item[0], dict))
                and item is not None
            ):
                lines.append(f"{_toml_key(key)} = {_toml_value(item)}")
        for key, item in table.items():
            if isinstance(item, dict):
                lines.append("")
                emit(item, (*path, key), header=True)
            elif isinstance(item, list) and item and isinstance(item[0], dict):
                for entry in item:
                    lines.append("")
                    lines.append("[[" + ".".join(_toml_key(part) for part in (*path, key)) + "]]")
                    emit(entry, (*path, key), header=False)

    emit(value, (), header=False)
    return "\n".join(lines) + "\n"


class MemoryRepo:
    def __init__(self, task: dict[str, Any] | None = None) -> None:
        self.files: dict[str, bytes] = {}
        for path in (ROOT / "config").rglob("*"):
            if path.is_file():
                self.files[path.relative_to(ROOT).as_posix()] = path.read_bytes()
        self.tags: dict[str, tuple[str, str]] = {}
        self.commit = "a" * 40
        if task is not None:
            self.install_task(task)

    def install_task(self, task: dict[str, Any]) -> None:
        task_id = task["task_id"]
        self.files[f"corpus/tasks/{task_id}/task.toml"] = _toml_dumps(task).encode()

    def read_file(self, commit: str, path: str) -> bytes:
        assert commit == self.commit or commit in self.tags
        return self.files[path]

    def read_tree(self, commit: str, directory: str) -> dict[str, bytes]:
        assert commit == self.commit or commit in self.tags
        prefix = directory.rstrip("/") + "/"
        return {key: value for key, value in self.files.items() if key.startswith(prefix)}

    def tree_hash(self, commit: str, directory: str) -> str:
        digest = hashlib.sha1()
        for path, content in sorted(self.read_tree(commit, directory).items()):
            digest.update(path.encode())
            digest.update(content)
        return digest.hexdigest()

    def list_tags(self, pattern: str = "*") -> tuple[str, ...]:
        import fnmatch

        return tuple(sorted(tag for tag in self.tags if fnmatch.fnmatch(tag, pattern)))

    def tag_message(self, tag: str) -> str:
        return self.tags[tag][1]

    def resolve(self, revision: str) -> str:
        return self.tags.get(revision, (revision, ""))[0]

    def is_ancestor(self, ancestor: str, descendant: str) -> bool:
        return ancestor == descendant

    def create_signed_tag(self, tag: str, commit: str, message: str) -> None:
        if tag in self.tags:
            raise ValueError("tag exists")
        self.tags[tag] = (commit, message)


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def valid_task() -> tuple[dict[str, Any], MemoryRepo]:
    task_id = "binary-search"
    task: dict[str, Any] = {
        "task_id": task_id,
        "track": 1,
        "property_levels": ["functional_correctness"],
        "integer_semantics": "mathematical",
        "track5_selected": False,
        "track6_selected": False,
        "provenance": {
            "source_collection": "newly written",
            "original_tool": "independent",
            "port": "none",
        },
        "topics": ["searching"],
        "runtime_depends_on_input_size": False,
        "frame_condition_opt_in": False,
        "test_vector_time_limit_ms": 1000,
        "matched_task_set": "A",
        "neutral_specification": ["neutral_spec/spec.md"],
        "translations": {
            "spark": ["translations/spark/main.ads"],
            "verus": ["translations/verus/main.rs"],
        },
        "prover_settings": {
            "spark": {
                "primary": "prover_settings/spark/primary.toml",
                "z3_only": "prover_settings/spark/z3_only.toml",
            },
            "verus": {"primary": "prover_settings/verus/primary.toml"},
        },
        "build_files": {},
        "test_drivers": {},
        "test_vectors": [
            {"path": "test_vectors/basic.io", "input": ["1"], "expected_output": ["0"]}
        ],
        "performance_inputs": [
            {
                "path": "performance_inputs/default.perf",
                "expected_output_checksum": "0" * 64,
                "inner_loop_count": 1,
                "per_repetition_time_limit_ms": 1000,
            }
        ],
        "in_source_limit_caps": {
            "spark": {"proof timeout": 0, "proof steps": 0},
            "verus": {"verifier rlimit": 0},
        },
        "escape_hatch_policy": {"spark": {"forbid_all": True}, "verus": {"forbid_all": True}},
        "unverified_baselines": {"c": "c1", "rust": "r1"},
    }
    repo = MemoryRepo()
    base = f"corpus/tasks/{task_id}/"
    contents = {
        "neutral_spec/spec.md": b"Return the matching index.\n",
        "translations/spark/main.ads": b"function Search return Integer;\n",
        "translations/verus/main.rs": b"spec fn search() -> int;\n",
        "build_files/spark/gnat.adc": b"pragma SPARK_Mode (On);\n",
        "build_files/spark/project.gpr": (
            b'project P is for Global_Configuration_Pragmas use "gnat.adc"; end P;\n'
        ),
        "build_files/verus/Cargo.toml": b"[package]\nname='p'\nversion='0.1.0'\n",
        "build_files/verus/.cargo/config.toml": (
            b'[source.crates-io]\nreplace-with="vendored-sources"\n'
            b'[source.vendored-sources]\ndirectory="vendor"\n'
        ),
        "test_drivers/spark/main.adb": b"procedure Main is begin null; end Main;\n",
        "test_drivers/verus/main.rs": b"fn main() {}\n",
        "prover_settings/spark/primary.toml": (
            ROOT / "config/prover_settings/spark.example.toml"
        ).read_bytes(),
        "prover_settings/spark/z3_only.toml": (
            ROOT / "config/prover_settings/spark.example.toml"
        ).read_bytes(),
        "prover_settings/verus/primary.toml": (
            ROOT / "config/prover_settings/verus.example.toml"
        ).read_bytes(),
        "test_vectors/basic.io": b"1\n0\n",
        "performance_inputs/default.perf": b"1\n",
    }
    repo.files.update({base + path: value for path, value in contents.items()})
    task["build_files"] = {
        "spark": [
            {"path": path, "sha256": _digest(contents[path])}
            for path in ("build_files/spark/gnat.adc", "build_files/spark/project.gpr")
        ],
        "verus": [
            {"path": path, "sha256": _digest(contents[path])}
            for path in ("build_files/verus/Cargo.toml", "build_files/verus/.cargo/config.toml")
        ],
    }
    task["test_drivers"] = {
        "spark": {
            "path": "test_drivers/spark/main.adb",
            "sha256": _digest(contents["test_drivers/spark/main.adb"]),
        },
        "verus": {
            "path": "test_drivers/verus/main.rs",
            "sha256": _digest(contents["test_drivers/verus/main.rs"]),
        },
    }
    repo.install_task(task)
    return copy.deepcopy(task), repo


class Extractor:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail

    def extract(
        self,
        tool: str,
        files: Mapping[str, bytes],
        *,
        include_frame_conditions: bool,
    ) -> Sequence[SpecElement]:
        from harness.parsers.protocols import ParseError

        path = next(iter(files))
        if self.fail:
            raise ParseError(path, "synthetic parse failure")
        return [
            SpecElement(f"Example.{tool}", "contract", ("requires", "true"), SourceSpan(path, 1, 1))
        ]


class Formatter:
    def format(self, tool: str, files: Mapping[str, bytes]) -> Mapping[str, bytes]:
        return files


def config_for(repo: MemoryRepo) -> Config:
    return load_config(repo, repo.commit)
