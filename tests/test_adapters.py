from __future__ import annotations

from collections.abc import Sequence

import pytest
import zstandard

from harness.adapters.base import ProcessResult, QueryFile, classify_exit
from harness.adapters.baseline import (
    BuildConfiguration,
    c_baseline_build,
    performance_builds,
    spark_build,
    verus_build,
)
from harness.adapters.formatters import GnatFormatter, VerusFormatter
from harness.adapters.gnatprove import GnatproveMode
from harness.adapters.gnatprove import build_command as build_gnatprove_command
from harness.adapters.queries_spark import SparkQueryDescriptor, collect_saved_queries
from harness.adapters.queries_verus import compress_query, split_incremental_log
from harness.adapters.replay import Solver, replay_query
from harness.adapters.verus import (
    VerusMode,
    build_cargo_command,
)
from harness.adapters.verus import build_command as build_verus_command

SPARK_SETTINGS: dict[str, object] = {
    "provers": ["cvc5", "z3", "altergo"],
    "steps": 100_000,
    "timeout_seconds": 300,
    "memory_limit_mb": 4096,
    "proof_mode": "per_check:lazy",
    "counterexamples": False,
    "proof_warnings": False,
    "checks_as_errors": True,
    "keep_going": True,
    "force": True,
    "analyze_all_units": True,
    "cores": 8,
}
VERUS_SETTINGS: dict[str, object] = {
    "rlimit": 100,
    "timeout_seconds": 300,
    "num_threads": 8,
    "multiple_errors": 2,
    "auto_recommends_check": False,
    "output_json": True,
    "smt_random_seed": 7,
}


def test_gnatprove_command_has_exact_explicit_switches() -> None:
    command = build_gnatprove_command(
        SPARK_SETTINGS,
        4,
        GnatproveMode(
            archive_queries=True,
            checks_as_errors_distinct=True,
            primary_provers=("cvc5", "z3", "altergo"),
        ),
        project_file="corpus/build/task.gpr",
    )

    assert command == (
        "gnatprove",
        "-P",
        "corpus/build/task.gpr",
        "--prover=cvc5,z3,altergo",
        "--steps=100000",
        "--timeout=300",
        "--memlimit=4096",
        "--proof=per_check:lazy",
        "--counterexamples=off",
        "--proof-warnings=off",
        "-k",
        "-j4",
        "-f",
        "-U",
        "--output-header",
        "--report=statistics",
        "--checks-as-errors=on",
        "--debug-save-vcs",
    )
    assert not {"--level", "--replay", "--memcached-server"}.intersection(command)


def test_gnatprove_checks_as_errors_requires_confirmation() -> None:
    command = build_gnatprove_command(SPARK_SETTINGS, 8, GnatproveMode())
    assert "--checks-as-errors=on" not in command


def test_gnatprove_z3_only_uses_z3_and_why3_configuration() -> None:
    command = build_gnatprove_command(
        SPARK_SETTINGS,
        2,
        GnatproveMode(condition="z3_only", why3_conf="run/why3.conf"),
    )
    assert "--prover=z3" in command
    assert "--why3-conf=run/why3.conf" in command
    with pytest.raises(ValueError, match="why3_conf"):
        build_gnatprove_command(SPARK_SETTINGS, 2, GnatproveMode(condition="z3_only"))


def test_gnatprove_rejects_primary_solver_drift() -> None:
    with pytest.raises(ValueError, match="Primary solver set"):
        build_gnatprove_command(
            SPARK_SETTINGS,
            8,
            GnatproveMode(primary_provers=("z3",)),
        )


def test_verus_command_has_exact_switches_and_core_count() -> None:
    command = build_verus_command(
        VERUS_SETTINGS,
        3,
        VerusMode(archive_queries=True, smt_random_seed=19),
        source_file="solution/src/lib.rs",
    )

    assert command == (
        "verus",
        "solution/src/lib.rs",
        "--num-threads",
        "3",
        "--rlimit",
        "100",
        "--multiple-errors",
        "2",
        "--no-auto-recommends-check",
        "--time",
        "--output-json",
        "--smt-option",
        "smt.random_seed=19",
        "--log",
        "smt",
        "--log",
        "smt-transcript",
    )


def test_verus_solver_version_change_and_z3_only_rejection() -> None:
    command = build_verus_command(
        VERUS_SETTINGS,
        8,
        VerusMode(solver_version_change=True),
    )
    assert command[-2:] == ("-V", "no-solver-version-check")
    with pytest.raises(ValueError, match="only to SPARK"):
        build_verus_command(VERUS_SETTINGS, 8, VerusMode(condition="z3_only"))


def test_cargo_build_is_offline_and_uses_fresh_target() -> None:
    assert build_cargo_command("corpus/Cargo.toml", "run/target", release=True) == (
        "cargo",
        "build",
        "--offline",
        "--manifest-path",
        "corpus/Cargo.toml",
        "--target-dir",
        "run/target",
        "--release",
    )


def test_exit_status_mapping_fails_closed() -> None:
    mapping = {"0": "success", "1": "unproved", "9": "future"}
    assert classify_exit(0, mapping) == "success"
    assert classify_exit(1, mapping) == "unproved"
    assert classify_exit(2, mapping) == "error"
    assert classify_exit(9, mapping) == "error"


def test_mariposa_style_split_preserves_only_active_frames() -> None:
    log = b"""; prelude comment with )
(set-option :produce-models true)
(declare-const a Bool)
(declare-const b Bool)
(push 1)
(assert (! a :named |a goal|))
(check-sat)
(get-model)
(pop 1)
(assert b)
(check-sat-assuming ())
"""
    first, second = split_incremental_log(log, function="crate::f")

    assert first.key == "crate::f#1"
    assert b"(assert (! a :named |a goal|))" in first.content
    assert b"(assert b)" not in first.content
    assert b"(get-model)" not in first.content
    assert b"(assert b)" in second.content
    assert b"(assert (! a :named |a goal|))" not in second.content
    assert first.content.endswith(b"(check-sat)\n(exit)\n")
    assert second.content.endswith(b"(check-sat-assuming ())\n(exit)\n")


def test_query_split_rejects_malformed_stack_and_parentheses() -> None:
    with pytest.raises(ValueError, match="pops beyond"):
        split_incremental_log(b"(pop 1)\n(check-sat)\n")
    with pytest.raises(ValueError, match="inside a command"):
        split_incremental_log(b"(assert true\n")


def test_query_compression_hashes_uncompressed_content() -> None:
    query = QueryFile("f#1", "z3", b"(check-sat)\n")
    captured = compress_query(query)
    assert zstandard.ZstdDecompressor().decompress(captured.compressed) == query.content
    assert len(captured.content_hash) == 64


def test_spark_query_capture_uses_confirmation_descriptors() -> None:
    descriptor = SparkQueryDescriptor(
        "gnatprove/vcs/g1-z3.smt2",
        "goal-1",
        "z3",
        ("z3", "-smt2", "-in"),
        {"timeout_seconds": 5, "rlimit": 100},
    )
    captured = collect_saved_queries(
        {"gnatprove/vcs/g1-z3.smt2": b"(check-sat)\n"},
        (descriptor,),
    )
    assert captured[0].query.key == "goal-1:z3"
    assert captured[0].query.command == ("z3", "-smt2", "-in")
    assert captured[0].query.limits == {"timeout_seconds": 5, "rlimit": 100}


def test_spark_query_capture_rejects_ambiguous_pattern() -> None:
    descriptor = SparkQueryDescriptor("*.smt2", "goal-1", "z3", ("z3",), {})
    with pytest.raises(ValueError, match="matched 2"):
        collect_saved_queries({"a.smt2": b"", "b.smt2": b""}, (descriptor,))


def test_query_replay_uses_recorded_command_limits_and_version() -> None:
    calls: list[tuple[tuple[str, ...], bytes, int | None]] = []

    def execute(argv: Sequence[str], stdin: bytes, timeout: int | None) -> ProcessResult:
        command = tuple(argv)
        calls.append((command, stdin, timeout))
        if command == ("z3", "--version"):
            return ProcessResult(0, b"Z3 version 4.13.0\n")
        return ProcessResult(0, b"unsat\n")

    result = replay_query(
        QueryFile("f#1", "z3", b"(check-sat)\n", command=("z3", "-smt2", "-in")),
        Solver("z3", "z3"),
        {"timeout_seconds": 7, "rlimit": 10, "rlimit_scale": 3},
        executor=execute,
    )

    assert result.result == "unsat"
    assert result.version == "Z3 version 4.13.0"
    assert calls[0][0] == ("z3", "-smt2", "-in")
    assert calls[0][1].startswith(b"(set-option :rlimit 30)\n")
    assert calls[0][2] == 7


def test_query_replay_rejects_wrong_solver_and_non_smtlib() -> None:
    with pytest.raises(ValueError, match="not cvc5"):
        replay_query(QueryFile("q", "z3", b""), Solver("cvc5", "cvc5"), {})
    with pytest.raises(ValueError, match="not replayable"):
        replay_query(
            QueryFile("q", "altergo", b"", query_format="native"),
            Solver("altergo", "alt-ergo"),
            {},
        )


def test_test_builds_force_runtime_and_overflow_checks() -> None:
    spark = spark_build(
        "spark@sha256:x",
        "task.gpr",
        "run/obj",
        ("-O2",),
        checks=True,
        test=True,
    )
    verus = verus_build(
        "verus@sha256:x",
        "Cargo.toml",
        "run/target",
        ("--release",),
        overflow_checks=True,
        test=True,
    )
    assert spark.configuration is BuildConfiguration.TEST_SPARK
    assert "-gnato" in spark.compiler_flags
    assert verus.configuration is BuildConfiguration.TEST_VERUS
    assert "overflow-checks=true" in verus.compiler_flags
    assert "--offline" in verus.argv


def test_baseline_build_includes_immutable_test_driver() -> None:
    plan = c_baseline_build(
        "baseline@sha256:x",
        ("src/baseline.c",),
        "corpus/driver.c",
        "run/test-driver",
        ("-O2",),
    )
    assert plan.compiler == "gcc"
    assert "corpus/driver.c" in plan.argv
    assert plan.argv[-2:] == ("-o", "run/test-driver")


def test_performance_builds_cover_every_configuration() -> None:
    plans = performance_builds(
        {"spark": "spark", "verus": "verus", "baseline_c": "baseline"},
        {
            "spark_checks_on": ("-O2", "-gnato"),
            "spark_checks_off": ("-O2", "-gnatp"),
            "verus_release": ("--release", "overflow-checks=false", "lto=false"),
            "verus_release_overflow": (
                "--release",
                "overflow-checks=true",
                "lto=false",
            ),
            "c_baseline": ("-O2",),
            "rust_baseline": ("--release", "lto=false"),
        },
        spark_project="task.gpr",
        spark_object_root="run/obj",
        verus_manifest="Cargo.toml",
        verus_target_root="run/verus",
        c_sources=("baseline.c",),
        c_driver="driver.c",
        c_output="run/c",
        rust_manifest="baseline/Cargo.toml",
        rust_target="run/rust",
    )
    assert {plan.configuration for plan in plans} == {
        BuildConfiguration.SPARK_CHECKS_ON,
        BuildConfiguration.SPARK_CHECKS_OFF,
        BuildConfiguration.VERUS_RELEASE,
        BuildConfiguration.VERUS_RELEASE_OVERFLOW,
        BuildConfiguration.C_BASELINE,
        BuildConfiguration.RUST_BASELINE,
    }


def test_formatters_use_pipes_and_preserve_repository_files() -> None:
    calls: list[tuple[str, tuple[str, ...], bytes]] = []

    def execute(image: str, argv: Sequence[str], stdin: bytes) -> bytes:
        calls.append((image, tuple(argv), stdin))
        return stdin.strip() + b"\n"

    gnat = GnatFormatter("spark-image", execute)
    verus = VerusFormatter("verus-image", execute)
    assert gnat.format("spark", {"src/a.adb": b"  ada  "}) == {"src/a.adb": b"ada\n"}
    assert verus.format("verus", {"src/lib.rs": b"  rust  "}) == {"src/lib.rs": b"rust\n"}
    assert calls == [
        ("spark-image", ("gnatformat", "--pipe", "src/a.adb"), b"  ada  "),
        ("verus-image", ("verusfmt", "--stdin", "src/lib.rs"), b"  rust  "),
    ]


def test_formatter_rejects_wrong_tool() -> None:
    formatter = GnatFormatter("spark-image", lambda _image, _argv, stdin: stdin)
    with pytest.raises(ValueError, match="supports only spark"):
        formatter.format("verus", {"x.rs": b""})
