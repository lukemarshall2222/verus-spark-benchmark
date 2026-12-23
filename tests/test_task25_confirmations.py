"""Task 25 scored Verus closure and confirmation tests."""

from __future__ import annotations

import hashlib
import io
import json
import tarfile
import zipfile
from pathlib import Path

import pytest
from scripts.materialize_verus_closure import (
    ClosureError,
    materialize_verus_release,
    materialize_verusfmt_source,
    sha256_file,
)

from harness.confirm.verus_probe import (
    ENTRY_POINTS,
    MULTIPLE_ERRORS,
    RLIMIT_PER_SECOND_Z3,
)
from harness.confirm.verus_results import _item_values
from harness.toolout.verus import parse_verus


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _source_archive(path: Path) -> bytes:
    with tarfile.open(path, "w:gz") as archive:
        for name, data in {
            "verusfmt-0.7.5/Cargo.toml": b"[package]\nname='verusfmt'\nversion='0.7.5'\n",
            "verusfmt-0.7.5/Cargo.lock": b"# lock\n",
            "verusfmt-0.7.5/LICENSE": b"MIT\n",
            "verusfmt-0.7.5/src/main.rs": b"fn main() {}\n",
        }.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return path.read_bytes()


def test_public_verus_closures_are_regular_complete_and_deterministic(tmp_path: Path) -> None:
    release = tmp_path / "verus.zip"
    with zipfile.ZipFile(release, "w") as archive:
        for name in ("verus", "rust_verify", "cargo-verus", "z3"):
            info = zipfile.ZipInfo(f"verus-arm64-linux/{name}")
            info.external_attr = (0o100755 << 16)
            archive.writestr(info, name.encode())
        info = zipfile.ZipInfo("verus-arm64-linux/version.json")
        info.external_attr = (0o100644 << 16)
        archive.writestr(info, b"{}")
    license_file = tmp_path / "LICENSE"
    license_file.write_bytes(b"MIT\n")
    source = tmp_path / "verusfmt.tar.gz"
    source_bytes = _source_archive(source)
    vendor = tmp_path / "vendor/crate-1.0.0"
    vendor.mkdir(parents=True)
    (vendor / "Cargo.toml").write_text("[package]\nname='crate'\nversion='1.0.0'\n")
    (vendor / ".cargo-checksum.json").write_text(json.dumps({"files": {}, "package": None}))
    output = tmp_path / "sealed"

    release_archive, release_manifest = materialize_verus_release(
        release,
        sha256_file(release),
        license_file,
        sha256_file(license_file),
        output,
    )
    formatter_archive, formatter_manifest = materialize_verusfmt_source(
        source,
        _sha(source_bytes),
        tmp_path / "vendor",
        output,
    )
    first_hashes = (sha256_file(release_archive), sha256_file(formatter_archive))
    materialize_verus_release(
        release,
        sha256_file(release),
        license_file,
        sha256_file(license_file),
        output,
    )
    materialize_verusfmt_source(source, _sha(source_bytes), tmp_path / "vendor", output)

    assert (sha256_file(release_archive), sha256_file(formatter_archive)) == first_hashes
    assert "verus/LICENSE" in json.loads(release_manifest.read_text())
    formatter_files = json.loads(formatter_manifest.read_text())
    assert ".cargo/config.toml" in formatter_files
    assert any(name.startswith("vendor/") for name in formatter_files)
    with tarfile.open(release_archive, "r:gz") as archive:
        assert all(member.isfile() for member in archive.getmembers())


def test_verus_closure_rejects_unsafe_release_path(tmp_path: Path) -> None:
    release = tmp_path / "unsafe.zip"
    with zipfile.ZipFile(release, "w") as archive:
        info = zipfile.ZipInfo("../escape")
        info.external_attr = (0o100644 << 16)
        archive.writestr(info, b"bad")
    license_file = tmp_path / "LICENSE"
    license_file.write_bytes(b"MIT")
    with pytest.raises(ClosureError, match="unsafe"):
        materialize_verus_release(
            release,
            sha256_file(release),
            license_file,
            sha256_file(license_file),
            tmp_path / "out",
        )


def _confirmation_evidence() -> dict[str, object]:
    function_success = {
        "verus_confirmation::entry_increment": True,
        "verus_confirmation::entry_uses_helper": True,
        "verus_confirmation::helper_identity": True,
        "verus_confirmation::MODULE_CONSTANT": True,
        "verus_confirmation::overflow_probe": False,
        "verus_confirmation::bounds_probe": False,
        "verus_confirmation::unwrap_probe": False,
    }
    breakdown = [
        {"function": name, "success": success, "time-micros": 100}
        for name, success in function_success.items()
    ]
    structured = {
        "func-details": {
            name: {"obligation_proof_notes": [], "failed_proof_notes": []}
            for name in function_success
        },
        "verification-results": {"verified": 4, "errors": 3, "success": False},
        "times-ms": {
            "smt": {
                "total": 4,
                "smt-run-module-times": [{"function-breakdown": breakdown}],
            }
        },
        "verus": {"version": "0.2026.12.06.d8ac11a"},
    }
    base_command = [
        "verus",
        "fixture.rs",
        "--num-threads",
        "1",
        "--rlimit",
        "10",
        "--multiple-errors",
        "8",
        "--no-auto-recommends-check",
        "--time",
        "--output-json",
        "--smt-option",
        "smt.random_seed=7",
    ]
    cpu_runs = [
        {
            "process_observation": {
                "z3_process_count": 1,
                "z3_cpu_us": 10_000,
                "verus_reported_smt_ms": 12,
            }
        }
        for _ in range(4)
    ]
    return {
        "probe": {
            "invocation": {
                "command": base_command,
                "structured_output": structured,
                "replay": [{"matches": True, "actual": "unsat"}],
            },
            "solver_version_change": {
                "command": [*base_command, "-V", "no-solver-version-check"]
            },
            "cpu_runs": cpu_runs,
            "entry_points": list(ENTRY_POINTS),
            "rlimit_scale": RLIMIT_PER_SECOND_Z3,
            "rlimit_values": [30_000_000],
        }
    }


def test_confirmation_derivation_covers_invocation_e_g_h_and_n() -> None:
    evidence = _confirmation_evidence()
    invocation, _ = _item_values("verus_invocation", evidence)
    item_e, _ = _item_values("E", evidence)
    item_g, _ = _item_values("G", evidence)
    item_h, _ = _item_values("H", evidence)
    item_n, _ = _item_values("N", evidence)

    assert invocation["rlimit_per_second_z3"] == 3_000_000
    assert invocation["multiple_errors"] == MULTIPLE_ERRORS
    assert item_e["verified_functions"] == 4
    assert item_e["module_level_node_required"] is False
    assert item_g["z3_separate_process"] is True
    assert item_h["runtime_check_counts_available"] is False
    assert item_h["fallback"] == "fully_proved_function_rate"
    assert item_n["all_replays_match"] is True


def test_verus_parser_reads_confirmed_function_breakdown_schema() -> None:
    evidence = _confirmation_evidence()
    probe = evidence["probe"]
    assert isinstance(probe, dict)
    invocation = probe["invocation"]
    assert isinstance(invocation, dict)
    structured = invocation["structured_output"]
    parsed = parse_verus(
        json.dumps(structured),
        b"",
        {"function_details": True},
        {"per_assertion_results": False},
    )

    assert len(parsed.function_results) == 7
    assert sum(item.verified_count for item in parsed.function_results) == 4
    assert sum(item.error_count for item in parsed.function_results) == 3
    assert parsed.tool_reported_solver_ms == {"z3": 4}
    assert parsed.goals == ()
