"""Synthetic pytest suite for Phase 3C identity resolution & entity classification.

NOTICE: 100% INVENTED, FICTIONAL TEST FIXTURES. Zero NPCI data used.
Covers Tasks 013 and 013A requirements.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from upi_sentinel.identity import (
    IdentityError,
    load_identity_config,
    resolve_identities,
    stable_member_id,
)
from upi_sentinel.manifest import compute_sha256
from upi_sentinel.run_identity import (
    ELIGIBILITY_SUMMARY_FILENAME,
    REVIEW_JSONL_FILENAME,
    VALIDATED_JSONL_FILENAME,
    run_identity_resolution,
)


def _tr_row(
    raw_name: str,
    norm_name: str | None = None,
    *,
    period: str = "2099-01",
    excel_row_num: int = 3,
    role: str = "REMITTER",
) -> dict:
    return {
        "verified_period": period,
        "excel_row_num": excel_row_num,
        "payment_role": role,
        "raw_member_name": raw_name,
        "normalized_name_candidate": norm_name if norm_name is not None else " ".join(raw_name.split()),
        "total_volume_mn": "10.000000",
        "approved_rate": "0.950000000000",
        "bd_rate": "0.040000000000",
        "td_rate": "0.010000000000",
    }


def _write_cfg(
    path: Path,
    members: list[dict],
    aliases: list[dict],
    exclusions: list[dict] | None = None,
) -> Path:
    path.write_text(
        json.dumps(
            {
                "schema_version": "2.0",
                "members": members,
                "aliases": aliases,
                "analytical_exclusion_rules": exclusions or [],
            }
        ),
        encoding="utf-8",
    )
    return path


def _mem(
    cname: str,
    *,
    member_id: str | None = None,
    identity_seed: str | None = None,
    mtype: str = "COMMERCIAL_BANK",
    is_bank: int | None = 1,
    status: str = "APPROVED",
    eff_from: str | None = None,
    eff_to: str | None = None,
    amalg_date: str | None = None,
    sched_date: str | None = None,
) -> dict:
    seed = identity_seed or cname
    return {
        "member_id": member_id or stable_member_id(seed),
        "identity_seed": seed,
        "canonical_name": cname,
        "member_type": mtype,
        "is_bank": is_bank,
        "identity_status": status,
        "effective_from": eff_from,
        "effective_to": eff_to,
        "amalgamation_effective_date": amalg_date,
        "second_schedule_notification_date": sched_date,
        "evidence_ref": "Fictional Registry Doc 001",
        "evidence_url": "https://example.invalid/doc",
        "retrieved_date": "2099-01-01",
        "notes": "Synthetic test fixture.",
    }


def _alias(
    raw: str,
    member_id: str,
    *,
    method: str = "CASE_PUNCT_SUFFIX_ALIAS",
    valid_from: str | None = None,
    valid_to: str | None = None,
    vstatus: str = "APPROVED",
) -> dict:
    return {
        "raw_name_exact": raw,
        "normalized_name_candidate": " ".join(raw.split()),
        "member_id": member_id,
        "match_method": method,
        "valid_from": valid_from,
        "valid_to": valid_to,
        "reason": "Synthetic test alias.",
        "evidence_ref": "Fictional Registry Doc 001",
        "verification_status": vstatus,
    }


def test_case_punct_unicode_variants_and_raw_preservation(tmp_path: Path) -> None:
    mid = stable_member_id("Aurora Bank Limited")
    cfg = load_identity_config(
        _write_cfg(
            tmp_path / "cfg.json",
            [_mem("Aurora Bank Limited")],
            [
                _alias("Aurora Bank Limited", mid, method="EXACT"),
                _alias("AURORA BANK LTD.", mid),
                _alias("Aurora\xa0Bank\n  Limited", mid, method="UNICODE_WHITESPACE_CLEAN"),
            ],
        )
    )
    rows = [
        _tr_row("Aurora Bank Limited", period="2099-01", excel_row_num=3),
        _tr_row("AURORA BANK LTD.", period="2099-02", excel_row_num=3),
        _tr_row("Aurora\xa0Bank\n  Limited", "Aurora Bank Limited", period="2099-03", excel_row_num=3),
    ]
    enriched, _, summary, elig = resolve_identities(rows, cfg)
    assert summary["batch_status"] == "VALIDATED_COMPLETE"
    assert summary["production_ready_fact_dataset"] is True
    assert summary["reconciliation_exact_match"] is True
    assert {r["canonical_member_id"] for r in enriched} == {mid}
    assert enriched[2]["raw_member_name"] == "Aurora\xa0Bank\n  Limited"
    assert elig["banks_only_scope"]["eligible_rows"] == 3


def test_persisted_id_survives_display_name_change_and_detects_collision(tmp_path: Path) -> None:
    orig_id = stable_member_id("Original Display Bank")
    # Display name renamed, persisted member_id kept identical!
    cfg = load_identity_config(
        _write_cfg(
            tmp_path / "cfg.json",
            [_mem("Renamed Display Bank Ltd.", member_id=orig_id, identity_seed="Original Display Bank")],
            [_alias("Renamed Display Bank Ltd.", orig_id, method="MANUAL_APPROVED_RENAME")],
        )
    )
    enriched, _, _, _ = resolve_identities([_tr_row("Renamed Display Bank Ltd.")], cfg)
    assert enriched[0]["canonical_member_id"] == orig_id
    assert enriched[0]["canonical_name"] == "Renamed Display Bank Ltd."

    # Duplicate/colliding persisted member_id (even with matching seed) must fail closed!
    with pytest.raises(IdentityError, match="collision"):
        load_identity_config(
            _write_cfg(
                tmp_path / "coll.json",
                [
                    _mem("Bank One", member_id=orig_id, identity_seed="Original Display Bank"),
                    _mem("Bank Two", member_id=orig_id, identity_seed="Original Display Bank"),
                ],
                [],
            )
        )


def test_same_legal_entity_rename_vs_rrb_predecessor_successor(tmp_path: Path) -> None:
    mid_ren = stable_member_id("Old Name Small Bank")
    mid_old_rrb = stable_member_id("Old Rural Bank")
    mid_new_rrb = stable_member_id("New Rural Bank")
    cfg = load_identity_config(
        _write_cfg(
            tmp_path / "cfg.json",
            [
                _mem("New Name Small Bank", member_id=mid_ren, identity_seed="Old Name Small Bank", mtype="SMALL_FINANCE_BANK"),
                _mem("Old Rural Bank", mtype="RRB", eff_to="2099-04-30", amalg_date="2099-05-01", sched_date="2099-12-02"),
                _mem("New Rural Bank", mtype="RRB", eff_from="2099-05-01", amalg_date="2099-05-01", sched_date="2099-12-02"),
            ],
            [
                _alias("Old Name Small Bank", mid_ren, method="MANUAL_APPROVED_RENAME"),
                _alias("New Name Small Bank", mid_ren, method="EXACT"),
                _alias("Old Rural Bank", mid_old_rrb, method="EXACT"),
                _alias("New Rural Bank", mid_new_rrb, method="EXACT"),
            ],
        )
    )
    rows = [
        _tr_row("Old Name Small Bank", period="2099-04", excel_row_num=3),
        _tr_row("New Name Small Bank", period="2099-05", excel_row_num=3),
        _tr_row("Old Rural Bank", period="2099-04", excel_row_num=4),
        _tr_row("Old Rural Bank", period="2099-05", excel_row_num=4),  # post-merger legacy label!
        _tr_row("New Rural Bank", period="2099-05", excel_row_num=5),
    ]
    enriched, _, summary, elig = resolve_identities(rows, cfg)
    by_k = {(r["raw_member_name"], r["verified_period"]): r for r in enriched}
    # Legal rename shares one ID & stays eligible
    assert by_k[("Old Name Small Bank", "2099-04")]["canonical_member_id"] == by_k[("New Name Small Bank", "2099-05")]["canonical_member_id"]
    # Predecessor & successor RRBs stay distinct IDs
    assert mid_old_rrb != mid_new_rrb
    assert by_k[("Old Rural Bank", "2099-04")]["amalgamation_effective_date"] == "2099-05-01"
    assert by_k[("Old Rural Bank", "2099-04")]["second_schedule_notification_date"] == "2099-12-02"
    # Post-merger legacy label flagged & excluded from BOTH scopes & watchlist history!
    legacy = by_k[("Old Rural Bank", "2099-05")]
    assert legacy["classification_status"] == "CLASSIFICATION_OUTSIDE_EFFECTIVE_DATES"
    assert legacy["is_bank_at_period"] is None
    assert legacy["analytical_eligibility_banks_only"] == "EXCLUDED"
    assert legacy["analytical_eligibility_all_members"] == "EXCLUDED"
    assert legacy["counts_toward_watchlist_history_banks_only"] is False
    assert legacy["exclusion_reason"] == "POST_AMALGAMATION_LEGACY_LABEL"
    # Mutually exclusive reconciliation matches total rows
    assert summary["counts_by_classification_and_member_type"]["VERIFIED_BANK"]["subtotal_rows"] == 4
    assert summary["counts_by_classification_and_member_type"]["CLASSIFICATION_OUTSIDE_EFFECTIVE_DATES"]["subtotal_rows"] == 1
    assert elig["banks_only_scope"]["eligible_rows"] == 4


def test_simultaneous_exclusion_period_scoped_and_preserves_is_bank(tmp_path: Path) -> None:
    mid_main = stable_member_id("Apex Bank")
    mid_amb = stable_member_id("Apex Bank (Erstwhile Beta)")
    mid_ppi = stable_member_id("Wallet Corp")
    mid_lbl = stable_member_id("Apex Bank TAG")
    cfg = load_identity_config(
        _write_cfg(
            tmp_path / "cfg.json",
            [
                _mem("Apex Bank", mtype="SMALL_FINANCE_BANK", is_bank=1),
                _mem("Apex Bank (Erstwhile Beta)", mtype="UNKNOWN_REVIEW", is_bank=None, status="UNRESOLVED_IDENTITY_AMBIGUITY"),
                _mem("Wallet Corp", mtype="PPI_NON_BANK", is_bank=0),
                _mem("Apex Bank TAG", mtype="UNKNOWN_REVIEW", is_bank=None, status="UNRESOLVED_REPORTING_LABEL"),
            ],
            [
                _alias("Apex Bank", mid_main, method="EXACT"),
                _alias("Apex Bank (Erstwhile Beta)", mid_amb, method="MANUAL_APPROVED", vstatus="UNRESOLVED_IDENTITY_AMBIGUITY"),
                _alias("Wallet Corp", mid_ppi, method="EXACT"),
                _alias("Apex Bank TAG", mid_lbl, method="MANUAL_APPROVED", vstatus="UNRESOLVED_REPORTING_LABEL"),
            ],
            exclusions=[
                {
                    "rule_id": "EXCL_APEX_2099_07",
                    "verified_period": "2099-07",
                    "member_ids": [mid_main, mid_amb],
                    "exclusion_reason": "SIMULTANEOUS_AMBIGUOUS_APEX_2099_07",
                    "decision_ref": "DEC-SYNTH",
                    "rationale": "Synthetic simultaneous ambiguity test.",
                }
            ],
        )
    )
    rows = [
        _tr_row("Apex Bank", period="2099-06", excel_row_num=3),
        _tr_row("Apex Bank", period="2099-07", excel_row_num=3),
        _tr_row("Apex Bank (Erstwhile Beta)", period="2099-07", excel_row_num=4),
        _tr_row("Apex Bank", period="2099-08", excel_row_num=3),
        _tr_row("Wallet Corp", period="2099-07", excel_row_num=5),
        _tr_row("Apex Bank TAG", period="2099-07", excel_row_num=6),
    ]
    enriched, _, summary, elig = resolve_identities(rows, cfg)
    assert len(enriched) == 6  # all source records preserved!
    by_k = {(r["raw_member_name"], r["verified_period"]): r for r in enriched}

    # Apex Bank in 2099-07: excluded WITHOUT overwriting is_bank_at_period = 1!
    a_jul = by_k[("Apex Bank", "2099-07")]
    assert a_jul["is_bank_at_period"] == 1
    assert a_jul["analytical_eligibility_banks_only"] == "EXCLUDED"
    assert a_jul["analytical_eligibility_all_members"] == "EXCLUDED"
    assert a_jul["counts_toward_watchlist_history_banks_only"] is False
    assert a_jul["exclusion_reason"] == "SIMULTANEOUS_AMBIGUOUS_APEX_2099_07"

    # Apex Bank in adjacent months stays ELIGIBLE!
    assert by_k[("Apex Bank", "2099-06")]["analytical_eligibility_banks_only"] == "ELIGIBLE"
    assert by_k[("Apex Bank", "2099-08")]["analytical_eligibility_banks_only"] == "ELIGIBLE"
    assert by_k[("Apex Bank", "2099-08")]["counts_toward_watchlist_history_banks_only"] is True

    # Non-bank PPI excluded from BANKS_ONLY, ELIGIBLE in ALL_MEMBERS
    w = by_k[("Wallet Corp", "2099-07")]
    assert w["is_bank_at_period"] == 0
    assert w["analytical_eligibility_banks_only"] == "EXCLUDED"
    assert w["analytical_eligibility_all_members"] == "ELIGIBLE"

    # Unresolved reporting label excluded from BOTH scopes (incl. ALL_MEMBERS sensitivity!)
    t = by_k[("Apex Bank TAG", "2099-07")]
    assert t["analytical_eligibility_banks_only"] == "EXCLUDED"
    assert t["analytical_eligibility_all_members"] == "EXCLUDED"

    assert elig["banks_only_scope"]["eligible_rows"] == 2
    assert elig["all_members_scope"]["eligible_rows"] == 3
    assert elig["all_members_scope"]["excluded_rows"] == 3
    assert summary["reconciliation_exact_match"] is True


def test_similar_names_distinct_fuzzy_and_overlap_guard(tmp_path: Path) -> None:
    mid_a = stable_member_id("Northstar Credit Bank Limited")
    mid_b = stable_member_id("Northstar Rural Bank Limited")
    cfg = load_identity_config(
        _write_cfg(
            tmp_path / "cfg.json",
            [_mem("Northstar Credit Bank Limited"), _mem("Northstar Rural Bank Limited")],
            [
                _alias("Northstar Credit Bank Limited", mid_a, method="EXACT"),
                _alias("Northstar Rural Bank Limited", mid_b, method="EXACT"),
            ],
        )
    )
    rows = [
        _tr_row("Northstar Credit Bank Limited", period="2099-01", excel_row_num=3),
        _tr_row("Northstar Rural Bank Limited", period="2099-01", excel_row_num=4),
    ]
    _, fuzzy, summary, _ = resolve_identities(rows, cfg, fuzzy_threshold=0.75)
    assert any(c["auto_merged"] is False and c["status"] == "REVIEW_CANDIDATE_ONLY" for c in fuzzy)
    assert summary["batch_status"] == "VALIDATED_COMPLETE"

    # Task 015B B1: overlapping alias validity windows MUST be rejected statically at LOAD time!
    with pytest.raises(IdentityError, match="Overlapping alias validity windows"):
        load_identity_config(
            _write_cfg(
                tmp_path / "overlap.json",
                [_mem("Northstar Credit Bank Limited"), _mem("Northstar Rural Bank Limited")],
                [
                    _alias("Overlap Label", mid_a, valid_from="2099-01", valid_to="2099-06"),
                    _alias("Overlap Label", mid_b, valid_from="2099-05", valid_to="2099-12"),
                ],
            )
        )

    with pytest.raises(IdentityError, match="disallowed match_method"):
        load_identity_config(
            _write_cfg(
                tmp_path / "bad.json",
                [_mem("Northstar Credit Bank Limited")],
                [_alias("Northstar C Bank", mid_a, method="FUZZY_AUTO")],
            )
        )


def test_unapproved_alias_to_approved_bank_and_config_hardening(tmp_path: Path) -> None:
    mid = stable_member_id("Trusted Bank Limited")
    # Unapproved alias pointing to an APPROVED bank MUST NEVER become eligible!
    cfg = load_identity_config(
        _write_cfg(
            tmp_path / "unapp.json",
            [_mem("Trusted Bank Limited")],
            [
                _alias("Trusted Bank Limited", mid, method="EXACT", vstatus="APPROVED"),
                _alias("Trusted Bank TAG", mid, method="MANUAL_APPROVED", vstatus="UNRESOLVED_REPORTING_LABEL"),
            ],
        )
    )
    rows = [
        _tr_row("Trusted Bank Limited", period="2099-01", excel_row_num=3),
        _tr_row("Trusted Bank TAG", period="2099-02", excel_row_num=3),
    ]
    enriched, _, summary, elig = resolve_identities(rows, cfg)
    by_k = {r["raw_member_name"]: r for r in enriched}
    assert by_k["Trusted Bank Limited"]["analytical_eligibility_banks_only"] == "ELIGIBLE"
    assert by_k["Trusted Bank TAG"]["is_bank_at_period"] is None
    assert by_k["Trusted Bank TAG"]["analytical_eligibility_banks_only"] == "EXCLUDED"
    assert by_k["Trusted Bank TAG"]["analytical_eligibility_all_members"] == "EXCLUDED"
    assert summary["batch_status"] == "VALIDATED_WITH_APPROVED_EXCLUSIONS"
    assert summary["ready_for_validation_gate"] is True
    assert elig["banks_only_scope"]["eligible_rows"] == 1

    # Reject unknown alias verification_status
    with pytest.raises(IdentityError, match="verification_status"):
        load_identity_config(
            _write_cfg(tmp_path / "bad_vs.json", [_mem("Trusted Bank Limited")], [_alias("T", mid, vstatus="MAYBE")])
        )

    # Reject bool for is_bank
    with pytest.raises(IdentityError, match="Invalid is_bank"):
        load_identity_config(
            _write_cfg(tmp_path / "bool.json", [_mem("Trusted Bank Limited", is_bank=True)], [])  # type: ignore[arg-type]
        )

    # Reject inconsistent member_id vs identity_seed (never auto-reassign!)
    with pytest.raises(IdentityError, match="inconsistent with identity_seed"):
        load_identity_config(
            _write_cfg(tmp_path / "seed.json", [_mem("Trusted Bank Limited", member_id="MBR_000000000000", identity_seed="Trusted Bank Limited")], [])
        )

    # Reject invalid date ordering
    with pytest.raises(IdentityError, match="Invalid date order"):
        load_identity_config(
            _write_cfg(tmp_path / "date.json", [_mem("Trusted Bank Limited", eff_from="2099-06", eff_to="2099-01")], [])
        )

    # Reject duplicate exclusion rules
    with pytest.raises(IdentityError, match="Duplicate exclusion rule_id"):
        load_identity_config(
            _write_cfg(
                tmp_path / "dup_exc.json",
                [_mem("Trusted Bank Limited")],
                [],
                exclusions=[
                    {"rule_id": "E1", "verified_period": "2099-01", "member_ids": [mid], "exclusion_reason": "R", "decision_ref": "D", "rationale": "x"},
                    {"rule_id": "E1", "verified_period": "2099-02", "member_ids": [mid], "exclusion_reason": "R", "decision_ref": "D", "rationale": "y"},
                ],
            )
        )


def test_post_mapping_collision_retains_all_rows_and_cli_outputs(tmp_path: Path) -> None:
    mid = stable_member_id("Orion Bank Limited")
    tr_dir = tmp_path / "tr"
    tr_dir.mkdir()
    out1, out2 = tmp_path / "o1", tmp_path / "o2"
    cfg_path = _write_cfg(
        tmp_path / "cfg.json",
        [_mem("Orion Bank Limited")],
        [_alias("Orion Bank", mid), _alias("ORION BANK LTD.", mid)],
    )
    tr_rows = [
        _tr_row("Orion Bank", period="2099-01", excel_row_num=3),
        _tr_row("ORION BANK LTD.", period="2099-01", excel_row_num=7),
    ]
    tr_jsonl = tr_dir / "transformed_remitter.jsonl"
    tr_jsonl.write_text("\n".join(json.dumps(r, sort_keys=True) for r in tr_rows) + "\n", encoding="utf-8")
    (tr_dir / "transformation_summary.json").write_text(
        json.dumps(
            {
                "batch_status": "SUCCESS",
                "accepted_rows": 2,
                "output_transformed_jsonl_sha256": compute_sha256(tr_jsonl),
            }
        ),
        encoding="utf-8",
    )
    s1 = run_identity_resolution(tr_dir, cfg_path, out1)
    s2 = run_identity_resolution(tr_dir, cfg_path, out2)
    assert s1["post_mapping_collision_groups"] == 1
    assert s1["post_mapping_collision_rows"] == 2
    assert s1["production_ready_fact_dataset"] is False
    assert (out1 / REVIEW_JSONL_FILENAME).exists()
    assert not (out1 / VALIDATED_JSONL_FILENAME).exists()
    assert (out1 / ELIGIBILITY_SUMMARY_FILENAME).exists()
    assert s1["output_jsonl_sha256"] == s2["output_jsonl_sha256"]
    assert s1["output_eligibility_summary_sha256"] == s2["output_eligibility_summary_sha256"]


def test_row_order_independence_unknown_is_bank_and_stale_validated_removal(tmp_path: Path) -> None:
    """Restores explicit Task 013 assertions consolidated in Task 013A."""
    mid_a = stable_member_id("Zenith Bank Limited")
    mid_b = stable_member_id("Boreal Bank Limited")
    mid_unk = stable_member_id("Mystery Entity Corp")
    cfg_ok_path = _write_cfg(
        tmp_path / "cfg_ok.json",
        [_mem("Zenith Bank Limited"), _mem("Boreal Bank Limited")],
        [
            _alias("Zenith Bank", mid_a),
            _alias("Boreal Bank Limited", mid_b, method="EXACT"),
        ],
    )
    cfg_ok = load_identity_config(cfg_ok_path)
    r_a = _tr_row("Zenith Bank", period="2099-01", excel_row_num=3)
    r_b = _tr_row("Boreal Bank Limited", period="2099-01", excel_row_num=4)
    e1, _, _, _ = resolve_identities([r_a, r_b], cfg_ok)
    e2, _, _, _ = resolve_identities([r_b, r_a], cfg_ok)
    assert e1 == e2

    # Validated run -> then add unknown/unmapped entity -> stale validated file MUST be deleted!
    tr_dir = tmp_path / "tr"
    tr_dir.mkdir()
    out_dir = tmp_path / "out"
    tr_jsonl = tr_dir / "transformed_remitter.jsonl"
    tr_jsonl.write_text("\n".join(json.dumps(r, sort_keys=True) for r in [r_a, r_b]) + "\n", encoding="utf-8")
    (tr_dir / "transformation_summary.json").write_text(
        json.dumps({"batch_status": "SUCCESS", "accepted_rows": 2, "output_transformed_jsonl_sha256": compute_sha256(tr_jsonl)}),
        encoding="utf-8",
    )
    s_val = run_identity_resolution(tr_dir, cfg_ok_path, out_dir)
    assert s_val["batch_status"] == "VALIDATED_COMPLETE"
    assert (out_dir / VALIDATED_JSONL_FILENAME).exists()

    cfg_unk = _write_cfg(
        tmp_path / "cfg_unk.json",
        [_mem("Zenith Bank Limited"), _mem("Boreal Bank Limited"), _mem("Mystery Entity Corp", mtype="UNKNOWN_REVIEW", is_bank=None)],
        [
            _alias("Zenith Bank", mid_a),
            _alias("Boreal Bank Limited", mid_b, method="EXACT"),
            _alias("Mystery Entity Corp", mid_unk, method="EXACT"),
        ],
    )
    tr_rows_unk = [r_a, r_b, _tr_row("Mystery Entity Corp", period="2099-01", excel_row_num=5), _tr_row("Unmapped Entity", period="2099-01", excel_row_num=6)]
    tr_jsonl.write_text("\n".join(json.dumps(r, sort_keys=True) for r in tr_rows_unk) + "\n", encoding="utf-8")
    (tr_dir / "transformation_summary.json").write_text(
        json.dumps({"batch_status": "SUCCESS", "accepted_rows": 4, "output_transformed_jsonl_sha256": compute_sha256(tr_jsonl)}),
        encoding="utf-8",
    )
    s_rev = run_identity_resolution(tr_dir, cfg_unk, out_dir)
    assert s_rev["batch_status"] == "REVIEW_STAGE_ONLY"
    assert s_rev["counts_by_disposition_mutually_exclusive"]["UNRESOLVED_CLASSIFICATION_REVIEW"] == 1
    assert s_rev["counts_by_disposition_mutually_exclusive"]["UNRESOLVED_IDENTITY_REVIEW"] == 1
    assert (out_dir / REVIEW_JSONL_FILENAME).exists()
    assert not (out_dir / VALIDATED_JSONL_FILENAME).exists()


def test_effective_date_non_overlapping_shared_label_switch(tmp_path: Path) -> None:
    mid_a = stable_member_id("Alpha Bank")
    mid_b = stable_member_id("Beta Bank")
    cfg = load_identity_config(
        _write_cfg(
            tmp_path / "cfg.json",
            [_mem("Alpha Bank"), _mem("Beta Bank")],
            [
                _alias("Shared Label", mid_a, valid_to="2099-03"),
                _alias("Shared Label", mid_b, valid_from="2099-04"),
            ],
        )
    )
    enriched, _, summary, _ = resolve_identities(
        [
            _tr_row("Shared Label", period="2099-03", excel_row_num=3),
            _tr_row("Shared Label", period="2099-04", excel_row_num=3),
        ],
        cfg,
    )
    assert summary["batch_status"] == "VALIDATED_COMPLETE"
    assert enriched[0]["canonical_name"] == "Alpha Bank"
    assert enriched[1]["canonical_name"] == "Beta Bank"
