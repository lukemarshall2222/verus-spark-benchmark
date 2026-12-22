"""Native Linux image checks for the available Task 23 parser image."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from harness.confirm.runner import DevelopmentConfirmationRunner, DevelopmentRequest
from harness.development.platforms import load_image_locks
from harness.development.provider import PodmanMachineProvider
from harness.spec.elements import SourceSpan, SpecElement, specification_hash

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures/tasks/sources"


def _run_parser(source: Path) -> dict[str, object]:
    locks = load_image_locks((ROOT / "config/images.toml").read_bytes())
    lock = locks.exact("development_confirmation", "verus", "parser", "linux/arm64")
    completed = subprocess.run(
        [
            "podman",
            "run",
            "--rm",
            "--network=none",
            "--platform",
            "linux/arm64",
            "--mount",
            f"type=bind,src={FIXTURES},dst=/fixtures,ro=true",
            lock.image_reference,
            "verus-syn-helper",
            "--mode",
            "elements",
            f"/fixtures/{source.name}",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr
    value = json.loads(completed.stdout)
    assert isinstance(value, dict)
    return value


def _elements(value: dict[str, object]) -> tuple[SpecElement, ...]:
    raw = value["elements"]
    assert isinstance(raw, list)
    result = []
    for item in raw:
        assert isinstance(item, dict)
        span = item["span"]
        tokens = item["tokens"]
        assert isinstance(span, dict) and isinstance(tokens, list)
        result.append(
            SpecElement(
                str(item["qualified_name"]),
                str(item["kind"]),
                tuple(str(token) for token in tokens),
                SourceSpan(str(span["file"]), int(span["first_line"]), int(span["last_line"])),
            )
        )
    return tuple(result)


@pytest.mark.container
@pytest.mark.verus_helper
def test_verus_syn_suite_runs_in_pinned_native_linux_image() -> None:
    one_raw = _run_parser(FIXTURES / "spec_one.rs")
    two_raw = _run_parser(FIXTURES / "spec_two.rs")
    assert one_raw["errors"] == [] and two_raw["errors"] == []
    one = _elements(one_raw)
    two = _elements(two_raw)
    assert specification_hash(one) != specification_hash(two)
    one_value = next(item for item in one if item.qualified_name == "value")
    two_value = next(item for item in two if item.qualified_name == "value")
    assert "1" in one_value.tokens and "2" in two_value.tokens
    assert "{" in one_value.tokens and "}" in one_value.tokens


@pytest.mark.container
@pytest.mark.verus_helper
def test_controller_dispatch_records_real_linux_guest_provenance() -> None:
    locks = load_image_locks((ROOT / "config/images.toml").read_bytes())
    lock = locks.exact("development_confirmation", "verus", "parser", "linux/arm64")
    runner = DevelopmentConfirmationRunner(PodmanMachineProvider(), locks)
    result = runner.run_experiment(
        DevelopmentRequest(
            "verus-syn-version",
            "parser_suite",
            "verus",
            "parser",
            "linux/arm64",
            ("verus-syn-helper", "--version"),
        ),
        observed_versions=lock.observed_versions,
    )
    assert result.evidence is not None
    record = result.evidence.as_record()
    assert record["execution_profile"] == "development_confirmation"
    assert record["timing_comparability"] == "development-noncomparable"
    assert record["eligible"] is False
    worker = record["worker"]
    assert isinstance(worker, dict)
    assert worker["guest_architecture"] in {"arm64", "aarch64"}
    assert worker["cgroup_version"] == "v2"


@pytest.mark.container
@pytest.mark.verus_helper
def test_verus_syn_image_rejects_incomplete_or_invalid_semantics() -> None:
    value = _run_parser(FIXTURES / "tool_error.rs")
    errors = value["errors"]
    assert isinstance(errors, list) and errors
    assert errors[0]["kind"] in {"parse_error", "incomplete_semantics"}
