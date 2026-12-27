"""Synthetic pytest suite for Phase 3B data transformation & standardization.

NOTICE: 100% INVENTED, FICTIONAL TEST FIXTURES. Zero NPCI data used.
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest

from upi_sentinel.manifest import compute_sha256
from upi_sentinel.run_transform import (
    DQ_ISSUES_JSONL_FILENAME,
    SUMMARY_FILENAME,
    TRANSFORMED_JSONL_FILENAME,
    run_transformation,
)
from upi_sentinel.transform import (
    CONVENTION_EXCEL_FLOAT,
    CONVENTION_MIXED,
    CONVENTION_TEXT_PCT,
    CellExceptionRule,
    ManifestConvention,
    TransformError,
    load_cell_exceptions,
    normalize_member_name_conservative,
    transform_rows,
)


def _cell(ref: str, ooxml_type: str, raw_xml: str | None, resolved: str | None = None, fmt: str = "General") -> dict:
    return {
        "ref": ref,
        "ooxml_type": ooxml_type,
        "raw_xml_value": raw_xml,
        "resolved_value": resolved if resolved is not None else raw_xml,
        "number_format": fmt,
        "formula": None,
    }


def _row(
    period: str = "2099-01",
    excel_row_num: int = 3,
    *,
    sha: str = "A" * 64,
    member: str = "Fictional Alpha Bank",
    vol: dict | None = None,
    app: dict | None = None,
    bd: dict | None = None,
    td: dict | None = None,
    rev_cnt: dict | None = None,
    rev_sr: dict | None = None,
    udir_auto: dict | None = None,
    udir_ref: dict | None = None,
    extra_headers: dict[str, str] | None = None,
    banner_period: str | None = None,
    rank: str = "1",
    convention: str = CONVENTION_TEXT_PCT,
) -> dict:
    headers = {
        "sr_no": "Sr. No.",
        "member_name": "UPI Remitter Banks",
        "total_volume_mn": "Total Volume (In Mn)",
        "approved_pct": "Approved %",
        "bd_pct": "BD %",
        "td_pct": "TD%",
        "debit_rev_count_mn": "Total Debit Reversal Count (In Mn)",
        "debit_rev_success_pct": "Debit Reversal Success %",
    }
    cells = {
        "sr_no": _cell("A3", "s", "0", rank, "@"),
        "member_name": _cell("B3", "s", "1", member, "@"),
        "total_volume_mn": vol or _cell("C3", "s", "2", "1,234.56", "@"),
        "approved_pct": app or _cell("D3", "s", "3", "95.00%", "@"),
        "bd_pct": bd or _cell("E3", "s", "4", "4.50%", "@"),
        "td_pct": td or _cell("F3", "s", "5", "0.50%", "@"),
        "debit_rev_count_mn": rev_cnt or _cell("G3", "s", "6", "1.20", "@"),
        "debit_rev_success_pct": rev_sr or _cell("H3", "s", "7", "92.00%", "@"),
    }
    if udir_auto is not None:
        headers["udir_auto_update_sr_pct"] = "UDIR Auto Update SR%"
        cells["udir_auto_update_sr_pct"] = udir_auto
    if udir_ref is not None:
        headers["udir_refund_sr_pct"] = "UDIR Refund SR%"
        cells["udir_refund_sr_pct"] = udir_ref
    if extra_headers:
        headers.update(extra_headers)
    return {
        "anomaly_flags": [],
        "banner_period": banner_period if banner_period is not None else period,
        "cells": cells,
        "excel_row_num": excel_row_num,
        "header_row_excel": 2,
        "original_headers": headers,
        "payment_role": "REMITTER",
        "pct_format_convention": convention,
        "row1_banner_text": f"Fictional ({period})",
        "schema_variant": "10col_udir" if udir_auto is not None else "8col_core",
        "source_filename": f"synth_{period}.xlsx",
        "source_relative_path": f"data/raw/remitter/synth_{period}.xlsx",
        "source_sha256": sha,
        "source_validation_status": "VALID",
        "verified_period": period,
        "worksheet_name": "SynthSheet",
        "worksheet_state": "visible",
    }


def _mc(
    period: str = "2099-01",
    sha: str = "A" * 64,
    convention: str = CONVENTION_TEXT_PCT,
    details: str = "",
) -> dict[str, ManifestConvention]:
    return {
        period: ManifestConvention(
            period=period,
            filename=f"synth_{period}.xlsx",
            sha256=sha,
            validation_status="VALID",
            pct_format_convention=convention,
            pct_format_details=details,
            expected_row_count=1,
            has_udir_columns=False,
        )
    }


def test_text_pct_conversion_and_volume_precision() -> None:
    acc, _, summary = transform_rows(
        [_row(vol=_cell("C3", "s", "2", "9,863.785202", "@"))],
        _mc(),
    )
    assert summary["files_accepted"] == 1
    rec = acc[0]
    assert rec["total_volume_mn"] == "9863.785202"
    assert rec["approved_rate"] == "0.950000000000"
    assert rec["bd_rate"] == "0.045000000000"
    assert rec["td_rate"] == "0.005000000000"
    assert rec["pct_sum_check"] == "1.000000000000"


def test_excel_fractional_pct_and_scientific_notation() -> None:
    r = _row(
        convention=CONVENTION_EXCEL_FLOAT,
        app=_cell("D3", "n", "0.970682249777", fmt="0.00%"),
        bd=_cell("E3", "n", "1.7244896545E-2", fmt="0.00%"),
        td=_cell("F3", "n", "1.2072853678E-2", fmt="0.00%"),
        rev_sr=_cell("H3", "n", "0.85", fmt="0.00%"),
    )
    acc, _, summary = transform_rows([r], _mc(convention=CONVENTION_EXCEL_FLOAT))
    assert summary["files_accepted"] == 1
    assert acc[0]["bd_rate"] == "0.017244896545"
    assert acc[0]["td_rate"] == "0.012072853678"
    assert summary["pct_parse_mode_counts_all_input_rows"]["excel_sci_notation_float"] == 2


def test_declared_mixed_column_convention() -> None:
    from upi_sentinel.transform import ColumnPctPolicy, PeriodTransformPolicy

    r = _row(
        convention=CONVENTION_MIXED,
        rev_sr=_cell("H3", "n", "0.8842", fmt="0.00%"),
    )
    # Without structured transform_policy.json, MIXED_REQUIRES_CELL_AUDIT fails closed!
    _, iss_no_pol, sum_no_pol = transform_rows([r], _mc(convention=CONVENTION_MIXED))
    assert sum_no_pol["files_blocked"] == 1
    assert any(i["issue_code"] == "UNDECLARED_PCT_CONVENTION" for i in iss_no_pol)

    # With structured machine-readable per-column policy -> succeeds!
    pol = {
        "2099-01": PeriodTransformPolicy(
            period="2099-01",
            source_pct_convention=CONVENTION_MIXED,
            has_udir_columns=False,
            expected_row_count=1,
            columns={
                "approved_pct": ColumnPctPolicy(CONVENTION_TEXT_PCT, False),
                "bd_pct": ColumnPctPolicy(CONVENTION_TEXT_PCT, False),
                "td_pct": ColumnPctPolicy(CONVENTION_TEXT_PCT, False),
                "debit_rev_success_pct": ColumnPctPolicy(CONVENTION_EXCEL_FLOAT, True),
            },
        )
    }
    acc, _, summary = transform_rows([r], _mc(convention=CONVENTION_MIXED), transform_policy=pol)
    assert summary["files_accepted"] == 1
    assert acc[0]["approved_rate"] == "0.950000000000"
    assert acc[0]["debit_rev_success_rate"] == "0.884200000000"


def test_strict_numeric_grammar_negative_zero_and_row_count_mismatch() -> None:
    # Bad grouped commas, NaN, Infinity MUST block!
    for bad_vol in ("12,50", "1,2,3", "NaN", "Infinity", "-Infinity", "1e4"):
        _, iss, s = transform_rows([_row(vol=_cell("C3", "s", "2", bad_vol, "@"))], _mc())
        assert s["files_blocked"] == 1, f"Expected {bad_vol!r} to block"
        assert any(i["issue_code"] == "INVALID_NUMERIC" for i in iss)

    # Rank with comma MUST block!
    _, iss_r, s_r = transform_rows([_row(rank="1,0")], _mc())
    assert s_r["files_blocked"] == 1
    assert any(i["issue_code"] == "INVALID_RANK" for i in iss_r)

    # Negative zero normalized to canonical zero while preserving raw token
    acc_nz, iss_nz, s_nz = transform_rows([_row(vol=_cell("C3", "s", "2", "-0.0", "@"))], _mc())
    assert s_nz["files_accepted"] == 1
    assert acc_nz[0]["total_volume_mn"] == "0.000000"
    assert acc_nz[0]["raw_values"]["total_volume_mn"]["resolved_value"] == "-0.0"
    assert any(i["issue_code"] == "NEGATIVE_ZERO_NORMALIZED" for i in iss_nz)

    # Manifest per-file row count mismatch MUST block!
    mc_exp2 = _mc()
    mc_exp2["2099-01"] = ManifestConvention(
        period="2099-01", filename="synth_2099-01.xlsx", sha256="A" * 64,
        validation_status="VALID", pct_format_convention=CONVENTION_TEXT_PCT,
        pct_format_details="", expected_row_count=2, has_udir_columns=False,
    )
    _, iss_rc, s_rc = transform_rows([_row()], mc_exp2)
    assert s_rc["files_blocked"] == 1
    assert any(i["issue_code"] == "ROW_COUNT_MISMATCH_VS_MANIFEST" for i in iss_rc)


def test_ambiguous_numeric_pct_blocks_file() -> None:
    # Non-zero plain numeric cell in a TEXT_PCT column without '%' format -> AMBIGUOUS_PCT_FORMAT!
    r_plain = _row(bd=_cell("E3", "n", "0.0172", fmt="General"))
    acc, issues, summary = transform_rows([r_plain], _mc(convention=CONVENTION_TEXT_PCT))
    assert summary["files_blocked"] == 1
    assert summary["files_accepted"] == 0
    assert acc == []
    assert any(i["issue_code"] == "AMBIGUOUS_PCT_FORMAT" for i in issues)

    # Scientific notation inside TEXT_PCT column (allow_scientific=False) -> MALFORMED_NUMERIC_PCT!
    r_sci = _row(bd=_cell("E3", "n", "1.72E-2", fmt="General"))
    _, issues_sci, sum_sci = transform_rows([r_sci], _mc(convention=CONVENTION_TEXT_PCT))
    assert sum_sci["files_blocked"] == 1
    assert any(i["issue_code"] == "MALFORMED_NUMERIC_PCT" for i in issues_sci)


def test_zero_vs_missing_vs_error_and_optional_udir_absence() -> None:
    r = _row(
        rev_cnt=_cell("G3", "s", "6", "-", "@"),
        rev_sr=_cell("H3", "e", "#N/A", "#N/A", "General"),
        udir_auto=_cell("I3", "n", "0", "0", "General"),
        udir_ref=_cell("J3", "s", "9", "-", "@"),
    )
    acc, issues, summary = transform_rows([r], _mc())
    assert summary["files_accepted"] == 1
    rec = acc[0]
    assert rec["debit_rev_count_mn"] is None
    assert rec["missing_value_flags"]["debit_rev_count_mn"] == "SENTINEL_HYPHEN"
    assert rec["debit_rev_success_rate"] is None
    assert rec["missing_value_flags"]["debit_rev_success_rate"] == "EXCEL_ERROR:#N/A"
    assert rec["udir_auto_update_sr"] == "0.000000000000"
    assert rec["udir_auto_update_sr_meta"]["present_in_schema"] is True
    assert rec["udir_refund_sr"] is None
    assert rec["udir_refund_sr_meta"]["status"] == "PRESENT_MISSING_OR_UNRESOLVED"
    assert any(i["issue_code"] == "NUMERIC_LITERAL_ZERO_IN_TEXT_PCT_COL" for i in issues)

    # Historical 8-col row marks UDIR as SCHEMA_ABSENT
    acc8, _, summary8 = transform_rows([_row()], _mc())
    assert acc8[0]["udir_auto_update_sr_meta"]["status"] == "SCHEMA_ABSENT"
    assert summary8["optional_schema_absent_counts_all_input_rows_by_field"]["udir_auto_update_sr"] == 1
    assert summary8["optional_schema_absent_counts_accepted_rows_by_field"]["udir_auto_update_sr"] == 1


def test_rate_identity_tolerance_boundary() -> None:
    # Exactly 0.0002 (0.02 pp) deviation -> PASS
    r_ok = _row(
        app=_cell("D3", "s", "0", "95.00%", "@"),
        bd=_cell("E3", "s", "1", "4.50%", "@"),
        td=_cell("F3", "s", "2", "0.48%", "@"),
    )
    acc_ok, _, sum_ok = transform_rows([r_ok], _mc())
    assert sum_ok["files_accepted"] == 1
    assert Decimal(acc_ok[0]["pct_sum_abs_dev"]) == Decimal("0.0002")

    # 0.0003 (0.03 pp) deviation -> BLOCK FILE
    r_bad = _row(
        app=_cell("D3", "s", "0", "95.00%", "@"),
        bd=_cell("E3", "s", "1", "4.50%", "@"),
        td=_cell("F3", "s", "2", "0.47%", "@"),
    )
    acc_bad, issues_bad, sum_bad = transform_rows([r_bad], _mc())
    assert sum_bad["files_blocked"] == 1
    assert acc_bad == []
    assert any(i["issue_code"] == "RATE_IDENTITY_FAILED" for i in issues_bad)


def test_negative_volume_and_out_of_range_pct_block() -> None:
    r_neg = _row(vol=_cell("C3", "s", "2", "-5.00", "@"))
    _, _, s1 = transform_rows([r_neg], _mc())
    assert s1["files_blocked"] == 1

    r_oor = _row(app=_cell("D3", "s", "3", "105.00%", "@"))
    _, _, s2 = transform_rows([r_oor], _mc())
    assert s2["files_blocked"] == 1


def test_unknown_header_blocks_file() -> None:
    r = _row(extra_headers={"surprise_col": "Surprise"})
    _, issues, summary = transform_rows([r], _mc())
    assert summary["files_blocked"] == 1
    assert any(i["issue_code"] == "UNKNOWN_CANONICAL_HEADER" for i in issues)


def test_whitespace_unicode_cleaning_preserves_raw_name() -> None:
    raw = "  Fictional\xa0Beta\n  Bank  "
    assert normalize_member_name_conservative(raw) == "Fictional Beta Bank"
    r = _row(member=raw)
    acc, _, _ = transform_rows([r], _mc())
    assert acc[0]["raw_member_name"] == raw
    assert acc[0]["normalized_name_candidate"] == "Fictional Beta Bank"


def test_reconciliation_determinism_and_failed_batch_safety(tmp_path: Path) -> None:
    ext_dir = tmp_path / "ext"
    ext_dir.mkdir()
    r1 = _row(period="2099-01", excel_row_num=3, sha="A" * 64)
    ext_jsonl = ext_dir / "stg_remitter_raw.jsonl"
    ext_jsonl.write_text(json.dumps(r1, sort_keys=True) + "\n", encoding="utf-8")
    ext_hash = compute_sha256(ext_jsonl)
    (ext_dir / "extraction_summary.json").write_text(
        json.dumps({"output_jsonl_sha256": ext_hash, "actual_extracted_rows": 1}),
        encoding="utf-8",
    )
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(
        json.dumps({
            "records": [{
                "period": "2099-01",
                "role": "remitter",
                "filename": "synth_2099-01.xlsx",
                "sha256": "A" * 64,
                "validation_status": "VALID",
                "pct_format_convention": CONVENTION_TEXT_PCT,
                "pct_format_details": "",
                "row_count": 1,
                "has_udir_columns": False,
            }]
        }),
        encoding="utf-8",
    )

    out1, out2 = tmp_path / "o1", tmp_path / "o2"
    s1 = run_transformation(tmp_path, manifest_path, ext_dir, out1)
    s2 = run_transformation(tmp_path, manifest_path, ext_dir, out2)
    assert s1["reconciliation_exact_match"] is True
    assert s1["output_transformed_jsonl_sha256"] == s2["output_transformed_jsonl_sha256"]
    assert (out1 / TRANSFORMED_JSONL_FILENAME).read_bytes() == (out2 / TRANSFORMED_JSONL_FILENAME).read_bytes()

    # Corrupt summary hash -> must raise TransformError and write NO outputs
    (ext_dir / "extraction_summary.json").write_text(
        json.dumps({"output_jsonl_sha256": "F" * 64, "actual_extracted_rows": 1}),
        encoding="utf-8",
    )
    out_fail = tmp_path / "o_fail"
    with pytest.raises(TransformError, match="SHA-256 mismatch"):
        run_transformation(tmp_path, manifest_path, ext_dir, out_fail)
    assert not (out_fail / TRANSFORMED_JSONL_FILENAME).exists()

    # Restore valid summary, inject blocked file -> transformed_remitter.jsonl must NOT be published!
    r_bad = _row(period="2099-01", excel_row_num=3, sha="A" * 64, bd=_cell("E3", "n", "1.72E-2", fmt="General"))
    ext_jsonl.write_text(json.dumps(r_bad, sort_keys=True) + "\n", encoding="utf-8")
    (ext_dir / "extraction_summary.json").write_text(
        json.dumps({"output_jsonl_sha256": compute_sha256(ext_jsonl), "actual_extracted_rows": 1}),
        encoding="utf-8",
    )
    out_blk = tmp_path / "o_blk"
    sb = run_transformation(tmp_path, manifest_path, ext_dir, out_blk)
    assert sb["batch_status"] == "BLOCKED_FILES_DETECTED"
    assert not (out_blk / TRANSFORMED_JSONL_FILENAME).exists()
    assert (out_blk / DQ_ISSUES_JSONL_FILENAME).exists()
    assert (out_blk / SUMMARY_FILENAME).exists()


def _make_synth_exc(
    *,
    sha: str = "A" * 64,
    period: str = "2099-01",
    sheet: str = "SynthSheet",
    row_num: int = 3,
    field: str = "debit_rev_count_mn",
    ooxml_type: str = "s",
    raw_val: str = "0.00%",
) -> dict[tuple[str, str, str, int, str, str, str], CellExceptionRule]:
    rule = CellExceptionRule(
        decision_ref="DEC-SYNTH-EXC",
        source_sha256=sha,
        verified_period=period,
        worksheet_name=sheet,
        excel_row_num=row_num,
        canonical_field=field,
        ooxml_type=ooxml_type,
        exact_raw_value=raw_val,
        action="SET_NULL_AUTHORIZED_EXCEPTION",
        issue_code="AUTHORIZED_MALFORMED_PCT_IN_COUNT_COL",
        severity="WARNING",
        rationale="Fictional synthetic test exception.",
    )
    return {rule.match_key(): rule}


def test_text_literal_zero_accepted_and_ambiguous_nonzero_rejected() -> None:
    # Exact literal text "0" in declared TEXT_PCT column -> accepted as 0.000000000000
    r_zero = _row(rev_sr=_cell("H3", "s", "99", "0", "@"))
    acc, issues, summary = transform_rows([r_zero], _mc())
    assert summary["files_accepted"] == 1
    assert acc[0]["debit_rev_success_rate"] == "0.000000000000"
    assert acc[0]["raw_values"]["debit_rev_success_pct"]["resolved_value"] == "0"
    assert acc[0]["raw_values"]["debit_rev_success_pct"]["ooxml_type"] == "s"
    assert acc[0]["raw_values"]["debit_rev_success_pct"]["number_format"] == "@"
    assert any(i["issue_code"] == "TEXT_LITERAL_ZERO_IN_TEXT_PCT_COL" for i in issues)

    # Genuine numeric 0% also preserved cleanly
    r_num_zero = _row(rev_sr=_cell("H3", "s", "98", "0.00%", "@"))
    acc_z, _, sum_z = transform_rows([r_num_zero], _mc())
    assert sum_z["files_accepted"] == 1
    assert acc_z[0]["debit_rev_success_rate"] == "0.000000000000"

    # Ambiguous nonzero strings MUST remain blocked!
    for bad_val in ("0.5", "1", "50", "0.0"):
        r_amb = _row(rev_sr=_cell("H3", "s", "97", bad_val, "@"))
        acc_b, iss_b, sum_b = transform_rows([r_amb], _mc())
        assert sum_b["files_blocked"] == 1, f"Expected {bad_val!r} to block"
        assert acc_b == []
        assert any(i["issue_code"] == "AMBIGUOUS_PCT_FORMAT" for i in iss_b)


def test_authorized_optional_count_exception_scoped_and_strict(tmp_path: Path) -> None:
    r_mal = _row(rev_cnt=_cell("G3", "s", "203", "0.00%", "@"))

    # Without authorization -> still blocked!
    acc_no, iss_no, sum_no = transform_rows([r_mal], _mc())
    assert sum_no["files_blocked"] == 1
    assert acc_no == []
    assert any(i["issue_code"] == "UNEXPECTED_PCT_SIGN" for i in iss_no)

    # With exact matching authorization -> NULL + WARNING, file accepted!
    exc = _make_synth_exc()
    acc_ok, iss_ok, sum_ok = transform_rows([r_mal], _mc(), cell_exceptions=exc)
    assert sum_ok["files_accepted"] == 1
    assert acc_ok[0]["debit_rev_count_mn"] is None
    assert acc_ok[0]["raw_values"]["debit_rev_count_mn"]["resolved_value"] == "0.00%"
    assert sum_ok["authorized_cell_exceptions_applied_count"] == 1
    assert any(
        i["issue_code"] == "AUTHORIZED_MALFORMED_PCT_IN_COUNT_COL" and i["severity"] == "WARNING"
        for i in iss_ok
    )

    # Wrong hash, wrong row, wrong sheet, or wrong raw value -> CANNOT activate exception!
    mismatched_excs = [
        _make_synth_exc(sha="B" * 64),
        _make_synth_exc(row_num=99),
        _make_synth_exc(sheet="OtherSheet"),
        _make_synth_exc(raw_val="1.00%"),
        _make_synth_exc(period="2099-02"),
        _make_synth_exc(field="udir_refund_sr_pct"),
    ]
    for bad_exc in mismatched_excs:
        _, iss_m, sum_m = transform_rows([r_mal], _mc(), cell_exceptions=bad_exc)
        assert sum_m["files_blocked"] == 1
        assert any(i["issue_code"] == "UNEXPECTED_PCT_SIGN" for i in iss_m)


def test_mandatory_field_exception_forbidden_and_remains_blocking(tmp_path: Path) -> None:
    # Loader must reject any exception rule targeting a mandatory field
    bad_exc_file = tmp_path / "bad_exc.json"
    bad_exc_file.write_text(
        json.dumps(
            {
                "exceptions": [
                    {
                        "decision_ref": "DEC-BAD",
                        "source_sha256": "A" * 64,
                        "verified_period": "2099-01",
                        "worksheet_name": "SynthSheet",
                        "excel_row_num": 3,
                        "canonical_field": "total_volume_mn",
                        "ooxml_type": "s",
                        "exact_raw_value": "0.00%",
                        "action": "SET_NULL_AUTHORIZED_EXCEPTION",
                        "issue_code": "BAD",
                        "severity": "WARNING",
                        "rationale": "Should be rejected by loader.",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(TransformError, match="mandatory field"):
        load_cell_exceptions(bad_exc_file)

    # Even if forced into a dict directly, mandatory volume anomaly MUST still block!
    r_vol_bad = _row(vol=_cell("C3", "s", "2", "0.00%", "@"))
    forced = _make_synth_exc(field="total_volume_mn")
    _, iss_v, sum_v = transform_rows([r_vol_bad], _mc(), cell_exceptions=forced)
    assert sum_v["files_blocked"] == 1
    assert any(i["issue_code"] == "UNEXPECTED_PCT_SIGN" for i in iss_v)


def test_failed_rerun_removes_stale_successful_output(tmp_path: Path) -> None:
    ext_dir = tmp_path / "ext"
    ext_dir.mkdir()
    out_dir = tmp_path / "out"
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "records": [
                    {
                        "period": "2099-01",
                        "role": "remitter",
                        "filename": "synth_2099-01.xlsx",
                        "sha256": "A" * 64,
                        "validation_status": "VALID",
                        "pct_format_convention": CONVENTION_TEXT_PCT,
                        "pct_format_details": "",
                        "row_count": 1,
                        "has_udir_columns": False,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    ext_jsonl = ext_dir / "stg_remitter_raw.jsonl"

    # Run 1: succeeds and publishes transformed_remitter.jsonl
    ext_jsonl.write_text(json.dumps(_row(period="2099-01", excel_row_num=3, sha="A" * 64), sort_keys=True) + "\n", encoding="utf-8")
    (ext_dir / "extraction_summary.json").write_text(
        json.dumps({"output_jsonl_sha256": compute_sha256(ext_jsonl), "actual_extracted_rows": 1}),
        encoding="utf-8",
    )
    s_ok = run_transformation(tmp_path, manifest_path, ext_dir, out_dir)
    assert s_ok["batch_status"] == "SUCCESS"
    assert (out_dir / TRANSFORMED_JSONL_FILENAME).exists()

    # Run 2: blocked file MUST delete stale transformed_remitter.jsonl so consumers never read it!
    r_bad = _row(period="2099-01", excel_row_num=3, sha="A" * 64, rev_cnt=_cell("G3", "s", "203", "0.00%", "@"))
    ext_jsonl.write_text(json.dumps(r_bad, sort_keys=True) + "\n", encoding="utf-8")
    (ext_dir / "extraction_summary.json").write_text(
        json.dumps({"output_jsonl_sha256": compute_sha256(ext_jsonl), "actual_extracted_rows": 1}),
        encoding="utf-8",
    )
    s_blk = run_transformation(tmp_path, manifest_path, ext_dir, out_dir)
    assert s_blk["batch_status"] == "BLOCKED_FILES_DETECTED"
    assert not (out_dir / TRANSFORMED_JSONL_FILENAME).exists()
