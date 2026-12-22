"""Harness version discovery."""

from __future__ import annotations

import subprocess
from pathlib import Path


class VersionError(RuntimeError):
    """Raised when the harness Git revision cannot be determined."""


def harness_version(repository: Path | None = None) -> str:
    """Return the commit hash containing the harness implementation."""
    root = repository or Path(__file__).resolve().parents[2]
    result = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--verify", "HEAD"],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        detail = result.stderr.strip() or "repository has no HEAD commit"
        raise VersionError(f"cannot determine harness version: {detail}")
    return result.stdout.strip()
