#!/usr/bin/env python3
"""Build all benchmark images and atomically record content digests.

Base image references and version strings are supplied explicitly as build
arguments. Base references must include ``@sha256:`` and must already exist in
the local OCI store; builds run with pulling and networking disabled.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")


@dataclass(frozen=True)
class ImageDefinition:
    key: str
    name: str
    containerfile: str
    required_args: tuple[str, ...]


DEFINITIONS = (
    ImageDefinition(
        "spark",
        "spark-toolchain",
        "images/spark/Containerfile",
        ("SPARK_BASE", "GNAT_VERSION", "GNATPROVE_VERSION", "ADA_FORMATTER"),
    ),
    ImageDefinition(
        "verus",
        "verus-toolchain",
        "images/verus/Containerfile",
        ("VERUS_BASE", "VERUS_VERSION", "VERUSFMT_VERSION"),
    ),
    ImageDefinition(
        "alternate_solver_spark",
        "spark-alternate-solvers",
        "images/spark-alternate/Containerfile",
        ("TOOL_IMAGE", "ALTERNATE_SOLVER_DIR"),
    ),
    ImageDefinition(
        "alternate_solver_verus",
        "verus-alternate-solvers",
        "images/verus-alternate/Containerfile",
        ("TOOL_IMAGE", "ALTERNATE_SOLVER_DIR"),
    ),
    ImageDefinition(
        "baseline_c",
        "c-baseline",
        "images/baseline/Containerfile",
        ("SPARK_IMAGE", "GCC_VERSION"),
    ),
    ImageDefinition(
        "statistics_r",
        "r-lme4",
        "images/r/Containerfile",
        ("R_BASE", "R_VERSION", "LME4_VERSION"),
    ),
)


def _arguments(values: Sequence[str]) -> dict[str, str]:
    result: dict[str, str] = {}
    for value in values:
        key, separator, item = value.partition("=")
        if not separator or not key or not item:
            raise ValueError(f"build argument must be NAME=VALUE: {value!r}")
        result[key] = item
    return result


def _require_digest_reference(name: str, value: str) -> None:
    if name.endswith("_BASE") and "@sha256:" not in value:
        raise ValueError(f"{name} must be an OCI reference pinned with @sha256: {value!r}")


def _run(command: Sequence[str], *, cwd: Path) -> str:
    completed = subprocess.run(
        list(command),
        cwd=cwd,
        check=False,
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        detail = completed.stderr.strip() or completed.stdout.strip()
        raise RuntimeError(f"command failed ({completed.returncode}): {detail}")
    return completed.stdout


def image_digest(runtime: str, name: str, *, cwd: Path) -> str:
    """Return and validate the local content digest of a built image."""

    raw = _run((runtime, "image", "inspect", name, "--format", "json"), cwd=cwd)
    value = json.loads(raw)
    record = value[0] if isinstance(value, list) else value
    if not isinstance(record, dict):
        raise RuntimeError(f"unexpected image inspect result for {name}")
    digest = record.get("Digest")
    if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
        image_id = record.get("Id")
        if isinstance(image_id, str) and _DIGEST.fullmatch(image_id):
            digest = image_id
        else:
            raise RuntimeError(f"runtime did not report a content digest for {name}")
    return digest


def render_config(images: Mapping[str, str]) -> str:
    """Render deterministic TOML after every required image was built."""

    missing = [definition.key for definition in DEFINITIONS if definition.key not in images]
    if missing:
        raise ValueError(f"missing built image digests: {', '.join(missing)}")
    lines = ["schema_version = 1", 'status = "pinned"', "", "[images]"]
    for definition in DEFINITIONS:
        reference = images[definition.key]
        if "@sha256:" not in reference:
            raise ValueError(f"image {definition.key} is not pinned by digest")
        lines.append(f'{definition.key} = "{reference}"')
    return "\n".join(lines) + "\n"


def build_images(
    root: Path,
    runtime: str,
    supplied_args: Mapping[str, str],
) -> dict[str, str]:
    """Build in dependency order and return ``config key -> pinned ref``."""

    arguments = dict(supplied_args)
    for key, value in tuple(arguments.items()):
        _require_digest_reference(key, value)
    references: dict[str, str] = {}
    for definition in DEFINITIONS:
        if definition.key == "alternate_solver_spark":
            arguments["TOOL_IMAGE"] = references["spark"]
        elif definition.key == "alternate_solver_verus":
            arguments["TOOL_IMAGE"] = references["verus"]
        elif definition.key == "baseline_c":
            arguments["SPARK_IMAGE"] = references["spark"]
        missing = [name for name in definition.required_args if not arguments.get(name)]
        if missing:
            raise ValueError(f"{definition.key} requires build arguments: {', '.join(missing)}")
        tag = f"localhost/{definition.name}:pinned-build"
        command = [
            runtime,
            "build",
            "--pull=never",
            "--network=none",
            "--tag",
            tag,
            "--file",
            definition.containerfile,
        ]
        for name in definition.required_args:
            command.extend(("--build-arg", f"{name}={arguments[name]}"))
        command.append(".")
        _run(command, cwd=root)
        digest = image_digest(runtime, tag, cwd=root)
        references[definition.key] = f"localhost/{definition.name}@{digest}"
    return references


def write_config(path: Path, content: str) -> None:
    """Atomically replace the digest file only after every build succeeds."""

    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", dir=path.parent, delete=False, encoding="utf-8"
    ) as handle:
        handle.write(content)
        temporary = Path(handle.name)
    temporary.replace(path)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", default="podman")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--output", type=Path, default=Path("config/images.toml"))
    parser.add_argument(
        "--build-arg",
        action="append",
        default=[],
        metavar="NAME=VALUE",
        help="repeat for pinned bases, tool versions, and alternate-solver directories",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    options = _parser().parse_args(argv)
    root = options.root.resolve()
    output = options.output if options.output.is_absolute() else root / options.output
    try:
        arguments = _arguments(options.build_arg)
        references = build_images(root, options.runtime, arguments)
        write_config(output, render_config(references))
    except (ValueError, RuntimeError, OSError, json.JSONDecodeError) as error:
        raise SystemExit(f"pin_images: {error}") from error
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
