"""Unit tests for versioned configuration loading."""

from __future__ import annotations

import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

from harness.config.loader import ConfigError, load_config, validate_prover_settings
from harness.config.model import UnconfirmedError
from harness.gitrepo import GitRepository

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    )
    return result.stdout.strip()


def _committed_config(
    tmp_path: Path, *, unconfirmed_item: str | None = None
) -> tuple[GitRepository, str]:
    shutil.copytree(PROJECT_ROOT / "config", tmp_path / "config")
    if unconfirmed_item is not None:
        confirmation = tmp_path / "config" / "confirmations" / f"{unconfirmed_item}.toml"
        confirmation.write_text(
            confirmation.read_text().replace('status = "confirmed"', 'status = "unconfirmed"')
        )
    _git(tmp_path, "init", "-q")
    _git(
        tmp_path,
        "-c",
        "user.name=Harness Tests",
        "-c",
        "user.email=tests@example.invalid",
        "add",
        "config",
    )
    _git(
        tmp_path,
        "-c",
        "user.name=Harness Tests",
        "-c",
        "user.email=tests@example.invalid",
        "commit",
        "-q",
        "-m",
        "test config",
    )
    return GitRepository(tmp_path), _git(tmp_path, "rev-parse", "HEAD")


def test_default_configuration_tree_validates(tmp_path: Path) -> None:
    repo, commit = _committed_config(tmp_path)

    config = load_config(repo, commit)

    assert config.schema_version == 1
    assert config.verification_core_count == 6
    assert config.track7_cores == tuple(range(6))
    assert config.analysis_plan["fully_verified"].primary_model == "glmer_binomial_logit"
    assert config.manual_record_fields["version"] == "1"
    assert len(config.confirmations) == 18


def test_load_config_ignores_working_tree_edits(tmp_path: Path) -> None:
    repo, commit = _committed_config(tmp_path)
    path = tmp_path / "config" / "harness.toml"
    path.write_text(path.read_text().replace("verification_runs = 6", "verification_runs = 99"))

    config = load_config(repo, commit)

    assert config.verification_core_count == 6
    assert repo.uncommitted_changes("config")


def test_required_confirmation_must_be_confirmed(tmp_path: Path) -> None:
    repo, commit = _committed_config(tmp_path, unconfirmed_item="I")
    config = load_config(repo, commit)

    with pytest.raises(UnconfirmedError, match="I"):
        config.confirmation("I")

    assert config.confirmation("I", required=False).status == "unconfirmed"


def test_prover_settings_missing_schema_key_fails() -> None:
    settings = tomllib.loads(
        (PROJECT_ROOT / "config" / "prover_settings" / "spark.example.toml").read_text()
    )
    del settings["steps"]

    with pytest.raises(ConfigError, match="steps"):
        validate_prover_settings("spark", settings, "task/prover_settings/spark/primary.toml")


def test_both_default_prover_setting_examples_validate() -> None:
    for tool in ("spark", "verus"):
        path = PROJECT_ROOT / "config" / "prover_settings" / f"{tool}.example.toml"
        validate_prover_settings(tool, tomllib.loads(path.read_text()), str(path))
