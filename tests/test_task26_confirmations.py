"""Task 26 cross-Tool confirmation and Corpus_Freeze tests."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from harness.confirm.cross_tool_results import (
    _escape_values,
    _exit_values,
    _load_evidence,
)
from harness.confirm.cross_tool_scored import _probe_script
from harness.confirm.results import ConfirmationResultError
from harness.corpus.freeze_check import formatter_freeze_check
from harness.development.platforms import load_image_locks
from harness.worker.hardware_manifest import (
    CONFIRMATION_LOAD_POLICY,
    FUNCTIONAL_ADAPTER_CONFIRMATION,
    ORDINARY_LOAD_POLICY,
    ORDINARY_RUN_PURPOSES,
    HardwareManifestError,
    load_hardware_manifest,
)
from harness.worker.provider import ProviderCommandOutput, ScoredWorkerProvider


class _StableFormatter:
    def format(self, tool: str, files: Mapping[str, bytes]) -> Mapping[str, bytes]:
        del tool
        return {path: content.strip() + b"\n" for path, content in files.items()}


class _AlternatingFormatter:
    def __init__(self) -> None:
        self.calls = 0

    def format(self, tool: str, files: Mapping[str, bytes]) -> Mapping[str, bytes]:
        del tool
        self.calls += 1
        suffix = b"a" if self.calls % 2 else b"b"
        return {path: content + suffix for path, content in files.items()}


def test_formatter_freeze_check_requires_repeatability_and_idempotence() -> None:
    files = {"spark": {"one.ads": b" package One is end One; \n"}}
    passed = formatter_freeze_check(files, {"spark": _StableFormatter()})
    assert passed.passed
    assert passed.checked_files == 1

    failed = formatter_freeze_check(files, {"spark": _AlternatingFormatter()})
    assert not failed.passed
    assert failed.failures[0].reason == "repeat output is not byte-identical"


def test_probe_script_binds_current_fixtures_and_ada_helper() -> None:
    repository = Path(__file__).parents[1]
    script, digest = _probe_script(repository)
    text = script.decode("utf-8")
    assert "tests/fixtures/tasks/sources/overload.ads" in text
    assert "def _elements(" in text
    assert 'globals().get("FIXTURE_FILES"' not in text
    assert len(digest) == 64


def _cross_evidence() -> dict[str, object]:
    spark_exit = {
        "proved": {
            "checks_as_errors_off": {"returncode": 0},
            "checks_as_errors_on": {"returncode": 0},
        },
        "unproved": {
            "checks_as_errors_off": {"returncode": 0},
            "checks_as_errors_on": {"returncode": 1},
        },
        "tool_error": {
            "checks_as_errors_off": {"returncode": 1},
            "checks_as_errors_on": {"returncode": 1},
        },
    }
    verus_exit = {
        "proved": {"returncode": 0},
        "unproved": {"returncode": 1},
        "tool_error": {"returncode": 1},
    }
    spark_escape = {
        name: {"candidate": {"returncode": 0}, "control": {"returncode": 1}}
        for name in (
            "GNATprove Skip_Proof annotation",
            "GNATprove Skip_Flow_And_Proof annotation",
            "imported subprogram with contract and no body",
        )
    }
    verus_escape = {
        name: {
            "candidate": {"returncode": 0},
            "control": {"returncode": 0},
            "no_cheating": {"returncode": 1},
        }
        for name in (
            "assume_specification",
            "external_fn_specification",
            "external_type_specification",
            "exec_allows_no_decreases_clause",
        )
    }
    return {
        "probes": {
            "spark": {"observations": {"J": spark_escape, "K": spark_exit}},
            "verus": {"observations": {"J": verus_escape, "K": verus_exit}},
        }
    }


def test_escape_and_exit_derivation_records_status_collisions() -> None:
    evidence = _cross_evidence()
    escape = _escape_values(evidence)
    exits = _exit_values(evidence)
    spark_confirmed = escape["spark_confirmed"]
    verus_confirmed = escape["verus_confirmed"]
    assert isinstance(spark_confirmed, list)
    assert isinstance(verus_confirmed, list)
    assert len(spark_confirmed) == 3
    assert len(verus_confirmed) == 4
    assert exits["spark_checks_as_errors_changes_unproved"] is True
    assert exits["spark_unproved_and_error_distinct"] is False
    assert exits["verus_unproved_and_error_distinct"] is False
    assert exits["output_parsing_required_for_error_disambiguation"] is True


def test_escape_derivation_rejects_candidate_without_oracle_difference() -> None:
    evidence = _cross_evidence()
    probes = evidence["probes"]
    assert isinstance(probes, dict)
    verus = probes["verus"]
    assert isinstance(verus, dict)
    observations = verus["observations"]
    assert isinstance(observations, dict)
    cases = observations["J"]
    assert isinstance(cases, dict)
    case = cases["external_type_specification"]
    assert isinstance(case, dict)
    case["no_cheating"] = {"returncode": 0}
    with pytest.raises(ConfirmationResultError, match="not accepted only"):
        _escape_values(evidence)


def test_scored_provider_attaches_probe_script_stdin() -> None:
    repository = Path(__file__).parents[1]
    lock = load_image_locks((repository / "config/images.toml").read_bytes()).exact(
        "ordinary", "spark", "tool", "linux/arm64"
    )
    calls: list[tuple[tuple[str, ...], bytes | None]] = []

    def runner(argv: Sequence[str], stdin: bytes | None = None) -> ProviderCommandOutput:
        calls.append((tuple(argv), stdin))
        return ProviderCommandOutput(0, b"ok", b"")

    provider = ScoredWorkerProvider("scbench-study", runner=runner)
    result = provider.execute_in_image(lock, ("python3", "-c", "pass"), "0-5", stdin=b"probe")
    assert result.returncode == 0
    assert calls[0][1] == b"probe"
    assert "--interactive" in calls[0][0]


def test_amended_manifest_isolates_confirmation_load_policy() -> None:
    repository = Path(__file__).parents[1]
    manifest = load_hardware_manifest(
        (repository / "config/scored/scored_hardware_identity_manifest.json").read_bytes()
    )
    confirmation_id, confirmation = manifest.load_policy(FUNCTIONAL_ADAPTER_CONFIRMATION)
    assert confirmation_id == CONFIRMATION_LOAD_POLICY
    assert confirmation["maximum_load_1m"] == "32.00"
    assert confirmation["maximum_load_5m"] == "32.00"
    for purpose in ORDINARY_RUN_PURPOSES:
        policy_id, policy = manifest.load_policy(purpose)
        assert policy_id == ORDINARY_LOAD_POLICY
        assert policy["maximum_load_1m"] == "8.00"
        assert policy["maximum_load_5m"] == "8.00"
    with pytest.raises(HardwareManifestError, match="no controller-load policy"):
        manifest.load_policy("confirmation")


def test_evidence_loader_rejects_development_profile(tmp_path: Path) -> None:
    path = tmp_path / "evidence.json"
    path.write_text(
        json.dumps(
            {
                "eligible_confirmation_evidence": True,
                "execution_profile": "development_confirmation",
                "timing_comparability": "development-noncomparable",
                "probes": {"spark": {}, "verus": {}},
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ConfirmationResultError, match="not benchmark-comparable"):
        _load_evidence(path)
