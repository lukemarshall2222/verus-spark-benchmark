"""Hash-verified secret inputs and safe proprietary archive validation."""

from __future__ import annotations

import hashlib
import os
import stat
import tarfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath


class InputValidationError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class VerifiedSecretInput:
    path: Path
    sha256: str
    size: int


@dataclass(frozen=True, slots=True)
class RuntimeClosure:
    files: Mapping[str, str]


def verify_secret_input(path: Path | None, expected_sha256: str) -> VerifiedSecretInput:
    if path is None or not path.is_file():
        raise InputValidationError("external prerequisite: proprietary input is unavailable")
    if len(expected_sha256) != 64 or any(ch not in "0123456789abcdef" for ch in expected_sha256):
        raise InputValidationError("expected proprietary input hash is invalid")
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        while block := handle.read(1024 * 1024):
            digest.update(block)
            size += len(block)
    actual = digest.hexdigest()
    if actual != expected_sha256:
        raise InputValidationError(
            f"proprietary input hash mismatch: expected {expected_sha256}, observed {actual}"
        )
    return VerifiedSecretInput(path, actual, size)


def validate_tar_archive(path: Path, declared_files: Mapping[str, str]) -> RuntimeClosure:
    """Validate a regular-file-only archive without extracting it."""
    normalized_declared: dict[str, str] = {}
    for name, expected_digest in declared_files.items():
        pure = PurePosixPath(name)
        if pure.is_absolute() or ".." in pure.parts or pure.as_posix() in normalized_declared:
            raise InputValidationError(f"unsafe or duplicate declared archive path {name!r}")
        normalized_declared[pure.as_posix()] = expected_digest
    seen: dict[str, str] = {}
    try:
        archive = tarfile.open(path, mode="r:*")  # noqa: SIM115
    except (tarfile.TarError, OSError) as error:
        raise InputValidationError(f"could not inspect proprietary archive: {error}") from error
    with archive:
        for member in archive.getmembers():
            pure = PurePosixPath(member.name)
            normalized = pure.as_posix()
            if pure.is_absolute() or ".." in pure.parts or normalized in {"", "."}:
                raise InputValidationError(f"unsafe archive member {member.name!r}")
            if normalized in seen:
                raise InputValidationError(f"duplicate normalized archive member {normalized!r}")
            if member.isdir():
                continue
            if (
                not member.isfile()
                or member.issym()
                or member.islnk()
                or member.isdev()
                or member.isfifo()
            ):
                raise InputValidationError(f"archive member is not a regular file: {normalized!r}")
            if normalized not in normalized_declared:
                raise InputValidationError(f"undeclared archive member {normalized!r}")
            extracted = archive.extractfile(member)
            if extracted is None:
                raise InputValidationError(f"archive member could not be read: {normalized!r}")
            digest = hashlib.sha256()
            while block := extracted.read(1024 * 1024):
                digest.update(block)
            actual = digest.hexdigest()
            expected = normalized_declared[normalized]
            if actual != expected:
                raise InputValidationError(
                    f"archive member hash mismatch for {normalized!r}: "
                    f"expected {expected}, observed {actual}"
                )
            seen[normalized] = actual
    missing = sorted(set(normalized_declared) - set(seen))
    if missing:
        raise InputValidationError(f"archive runtime closure is missing: {', '.join(missing)}")
    return RuntimeClosure(dict(sorted(seen.items())))


def validate_runtime_closure(root: Path, expected: RuntimeClosure) -> None:
    observed: dict[str, str] = {}
    for path in root.rglob("*"):
        relative = path.relative_to(root).as_posix()
        mode = path.lstat().st_mode
        if stat.S_ISDIR(mode):
            continue
        if not stat.S_ISREG(mode):
            raise InputValidationError(f"unexpected non-regular runtime object {relative!r}")
        if path.is_symlink():
            raise InputValidationError(f"unexpected runtime symlink {relative!r}")
        observed[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    unexpected = sorted(set(observed) - set(expected.files))
    missing = sorted(set(expected.files) - set(observed))
    changed = sorted(
        name
        for name in set(observed) & set(expected.files)
        if observed[name] != expected.files[name]
    )
    if unexpected or missing or changed:
        raise InputValidationError(
            "unexpected runtime closure: "
            f"unexpected={unexpected}, missing={missing}, changed={changed}"
        )


def secret_mount_argument(secret: VerifiedSecretInput, identifier: str) -> tuple[str, str]:
    """Return argv pieces for Podman without exposing payload bytes or hashes."""
    if not identifier or any(
        character not in "abcdefghijklmnopqrstuvwxyz0123456789_-" for character in identifier
    ):
        raise InputValidationError("invalid secret identifier")
    # Source paths are necessarily passed to Podman, but never persisted in lock files,
    # image metadata, or build arguments.  Callers must redact argv from evidence.
    return "--secret", f"id={identifier},src={os.fspath(secret.path)}"
