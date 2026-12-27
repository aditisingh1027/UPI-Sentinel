"""Synthetic full 4-stage end-to-end integration test (Extract -> Transform -> Identity -> Validate).

NOTICE: 100% INVENTED, FICTIONAL TEST FIXTURES. Zero NPCI data used.
"""

from __future__ import annotations

import json
from pathlib import Path

import openpyxl
import pytest

from upi_sentinel.identity import stable_member_id
from upi_sentinel.manifest import ManifestError, compute_sha256
from upi_sentinel.run_pipeline import main as pipeline_main


def _create_synth_xlsx(path: Path, period_label: str) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "SynthRemitter"
    ws.append([f"Fictional Top 50 Remitter Performance ({period_label})"])
    ws.append([
        "Sr. No.",
        "UPI Remitter Banks",
        "Total Volume (In Mn)",
        "Approved %",
        "BD %",
        "TD%",
        "Total Debit Reversal Count (In Mn)",
        "Debit Reversal Success %",
    ])
    ws.append(["1", "Fictional Alpha Bank", "100.25", "95.00%", "4.00%", "1.00%", "0.50", "90.00%"])
    ws.append(["2", "Fictional\xa0Beta Wallet", "20.00", "96.00%", "3.50%", "0.50%", "-", "-"])
    wb.save(path)
    return compute_sha256(path)


def test_full_4_stage_synthetic_pipeline_and_failed_rerun_invalidation(tmp_path: Path) -> None:
    rel = "data/raw/remitter/synth_2024_06.xlsx"
    xlsx_path = tmp_path / rel
    sha = _create_synth_xlsx(xlsx_path, "Jun'24")

    # Manifest with 1 fictional valid month
    manifest_dir = tmp_path / "docs"
    manifest_dir.mkdir(parents=True, exist_ok=True)
    (manifest_dir / "ACQUISITION_MANIFEST.json").write_text(
        json.dumps(
            {
                "records": [
                    {
                        "period": "2024-06",
                        "role": "remitter",
                        "filename": "synth_2024_06.xlsx",
                        "relative_path": rel,
                        "sha256": sha,
                        "size_bytes": xlsx_path.stat().st_size,
                        "validation_status": "VALID",
                        "pct_format_convention": "TEXT_PCT_STRING_0_100",
                        "pct_format_details": "",
                        "row_count": 2,
                        "has_udir_columns": False,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    # Structured transform policy
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "transform_policy.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "period_policies": {
                    "2024-06": {
                        "source_pct_convention": "TEXT_PCT_STRING_0_100",
                        "has_udir_columns": False,
                        "expected_row_count": 2,
                        "columns": {
                            "approved_pct": {"format": "TEXT_PCT_STRING_0_100", "allow_scientific_notation": False},
                            "bd_pct": {"format": "TEXT_PCT_STRING_0_100", "allow_scientific_notation": False},
                            "td_pct": {"format": "TEXT_PCT_STRING_0_100", "allow_scientific_notation": False},
                            "debit_rev_success_pct": {"format": "TEXT_PCT_STRING_0_100", "allow_scientific_notation": False},
                        },
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    # Identity config: 1 verified bank + 1 verified non-bank PPI
    mid_bank = stable_member_id("Fictional Alpha Bank")
    mid_ppi = stable_member_id("Fictional Beta Wallet")
    id_cfg_path = tmp_path / "synth_identity.json"
    id_cfg_path.write_text(
        json.dumps(
            {
                "schema_version": "2.0",
                "members": [
                    {
                        "member_id": mid_bank, "identity_seed": "Fictional Alpha Bank", "canonical_name": "Fictional Alpha Bank",
                        "member_type": "COMMERCIAL_BANK", "is_bank": 1, "identity_status": "APPROVED",
                        "effective_from": None, "effective_to": None, "amalgamation_effective_date": None,
                        "second_schedule_notification_date": None, "evidence_ref": "Synth Doc",
                        "evidence_url": "https://example.invalid", "retrieved_date": "2099-01-01", "notes": "",
                    },
                    {
                        "member_id": mid_ppi, "identity_seed": "Fictional Beta Wallet", "canonical_name": "Fictional Beta Wallet",
                        "member_type": "PPI_NON_BANK", "is_bank": 0, "identity_status": "APPROVED",
                        "effective_from": None, "effective_to": None, "amalgamation_effective_date": None,
                        "second_schedule_notification_date": None, "evidence_ref": "Synth Doc",
                        "evidence_url": "https://example.invalid", "retrieved_date": "2099-01-01", "notes": "",
                    },
                ],
                "aliases": [
                    {
                        "raw_name_exact": "Fictional Alpha Bank", "normalized_name_candidate": "Fictional Alpha Bank",
                        "member_id": mid_bank, "match_method": "EXACT", "valid_from": None, "valid_to": None,
                        "reason": "Exact", "evidence_ref": "Synth Doc", "verification_status": "APPROVED",
                    },
                    {
                        "raw_name_exact": "Fictional\xa0Beta Wallet", "normalized_name_candidate": "Fictional Beta Wallet",
                        "member_id": mid_ppi, "match_method": "UNICODE_WHITESPACE_CLEAN", "valid_from": None, "valid_to": None,
                        "reason": "NBSP cleaned", "evidence_ref": "Synth Doc", "verification_status": "APPROVED",
                    },
                ],
                "analytical_exclusion_rules": [],
            }
        ),
        encoding="utf-8",
    )

    # Matching synthetic baseline (34 missing months inside 35-mo calendar!)
    missing_34 = [
        f"{y:04d}-{m:02d}" for y in (2024, 2025, 2026) for m in range(1, 13)
        if (y, m) <= (2026, 11) and f"{y:04d}-{m:02d}" != "2024-06"
    ]
    bl_path = tmp_path / "synth_baseline.json"
    bl_path.write_text(
        json.dumps(
            {
                "methodology_version": "synth-e2e",
                "expected_counts": {
                    "approved_files": 1,
                    "expected_source_periods": ["2024-06"],
                    "missing_source_months": missing_34,
                    "expected_calendar_months": 35,
                    "expected_source_rows": 2,
                    "expected_verified_bank_legal_rows": 1,
                    "expected_verified_non_bank_legal_rows": 1,
                    "expected_fact_all_members": 2,
                    "expected_fact_banks_only": 1,
                    "expected_excluded_all_scopes": 0,
                },
                "approved_exclusion_rule_counts": {},
            }
        ),
        encoding="utf-8",
    )

    inter1 = tmp_path / "inter1"
    inter2 = tmp_path / "inter2"
    common = ["--project-root", str(tmp_path), "--identity-config", str(id_cfg_path), "--baseline", str(bl_path)]
    rc1 = pipeline_main([*common, "--intermediate-root", str(inter1)])
    rc2 = pipeline_main([*common, "--intermediate-root", str(inter2)])
    assert rc1 == 0
    assert rc2 == 0

    vr1 = json.loads((inter1 / "validated/validation_report.json").read_text(encoding="utf-8"))
    vr2 = json.loads((inter2 / "validated/validation_report.json").read_text(encoding="utf-8"))
    assert vr1["batch_status"] == "VALIDATED_OFFLINE_LOAD_CANDIDATE"
    assert vr1["critical_rules_failed"] == 0
    assert vr1["artifact_sha256"] == vr2["artifact_sha256"]
    assert vr1["reconciliation"]["fact_candidates_banks_only"] == 1
    assert vr1["reconciliation"]["fact_candidates_all_members"] == 2

    # Tamper with source .xlsx -> rerun MUST raise ManifestError & invalidate previous outputs!
    xlsx_path.write_bytes(b"CORRUPTED_BYTES")
    with pytest.raises(ManifestError, match="SHA-256 mismatch"):
        pipeline_main([*common, "--intermediate-root", str(inter1)])
    assert not (inter1 / "validated/fact_candidates_all_members.jsonl").exists()
    assert not (inter1 / "validated/validation_report.json").exists()
    assert not (inter1 / "extraction/stg_remitter_raw.jsonl").exists()
