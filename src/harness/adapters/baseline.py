"""Build plans for Test_Vector, performance, and unverified baseline code."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from harness.adapters.base import require_nonempty_path


class BuildConfiguration(StrEnum):
    TEST_SPARK = "test_spark"
    TEST_VERUS = "test_verus"
    SPARK_CHECKS_ON = "spark_checks_on"
    SPARK_CHECKS_OFF = "spark_checks_off"
    VERUS_RELEASE = "verus_release"
    VERUS_RELEASE_OVERFLOW = "verus_release_overflow"
    C_BASELINE = "c_baseline"
    RUST_BASELINE = "rust_baseline"


@dataclass(frozen=True, slots=True)
class BuildPlan:
    """A compiler command and the exact flags to record in a Run_Record."""

    configuration: BuildConfiguration
    image: str
    compiler: str
    argv: tuple[str, ...]
    compiler_flags: tuple[str, ...]
    environment: Mapping[str, str] = field(default_factory=dict)


def _flags(values: Sequence[object]) -> tuple[str, ...]:
    flags = tuple(str(value) for value in values)
    if any(not value for value in flags):
        raise ValueError("compiler flags must be non-empty")
    return flags


def _cargo_flags(flags: tuple[str, ...]) -> tuple[str, ...]:
    result: list[str] = []
    for flag in flags:
        if flag == "--release":
            result.append(flag)
        elif "=" in flag:
            key, value = flag.split("=", 1)
            result.extend(("--config", f"profile.release.{key}={value}"))
        else:
            result.append(flag)
    return tuple(result)


def c_baseline_build(
    image: str,
    sources: Sequence[str],
    test_driver: str,
    output: str,
    flags: Sequence[object],
) -> BuildPlan:
    """Compile a C baseline and the immutable Corpus Test_Driver."""

    if not sources:
        raise ValueError("at least one C baseline source is required")
    driver = require_nonempty_path(test_driver, "test_driver")
    destination = require_nonempty_path(output, "output")
    compiler_flags = _flags(flags)
    command = ("gcc", *compiler_flags, *sources, driver, "-o", destination)
    return BuildPlan(
        BuildConfiguration.C_BASELINE,
        image,
        "gcc",
        command,
        compiler_flags,
    )


def rust_baseline_build(
    image: str,
    manifest_path: str,
    target_dir: str,
    flags: Sequence[object],
) -> BuildPlan:
    """Build a plain Rust baseline offline with the Verus image's rustc."""

    manifest = require_nonempty_path(manifest_path, "manifest_path")
    target = require_nonempty_path(target_dir, "target_dir")
    compiler_flags = _flags(flags)
    command = (
        "cargo",
        "build",
        "--offline",
        "--manifest-path",
        manifest,
        "--target-dir",
        target,
        *_cargo_flags(compiler_flags),
    )
    return BuildPlan(
        BuildConfiguration.RUST_BASELINE,
        image,
        "rustc",
        command,
        compiler_flags,
    )


def spark_build(
    image: str,
    project_file: str,
    object_dir: str,
    flags: Sequence[object],
    *,
    checks: bool,
    test: bool = False,
) -> BuildPlan:
    """Build SPARK through the Corpus project with explicit check mode."""

    project = require_nonempty_path(project_file, "project_file")
    target = require_nonempty_path(object_dir, "object_dir")
    compiler_flags = _flags(flags)
    check_flag = "-gnato" if checks else "-gnatp"
    if test and not checks:
        raise ValueError("SPARK test builds must enable runtime checks")
    if checks and "-gnatp" in compiler_flags:
        raise ValueError("checks-on build contains the checks-suppressed flag")
    if not checks and "-gnato" in compiler_flags:
        raise ValueError("checks-off build contains a runtime-check flag")
    recorded_flags = (
        compiler_flags if check_flag in compiler_flags else (*compiler_flags, check_flag)
    )
    configuration = (
        BuildConfiguration.TEST_SPARK
        if test
        else (BuildConfiguration.SPARK_CHECKS_ON if checks else BuildConfiguration.SPARK_CHECKS_OFF)
    )
    command = (
        "gprbuild",
        "-P",
        project,
        "-p",
        "-f",
        f"--relocate-build-tree={target}",
        "-cargs:Ada",
        *recorded_flags,
    )
    return BuildPlan(configuration, image, "gnat", command, recorded_flags)


def verus_build(
    image: str,
    manifest_path: str,
    target_dir: str,
    flags: Sequence[object],
    *,
    overflow_checks: bool,
    test: bool = False,
) -> BuildPlan:
    """Build verified Rust offline with the declared overflow-check mode."""

    manifest = require_nonempty_path(manifest_path, "manifest_path")
    target = require_nonempty_path(target_dir, "target_dir")
    compiler_flags = _flags(flags)
    if test and not overflow_checks:
        raise ValueError("Verus test builds must enable overflow checks")
    required = f"overflow-checks={'true' if overflow_checks else 'false'}"
    without_overflow = tuple(
        flag for flag in compiler_flags if not flag.startswith("overflow-checks=")
    )
    recorded_flags = (*without_overflow, required)
    configuration = (
        BuildConfiguration.TEST_VERUS
        if test
        else (
            BuildConfiguration.VERUS_RELEASE_OVERFLOW
            if overflow_checks
            else BuildConfiguration.VERUS_RELEASE
        )
    )
    command = (
        "cargo",
        "build",
        "--offline",
        "--manifest-path",
        manifest,
        "--target-dir",
        target,
        *_cargo_flags(recorded_flags),
    )
    return BuildPlan(configuration, image, "rustc", command, recorded_flags)


def performance_builds(
    images: Mapping[str, str],
    flags: Mapping[str, Sequence[object]],
    *,
    spark_project: str,
    spark_object_root: str,
    verus_manifest: str,
    verus_target_root: str,
    c_sources: Sequence[str],
    c_driver: str,
    c_output: str,
    rust_manifest: str,
    rust_target: str,
) -> tuple[BuildPlan, ...]:
    """Build every declared performance configuration."""

    return (
        spark_build(
            images["spark"],
            spark_project,
            f"{spark_object_root}/checks-on",
            flags["spark_checks_on"],
            checks=True,
        ),
        spark_build(
            images["spark"],
            spark_project,
            f"{spark_object_root}/checks-off",
            flags["spark_checks_off"],
            checks=False,
        ),
        verus_build(
            images["verus"],
            verus_manifest,
            f"{verus_target_root}/release",
            flags["verus_release"],
            overflow_checks=False,
        ),
        verus_build(
            images["verus"],
            verus_manifest,
            f"{verus_target_root}/release-overflow",
            flags["verus_release_overflow"],
            overflow_checks=True,
        ),
        c_baseline_build(images["baseline_c"], c_sources, c_driver, c_output, flags["c_baseline"]),
        rust_baseline_build(images["verus"], rust_manifest, rust_target, flags["rust_baseline"]),
    )
