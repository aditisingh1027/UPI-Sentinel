"""Schema-aware read-only extraction of NPCI Top 50 Remitter Excel reports.

Phase 3A (Task 011): extraction ONLY.
- Uses openpyxl (read-only workbook validation) + OOXML XML parsing (exact
  lexical cell values, cell types, number formats, formulas, error tokens).
- Preserves raw strings verbatim (NBSP, newlines, commas, '%', '-', '#N/A').
- Zero transformation, percentage scaling, alias resolution, or DB loading.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import openpyxl

from upi_sentinel.manifest import ApprovedSourceFile

NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS_PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"

BUILTIN_NUMFMTS: dict[int, str] = {
    0: "General",
    1: "0",
    2: "0.00",
    3: "#,##0",
    4: "#,##0.00",
    9: "0%",
    10: "0.00%",
    11: "0.00E+00",
    14: "m/d/yy",
    22: "m/d/yy h:mm",
    49: "@",
}

MANDATORY_CANONICAL_COLUMNS = frozenset(
    {
        "sr_no",
        "member_name",
        "total_volume_mn",
        "approved_pct",
        "bd_pct",
        "td_pct",
        "debit_rev_count_mn",
        "debit_rev_success_pct",
    }
)

OPTIONAL_CANONICAL_COLUMNS = frozenset(
    {
        "udir_auto_update_sr_pct",
        "udir_refund_sr_pct",
    }
)

HEADER_SYNONYMS: dict[str, str] = {
    "srno": "sr_no",
    "upiremitterbanks": "member_name",
    "upiremittermembers": "member_name",
    "remitterbanks": "member_name",
    "remittermembers": "member_name",
    "totalvolumeinmn": "total_volume_mn",
    "totalvolumemn": "total_volume_mn",
    "approvedpct": "approved_pct",
    "bdpct": "bd_pct",
    "tdpct": "td_pct",
    "totaldebitreversalcountinmn": "debit_rev_count_mn",
    "totaldebitreversalcountmn": "debit_rev_count_mn",
    "debitreversalsuccesspct": "debit_rev_success_pct",
    "udirautoupdatesrpct": "udir_auto_update_sr_pct",
    "udirrefundsrpct": "udir_refund_sr_pct",
}

MONTH_MAP: dict[str, int] = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}

SENTINEL_VALUES = frozenset({"-", "–", "—", "na", "n/a", "null", "none"})


class ExtractionError(RuntimeError):
    """Raised when a workbook cannot be safely and unambiguously extracted."""


@dataclass(frozen=True)
class RawCell:
    """Lossless representation of one OOXML worksheet cell."""

    ref: str
    col_idx: int
    ooxml_type: str  # s, n, e, b, str, inlineStr, blank
    raw_xml_value: str | None
    resolved_value: str | bool | None
    number_format: str
    formula: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ref": self.ref,
            "ooxml_type": self.ooxml_type,
            "raw_xml_value": self.raw_xml_value,
            "resolved_value": self.resolved_value,
            "number_format": self.number_format,
            "formula": self.formula,
        }


def _col_to_idx(ref: str) -> int:
    match = re.match(r"([A-Z]+)", ref)
    if not match:
        return 0
    idx = 0
    for ch in match.group(1):
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx


def _normalize_header_token(header: str) -> str:
    s = header.replace("\xa0", " ").replace("%", "pct").strip().lower()
    return re.sub(r"[^a-z0-9]", "", s)


def _map_header(header: str) -> str | None:
    return HEADER_SYNONYMS.get(_normalize_header_token(header))


def _parse_banner_period(text: str | None) -> str | None:
    if not text:
        return None
    match = re.search(
        r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
        r"jul(?:y)?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|"
        r"dec(?:ember)?)\s*['’`\-\s]?\s*(202\d|\d{2})\b",
        text,
        re.IGNORECASE,
    )
    if not match:
        return None
    month = MONTH_MAP.get(match.group(1).lower())
    year_raw = match.group(2)
    year = int(year_raw) if len(year_raw) == 4 else 2000 + int(year_raw)
    if month is None or not (2020 <= year <= 2035):
        return None
    return f"{year:04d}-{month:02d}"


def _parse_styles(zf: zipfile.ZipFile) -> list[str]:
    if "xl/styles.xml" not in zf.namelist():
        return []
    root = ET.fromstring(zf.read("xl/styles.xml"))
    custom: dict[int, str] = {}
    num_fmts = root.find(f"{{{NS_MAIN}}}numFmts")
    if num_fmts is not None:
        for nf in num_fmts.findall(f"{{{NS_MAIN}}}numFmt"):
            custom[int(nf.attrib["numFmtId"])] = nf.attrib.get("formatCode", "")
    all_fmts = {**BUILTIN_NUMFMTS, **custom}

    xf_fmts: list[str] = []
    cell_xfs = root.find(f"{{{NS_MAIN}}}cellXfs")
    if cell_xfs is not None:
        for xf in cell_xfs.findall(f"{{{NS_MAIN}}}xf"):
            fmt_id = int(xf.attrib.get("numFmtId", 0))
            xf_fmts.append(all_fmts.get(fmt_id, f"custom_numFmtId_{fmt_id}"))
    return xf_fmts


def _parse_shared_strings(zf: zipfile.ZipFile) -> list[str]:
    if "xl/sharedStrings.xml" not in zf.namelist():
        return []
    root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
    return [
        "".join(t.text or "" for t in si.iter(f"{{{NS_MAIN}}}t"))
        for si in root.findall(f"{{{NS_MAIN}}}si")
    ]


def _get_sheets(zf: zipfile.ZipFile) -> list[tuple[str, str, str]]:
    wb = ET.fromstring(zf.read("xl/workbook.xml"))
    rels = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
    rid_to_target = {
        rel.attrib["Id"]: rel.attrib["Target"]
        for rel in rels.findall(f"{{{NS_PKG_REL}}}Relationship")
    }
    sheets: list[tuple[str, str, str]] = []
    sheets_el = wb.find(f"{{{NS_MAIN}}}sheets")
    if sheets_el is None:
        return sheets
    for sh in sheets_el.findall(f"{{{NS_MAIN}}}sheet"):
        rid = sh.attrib[f"{{{NS_REL}}}id"]
        target = rid_to_target[rid]
        if target.startswith("/"):
            path = target.lstrip("/")
        elif target.startswith("xl/"):
            path = target
        else:
            path = f"xl/{target}"
        sheets.append((sh.attrib["name"], sh.attrib.get("state", "visible"), path))
    return sheets


def _parse_sheet_rows(
    zf: zipfile.ZipFile,
    sheet_path: str,
    shared_strings: list[str],
    xf_fmts: list[str],
) -> list[tuple[int, dict[int, RawCell]]]:
    root = ET.fromstring(zf.read(sheet_path))
    sheet_data = root.find(f"{{{NS_MAIN}}}sheetData")
    if sheet_data is None:
        return []

    rows: list[tuple[int, dict[int, RawCell]]] = []
    for r_el in sheet_data.findall(f"{{{NS_MAIN}}}row"):
        rnum = int(r_el.attrib["r"])
        cells: dict[int, RawCell] = {}
        for c_el in r_el.findall(f"{{{NS_MAIN}}}c"):
            ref = c_el.attrib.get("r", "")
            cidx = _col_to_idx(ref)
            raw_t = c_el.attrib.get("t")
            s_idx = int(c_el.attrib["s"]) if "s" in c_el.attrib else -1
            num_fmt = xf_fmts[s_idx] if 0 <= s_idx < len(xf_fmts) else "General"
            f_el = c_el.find(f"{{{NS_MAIN}}}f")
            v_el = c_el.find(f"{{{NS_MAIN}}}v")
            is_el = c_el.find(f"{{{NS_MAIN}}}is")
            raw_v = v_el.text if v_el is not None else None
            formula = f_el.text if f_el is not None else None

            if raw_v is None and is_el is None:
                ooxml_type = "blank"
                resolved: str | bool | None = None
            elif raw_t == "s":
                ooxml_type = "s"
                resolved = shared_strings[int(raw_v)] if raw_v is not None else None
            elif raw_t == "inlineStr":
                ooxml_type = "inlineStr"
                resolved = (
                    "".join(t.text or "" for t in is_el.iter(f"{{{NS_MAIN}}}t"))
                    if is_el is not None
                    else ""
                )
            elif raw_t == "str":
                ooxml_type = "str"
                resolved = raw_v
            elif raw_t == "e":
                ooxml_type = "e"
                resolved = raw_v
            elif raw_t == "b":
                ooxml_type = "b"
                resolved = raw_v == "1"
            else:
                ooxml_type = "n"
                resolved = raw_v

            cells[cidx] = RawCell(
                ref=ref,
                col_idx=cidx,
                ooxml_type=ooxml_type,
                raw_xml_value=raw_v,
                resolved_value=resolved,
                number_format=num_fmt,
                formula=formula,
            )
        rows.append((rnum, cells))
    return rows


def _is_non_empty_row(cells: dict[int, RawCell]) -> bool:
    for cell in cells.values():
        if cell.resolved_value is None:
            continue
        if isinstance(cell.resolved_value, bool):
            return True
        if str(cell.resolved_value).strip() != "":
            return True
    return False


def _detect_header_in_sheet(
    non_empty_rows: list[tuple[int, dict[int, RawCell]]],
) -> tuple[int, dict[int, str], dict[int, str], list[str], str] | None:
    """Detect remitter header row and banner text, rejecting non-remitter sheets."""
    banner_lines: list[str] = []
    for idx, (rnum, cells) in enumerate(non_empty_rows[:10]):
        col_headers: dict[int, str] = {}
        mapped: dict[int, str] = {}
        for cidx in sorted(cells):
            val = cells[cidx].resolved_value
            if val is None or str(val).strip() == "":
                continue
            text = str(val)
            col_headers[cidx] = text
            canon = _map_header(text)
            if canon is not None:
                mapped[cidx] = canon

        raw_joined = " ".join(col_headers.values()).lower()
        # Reject non-remitter sheets explicitly
        if "beneficiary" in raw_joined or "deemed" in raw_joined:
            return None
        if "chargeback" in raw_joined or "cb ratio" in raw_joined:
            return None
        if "value" in raw_joined and "approved" not in raw_joined:
            return None

        canon_set = set(mapped.values())
        if MANDATORY_CANONICAL_COLUMNS.issubset(canon_set):
            # Guard against duplicate canonical column mapping in one header
            if len(canon_set) != len(mapped):
                raise ExtractionError(
                    f"Duplicate canonical columns detected in header row {rnum}: {mapped}"
                )
            unknown_cols = [
                col_headers[cidx]
                for cidx in sorted(col_headers)
                if cidx not in mapped
            ]
            if unknown_cols:
                raise ExtractionError(
                    f"Unexpected extra column(s) in remitter header row {rnum}: {unknown_cols}"
                )
            return idx, col_headers, mapped, banner_lines, f"excel_row_{rnum}"

        line_text = " ".join(str(cells[c].resolved_value) for c in sorted(cells) if cells[c].resolved_value is not None and str(cells[c].resolved_value).strip() != "")
        if line_text:
            banner_lines.append(line_text)

    return None


def _is_footer_or_glossary_row(cells: dict[int, RawCell], used_cols: list[int]) -> str | None:
    texts = [
        str(cells[c].resolved_value).strip()
        for c in used_cols
        if c in cells and cells[c].resolved_value is not None and str(cells[c].resolved_value).strip() != ""
    ]
    if not texts:
        return "blank"
    joined = " ".join(texts).lower()
    if joined.startswith("glossary") or "business decline (bd) -" in joined or "technical decline (td) -" in joined:
        return "glossary_footer"
    first_val = cells.get(used_cols[0])
    first_blank = first_val is None or first_val.resolved_value is None or str(first_val.resolved_value).strip() == ""
    if first_blank and any(t.lower() in {"total", "grand total"} for t in texts):
        return "total_footer"
    return None


def _detect_row_anomalies(
    cell_by_canon: dict[str, RawCell],
    banner_period: str | None,
    verified_period: str,
) -> list[str]:
    anomalies: list[str] = []
    if banner_period is not None and banner_period != verified_period:
        anomalies.append(f"BANNER_PERIOD_MISMATCH:{banner_period}_vs_{verified_period}")

    member_cell = cell_by_canon.get("member_name")
    if member_cell and isinstance(member_cell.resolved_value, str):
        raw_name = member_cell.resolved_value
        if "\xa0" in raw_name:
            anomalies.append("NBSP_IN_MEMBER_NAME")
        if "\n" in raw_name or "\r" in raw_name:
            anomalies.append("NEWLINE_IN_MEMBER_NAME")
        if raw_name != raw_name.strip():
            anomalies.append("LEADING_TRAILING_WHITESPACE")

    for canon, cell in sorted(cell_by_canon.items()):
        if cell.formula is not None:
            anomalies.append(f"FORMULA_PRESENT:{canon}")
        if cell.ooxml_type == "blank":
            anomalies.append(f"BLANK_CELL:{canon}")
        elif cell.ooxml_type == "e":
            anomalies.append(f"EXCEL_ERROR_CELL:{canon}:{cell.resolved_value}")
        elif isinstance(cell.resolved_value, str):
            stripped = cell.resolved_value.strip().lower()
            if stripped in SENTINEL_VALUES:
                anomalies.append(f"SENTINEL_VALUE:{canon}:{cell.resolved_value.strip()}")
    return anomalies


def extract_remitter_workbook(
    source: ApprovedSourceFile,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Extract raw remitter rows and file-level summary from one verified workbook.

    Strictly read-only; raises ExtractionError on corrupt/ambiguous workbooks.
    """
    path = source.absolute_path
    if not zipfile.is_zipfile(path):
        raise ExtractionError(f"Not a valid ZIP/XLSX workbook: {source.filename}")

    # Validate workbook structure with openpyxl (read-only, no recalculation)
    wb = openpyxl.load_workbook(path, read_only=True, data_only=False)
    try:
        openpyxl_sheet_names = list(wb.sheetnames)
    finally:
        wb.close()

    with zipfile.ZipFile(path, "r") as zf:
        xf_fmts = _parse_styles(zf)
        shared_strings = _parse_shared_strings(zf)
        sheets = _get_sheets(zf)

        sheet_inspections: list[dict[str, Any]] = []
        matches: list[tuple[tuple[str, str, str], int, list[tuple[int, dict[int, RawCell]]], dict[int, str], dict[int, str], list[str]]] = []

        for sh_name, sh_state, sh_path in sheets:
            all_rows = _parse_sheet_rows(zf, sh_path, shared_strings, xf_fmts)
            non_empty = [(rn, cs) for rn, cs in all_rows if _is_non_empty_row(cs)]
            detection = _detect_header_in_sheet(non_empty)
            if detection is None:
                sheet_inspections.append(
                    {
                        "sheet_name": sh_name,
                        "state": sh_state,
                        "status": "skipped_non_remitter_schema",
                        "xml_row_count": len(all_rows),
                        "non_empty_row_count": len(non_empty),
                    }
                )
                continue

            hdr_idx, col_headers, mapped, banner_lines, _ = detection
            sheet_inspections.append(
                {
                    "sheet_name": sh_name,
                    "state": sh_state,
                    "status": "matched_remitter_schema",
                    "xml_row_count": len(all_rows),
                    "non_empty_row_count": len(non_empty),
                    "header_row_excel": non_empty[hdr_idx][0],
                }
            )
            matches.append(((sh_name, sh_state, sh_path), hdr_idx, non_empty, col_headers, mapped, banner_lines))

    if len(matches) == 0:
        raise ExtractionError(
            f"No remitter worksheet matched in {source.filename}; sheets={openpyxl_sheet_names}"
        )
    if len(matches) > 1:
        matched_names = [m[0][0] for m in matches]
        raise ExtractionError(
            f"Ambiguous workbook {source.filename}: multiple sheets matched remitter schema: {matched_names}"
        )

    (sh_name, sh_state, _), hdr_idx, non_empty, col_headers, mapped, banner_lines = matches[0]
    hdr_excel_row = non_empty[hdr_idx][0]
    banner_text = " | ".join(banner_lines) if banner_lines else None
    banner_period = _parse_banner_period(banner_text)
    used_cols = sorted(mapped)
    canon_set = set(mapped.values())
    has_udir = bool(OPTIONAL_CANONICAL_COLUMNS.intersection(canon_set))
    schema_variant = f"{len(used_cols)}col_{'udir' if has_udir else 'core'}"

    records: list[dict[str, Any]] = []
    skipped_footer_counts: Counter[str] = Counter()
    cell_type_counts: Counter[str] = Counter()
    anomaly_counts: Counter[str] = Counter()
    disposition_counts: Counter[str] = Counter()

    for excel_row_num, row_cells in non_empty[hdr_idx + 1:]:
        footer_kind = _is_footer_or_glossary_row(row_cells, used_cols)
        if footer_kind is not None:
            skipped_footer_counts[footer_kind] += 1
            disposition_counts[f"skipped_{footer_kind}"] += 1
            continue

        cell_by_canon: dict[str, RawCell] = {}
        raw_cells_dict: dict[str, dict[str, Any]] = {}
        for cidx in used_cols:
            canon = mapped[cidx]
            cell = row_cells.get(cidx)
            if cell is None:
                cell = RawCell(
                    ref=f"col{cidx}_r{excel_row_num}",
                    col_idx=cidx,
                    ooxml_type="blank",
                    raw_xml_value=None,
                    resolved_value=None,
                    number_format="General",
                    formula=None,
                )
            cell_by_canon[canon] = cell
            raw_cells_dict[canon] = cell.to_dict()
            cell_type_counts[cell.ooxml_type] += 1

        row_anomalies = _detect_row_anomalies(
            cell_by_canon=cell_by_canon,
            banner_period=banner_period,
            verified_period=source.period,
        )
        for anom in row_anomalies:
            anomaly_counts[anom.split(":")[0]] += 1

        disposition_counts["extracted_raw_row"] += 1
        records.append(
            {
                "anomaly_flags": row_anomalies,
                "banner_period": banner_period,
                "cells": raw_cells_dict,
                "excel_row_num": excel_row_num,
                "header_row_excel": hdr_excel_row,
                "original_headers": {mapped[c]: col_headers[c] for c in used_cols},
                "payment_role": "REMITTER",
                "pct_format_convention": source.pct_format_convention,
                "row1_banner_text": banner_text,
                "schema_variant": schema_variant,
                "source_filename": source.filename,
                "source_relative_path": source.relative_path,
                "source_sha256": source.sha256,
                "source_validation_status": source.validation_status,
                "verified_period": source.period,
                "worksheet_name": sh_name,
                "worksheet_state": sh_state,
            }
        )

    file_summary = {
        "verified_period": source.period,
        "source_filename": source.filename,
        "source_relative_path": source.relative_path,
        "source_sha256": source.sha256,
        "worksheet_count": len(openpyxl_sheet_names),
        "worksheet_names": openpyxl_sheet_names,
        "selected_worksheet": sh_name,
        "sheet_inspections": sheet_inspections,
        "header_row_excel": hdr_excel_row,
        "schema_variant": schema_variant,
        "has_udir_columns": has_udir,
        "row1_banner_text": banner_text,
        "banner_period": banner_period,
        "banner_matches_verified_period": (banner_period == source.period),
        "pct_format_convention": source.pct_format_convention,
        "original_headers": {mapped[c]: col_headers[c] for c in used_cols},
        "extracted_row_count": len(records),
        "skipped_footer_counts": dict(sorted(skipped_footer_counts.items())),
        "disposition_counts": dict(sorted(disposition_counts.items())),
        "cell_type_counts": dict(sorted(cell_type_counts.items())),
        "anomaly_counts": dict(sorted(anomaly_counts.items())),
    }
    return records, file_summary
