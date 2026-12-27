"""Synthetic pytest suite for Phase 3D final offline DQ validation.

NOTICE: 100% INVENTED, FICTIONAL TEST FIXTURES. Zero NPCI data used.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from upi_sentinel.identity import load_identity_config, stable_member_id
from upi_sentinel.manifest import compute_sha256
from upi_sentinel.run_validate import LOAD_CANDIDATE_FILENAMES, run_validation
from upi_sentinel.validate import (
    BaselineConfig,
    EXPECTED_CALENDAR_MONTHS,
    ValidationError,
    build_dim_calendar,
    compute_calendar_and_history_feasibility,
    validate_offline_pipeline,
)


def _write_jsonl(path: Path, rows: list[dict]) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r, sort_keys=True) for r in rows) + ("\n" if rows else ""), encoding="utf-8")
    return compute_sha256(path)


def _build_synth_env(tmp_path: Path, *, period: str = "2024-06", bad_vol: str | None = None, dup_fact: bool = False, orphan_mid: bool = False, bad_excl_flag: bool = False) -> dict:
    raw_file = tmp_path / "data/raw/remitter/synth.xlsx"
    raw_file.parent.mkdir(parents=True, exist_ok=True)
    raw_file.write_bytes(b"FICTIONAL_SYNTH_BYTES")
    raw_sha = compute_sha256(raw_file)

    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "records": [
                    {
                        "period": period,
                        "role": "remitter",
                        "relative_path": "data/raw/remitter/synth.xlsx",
                        "sha256": raw_sha,
                        "validation_status": "VALID",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    m_sha = compute_sha256(manifest_path)

    mid = stable_member_id("Fictional Bank One")
    cfg_path = tmp_path / "cfg.json"
    cfg_path.write_text(
        json.dumps(
            {
                "schema_version": "2.0",
                "members": [
                    {
                        "member_id": mid,
                        "identity_seed": "Fictional Bank One",
                        "canonical_name": "Fictional Bank One",
                        "member_type": "COMMERCIAL_BANK",
                        "is_bank": 1,
                        "identity_status": "APPROVED",
                        "effective_from": None,
                        "effective_to": None,
                        "amalgamation_effective_date": None,
                        "second_schedule_notification_date": None,
                        "evidence_ref": "Synth Doc",
                        "evidence_url": "https://example.invalid",
                        "retrieved_date": "2099-01-01",
                        "notes": "",
                    }
                ],
                "aliases": [
                    {
                        "raw_name_exact": "Fictional Bank One",
                        "normalized_name_candidate": "Fictional Bank One",
                        "member_id": mid,
                        "match_method": "EXACT",
                        "valid_from": None,
                        "valid_to": None,
                        "reason": "Exact",
                        "evidence_ref": "Synth Doc",
                        "verification_status": "APPROVED",
                    }
                ],
                "analytical_exclusion_rules": [],
            }
        ),
        encoding="utf-8",
    )
    cfg_sha = compute_sha256(cfg_path)

    ext_dir = tmp_path / "ext"
    tr_dir = tmp_path / "tr"
    id_dir = tmp_path / "id"
    out_dir = tmp_path / "val"

    base_rows = [
        {
            "verified_period": period,
            "excel_row_num": 3,
            "payment_role": "REMITTER",
            "reported_rank": 1,
            "raw_member_name": "Fictional Bank One",
            "normalized_name_candidate": "Fictional Bank One",
            "total_volume_mn": bad_vol or "10.000000",
            "approved_rate": "0.950000000000",
            "bd_rate": "0.040000000000",
            "td_rate": "0.010000000000",
            "debit_rev_count_mn": None,
            "debit_rev_success_rate": None,
            "udir_auto_update_sr": None,
            "udir_refund_sr": None,
            "udir_auto_update_sr_meta": {"status": "SCHEMA_ABSENT"},
            "udir_refund_sr_meta": {"status": "SCHEMA_ABSENT"},
            "missing_value_flags": {"debit_rev_count_mn": "SENTINEL_HYPHEN", "debit_rev_success_rate": "SENTINEL_HYPHEN"},
            "canonical_member_id": "MBR_DEADBEEF0000" if orphan_mid else mid,
            "canonical_name": "Fictional Bank One",
            "identity_status": "APPROVED",
            "member_type": "COMMERCIAL_BANK",
            "is_bank_at_period": 1,
            "classification_status": "VERIFIED_BANK",
            "analytical_eligibility_banks_only": "EXCLUDED" if bad_excl_flag else "ELIGIBLE",
            "analytical_eligibility_all_members": "EXCLUDED" if bad_excl_flag else "ELIGIBLE",
            "counts_toward_watchlist_history_banks_only": True,  # mismatch when bad_excl_flag=True!
            "counts_toward_watchlist_history_all_members": True,
            "exclusion_reason": "TEST_EXCL" if bad_excl_flag else "NONE",
            "exclusion_decision_ref": None,
            "collision_flag": False,
        }
    ]
    if dup_fact:
        r2 = dict(base_rows[0])
        r2["excel_row_num"] = 4
        r2["reported_rank"] = 2
        base_rows.append(r2)

    ext_sha = _write_jsonl(ext_dir / "stg_remitter_raw.jsonl", [{"verified_period": r["verified_period"], "excel_row_num": r["excel_row_num"]} for r in base_rows])
    (ext_dir / "extraction_summary.json").write_text(json.dumps({"output_jsonl_sha256": ext_sha}), encoding="utf-8")

    tr_sha = _write_jsonl(tr_dir / "transformed_remitter.jsonl", [{"verified_period": r["verified_period"], "excel_row_num": r["excel_row_num"]} for r in base_rows])
    dq_sha = _write_jsonl(tr_dir / "dq_issues.jsonl", [])
    (tr_dir / "transformation_summary.json").write_text(
        json.dumps({"input_manifest_sha256": m_sha, "input_extraction_jsonl_sha256": ext_sha, "output_transformed_jsonl_sha256": tr_sha, "output_dq_issues_jsonl_sha256": dq_sha}),
        encoding="utf-8",
    )

    id_sha = _write_jsonl(id_dir / "identity_enriched_review.jsonl", base_rows)
    (id_dir / "identity_resolution_summary.json").write_text(
        json.dumps(
            {
                "batch_status": "VALIDATED_COMPLETE",
                "unexpected_unresolved_rows": 0,
                "post_mapping_collision_groups": 0,
                "input_transformed_jsonl_sha256": tr_sha,
                "input_identity_config_sha256": cfg_sha,
                "output_jsonl_sha256": id_sha,
            }
        ),
        encoding="utf-8",
    )

    return dict(
        project_root=tmp_path,
        manifest_path=manifest_path,
        exceptions_path=None,
        extract_dir=ext_dir,
        transform_dir=tr_dir,
        identity_dir=id_dir,
        identity_config_path=cfg_path,
        output_dir=out_dir,
    )


def _rule_map(report: dict) -> dict[str, dict]:
    return {r["rule_id"]: r for r in report["validation_rules"]}


def test_missing_or_corrupted_artifact_fails_closed(tmp_path: Path) -> None:
    env = _build_synth_env(tmp_path)
    (env["transform_dir"] / "transformed_remitter.jsonl").unlink()
    with pytest.raises(ValidationError, match="missing"):
        run_validation(**env)

    env2 = _build_synth_env(tmp_path / "c2")
    (env2["transform_dir"] / "transformed_remitter.jsonl").write_text("{not-json\n", encoding="utf-8")
    with pytest.raises(ValidationError, match="Corrupted JSON"):
        run_validation(**env2)


def test_reconciliation_failure_and_stale_output_removed(tmp_path: Path) -> None:
    env = _build_synth_env(tmp_path)
    # Seed a stale validated output first
    out = env["output_dir"]
    out.mkdir(parents=True, exist_ok=True)
    stale = out / "fact_candidates_all_members.jsonl"
    stale.write_text("STALE_OLD_DATA\n", encoding="utf-8")

    # Drop one row from transformation JSONL to break REC-001 reconciliation!
    (env["transform_dir"] / "transformed_remitter.jsonl").write_text("", encoding="utf-8")
    new_sha = compute_sha256(env["transform_dir"] / "transformed_remitter.jsonl")
    tr_s = json.loads((env["transform_dir"] / "transformation_summary.json").read_text(encoding="utf-8"))
    tr_s["output_transformed_jsonl_sha256"] = new_sha
    (env["transform_dir"] / "transformation_summary.json").write_text(json.dumps(tr_s), encoding="utf-8")

    rep = run_validation(**env)
    assert rep["batch_status"] == "VALIDATION_FAILED_BLOCKED"
    assert _rule_map(rep)["REC-001"]["status"] == "FAIL"
    assert not stale.exists()  # stale load-candidate deleted!


def test_duplicate_fact_keys_orphan_ids_invalid_values_and_flag_mismatch(tmp_path: Path) -> None:
    r_dup = run_validation(**_build_synth_env(tmp_path / "d", dup_fact=True))
    assert _rule_map(r_dup)["REC-002"]["status"] == "FAIL"
    assert r_dup["batch_status"] == "VALIDATION_FAILED_BLOCKED"

    r_orp = run_validation(**_build_synth_env(tmp_path / "o", orphan_mid=True))
    assert _rule_map(r_orp)["IDN-001"]["status"] == "FAIL"

    r_bad = run_validation(**_build_synth_env(tmp_path / "v", bad_vol="-1.000000"))
    assert _rule_map(r_bad)["SCH-002"]["status"] == "FAIL"
    assert _rule_map(r_bad)["SCH-003"]["status"] == "FAIL"

    r_flg = run_validation(**_build_synth_env(tmp_path / "f", bad_excl_flag=True))
    assert _rule_map(r_flg)["IDN-002"]["status"] == "FAIL"


def test_missing_calendar_months_and_consecutive_history_gaps() -> None:
    avail = set(EXPECTED_CALENDAR_MONTHS) - {"2026-05", "2026-09"}
    cal = build_dim_calendar(avail)
    assert len(cal) == 35
    by_m = {c["month_label"]: c for c in cal}
    assert by_m["2026-05"]["remitter_data_status"] == "MISSING_REPORT"
    assert by_m["2026-09"]["remitter_data_status"] == "MISSING_REPORT"
    assert by_m["2026-04"]["streak_group_id"] == 1
    assert by_m["2026-06"]["streak_group_id"] == 2
    assert by_m["2026-10"]["streak_group_id"] == 3

    # Build fictional member with 2025-11..2026-04 present (6 consecutive mo) -> June 2026 lag-2 eligible!
    # Also test excluded month breaks consecutive history!
    rows = [
        {"canonical_member_id": "MBR_111111111111", "verified_period": m, "counts_toward_watchlist_history_banks_only": True, "counts_toward_watchlist_history_all_members": True}
        for m in ("2025-11", "2025-12", "2026-01", "2026-02", "2026-03", "2026-04")
    ]
    # Add member whose 2026-02 is EXCLUDED -> must NOT qualify for June 2026 lag-2!
    rows.extend(
        {"canonical_member_id": "MBR_222222222222", "verified_period": m, "counts_toward_watchlist_history_banks_only": (m != "2026-02"), "counts_toward_watchlist_history_all_members": (m != "2026-02")}
        for m in ("2025-11", "2025-12", "2026-01", "2026-02", "2026-03", "2026-04")
    )
    feas = compute_calendar_and_history_feasibility(cal, rows)
    assert feas["deferred_june_2026_lag2_case"]["calendar_fully_available"] is True
    assert feas["deferred_june_2026_lag2_case"]["eligible_candidate_count_banks_only"] == 1


def test_deterministic_validation_outputs(tmp_path: Path) -> None:
    env1 = _build_synth_env(tmp_path / "r1")
    env2 = _build_synth_env(tmp_path / "r2")
    rep1 = run_validation(**env1)
    rep2 = run_validation(**env2)
    assert rep1["artifact_sha256"] == rep2["artifact_sha256"]
    assert rep1["reconciliation"] == rep2["reconciliation"]


def test_full_33_month_validation_success_publish_and_failed_rerun_invalidation(tmp_path: Path) -> None:
    """Tests a genuine VALIDATED_OFFLINE_LOAD_CANDIDATE SUCCESS path + stale removal on rerun!"""
    periods = [m for m in EXPECTED_CALENDAR_MONTHS if m not in {"2026-05", "2026-09"}]
    raw_file = tmp_path / "data/raw/remitter/synth.xlsx"
    raw_file.parent.mkdir(parents=True, exist_ok=True)
    raw_file.write_bytes(b"SYNTH_OK")
    raw_sha = compute_sha256(raw_file)

    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "records": [
                    {
                        "period": p,
                        "role": "remitter",
                        "relative_path": "data/raw/remitter/synth.xlsx",
                        "sha256": raw_sha,
                        "validation_status": "VALID",
                        "row_count": 1,
                    }
                    for p in periods
                ]
            }
        ),
        encoding="utf-8",
    )
    m_sha = compute_sha256(manifest_path)

    mid = stable_member_id("Fictional Bank One")
    cfg_path = tmp_path / "cfg.json"
    cfg_path.write_text(
        json.dumps(
            {
                "schema_version": "2.0",
                "members": [
                    {
                        "member_id": mid,
                        "identity_seed": "Fictional Bank One",
                        "canonical_name": "Fictional Bank One",
                        "member_type": "COMMERCIAL_BANK",
                        "is_bank": 1,
                        "identity_status": "APPROVED",
                        "effective_from": None,
                        "effective_to": None,
                        "amalgamation_effective_date": None,
                        "second_schedule_notification_date": None,
                        "evidence_ref": "Synth",
                        "evidence_url": "https://example.invalid",
                        "retrieved_date": "2099-01-01",
                        "notes": "",
                    }
                ],
                "aliases": [
                    {
                        "raw_name_exact": "Fictional Bank One",
                        "normalized_name_candidate": "Fictional Bank One",
                        "member_id": mid,
                        "match_method": "EXACT",
                        "valid_from": None,
                        "valid_to": None,
                        "reason": "Exact",
                        "evidence_ref": "Synth",
                        "verification_status": "APPROVED",
                    }
                ],
                "analytical_exclusion_rules": [],
            }
        ),
        encoding="utf-8",
    )
    cfg_sha = compute_sha256(cfg_path)

    bl_path = tmp_path / "baseline.json"
    bl_path.write_text(
        json.dumps(
            {
                "methodology_version": "synth-1.0",
                "expected_counts": {
                    "approved_files": 33,
                    "expected_source_periods": periods,
                    "missing_source_months": ["2026-05", "2026-09"],
                    "expected_calendar_months": 35,
                    "expected_source_rows": 33,
                    "expected_verified_bank_legal_rows": 33,
                    "expected_verified_non_bank_legal_rows": 0,
                    "expected_fact_all_members": 33,
                    "expected_fact_banks_only": 33,
                    "expected_excluded_all_scopes": 0,
                },
                "approved_exclusion_rule_counts": {},
            }
        ),
        encoding="utf-8",
    )

    rows = [
        {
            "verified_period": p, "excel_row_num": 3, "payment_role": "REMITTER", "reported_rank": 1,
            "raw_member_name": "Fictional Bank One", "normalized_name_candidate": "Fictional Bank One",
            "total_volume_mn": "10.000000", "approved_rate": "0.950000000000", "bd_rate": "0.040000000000", "td_rate": "0.010000000000",
            "debit_rev_count_mn": None, "debit_rev_success_rate": None, "udir_auto_update_sr": None, "udir_refund_sr": None,
            "udir_auto_update_sr_meta": {"status": "SCHEMA_ABSENT"}, "udir_refund_sr_meta": {"status": "SCHEMA_ABSENT"},
            "missing_value_flags": {"debit_rev_count_mn": "SENTINEL_HYPHEN", "debit_rev_success_rate": "SENTINEL_HYPHEN"},
            "canonical_member_id": mid, "canonical_name": "Fictional Bank One", "identity_status": "APPROVED",
            "alias_verification_status": "APPROVED", "member_type": "COMMERCIAL_BANK", "is_bank_at_period": 1,
            "classification_status": "VERIFIED_BANK", "analytical_eligibility_banks_only": "ELIGIBLE",
            "analytical_eligibility_all_members": "ELIGIBLE", "counts_toward_watchlist_history_banks_only": True,
            "counts_toward_watchlist_history_all_members": True, "exclusion_reason": "NONE", "exclusion_decision_ref": None,
            "collision_flag": False,
        }
        for p in periods
    ]

    ext_dir, tr_dir, id_dir, out_dir = tmp_path / "ext", tmp_path / "tr", tmp_path / "id", tmp_path / "val"
    ext_sha = _write_jsonl(ext_dir / "stg_remitter_raw.jsonl", [{"verified_period": r["verified_period"], "excel_row_num": 3} for r in rows])
    (ext_dir / "extraction_summary.json").write_text(json.dumps({"output_jsonl_sha256": ext_sha}), encoding="utf-8")
    tr_sha = _write_jsonl(tr_dir / "transformed_remitter.jsonl", [{"verified_period": r["verified_period"], "excel_row_num": 3} for r in rows])
    dq_sha = _write_jsonl(tr_dir / "dq_issues.jsonl", [])
    (tr_dir / "transformation_summary.json").write_text(json.dumps({"input_manifest_sha256": m_sha, "input_extraction_jsonl_sha256": ext_sha, "output_transformed_jsonl_sha256": tr_sha, "output_dq_issues_jsonl_sha256": dq_sha}), encoding="utf-8")
    id_sha = _write_jsonl(id_dir / "identity_enriched_validated.jsonl", rows)
    (id_dir / "identity_resolution_summary.json").write_text(json.dumps({"batch_status": "VALIDATED_COMPLETE", "unexpected_unresolved_rows": 0, "post_mapping_collision_groups": 0, "input_transformed_jsonl_sha256": tr_sha, "input_identity_config_sha256": cfg_sha, "output_jsonl_sha256": id_sha}), encoding="utf-8")

    rep = run_validation(
        project_root=tmp_path, manifest_path=manifest_path, exceptions_path=None,
        extract_dir=ext_dir, transform_dir=tr_dir, identity_dir=id_dir,
        identity_config_path=cfg_path, output_dir=out_dir, baseline_path=bl_path,
    )
    assert rep["batch_status"] == "VALIDATED_OFFLINE_LOAD_CANDIDATE"
    assert rep["critical_rules_failed"] == 0
    assert (out_dir / "fact_candidates_all_members.jsonl").exists()
    assert _rule_map(rep)["DQ-001"]["status"] == "NOT_APPLICABLE"

    # Early fatal exception on rerun MUST remove previously published validated artifacts!
    (tr_dir / "transformed_remitter.jsonl").unlink()
    with pytest.raises(ValidationError):
        run_validation(
            project_root=tmp_path, manifest_path=manifest_path, exceptions_path=None,
            extract_dir=ext_dir, transform_dir=tr_dir, identity_dir=id_dir,
            identity_config_path=cfg_path, output_dir=out_dir, baseline_path=bl_path,
        )
    assert not (out_dir / "fact_candidates_all_members.jsonl").exists()
    assert not (out_dir / "validation_report.json").exists()
