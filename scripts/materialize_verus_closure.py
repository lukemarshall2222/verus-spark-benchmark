#!/usr/bin/env python3
"""Materialize regular-file-only Verus image inputs from pinned public sources."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import shutil
import stat
import tarfile
import tempfile
import zipfile
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path, PurePosixPath

_CHUNK = 1024 * 1024


class ClosureError(ValueError):
    """Raised when a public input cannot form a safe, complete closure."""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while block := handle.read(_CHUNK):
            digest.update(block)
    return digest.hexdigest()


def _verify(path: Path, expected: str, label: str) -> None:
    if not path.is_file():
        raise ClosureError(f"{label} is unavailable: {path}")
    actual = sha256_file(path)
    if actual != expected:
        raise ClosureError(f"{label} hash mismatch: expected {expected}, observed {actual}")


def _safe_name(name: str) -> PurePosixPath:
    path = PurePosixPath(name)
    if path.is_absolute() or not path.parts or ".." in path.parts:
        raise ClosureError(f"unsafe archive member {name!r}")
    return path


def _write_archive(
    destination: Path,
    files: Mapping[str, tuple[bytes, int]],
) -> dict[str, str]:
    destination.parent.mkdir(parents=True, exist_ok=True)
    seen: set[str] = set()
    manifest: dict[str, str] = {}
    with (
        destination.open("wb") as raw,
        gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as compressed,
        tarfile.open(fileobj=compressed, mode="w", format=tarfile.PAX_FORMAT) as archive,
    ):
        for name in sorted(files):
            normalized = _safe_name(name).as_posix()
            if normalized in seen:
                raise ClosureError(f"duplicate normalized archive member {normalized!r}")
            seen.add(normalized)
            data, mode = files[name]
            info = tarfile.TarInfo(normalized)
            info.size = len(data)
            info.mode = mode & 0o777
            info.uid = 0
            info.gid = 0
            info.uname = "root"
            info.gname = "root"
            info.mtime = 0
            archive.addfile(info, io.BytesIO(data))
            manifest[normalized] = hashlib.sha256(data).hexdigest()
    return manifest


def _write_manifest(destination: Path, files: Mapping[str, str]) -> None:
    destination.write_text(
        json.dumps(dict(sorted(files.items())), sort_keys=True, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )


def materialize_verus_release(
    release: Path,
    expected_sha256: str,
    license_file: Path,
    license_sha256: str,
    output: Path,
) -> tuple[Path, Path]:
    """Convert the official ZIP into a normalized closure with its MIT notice."""

    _verify(release, expected_sha256, "Verus release")
    _verify(license_file, license_sha256, "Verus license")
    files: dict[str, tuple[bytes, int]] = {}
    with zipfile.ZipFile(release) as archive:
        for member in archive.infolist():
            path = _safe_name(member.filename)
            mode = member.external_attr >> 16
            if member.is_dir():
                continue
            if stat.S_ISLNK(mode) or not stat.S_ISREG(mode):
                raise ClosureError(
                    f"Verus release member is not a regular file: {member.filename!r}"
                )
            if len(path.parts) < 2 or path.parts[0] != "verus-arm64-linux":
                raise ClosureError(f"unexpected Verus release path {member.filename!r}")
            target = PurePosixPath("verus", *path.parts[1:]).as_posix()
            if target in files:
                raise ClosureError(f"duplicate Verus release path {target!r}")
            files[target] = (archive.read(member), 0o755 if mode & 0o111 else 0o644)
    files["verus/LICENSE"] = (license_file.read_bytes(), 0o644)
    required = {"verus/verus", "verus/rust_verify", "verus/cargo-verus", "verus/z3"}
    missing = sorted(required - set(files))
    if missing:
        raise ClosureError(f"Verus release closure is incomplete: {', '.join(missing)}")
    archive_path = output / "verus-0.2026.12.06.d8ac11a-linux-arm64-regular.tar.gz"
    manifest_path = archive_path.with_suffix(archive_path.suffix + ".manifest.json")
    _write_manifest(manifest_path, _write_archive(archive_path, files))
    return archive_path, manifest_path


def _safe_extract_source(source: Path, root: Path) -> Path:
    top_levels: set[str] = set()
    seen: set[str] = set()
    with tarfile.open(source, mode="r:gz") as archive:
        for member in archive.getmembers():
            path = _safe_name(member.name)
            normalized = path.as_posix()
            if normalized in seen:
                raise ClosureError(f"duplicate verusfmt source member {normalized!r}")
            seen.add(normalized)
            top_levels.add(path.parts[0])
            if member.isdir():
                continue
            if not member.isfile() or member.issym() or member.islnk() or member.isdev():
                raise ClosureError(f"verusfmt source member is not regular: {normalized!r}")
            extracted = archive.extractfile(member)
            if extracted is None:
                raise ClosureError(f"could not read verusfmt source member {normalized!r}")
            destination = root.joinpath(*path.parts)
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(extracted.read())
            destination.chmod(member.mode & 0o777)
    if top_levels != {"verusfmt-0.7.5"}:
        raise ClosureError(f"unexpected verusfmt source roots: {sorted(top_levels)}")
    return root / "verusfmt-0.7.5"


def _regular_tree(root: Path) -> Iterable[tuple[str, tuple[bytes, int]]]:
    for path in sorted(root.rglob("*")):
        if path.is_dir() and not path.is_symlink():
            continue
        relative = path.relative_to(root).as_posix()
        mode = path.lstat().st_mode
        if path.is_symlink() or not stat.S_ISREG(mode):
            raise ClosureError(f"closure tree member is not regular: {relative!r}")
        yield relative, (path.read_bytes(), 0o755 if mode & 0o111 else 0o644)


def materialize_verusfmt_source(
    source: Path,
    expected_sha256: str,
    vendor: Path,
    output: Path,
) -> tuple[Path, Path]:
    """Combine the pinned source with Cargo's locked, versioned vendor tree."""

    _verify(source, expected_sha256, "verusfmt source")
    if not vendor.is_dir():
        raise ClosureError(f"verusfmt vendor tree is unavailable: {vendor}")
    with tempfile.TemporaryDirectory(prefix="verusfmt-closure-") as directory:
        source_root = _safe_extract_source(source, Path(directory))
        shutil.copytree(vendor, source_root / "vendor")
        cargo = source_root / ".cargo"
        cargo.mkdir()
        (cargo / "config.toml").write_text(
            '[source.crates-io]\nreplace-with = "vendored-sources"\n\n'
            '[source.vendored-sources]\ndirectory = "vendor"\n\n[net]\noffline = true\n',
            encoding="utf-8",
        )
        files = {name: value for name, value in _regular_tree(source_root)}
    required = {"Cargo.toml", "Cargo.lock", "LICENSE", ".cargo/config.toml"}
    missing = sorted(required - set(files))
    if missing:
        raise ClosureError(f"verusfmt source closure is incomplete: {', '.join(missing)}")
    if not any(name.startswith("vendor/") for name in files):
        raise ClosureError("verusfmt source closure has no vendored dependencies")
    archive_path = output / "verusfmt-0.7.5-source-vendored-regular.tar.gz"
    manifest_path = archive_path.with_suffix(archive_path.suffix + ".manifest.json")
    _write_manifest(manifest_path, _write_archive(archive_path, files))
    return archive_path, manifest_path


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verus-release", type=Path, required=True)
    parser.add_argument("--verus-release-sha256", required=True)
    parser.add_argument("--verus-license", type=Path, required=True)
    parser.add_argument("--verus-license-sha256", required=True)
    parser.add_argument("--verusfmt-source", type=Path, required=True)
    parser.add_argument("--verusfmt-source-sha256", required=True)
    parser.add_argument("--verusfmt-vendor", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    options = _parser().parse_args(argv)
    output = options.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    produced = [
        *materialize_verus_release(
            options.verus_release,
            options.verus_release_sha256,
            options.verus_license,
            options.verus_license_sha256,
            output,
        ),
        *materialize_verusfmt_source(
            options.verusfmt_source,
            options.verusfmt_source_sha256,
            options.verusfmt_vendor,
            output,
        ),
    ]
    for path in produced:
        print(f"{sha256_file(path)}  {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
