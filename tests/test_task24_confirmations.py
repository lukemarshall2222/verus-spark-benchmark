"""Task 24 scored GNATprove confirmation harness tests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.confirm.results import ConfirmationResultError, _evidence
from harness.confirm.scored import ConfirmationError, _decode_artifacts
from harness.confirm.spark_probe import (
    COMMON,
    PROVERS,
    _attempt_result,
    _normalize_solver_result,
)


def test_probe_uses_explicit_invocation_and_every_bundled_prover() -> None:
    assert "--steps=100000" in COMMON
    assert "--timeout=10" in COMMON
    assert "--memlimit=1024" in COMMON
    assert "-j6" in COMMON
    assert "--level" not in " ".join(COMMON)
    assert PROVERS == ("altergo", "colibri2", "cvc5", "z3")


def test_saved_query_maps_to_its_spark_attempt(tmp_path: Path) -> None:
    query = tmp_path / "probe.ads_11_19_postcondition_1.smt2"
    query.write_text("(check-sat)\n", encoding="utf-8")
    spark = {
        "proof": [
            {
                "check_file": "probe.ads",
                "check_line": 11,
                "check_col": 19,
                "rule": "VC_POSTCONDITION",
                "check_tree": [{"proof_attempts": {"Z3": {"result": "Valid"}}}],
            }
        ]
    }
    assert _attempt_result(spark, query, "z3") == "Valid"
    assert _normalize_solver_result("unsat\n", "") == "Valid"
    assert _normalize_solver_result("unknown\n", "") == "Unknown"


def test_scored_artifact_decode_checks_paths_hashes_and_sizes(tmp_path: Path) -> None:
    data = b"evidence"
    value = {
        "base64": "ZXZpZGVuY2U=",
        "sha256": "ee8250fb76e094b34b471f13a73dbbe51d1ae142e9df59d7c0d31ec20f0a0a8e",
        "size": len(data),
    }
    records = _decode_artifacts(tmp_path, {"run/gnatprove.out": value})
    assert records[0]["size"] == len(data)
    assert (tmp_path / "raw/run/gnatprove.out").read_bytes() == data
    with pytest.raises(ConfirmationError, match="unsafe"):
        _decode_artifacts(tmp_path, {"../escape": value})


def test_confirmation_derivation_rejects_development_evidence(tmp_path: Path) -> None:
    path = tmp_path / "evidence.json"
    path.write_text(
        json.dumps(
            {
                "eligible_confirmation_evidence": False,
                "execution_profile": "development_confirmation",
                "timing_comparability": "development-noncomparable",
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ConfirmationResultError, match="not eligible"):
        _evidence(path)
