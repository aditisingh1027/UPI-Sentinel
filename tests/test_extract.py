"""Synthetic unit & integration tests for Phase 3A raw extraction.

NOTICE: Every workbook, member name, and metric in this test suite is 100%
INVENTED AND FICTIONAL. Zero NPCI data or NPCI-derived fixtures are used.
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import openpyxl
import pytest

from upi_sentinel.extract import ExtractionError, extract_remitter_workbook
from upi_sentinel.manifest import (
    ManifestError,
    compute_sha256,
    load_approved_remitter_sources,
)
from upi_sentinel.run_extract import RAW_JSONL_FILENAME, run_extraction


def _write_manifest(tmp_path: Path, records: list[dict]) -> Path:
    manifest_path = tmp_path / "docs" / "ACQUISITION_MANIFEST.json"
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        json.dumps({"manifest_version": "synthetic-1.0", "records": records}, indent=2),
        encoding="utf-8",
    )
    return manifest_path


def _make_manifest_record(
    period: str,
    rel_path: str,
    file_path: Path,
    *,
    role: str = "remitter",
    status: str = "VALID",
    pct_convention: str = "TEXT_PCT_STRING_0_100",
) -> dict:
    return {
        "period": period,
        "role": role,
        "filename": file_path.name,
        "relative_path": rel_path,
        "sha256": compute_sha256(file_path),
        "size_bytes": file_path.stat().st_size,
        "validation_status": status,
        "pct_format_convention": pct_convention,
        "anomalies": [],
    }


def _create_synthetic_workbook(
    path: Path,
    *,
    sheet_name: str = "SynthRem",
    banner: str = "Fictional Remitter Report (Jan'99)",
    headers: list[str] | None = None,
    rows: list[list] | None = None,
    extra_sheets: dict[str, list[list]] | None = None,
    pct_as_decimal_format: bool = False,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet_name

    default_headers = [
        "Sr. No.",
        "UPI Remitter Banks",
        "Total Volume (In Mn)",
        "Approved %",
        "BD %",
        "TD%",
        "Total Debit Reversal Count (In Mn)",
        "Debit Reversal Success %",
    ]
    default_rows = [
        [1, "Fictional Alpha Bank", "1,234.56", "95.00%", "4.50%", "0.50%", "1.20", "92.00%"],
        [2, "Fictional Beta Bank", 250.0, "98.00%", "1.90%", "0.10%", 0.15, "96.50%"],
    ]

    ws.append([banner])
    ws.append(headers if headers is not None else default_headers)
    for r in (rows if rows is not None else default_rows):
        ws.append(r)

    if pct_as_decimal_format:
        for row_idx in range(3, ws.max_row + 1):
            for col_idx in (4, 5, 6, 8):
                cell = ws.cell(row=row_idx, column=col_idx)
                cell.number_format = "0.00%"

    if extra_sheets:
        for es_name, es_rows in extra_sheets.items():
            ews = wb.create_sheet(title=es_name)
            for er in es_rows:
                ews.append(er)

    wb.save(path)
    wb.close()
    return path


def _inject_error_cell_in_ooxml(xlsx_path: Path, target_ref: str, err_literal: str = "#N/A") -> None:
    """Replace one cell in sheet1.xml with a genuine OOXML error cell (type='e')."""
    tmp_zip = xlsx_path.with_suffix(".tmp.xlsx")
    with zipfile.ZipFile(xlsx_path, "r") as zin, zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                xml = data.decode("utf-8")
                import re
                pattern = rf'<c r="{target_ref}"[^>]*>.*?</c>'
                replacement = f'<c r="{target_ref}" t="e"><v>{err_literal}</v></c>'
                xml_new, count = re.subn(pattern, replacement, xml, count=1)
                assert count == 1, f"Could not patch cell {target_ref} in synthetic XML"
                data = xml_new.encode("utf-8")
            zout.writestr(item, data)
    tmp_zip.replace(xlsx_path)


def test_valid_workbook_extraction_and_provenance(tmp_path: Path) -> None:
    wb_path = _create_synthetic_workbook(tmp_path / "data/raw/remitter/synth_2099_01.xlsx")
    manifest = _write_manifest(
        tmp_path,
        [_make_manifest_record("2099-01", "data/raw/remitter/synth_2099_01.xlsx", wb_path)],
    )
    sel = load_approved_remitter_sources(tmp_path, manifest)
    assert len(sel.approved) == 1
    records, fsum = extract_remitter_workbook(sel.approved[0])
    assert len(records) == 2
    assert fsum["selected_worksheet"] == "SynthRem"
    assert fsum["schema_variant"] == "8col_core"
    assert records[0]["verified_period"] == "2099-01"
    assert records[0]["source_sha256"] == compute_sha256(wb_path)
    assert records[0]["excel_row_num"] == 3
    assert records[0]["cells"]["total_volume_mn"]["resolved_value"] == "1,234.56"


def test_historical_header_variants(tmp_path: Path) -> None:
    headers = [
        "Sr_No",
        "upi_remitter_banks",
        "Total Volume (In Mn.)",
        "Approved %",
        "BD%",
        "TD %",
        "Total Debit Reversal Count (In Mn.)",
        "Debit Reversal Success %",
    ]
    wb_path = _create_synthetic_workbook(
        tmp_path / "data/raw/remitter/synth_variants.xlsx",
        headers=headers,
    )
    manifest = _write_manifest(
        tmp_path,
        [_make_manifest_record("2099-02", "data/raw/remitter/synth_variants.xlsx", wb_path)],
    )
    src = load_approved_remitter_sources(tmp_path, manifest).approved[0]
    records, fsum = extract_remitter_workbook(src)
    assert len(records) == 2
    assert fsum["original_headers"]["member_name"] == "upi_remitter_banks"
    assert fsum["original_headers"]["sr_no"] == "Sr_No"


def test_multisheet_selection_skips_beneficiary_and_volval(tmp_path: Path) -> None:
    wb_path = _create_synthetic_workbook(
        tmp_path / "data/raw/remitter/synth_multi.xlsx",
        sheet_name="TOP 50 Remitter Members",
        extra_sheets={
            "TOP 50 Beneficiary Members": [
                ["Fictional Beneficiary"],
                ["Sr.No.", "UPI Beneficiary Banks", "Total Volume (In Mn)", "Approved %", "BD%", "TD%", "Deemed Approved %"],
                [1, "Fictional Ben Bank", 100.0, 0.99, 0.005, 0.005, 0.001],
            ],
            "TOP 50 remitter Vol val": [
                ["Sr. No.", "Bank Name", "Volume (Mn)", "Value (Cr)"],
                [1, "Fictional Alpha Bank", 500.0, 9000.0],
            ],
        },
    )
    manifest = _write_manifest(
        tmp_path,
        [_make_manifest_record("2099-03", "data/raw/remitter/synth_multi.xlsx", wb_path)],
    )
    src = load_approved_remitter_sources(tmp_path, manifest).approved[0]
    records, fsum = extract_remitter_workbook(src)
    assert fsum["worksheet_count"] == 3
    assert fsum["selected_worksheet"] == "TOP 50 Remitter Members"
    assert len(records) == 2


def test_optional_udir_columns(tmp_path: Path) -> None:
    headers = [
        "Sr. No.", "UPI Remitter Banks", "Total Volume (In Mn)",
        "Approved %", "BD %", "TD%",
        "Total Debit Reversal Count (In Mn)", "Debit Reversal Success %",
        "UDIR Auto Update SR%", "UDIR Refund SR%",
    ]
    rows = [[1, "Fictional Gamma Bank", 300.5, "94.00%", "5.50%", "0.50%", 1.1, "90.00%", "88.00%", "91.00%"]]
    wb_path = _create_synthetic_workbook(
        tmp_path / "data/raw/remitter/synth_udir.xlsx",
        headers=headers, rows=rows,
    )
    manifest = _write_manifest(
        tmp_path,
        [_make_manifest_record("2099-04", "data/raw/remitter/synth_udir.xlsx", wb_path)],
    )
    src = load_approved_remitter_sources(tmp_path, manifest).approved[0]
    records, fsum = extract_remitter_workbook(src)
    assert fsum["schema_variant"] == "10col_udir"
    assert fsum["has_udir_columns"] is True
    assert records[0]["cells"]["udir_auto_update_sr_pct"]["resolved_value"] == "88.00%"


def test_percentage_cell_metadata_preservation(tmp_path: Path) -> None:
    rows = [
        [1, "Fictional Delta Bank", 10.5, 0.99123456789, 0.005, 0.00376543211, 0.02, 0.85],
    ]
    wb_path = _create_synthetic_workbook(
        tmp_path / "data/raw/remitter/synth_pct.xlsx",
        rows=rows,
        pct_as_decimal_format=True,
    )
    manifest = _write_manifest(
        tmp_path,
        [_make_manifest_record("2099-05", "data/raw/remitter/synth_pct.xlsx", wb_path, pct_convention="EXCEL_DECIMAL_FLOAT_0_1")],
    )
    src = load_approved_remitter_sources(tmp_path, manifest).approved[0]
    records, _ = extract_remitter_workbook(src)
    app_cell = records[0]["cells"]["approved_pct"]
    assert app_cell["ooxml_type"] == "n"
    assert app_cell["number_format"] == "0.00%"
    assert app_cell["raw_xml_value"].startswith("0.99123456789")


def test_blank_error_hyphen_nbsp_and_formula_preservation(tmp_path: Path) -> None:
    rows = [
        [1, "Fictional Epsilon\xa0Bank\n ", 50.0, "99.00%", "0.50%", "0.50%", "-", "PLACEHOLDER_ERR"],
        [2, "Fictional Zeta Bank", "=10+20", "98.00%", "1.00%", "1.00%", None, "90.00%"],
    ]
    wb_path = _create_synthetic_workbook(tmp_path / "data/raw/remitter/synth_specials.xlsx", rows=rows)
    _inject_error_cell_in_ooxml(wb_path, "H3", "#N/A")
    manifest = _write_manifest(
        tmp_path,
        [_make_manifest_record("2099-06", "data/raw/remitter/synth_specials.xlsx", wb_path)],
    )
    src = load_approved_remitter_sources(tmp_path, manifest).approved[0]
    records, _ = extract_remitter_workbook(src)
    r1, r2 = records[0], records[1]

    assert r1["cells"]["member_name"]["resolved_value"] == "Fictional Epsilon\xa0Bank\n "
    assert "NBSP_IN_MEMBER_NAME" in r1["anomaly_flags"]
    assert "NEWLINE_IN_MEMBER_NAME" in r1["anomaly_flags"]
    assert r1["cells"]["debit_rev_count_mn"]["resolved_value"] == "-"
    assert "SENTINEL_VALUE:debit_rev_count_mn:-" in r1["anomaly_flags"]
    assert r1["cells"]["debit_rev_success_pct"]["ooxml_type"] == "e"
    assert r1["cells"]["debit_rev_success_pct"]["resolved_value"] == "#N/A"
    assert "EXCEL_ERROR_CELL:debit_rev_success_pct:#N/A" in r1["anomaly_flags"]

    assert r2["cells"]["total_volume_mn"]["formula"] == "10+20"
    assert "FORMULA_PRESENT:total_volume_mn" in r2["anomaly_flags"]
    assert r2["cells"]["debit_rev_count_mn"]["ooxml_type"] == "blank"
    assert "BLANK_CELL:debit_rev_count_mn" in r2["anomaly_flags"]


def test_ambiguous_or_invalid_workbook_schema_fails_closed(tmp_path: Path) -> None:
    hdr = ["Sr. No.", "UPI Remitter Banks", "Total Volume (In Mn)", "Approved %", "BD %", "TD%", "Total Debit Reversal Count (In Mn)", "Debit Reversal Success %"]
    wb_ambig = _create_synthetic_workbook(
        tmp_path / "data/raw/remitter/synth_ambig.xlsx",
        extra_sheets={"Remitter Copy": [["Dup"], hdr, [1, "Fake", 1, "99%", "0.5%", "0.5%", 0, "90%"]]},
    )
    m_ambig = _write_manifest(tmp_path, [_make_manifest_record("2099-07", "data/raw/remitter/synth_ambig.xlsx", wb_ambig)])
    with pytest.raises(ExtractionError, match="Ambiguous workbook"):
        extract_remitter_workbook(load_approved_remitter_sources(tmp_path, m_ambig).approved[0])

    # Workbook with beneficiary schema only must fail
    wb_ben = _create_synthetic_workbook(
        tmp_path / "data/raw/remitter/synth_ben_only.xlsx",
        headers=["Sr.No.", "UPI Beneficiary Banks", "Total Volume (In Mn)", "Approved %", "BD%", "TD%", "Deemed Approved %"],
        rows=[[1, "Fake Ben", 10, "99%", "0.5%", "0.5%", "0.1%"]],
    )
    m_ben = _write_manifest(tmp_path, [_make_manifest_record("2099-08", "data/raw/remitter/synth_ben_only.xlsx", wb_ben)])
    with pytest.raises(ExtractionError, match="No remitter worksheet matched"):
        extract_remitter_workbook(load_approved_remitter_sources(tmp_path, m_ben).approved[0])


def test_hash_mismatch_and_missing_file_fail_closed(tmp_path: Path) -> None:
    wb_path = _create_synthetic_workbook(tmp_path / "data/raw/remitter/synth_hash.xlsx")
    bad_rec = _make_manifest_record("2099-09", "data/raw/remitter/synth_hash.xlsx", wb_path)
    bad_rec["sha256"] = "0" * 64
    manifest = _write_manifest(tmp_path, [bad_rec])
    with pytest.raises(ManifestError, match="SHA-256 mismatch"):
        load_approved_remitter_sources(tmp_path, manifest)

    missing_rec = dict(bad_rec)
    missing_rec["relative_path"] = "data/raw/remitter/does_not_exist.xlsx"
    manifest2 = _write_manifest(tmp_path, [missing_rec])
    with pytest.raises(ManifestError, match="missing on disk"):
        load_approved_remitter_sources(tmp_path, manifest2)


def test_excludes_quarantined_and_out_of_scope_and_blocks_unknown_status(tmp_path: Path) -> None:
    good = _create_synthetic_workbook(tmp_path / "data/raw/remitter/synth_ok.xlsx")
    bad_q = _create_synthetic_workbook(tmp_path / "data/raw/remitter/quarantine/synth_q.xlsx")
    cb = _create_synthetic_workbook(tmp_path / "data/raw/remitter/quarantine/synth_cb.xlsx")
    records = [
        _make_manifest_record("2099-10", "data/raw/remitter/synth_ok.xlsx", good),
        _make_manifest_record("2099-11", "data/raw/remitter/quarantine/synth_q.xlsx", bad_q, status="QUARANTINED_INVALID_HTML_SHELL"),
        _make_manifest_record("2099-12", "data/raw/remitter/quarantine/synth_cb.xlsx", cb, role="chargeback_out_of_scope", status="QUARANTINED_WRONG_REPORT_TAB_CHARGEBACK"),
    ]
    manifest = _write_manifest(tmp_path, records)
    sel = load_approved_remitter_sources(tmp_path, manifest)
    assert len(sel.approved) == 1
    assert len(sel.excluded) == 2

    # Unknown status must fail closed
    unknown = _make_manifest_record("2099-12", "data/raw/remitter/synth_ok.xlsx", good, status="MYSTERY_STATUS_V9")
    manifest_bad = _write_manifest(tmp_path, [unknown])
    with pytest.raises(ManifestError, match="Unknown remitter validation_status"):
        load_approved_remitter_sources(tmp_path, manifest_bad)


def test_deterministic_reruns_and_source_integrity(tmp_path: Path) -> None:
    wb_path = _create_synthetic_workbook(tmp_path / "data/raw/remitter/synth_det.xlsx")
    orig_hash = compute_sha256(wb_path)
    manifest = _write_manifest(
        tmp_path,
        [_make_manifest_record("2099-01", "data/raw/remitter/synth_det.xlsx", wb_path)],
    )
    out1 = tmp_path / "out1"
    out2 = tmp_path / "out2"
    sum1 = run_extraction(tmp_path, manifest, out1)
    sum2 = run_extraction(tmp_path, manifest, out2)

    bytes1 = (out1 / RAW_JSONL_FILENAME).read_bytes()
    bytes2 = (out2 / RAW_JSONL_FILENAME).read_bytes()
    assert bytes1 == bytes2
    assert sum1["output_jsonl_sha256"] == sum2["output_jsonl_sha256"]
    assert compute_sha256(wb_path) == orig_hash
