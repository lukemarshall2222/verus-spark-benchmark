#!/usr/bin/env python3
"""Build platform-specific images and update the active image lock safely."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from harness.development.platforms import (  # noqa: E402
    OCIPlatformIdentity,
    load_image_locks,
    render_image_locks,
)

_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")


@dataclass(frozen=True)
class ImageDefinition:
    key: str
    tool: str
    image_role: str
    name: str
    containerfile: str
    required_args: tuple[str, ...]
    version_commands: Mapping[str, tuple[str, ...]]


DEFINITIONS = (
    ImageDefinition(
        "spark",
        "spark",
        "tool",
        "spark-toolchain",
        "images/spark/Containerfile",
        ("SPARK_BASE", "GNAT_VERSION", "GNATPROVE_VERSION", "ADA_FORMATTER"),
        {
            "tool": ("gnatprove", "--version"),
            "compiler": ("gnat", "--version"),
            "parser": ("python3", "-c", "import libadalang; print(libadalang.__version__)"),
            "solver": ("z3", "--version"),
        },
    ),
    ImageDefinition(
        "verus",
        "verus",
        "tool",
        "verus-toolchain",
        "images/verus/Containerfile",
        ("VERUS_BASE", "VERUS_VERSION", "VERUSFMT_VERSION"),
        {
            "tool": ("verus", "--version"),
            "compiler": ("rustc", "--version"),
            "parser": ("verus-syn-helper", "--version"),
            "solver": ("z3", "--version"),
        },
    ),
    ImageDefinition(
        "verus_parser",
        "verus",
        "parser",
        "verus-parser",
        "images/verus-parser/Containerfile",
        ("RUST_BASE",),
        {"compiler": ("rustc", "--version"), "parser": ("verus-syn-helper", "--version")},
    ),
    ImageDefinition(
        "alternate_solver_spark",
        "spark",
        "alternate_solver",
        "spark-alternate-solvers",
        "images/spark-alternate/Containerfile",
        ("TOOL_IMAGE", "ALTERNATE_SOLVER_DIR"),
        {"tool": ("gnatprove", "--version"), "solver": ("z3", "--version")},
    ),
    ImageDefinition(
        "alternate_solver_verus",
        "verus",
        "alternate_solver",
        "verus-alternate-solvers",
        "images/verus-alternate/Containerfile",
        ("TOOL_IMAGE", "ALTERNATE_SOLVER_DIR"),
        {"tool": ("verus", "--version"), "solver": ("z3", "--version")},
    ),
    ImageDefinition(
        "baseline_c",
        "baseline",
        "baseline",
        "c-baseline",
        "images/baseline/Containerfile",
        ("SPARK_IMAGE", "GCC_VERSION"),
        {"compiler": ("gcc", "--version")},
    ),
    ImageDefinition(
        "statistics_r",
        "statistics",
        "statistics",
        "r-lme4",
        "images/r/Containerfile",
        ("R_BASE", "R_VERSION", "LME4_VERSION"),
        {"tool": ("R", "--version")},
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
    if (name.endswith("_BASE") or name.endswith("_IMAGE")) and "@sha256:" not in value:
        raise ValueError(f"{name} must be an OCI reference pinned with @sha256: {value!r}")


def _run(command: Sequence[str], *, cwd: Path) -> bytes:
    completed = subprocess.run(tuple(command), cwd=cwd, check=False, capture_output=True)
    if completed.returncode != 0:
        detail = (
            completed.stderr.decode(errors="replace").strip()
            or completed.stdout.decode(errors="replace").strip()
        )
        raise RuntimeError(f"command failed ({completed.returncode}): {detail}")
    return completed.stdout


def image_identity(runtime: str, reference: str, *, cwd: Path) -> tuple[str, str]:
    """Return (platform manifest digest, local config ID) from independent fields."""
    raw = _run((runtime, "image", "inspect", reference, "--format", "json"), cwd=cwd)
    value = json.loads(raw)
    record = value[0] if isinstance(value, list) else value
    if not isinstance(record, dict):
        raise RuntimeError(f"unexpected image inspect result for {reference}")
    image_id = record.get("Id")
    if isinstance(image_id, str) and re.fullmatch(r"[0-9a-f]{64}", image_id):
        image_id = f"sha256:{image_id}"
    if not isinstance(image_id, str) or not _DIGEST.fullmatch(image_id):
        raise RuntimeError(f"runtime did not report a local config image ID for {reference}")
    manifest_digest = record.get("Digest")
    repo_digests = record.get("RepoDigests")
    if not isinstance(manifest_digest, str) or not _DIGEST.fullmatch(manifest_digest):
        raise RuntimeError(
            f"runtime descriptor API did not report a platform manifest for {reference}"
        )
    if not isinstance(repo_digests, list) or not any(
        isinstance(item, str) and item.endswith(f"@{manifest_digest}") for item in repo_digests
    ):
        raise RuntimeError(f"platform manifest for {reference} is not backed by a RepoDigest")
    if manifest_digest == image_id:
        raise RuntimeError("refusing ambiguous local image ID/platform manifest identity")
    return manifest_digest, image_id


def _base_digest(arguments: Mapping[str, str], definition: ImageDefinition) -> str:
    for name in definition.required_args:
        if name.endswith("_BASE") or name.endswith("_IMAGE"):
            value = arguments[name]
            digest = value.rsplit("@", 1)[-1]
            if _DIGEST.fullmatch(digest):
                return digest
    raise ValueError(f"{definition.key} has no digest-pinned base image argument")


def _input_closure(root: Path, definition: ImageDefinition, arguments: Mapping[str, str]) -> str:
    digest = hashlib.sha256()
    paths = [root / definition.containerfile]
    if definition.key in {"verus", "verus_parser"}:
        paths.extend(
            path
            for path in (root / "tools/verus_syn_helper").rglob("*")
            if path.is_file() and "target" not in path.parts
        )
    for path in sorted(paths):
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    for key, value in sorted(arguments.items()):
        if "SECRET" not in key and key in definition.required_args:
            digest.update(f"{key}={value}\n".encode())
    return "sha256:" + digest.hexdigest()


def _probe_versions(
    runtime: str, image: str, definition: ImageDefinition, platform: str, root: Path
) -> dict[str, str]:
    versions: dict[str, str] = {}
    for name, command in definition.version_commands.items():
        output = _run(
            (runtime, "run", "--rm", "--network=none", "--platform", platform, image, *command),
            cwd=root,
        )
        first = output.decode(errors="replace").splitlines()
        if not first:
            raise RuntimeError(f"{definition.key} did not report {name} version")
        versions[name] = first[0].strip()
    return versions


def build_image(
    root: Path,
    runtime: str,
    definition: ImageDefinition,
    supplied_args: Mapping[str, str],
    *,
    profile: str,
    platform: str,
) -> OCIPlatformIdentity:
    arguments = dict(supplied_args)
    for key, value in arguments.items():
        _require_digest_reference(key, value)
    missing = [name for name in definition.required_args if not arguments.get(name)]
    if missing:
        raise ValueError(f"{definition.key} requires build arguments: {', '.join(missing)}")
    tag = f"localhost/{definition.name}:{profile}-{platform.replace('/', '-')}"
    command = [
        runtime,
        "build",
        "--pull=never",
        "--network=none",
        "--platform",
        platform,
        "--tag",
        tag,
        "--file",
        definition.containerfile,
    ]
    for name in definition.required_args:
        command.extend(("--build-arg", f"{name}={arguments[name]}"))
    command.append(".")
    _run(command, cwd=root)
    manifest_digest, image_id = image_identity(runtime, tag, cwd=root)
    image_reference = f"localhost/{definition.name}@{manifest_digest}"
    versions = _probe_versions(runtime, image_reference, definition, platform, root)
    return OCIPlatformIdentity(
        execution_profile=profile,
        tool=definition.tool,
        image_role=definition.image_role,
        platform=platform,
        image_reference=image_reference,
        platform_manifest_digest=manifest_digest,
        index_digest=None,
        local_image_id_non_execution=image_id,
        base_platform_manifest_digest=_base_digest(arguments, definition),
        input_closure_hash=_input_closure(root, definition, arguments),
        observed_versions=versions,
    )


def render_config(images: Mapping[str, str]) -> str:
    """Legacy rendering helper retained for Tasks 1-22 tests; never substitutes image IDs."""
    missing = [
        definition.key
        for definition in DEFINITIONS
        if definition.key != "verus_parser" and definition.key not in images
    ]
    if missing:
        raise ValueError(f"missing built image digests: {', '.join(missing)}")
    lines = ["schema_version = 1", 'status = "pinned"', "", "[images]"]
    for definition in DEFINITIONS:
        if definition.key == "verus_parser":
            continue
        reference = images[definition.key]
        if "@sha256:" not in reference:
            raise ValueError(f"image {definition.key} is not pinned by digest")
        lines.append(f'{definition.key} = "{reference}"')
    return "\n".join(lines) + "\n"


def write_config(path: Path, content: str) -> None:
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
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--output", type=Path, default=Path("config/images.toml"))
    parser.add_argument(
        "--profile", required=True, choices=("development_confirmation", "ordinary")
    )
    parser.add_argument("--platform", required=True)
    parser.add_argument(
        "--image", action="append", choices=tuple(item.key for item in DEFINITIONS), required=True
    )
    parser.add_argument("--build-arg", action="append", default=[], metavar="NAME=VALUE")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    options = _parser().parse_args(argv)
    root = options.root.resolve()
    output = options.output if options.output.is_absolute() else root / options.output
    if options.profile == "development_confirmation" and options.platform not in {
        "linux/arm64",
        "linux/amd64",
    }:
        raise SystemExit(
            "pin_images: development profile supports linux/arm64 or emulated linux/amd64"
        )
    if options.profile == "ordinary" and options.platform != "linux/amd64":
        raise SystemExit("pin_images: ordinary scored locks require linux/amd64")
    try:
        arguments = _arguments(options.build_arg)
        current = load_image_locks(output.read_bytes())
        by_key = {definition.key: definition for definition in DEFINITIONS}
        updated = current
        for key in options.image:
            lock = build_image(
                root,
                options.runtime,
                by_key[key],
                arguments,
                profile=options.profile,
                platform=options.platform,
            )
            updated = updated.with_lock(lock)
        write_config(output, render_image_locks(updated))
    except (ValueError, RuntimeError, OSError, json.JSONDecodeError) as error:
        raise SystemExit(f"pin_images: {error}") from error
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
