"""Offline data transformation & standardization stage (Phase 3B, Task 012).

Consumes lossless extraction JSONL from Task 011 and produces:
- Exact Decimal-standardized records (serialized as strings to preserve precision)
- Complete cell-/row-level DQ issue register
- Conservative Unicode/whitespace member name normalization ONLY
  (no alias resolution, mergers, bank classification, or aggregation)
- Per-file fail-closed validation and full input row reconciliation
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any

from upi_sentinel.manifest import (
    APPROVED_REMITTER_STATUSES,
    compute_sha256,
)

RATE_QUANT = Decimal("0.000000000001")  # DECIMAL(14, 12)
VOL_QUANT = Decimal("0.000001")         # DECIMAL(14, 6)
PCT_SUM_TOLERANCE = Decimal("0.0002")   # 0.02 percentage points as fraction
ZERO = Decimal("0")
ONE = Decimal("1")
HUNDRED = Decimal("100")

SENTINEL_HYPHENS = frozenset({"-", "–", "—"})
MISSING_TOKENS = frozenset({"na", "n/a", "null", "none"})

# Task 015B B2: strict numeric grammar (replaces unrestricted comma stripping!)
STRICT_INT_RANK_RE = re.compile(r"^\d+$")
STRICT_NUM_RE = re.compile(r"^-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?$")
STRICT_SCI_NUM_RE = re.compile(r"^-?(?:\d+(?:\.\d+)?|\.\d+)[eE][+-]?\d+$")

MANDATORY_CANONICAL_FIELDS = frozenset(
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
OPTIONAL_CANONICAL_FIELDS = frozenset(
    {
        "udir_auto_update_sr_pct",
        "udir_refund_sr_pct",
    }
)
ALL_KNOWN_FIELDS = MANDATORY_CANONICAL_FIELDS | OPTIONAL_CANONICAL_FIELDS
NON_OVERRIDABLE_FIELDS = frozenset(
    {
        "sr_no",
        "member_name",
        "total_volume_mn",
        "approved_pct",
        "bd_pct",
        "td_pct",
    }
)
REQUIRED_RATE_FIELDS = ("approved_pct", "bd_pct", "td_pct")
OPTIONAL_RATE_FIELDS = ("udir_auto_update_sr_pct", "udir_refund_sr_pct")
ALL_RATE_FIELDS = REQUIRED_RATE_FIELDS + ("debit_rev_success_pct",) + OPTIONAL_RATE_FIELDS

CONVENTION_TEXT_PCT = "TEXT_PCT_STRING_0_100"
CONVENTION_EXCEL_FLOAT = "EXCEL_DECIMAL_FLOAT_0_1"
CONVENTION_MIXED = "MIXED_REQUIRES_CELL_AUDIT"

MIXED_DEFAULT_DECLARED_COLUMNS: dict[str, str] = {
    "approved_pct": CONVENTION_TEXT_PCT,
    "bd_pct": CONVENTION_TEXT_PCT,
    "td_pct": CONVENTION_TEXT_PCT,
    "debit_rev_success_pct": CONVENTION_EXCEL_FLOAT,
}

# Field name mapping from extraction canonical keys to DATABASE_DESIGN.md names
OUT_FIELD_NAMES = {
    "sr_no": "reported_rank",
    "member_name": "normalized_name_candidate",
    "total_volume_mn": "total_volume_mn",
    "approved_pct": "approved_rate",
    "bd_pct": "bd_rate",
    "td_pct": "td_rate",
    "debit_rev_count_mn": "debit_rev_count_mn",
    "debit_rev_success_pct": "debit_rev_success_rate",
    "udir_auto_update_sr_pct": "udir_auto_update_sr",
    "udir_refund_sr_pct": "udir_refund_sr",
}


class TransformError(RuntimeError):
    """Raised on fatal batch-level input integrity or manifest validation errors."""


@dataclass(frozen=True)
class ManifestConvention:
    period: str
    filename: str
    sha256: str
    validation_status: str
    pct_format_convention: str | None
    pct_format_details: str
    expected_row_count: int | None
    has_udir_columns: bool | None


@dataclass(frozen=True)
class CellExceptionRule:
    """Narrowly scoped authorization key for one malformed non-mandatory cell."""

    decision_ref: str
    source_sha256: str
    verified_period: str
    worksheet_name: str
    excel_row_num: int
    canonical_field: str
    ooxml_type: str
    exact_raw_value: str
    action: str
    issue_code: str
    severity: str
    rationale: str

    def match_key(self) -> tuple[str, str, str, int, str, str, str]:
        return (
            self.source_sha256.upper(),
            self.verified_period,
            self.worksheet_name,
            self.excel_row_num,
            self.canonical_field,
            self.ooxml_type,
            self.exact_raw_value,
        )


def load_cell_exceptions(
    exceptions_path: Path | None,
) -> dict[tuple[str, str, str, int, str, str, str], CellExceptionRule]:
    """Load and validate authorized cell-level exceptions (non-mandatory fields only)."""
    if exceptions_path is None or not exceptions_path.is_file():
        return {}
    with exceptions_path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    raw_list = data.get("exceptions")
    if not isinstance(raw_list, list):
        raise TransformError("Exceptions file 'exceptions' field must be a list.")

    required_keys = (
        "decision_ref",
        "source_sha256",
        "verified_period",
        "worksheet_name",
        "excel_row_num",
        "canonical_field",
        "ooxml_type",
        "exact_raw_value",
        "action",
        "issue_code",
        "severity",
        "rationale",
    )
    rules: dict[tuple[str, str, str, int, str, str, str], CellExceptionRule] = {}
    for idx, item in enumerate(raw_list):
        if not isinstance(item, dict):
            raise TransformError(f"Exception entry #{idx} must be a JSON object.")
        missing = [k for k in required_keys if k not in item or item[k] in (None, "")]
        if missing:
            raise TransformError(f"Exception entry #{idx} missing required keys: {missing}")
        field = str(item["canonical_field"]).strip()
        if field in NON_OVERRIDABLE_FIELDS:
            raise TransformError(
                f"Exception entry #{idx} illegally targets mandatory field {field!r}"
            )
        if field not in ALL_KNOWN_FIELDS:
            raise TransformError(
                f"Exception entry #{idx} targets unknown canonical field {field!r}"
            )
        rule = CellExceptionRule(
            decision_ref=str(item["decision_ref"]).strip(),
            source_sha256=str(item["source_sha256"]).strip().upper(),
            verified_period=str(item["verified_period"]).strip(),
            worksheet_name=str(item["worksheet_name"]),
            excel_row_num=int(item["excel_row_num"]),
            canonical_field=field,
            ooxml_type=str(item["ooxml_type"]).strip(),
            exact_raw_value=str(item["exact_raw_value"]),
            action=str(item["action"]).strip(),
            issue_code=str(item["issue_code"]).strip(),
            severity=str(item["severity"]).strip(),
            rationale=str(item["rationale"]).strip(),
        )
        key = rule.match_key()
        if key in rules:
            raise TransformError(f"Duplicate exception rule key: {key}")
        rules[key] = rule
    return rules


def load_manifest_conventions(manifest_path: Path) -> dict[str, ManifestConvention]:
    """Load declared per-period conventions for approved remitter manifest records."""
    if not manifest_path.is_file():
        raise TransformError(f"Manifest not found: {manifest_path}")
    with manifest_path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    records = data.get("records")
    if not isinstance(records, list):
        raise TransformError("Manifest 'records' must be a list.")

    conventions: dict[str, ManifestConvention] = {}
    for rec in records:
        if rec.get("role") != "remitter":
            continue
        status = str(rec.get("validation_status", "")).strip()
        if status not in APPROVED_REMITTER_STATUSES:
            continue
        period = str(rec.get("period", "")).strip()
        if period in conventions:
            raise TransformError(f"Duplicate approved manifest period: {period}")
        conventions[period] = ManifestConvention(
            period=period,
            filename=str(rec.get("filename", "")),
            sha256=str(rec.get("sha256", "")).strip().upper(),
            validation_status=status,
            pct_format_convention=rec.get("pct_format_convention"),
            pct_format_details=str(rec.get("pct_format_details") or ""),
            expected_row_count=rec.get("row_count"),
            has_udir_columns=rec.get("has_udir_columns"),
        )
    return conventions


def load_and_verify_extraction_inputs(
    extract_jsonl: Path,
    extract_summary_path: Path,
    manifest_conventions: dict[str, ManifestConvention],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fail closed on stale, corrupted, incomplete, or mismatched extraction inputs."""
    if not extract_jsonl.is_file():
        raise TransformError(f"Extraction JSONL not found: {extract_jsonl}")
    if not extract_summary_path.is_file():
        raise TransformError(f"Extraction summary not found: {extract_summary_path}")

    with extract_summary_path.open("r", encoding="utf-8") as fh:
        ext_summary = json.load(fh)

    expected_jsonl_hash = str(ext_summary.get("output_jsonl_sha256", "")).strip().upper()
    actual_jsonl_hash = compute_sha256(extract_jsonl)
    if not expected_jsonl_hash or actual_jsonl_hash != expected_jsonl_hash:
        raise TransformError(
            f"Extraction JSONL SHA-256 mismatch: expected={expected_jsonl_hash}, actual={actual_jsonl_hash}"
        )

    rows: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, int]] = set()
    with extract_jsonl.open("r", encoding="utf-8") as fh:
        for line_no, line in enumerate(fh, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError as exc:
                raise TransformError(f"Invalid JSON at line {line_no}: {exc}") from exc
            period = rec.get("verified_period")
            row_num = rec.get("excel_row_num")
            if period not in manifest_conventions:
                raise TransformError(
                    f"Extraction row at line {line_no} references unapproved period {period!r}"
                )
            mc = manifest_conventions[period]
            if str(rec.get("source_sha256", "")).upper() != mc.sha256:
                raise TransformError(
                    f"Source SHA-256 mismatch for period {period} at line {line_no}"
                )
            key = (str(period), int(row_num))
            if key in seen_keys:
                raise TransformError(f"Duplicate extracted (period, excel_row_num) key: {key}")
            seen_keys.add(key)
            rows.append(rec)

    expected_rows = ext_summary.get("actual_extracted_rows")
    if expected_rows is not None and len(rows) != int(expected_rows):
        raise TransformError(
            f"Extraction row count mismatch vs summary: summary={expected_rows}, jsonl={len(rows)}"
        )

    seen_periods = {r["verified_period"] for r in rows}
    missing_periods = sorted(set(manifest_conventions.keys()) - seen_periods)
    if missing_periods:
        raise TransformError(
            f"Extraction input missing approved manifest period(s): {missing_periods}"
        )
    return rows, ext_summary


def normalize_member_name_conservative(raw_name: str) -> str:
    """Deterministic Unicode/whitespace cleaning ONLY.

    No lowercasing, punctuation removal, suffix stripping, alias lookup,
    merger stitching, or bank classification.
    """
    s = unicodedata.normalize("NFKC", raw_name)
    s = s.replace("\xa0", " ").replace("\r", " ").replace("\n", " ").replace("\t", " ")
    s = re.sub(r" +", " ", s).strip()
    return s


def _make_issue(
    row: dict[str, Any],
    field: str,
    raw_value: Any,
    issue_code: str,
    severity: str,
    action: str,
) -> dict[str, Any]:
    return {
        "action": action,
        "canonical_field": field,
        "excel_row_num": row.get("excel_row_num"),
        "issue_code": issue_code,
        "raw_value": raw_value,
        "severity": severity,
        "source_filename": row.get("source_filename"),
        "verified_period": row.get("verified_period"),
        "worksheet_name": row.get("worksheet_name"),
    }


@dataclass(frozen=True)
class ColumnPctPolicy:
    format: str
    allow_scientific_notation: bool


@dataclass(frozen=True)
class PeriodTransformPolicy:
    period: str
    source_pct_convention: str
    has_udir_columns: bool
    expected_row_count: int
    columns: dict[str, ColumnPctPolicy]


def load_transform_policy(policy_path: Path | None) -> dict[str, PeriodTransformPolicy]:
    """Load machine-readable per-period/per-column percentage conventions (Task 015B B3)."""
    if policy_path is None or not policy_path.is_file():
        return {}
    data = json.loads(policy_path.read_text(encoding="utf-8"))
    pp = data.get("period_policies")
    if not isinstance(pp, dict):
        raise TransformError("Transform policy 'period_policies' must be an object.")
    out: dict[str, PeriodTransformPolicy] = {}
    for period, entry in pp.items():
        cols: dict[str, ColumnPctPolicy] = {}
        for cname, cspec in (entry.get("columns") or {}).items():
            fmt = str(cspec.get("format", "")).strip()
            if fmt not in {CONVENTION_TEXT_PCT, CONVENTION_EXCEL_FLOAT}:
                raise TransformError(f"Invalid column format {fmt!r} for {period}:{cname}")
            allow_sci = cspec.get("allow_scientific_notation", False)
            if not isinstance(allow_sci, bool):
                raise TransformError(f"allow_scientific_notation must be bool for {period}:{cname}")
            cols[cname] = ColumnPctPolicy(format=fmt, allow_scientific_notation=allow_sci)
        out[str(period)] = PeriodTransformPolicy(
            period=str(period),
            source_pct_convention=str(entry.get("source_pct_convention", "")).strip(),
            has_udir_columns=bool(entry.get("has_udir_columns", False)),
            expected_row_count=int(entry.get("expected_row_count", 0)),
            columns=cols,
        )
    return out


def _resolve_column_pct_convention(
    mc: ManifestConvention,
    canonical_field: str,
    period_policy: PeriodTransformPolicy | None = None,
) -> tuple[str | None, bool]:
    """Resolve declared convention strictly from structured policy (NO prose keyword matching!)."""
    if period_policy is not None:
        cp = period_policy.columns.get(canonical_field)
        if cp is not None:
            return cp.format, cp.allow_scientific_notation
        # Absent from structured policy -> unresolved (fail closed!)
        return None, False

    # Fallback ONLY for non-mixed single-convention manifest entries (e.g. minimal unit tests)
    conv = mc.pct_format_convention
    if conv == CONVENTION_TEXT_PCT:
        return CONVENTION_TEXT_PCT, False
    if conv == CONVENTION_EXCEL_FLOAT:
        return CONVENTION_EXCEL_FLOAT, True
    # MIXED_REQUIRES_CELL_AUDIT requires explicit structured transform_policy.json!
    return None, False


def _to_decimal_exact(text: str) -> Decimal:
    return Decimal(text.strip())


def _parse_strict_decimal(
    text: str,
    *,
    allow_scientific: bool = False,
) -> Decimal:
    """Strict numeric grammar (rejects bad commas like '12,50', '1,2,3', 'NaN', 'Infinity')."""
    s = text.strip()
    if s.lower() in {"nan", "inf", "+inf", "-inf", "infinity", "+infinity", "-infinity"}:
        raise InvalidOperation(f"Non-finite token rejected: {s!r}")
    if STRICT_NUM_RE.match(s):
        return Decimal(s.replace(",", ""))
    if allow_scientific and STRICT_SCI_NUM_RE.match(s):
        return Decimal(s)
    raise InvalidOperation(f"Malformed numeric grammar: {s!r}")


def parse_rank_cell(
    cell: dict[str, Any],
    row: dict[str, Any],
    issues: list[dict[str, Any]],
) -> tuple[int | None, str | None, bool]:
    """Parse reported rank strictly as bare integer digits 1..50 (no commas/decimals)."""
    ooxml_type = cell.get("ooxml_type", "blank")
    val = cell.get("resolved_value")
    if ooxml_type == "blank" or val is None or str(val).strip() == "":
        issues.append(_make_issue(row, "sr_no", val, "MISSING_RANK", "ERROR", "BLOCK_FILE"))
        return None, "BLANK", True
    if ooxml_type == "e":
        issues.append(_make_issue(row, "sr_no", val, "EXCEL_ERROR_IN_RANK", "ERROR", "BLOCK_FILE"))
        return None, "EXCEL_ERROR", True
    s = str(val).strip()
    if not STRICT_INT_RANK_RE.match(s):
        issues.append(_make_issue(row, "sr_no", val, "INVALID_RANK", "ERROR", "BLOCK_FILE"))
        return None, "INVALID_NUMERIC", True
    ival = int(s)
    if ival < 1 or ival > 50:
        issues.append(_make_issue(row, "sr_no", val, "INVALID_RANK", "ERROR", "BLOCK_FILE"))
        return None, "INVALID_NUMERIC", True
    return ival, None, False


def parse_numeric_cell(
    cell: dict[str, Any],
    field: str,
    row: dict[str, Any],
    *,
    required: bool,
    quant: Decimal,
    issues: list[dict[str, Any]],
    cell_exceptions: dict[tuple[str, str, str, int, str, str, str], CellExceptionRule] | None = None,
    applied_exceptions: list[dict[str, Any]] | None = None,
) -> tuple[str | None, str | None, str | None, bool]:
    """Parse non-percentage numeric fields using Decimal (no binary float!).

    Returns: (quantized_str, unrounded_str, missing_reason, blocking_error)
    """
    ooxml_type = cell.get("ooxml_type", "blank")
    raw_val = cell.get("raw_xml_value") if ooxml_type == "n" else cell.get("resolved_value")

    if ooxml_type == "blank" or raw_val is None or str(raw_val).strip() == "":
        sev = "ERROR" if required else "WARNING"
        issues.append(_make_issue(row, field, raw_val, "BLANK_CELL", sev, "BLOCK_FILE" if required else "SET_NULL"))
        return None, None, "BLANK", required

    if ooxml_type == "e":
        sev = "ERROR" if required else "WARNING"
        issues.append(_make_issue(row, field, cell.get("resolved_value"), "EXCEL_ERROR_CELL", sev, "BLOCK_FILE" if required else "SET_NULL"))
        return None, None, f"EXCEL_ERROR:{cell.get('resolved_value')}", required

    text = str(raw_val).strip()
    if text in SENTINEL_HYPHENS:
        sev = "ERROR" if required else "INFO"
        issues.append(_make_issue(row, field, text, "SENTINEL_HYPHEN", sev, "BLOCK_FILE" if required else "SET_NULL"))
        return None, None, "SENTINEL_HYPHEN", required
    if text.lower() in MISSING_TOKENS:
        sev = "ERROR" if required else "WARNING"
        issues.append(_make_issue(row, field, text, "MISSING_TOKEN", sev, "BLOCK_FILE" if required else "SET_NULL"))
        return None, None, "MISSING_TOKEN", required

    # Reject '%' inside a non-percentage numeric column UNLESS explicitly authorized
    # by a narrowly scoped exception rule on a non-mandatory field.
    if "%" in text:
        if not required and field not in NON_OVERRIDABLE_FIELDS and cell_exceptions:
            match_key = (
                str(row.get("source_sha256", "")).strip().upper(),
                str(row.get("verified_period", "")).strip(),
                str(row.get("worksheet_name", "")),
                int(row.get("excel_row_num", -1)),
                field,
                str(ooxml_type).strip(),
                str(raw_val),
            )
            exc = cell_exceptions.get(match_key)
            if exc is not None:
                iss = _make_issue(row, field, raw_val, exc.issue_code, exc.severity, exc.action)
                iss["decision_ref"] = exc.decision_ref
                issues.append(iss)
                if applied_exceptions is not None:
                    applied_exceptions.append(
                        {
                            "canonical_field": field,
                            "decision_ref": exc.decision_ref,
                            "excel_row_num": row.get("excel_row_num"),
                            "issue_code": exc.issue_code,
                            "severity": exc.severity,
                            "verified_period": row.get("verified_period"),
                            "worksheet_name": row.get("worksheet_name"),
                        }
                    )
                return None, None, f"AUTHORIZED_EXCEPTION:{exc.decision_ref}", False
        issues.append(_make_issue(row, field, text, "UNEXPECTED_PCT_SIGN", "ERROR", "BLOCK_FILE"))
        return None, None, "INVALID_NUMERIC", True

    try:
        dec = _parse_strict_decimal(text, allow_scientific=(ooxml_type == "n"))
    except InvalidOperation:
        issues.append(_make_issue(row, field, text, "INVALID_NUMERIC", "ERROR", "BLOCK_FILE" if required else "SET_NULL"))
        return None, None, "INVALID_NUMERIC", required

    if not dec.is_finite():
        issues.append(_make_issue(row, field, text, "NEGATIVE_OR_NONFINITE", "ERROR", "BLOCK_FILE"))
        return None, None, "OUT_OF_RANGE", True
    # Normalize negative zero (-0, -0.0) to canonical zero while preserving original raw value
    if dec == ZERO and dec.is_signed():
        dec = ZERO
        issues.append(_make_issue(row, field, text, "NEGATIVE_ZERO_NORMALIZED", "INFO", "ACCEPT_ZERO"))
    if dec < ZERO:
        issues.append(_make_issue(row, field, text, "NEGATIVE_OR_NONFINITE", "ERROR", "BLOCK_FILE"))
        return None, None, "OUT_OF_RANGE", True

    exp = dec.as_tuple().exponent
    q_exp = quant.as_tuple().exponent
    if isinstance(exp, int) and isinstance(q_exp, int) and exp < q_exp and dec != ZERO:
        issues.append(_make_issue(row, field, text, "OVERPRECISION_ROUNDED_QUANTIZE", "INFO", "QUANTIZE_KEEP_UNROUNDED"))

    unrounded_str = format(dec.normalize(), "f") if dec != ZERO else "0"
    quantized_str = format(dec.quantize(quant, rounding=ROUND_HALF_UP), "f")
    return quantized_str, unrounded_str, None, False


def parse_percentage_cell(
    cell: dict[str, Any],
    field: str,
    declared_convention: str | None,
    mc: ManifestConvention,
    row: dict[str, Any],
    *,
    required_for_identity: bool,
    is_optional_col: bool,
    allow_scientific: bool = False,
    issues: list[dict[str, Any]],
) -> tuple[str | None, str | None, Decimal | None, str | None, str, bool]:
    """Parse percentage cell strictly per manifest convention (NEVER guess scale!).

    Returns:
        (quantized_str, unrounded_str, unrounded_dec, missing_reason, parse_mode, blocking_error)
    """
    ooxml_type = cell.get("ooxml_type", "blank")
    num_fmt = str(cell.get("number_format") or "General")
    raw_lexical = cell.get("raw_xml_value") if ooxml_type == "n" else cell.get("resolved_value")

    if ooxml_type == "blank" or raw_lexical is None or str(raw_lexical).strip() == "":
        sev = "ERROR" if required_for_identity else "WARNING"
        issues.append(_make_issue(row, field, raw_lexical, "BLANK_PCT_CELL", sev, "BLOCK_FILE" if required_for_identity else "SET_NULL"))
        return None, None, None, "BLANK", "missing_blank", required_for_identity

    if ooxml_type == "e":
        sev = "ERROR" if required_for_identity else "WARNING"
        issues.append(_make_issue(row, field, cell.get("resolved_value"), "EXCEL_ERROR_PCT_CELL", sev, "BLOCK_FILE" if required_for_identity else "SET_NULL"))
        return None, None, None, f"EXCEL_ERROR:{cell.get('resolved_value')}", "missing_excel_error", required_for_identity

    text = str(raw_lexical).strip()
    if text in SENTINEL_HYPHENS:
        sev = "ERROR" if required_for_identity else "INFO"
        issues.append(_make_issue(row, field, text, "SENTINEL_HYPHEN", sev, "BLOCK_FILE" if required_for_identity else "SET_NULL"))
        return None, None, None, "SENTINEL_HYPHEN", "missing_hyphen", required_for_identity
    if text.lower() in MISSING_TOKENS:
        sev = "ERROR" if required_for_identity else "WARNING"
        issues.append(_make_issue(row, field, text, "MISSING_TOKEN", sev, "BLOCK_FILE" if required_for_identity else "SET_NULL"))
        return None, None, None, "MISSING_TOKEN", "missing_token", required_for_identity

    if declared_convention is None:
        sev = "ERROR" if not is_optional_col else "WARNING"
        issues.append(_make_issue(row, field, text, "UNDECLARED_PCT_CONVENTION", sev, "BLOCK_FILE" if not is_optional_col else "SET_NULL_PRESERVE_RAW"))
        return None, None, None, "UNDECLARED_CONVENTION", "unresolved_convention", (not is_optional_col)

    dec: Decimal | None = None
    parse_mode = ""

    if declared_convention == CONVENTION_TEXT_PCT:
        if ooxml_type in {"s", "inlineStr", "str"} and "%" in text:
            inner = text.replace("%", "").strip()
            try:
                dec = _parse_strict_decimal(inner, allow_scientific=False) / HUNDRED
                parse_mode = "text_pct_string"
            except InvalidOperation:
                issues.append(_make_issue(row, field, text, "MALFORMED_TEXT_PCT", "ERROR", "BLOCK_FILE"))
                return None, None, None, "INVALID_NUMERIC", "invalid", True
        elif ooxml_type == "n":
            # Scale-invariant literal zero explicitly allowed (e.g., 2026-11 UDIR Auto Update SR%)
            try:
                raw_dec = _parse_strict_decimal(text, allow_scientific=allow_scientific)
            except InvalidOperation:
                issues.append(_make_issue(row, field, text, "MALFORMED_NUMERIC_PCT", "ERROR", "BLOCK_FILE"))
                return None, None, None, "INVALID_NUMERIC", "invalid", True
            if raw_dec == ZERO:
                dec = ZERO
                parse_mode = "literal_zero_in_text_col"
                issues.append(_make_issue(row, field, text, "NUMERIC_LITERAL_ZERO_IN_TEXT_PCT_COL", "INFO", "ACCEPT_ZERO"))
            elif "%" in num_fmt:
                # Format contradicts declared TEXT_PCT convention! Fail closed.
                sev = "ERROR" if not is_optional_col else "WARNING"
                issues.append(_make_issue(row, field, text, "FORMAT_DRIFT_EXCEL_FLOAT_IN_TEXT_CONVENTION", sev, "BLOCK_FILE" if not is_optional_col else "SET_NULL_PRESERVE_RAW"))
                return None, None, None, "AMBIGUOUS_PCT_FORMAT", "ambiguous_blocked", (not is_optional_col)
            else:
                # Non-zero raw numeric cell with General/non-% format: AMBIGUOUS — NEVER guess scale!
                sev = "ERROR" if not is_optional_col else "WARNING"
                issues.append(_make_issue(row, field, text, "AMBIGUOUS_PCT_FORMAT", sev, "BLOCK_FILE" if not is_optional_col else "SET_NULL_PRESERVE_RAW"))
                return None, None, None, "AMBIGUOUS_PCT_FORMAT", "ambiguous_blocked", (not is_optional_col)
        elif ooxml_type in {"s", "inlineStr", "str"} and str(raw_lexical) == "0":
            # Task 012A Approved Decision 1: exact literal text "0" is scale-invariant.
            # Never extend to nonzero ambiguous strings such as "0.5", "1", or "50".
            dec = ZERO
            parse_mode = "literal_text_zero_in_text_col"
            iss = _make_issue(row, field, raw_lexical, "TEXT_LITERAL_ZERO_IN_TEXT_PCT_COL", "INFO", "ACCEPT_ZERO")
            iss["decision_ref"] = "DEC-034"
            issues.append(iss)
        else:
            # Plain string without '%' sign (other than exact literal "0") -> ambiguous!
            sev = "ERROR" if not is_optional_col else "WARNING"
            issues.append(_make_issue(row, field, text, "AMBIGUOUS_PCT_FORMAT", sev, "BLOCK_FILE" if not is_optional_col else "SET_NULL_PRESERVE_RAW"))
            return None, None, None, "AMBIGUOUS_PCT_FORMAT", "ambiguous_blocked", (not is_optional_col)

    elif declared_convention == CONVENTION_EXCEL_FLOAT:
        if ooxml_type == "n" and "%" in num_fmt:
            try:
                dec = _parse_strict_decimal(text, allow_scientific=allow_scientific)
                parse_mode = "excel_sci_notation_float" if ("e" in text.lower()) else "excel_decimal_float"
            except InvalidOperation:
                issues.append(_make_issue(row, field, text, "MALFORMED_EXCEL_FLOAT_PCT", "ERROR", "BLOCK_FILE"))
                return None, None, None, "INVALID_NUMERIC", "invalid", True
        elif ooxml_type == "n":
            try:
                raw_dec = _parse_strict_decimal(text, allow_scientific=allow_scientific)
            except InvalidOperation:
                issues.append(_make_issue(row, field, text, "MALFORMED_EXCEL_FLOAT_PCT", "ERROR", "BLOCK_FILE"))
                return None, None, None, "INVALID_NUMERIC", "invalid", True
            if raw_dec == ZERO:
                dec = ZERO
                parse_mode = "literal_zero_nonpct_fmt"
                issues.append(_make_issue(row, field, text, "NUMERIC_LITERAL_ZERO_NON_PCT_FMT", "INFO", "ACCEPT_ZERO"))
            else:
                sev = "ERROR" if not is_optional_col else "WARNING"
                issues.append(_make_issue(row, field, text, "AMBIGUOUS_PCT_FORMAT", sev, "BLOCK_FILE" if not is_optional_col else "SET_NULL_PRESERVE_RAW"))
                return None, None, None, "AMBIGUOUS_PCT_FORMAT", "ambiguous_blocked", (not is_optional_col)
        else:
            sev = "ERROR" if not is_optional_col else "WARNING"
            issues.append(_make_issue(row, field, text, "FORMAT_DRIFT_TEXT_IN_FLOAT_CONVENTION", sev, "BLOCK_FILE" if not is_optional_col else "SET_NULL_PRESERVE_RAW"))
            return None, None, None, "AMBIGUOUS_PCT_FORMAT", "ambiguous_blocked", (not is_optional_col)

    assert dec is not None
    if not dec.is_finite():
        issues.append(_make_issue(row, field, text, "PCT_OUT_OF_RANGE", "ERROR", "BLOCK_FILE"))
        return None, None, None, "OUT_OF_RANGE", "out_of_range", True
    if dec == ZERO and dec.is_signed():
        dec = ZERO
        issues.append(_make_issue(row, field, text, "NEGATIVE_ZERO_NORMALIZED", "INFO", "ACCEPT_ZERO"))
    if dec < ZERO or dec > ONE:
        issues.append(_make_issue(row, field, text, "PCT_OUT_OF_RANGE", "ERROR", "BLOCK_FILE"))
        return None, None, None, "OUT_OF_RANGE", "out_of_range", True

    unrounded_str = format(dec.normalize(), "f") if dec != ZERO else "0"
    quantized_str = format(dec.quantize(RATE_QUANT, rounding=ROUND_HALF_UP), "f")
    return quantized_str, unrounded_str, dec, None, parse_mode, False


def transform_rows(
    extracted_rows: list[dict[str, Any]],
    manifest_conventions: dict[str, ManifestConvention],
    *,
    cell_exceptions: dict[tuple[str, str, str, int, str, str, str], CellExceptionRule] | None = None,
    transform_policy: dict[str, PeriodTransformPolicy] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """Transform extracted rows per file with fail-closed file-level blocking."""
    rows_by_period: dict[str, list[dict[str, Any]]] = {}
    for row in extracted_rows:
        rows_by_period.setdefault(row["verified_period"], []).append(row)

    accepted_records: list[dict[str, Any]] = []
    all_issues: list[dict[str, Any]] = []
    file_statuses: list[dict[str, Any]] = []
    applied_exceptions: list[dict[str, Any]] = []

    pct_parse_mode_counts: Counter[str] = Counter()
    null_counts_by_field: Counter[str] = Counter()
    optional_absent_all_input_by_field: Counter[str] = Counter()
    optional_absent_accepted_by_field: Counter[str] = Counter()
    issue_counts_by_code: Counter[str] = Counter()
    disposition_counts: Counter[str] = Counter()
    rate_identity_max_dev = ZERO
    rate_identity_checked = 0
    rate_identity_failed = 0

    for period in sorted(rows_by_period):
        mc = manifest_conventions[period]
        ppol = transform_policy.get(period) if transform_policy else None
        period_rows = sorted(rows_by_period[period], key=lambda r: r["excel_row_num"])
        file_issues: list[dict[str, Any]] = []
        file_records: list[dict[str, Any]] = []
        file_blocked = False
        file_block_reasons: list[str] = []
        file_parse_modes: Counter[str] = Counter()
        file_max_dev = ZERO

        # Task 015B A2: enforce manifest-declared per-file row count
        if mc.expected_row_count is not None and len(period_rows) != mc.expected_row_count:
            file_blocked = True
            file_block_reasons.append(f"ROW_COUNT_MISMATCH:actual={len(period_rows)}_expected={mc.expected_row_count}")
            file_issues.append(
                {
                    "action": "BLOCK_FILE",
                    "canonical_field": "__file__",
                    "excel_row_num": 0,
                    "issue_code": "ROW_COUNT_MISMATCH_VS_MANIFEST",
                    "raw_value": f"actual={len(period_rows)},expected={mc.expected_row_count}",
                    "severity": "ERROR",
                    "source_filename": mc.filename,
                    "verified_period": period,
                    "worksheet_name": None,
                }
            )

        for row in period_rows:
            headers = row.get("original_headers", {})
            cells = row.get("cells", {})
            # Validate known headers & mandatory completeness
            header_keys = set(headers.keys())
            unknown_hdrs = header_keys - ALL_KNOWN_FIELDS
            if unknown_hdrs:
                file_issues.append(
                    _make_issue(row, "__headers__", sorted(unknown_hdrs), "UNKNOWN_CANONICAL_HEADER", "ERROR", "BLOCK_FILE")
                )
                file_blocked = True
                file_block_reasons.append(f"UNKNOWN_HEADER:{sorted(unknown_hdrs)}")
                continue
            missing_mandatory_hdrs = MANDATORY_CANONICAL_FIELDS - header_keys
            if missing_mandatory_hdrs:
                file_issues.append(
                    _make_issue(row, "__headers__", sorted(missing_mandatory_hdrs), "MISSING_MANDATORY_HEADER", "ERROR", "BLOCK_FILE")
                )
                file_blocked = True
                file_block_reasons.append(f"MISSING_MANDATORY_HEADER:{sorted(missing_mandatory_hdrs)}")
                continue

            row_issues: list[dict[str, Any]] = []
            row_missing_flags: dict[str, str] = {}
            row_blocking = False

            # Preserve stale-banner metadata warning as INFO/WARNING
            if row.get("banner_period") is not None and row.get("banner_period") != period:
                row_issues.append(
                    _make_issue(row, "__banner__", row.get("row1_banner_text"), "STALE_BANNER_VERIFIED_MANIFEST", "WARNING", "ACCEPT_USING_VERIFIED_PERIOD")
                )

            # Rank
            rank_val, rank_miss, rank_blk = parse_rank_cell(cells["sr_no"], row, row_issues)
            row_blocking = row_blocking or rank_blk
            if rank_miss:
                row_missing_flags["reported_rank"] = rank_miss

            # Institution name (conservative cleaning ONLY — no aliasing!)
            name_cell = cells["member_name"]
            raw_name = name_cell.get("resolved_value")
            if name_cell.get("ooxml_type") == "blank" or raw_name is None or str(raw_name).strip() == "":
                row_issues.append(_make_issue(row, "member_name", raw_name, "BLANK_MEMBER_NAME", "ERROR", "BLOCK_FILE"))
                norm_name = None
                raw_name_str = None
                row_blocking = True
            else:
                raw_name_str = str(raw_name)
                norm_name = normalize_member_name_conservative(raw_name_str)
                if raw_name_str != norm_name:
                    row_issues.append(
                        _make_issue(row, "member_name", raw_name_str, "NAME_WHITESPACE_OR_UNICODE_CLEANED", "INFO", "CLEAN_COPY_RAW_PRESERVED")
                    )

            # Volume (In Mn)
            vol_q, vol_u, vol_miss, vol_blk = parse_numeric_cell(
                cells["total_volume_mn"], "total_volume_mn", row, required=True, quant=VOL_QUANT, issues=row_issues
            )
            row_blocking = row_blocking or vol_blk
            if vol_miss:
                row_missing_flags["total_volume_mn"] = vol_miss

            # Required rate columns (Approved, BD, TD)
            rate_q: dict[str, str | None] = {}
            rate_u: dict[str, str | None] = {}
            rate_dec: dict[str, Decimal | None] = {}
            for rf in REQUIRED_RATE_FIELDS:
                conv, allow_sci = _resolve_column_pct_convention(mc, rf, ppol)
                q, u, d, miss, pmode, blk = parse_percentage_cell(
                    cells[rf], rf, conv, mc, row,
                    required_for_identity=True, is_optional_col=False, allow_scientific=allow_sci, issues=row_issues,
                )
                rate_q[rf], rate_u[rf], rate_dec[rf] = q, u, d
                file_parse_modes[pmode] += 1
                row_blocking = row_blocking or blk
                if miss:
                    row_missing_flags[OUT_FIELD_NAMES[rf]] = miss

            # Approved + BD + TD exact Decimal reconciliation check
            pct_sum_str: str | None = None
            pct_sum_dev_str: str | None = None
            if all(rate_dec[rf] is not None for rf in REQUIRED_RATE_FIELDS):
                pct_sum = rate_dec["approved_pct"] + rate_dec["bd_pct"] + rate_dec["td_pct"]  # type: ignore[operator]
                pct_dev = abs(pct_sum - ONE)
                pct_sum_str = format(pct_sum.quantize(RATE_QUANT, rounding=ROUND_HALF_UP), "f")
                pct_sum_dev_str = format(pct_dev.normalize(), "f") if pct_dev != ZERO else "0"
                rate_identity_checked += 1
                if pct_dev > file_max_dev:
                    file_max_dev = pct_dev
                if pct_dev > rate_identity_max_dev:
                    rate_identity_max_dev = pct_dev
                if pct_dev > PCT_SUM_TOLERANCE:
                    rate_identity_failed += 1
                    row_issues.append(
                        _make_issue(
                            row,
                            "approved_bd_td_sum",
                            pct_sum_str,
                            "RATE_IDENTITY_FAILED",
                            "ERROR",
                            "BLOCK_FILE",
                        )
                    )
                    row_blocking = True

            # Debit reversal fields (descriptive & provisional — nullable!)
            rev_cnt_q, rev_cnt_u, rev_cnt_miss, rev_cnt_blk = parse_numeric_cell(
                cells["debit_rev_count_mn"],
                "debit_rev_count_mn",
                row,
                required=False,
                quant=VOL_QUANT,
                issues=row_issues,
                cell_exceptions=cell_exceptions,
                applied_exceptions=applied_exceptions,
            )
            row_blocking = row_blocking or rev_cnt_blk
            if rev_cnt_miss:
                row_missing_flags["debit_rev_count_mn"] = rev_cnt_miss

            rev_sr_conv, rev_sr_sci = _resolve_column_pct_convention(mc, "debit_rev_success_pct", ppol)
            rev_sr_q, rev_sr_u, _, rev_sr_miss, rev_pmode, rev_sr_blk = parse_percentage_cell(
                cells["debit_rev_success_pct"], "debit_rev_success_pct", rev_sr_conv, mc, row,
                required_for_identity=False, is_optional_col=False, allow_scientific=rev_sr_sci, issues=row_issues,
            )
            file_parse_modes[rev_pmode] += 1
            row_blocking = row_blocking or rev_sr_blk
            if rev_sr_miss:
                row_missing_flags["debit_rev_success_rate"] = rev_sr_miss

            # Optional UDIR columns: distinguish absent-in-schema vs present-and-missing!
            udir_out: dict[str, dict[str, Any]] = {}
            for uf in OPTIONAL_CANONICAL_FIELDS:
                out_name = OUT_FIELD_NAMES[uf]
                if uf not in cells:
                    udir_out[out_name] = {
                        "present_in_schema": False,
                        "value": None,
                        "unrounded": None,
                        "raw": None,
                        "status": "SCHEMA_ABSENT",
                    }
                    optional_absent_all_input_by_field[out_name] += 1
                    continue

                uconv, usci = _resolve_column_pct_convention(mc, uf, ppol)
                uq, uu, _, umiss, upmode, ublk = parse_percentage_cell(
                    cells[uf], uf, uconv, mc, row,
                    required_for_identity=False, is_optional_col=True, allow_scientific=usci, issues=row_issues,
                )
                file_parse_modes[upmode] += 1
                row_blocking = row_blocking or ublk
                if umiss:
                    row_missing_flags[out_name] = umiss
                    u_status = "PRESENT_MISSING_OR_UNRESOLVED"
                else:
                    u_status = "PRESENT_VALID"
                udir_out[out_name] = {
                    "present_in_schema": True,
                    "value": uq,
                    "unrounded": uu,
                    "raw": cells[uf].get("raw_xml_value") if cells[uf].get("ooxml_type") == "n" else cells[uf].get("resolved_value"),
                    "status": u_status,
                }

            file_issues.extend(row_issues)
            if row_blocking:
                file_blocked = True
                for iss in row_issues:
                    if iss["severity"] == "ERROR":
                        file_block_reasons.append(f"R{row['excel_row_num']}:{iss['issue_code']}:{iss['canonical_field']}")
                continue

            has_warning = any(iss["severity"] in {"WARNING", "ERROR"} for iss in row_issues)
            raw_values_preserved = {
                k: {
                    "ooxml_type": cells[k].get("ooxml_type"),
                    "number_format": cells[k].get("number_format"),
                    "raw_xml_value": cells[k].get("raw_xml_value"),
                    "resolved_value": cells[k].get("resolved_value"),
                }
                for k in sorted(cells)
            }

            file_records.append(
                {
                    "approved_rate": rate_q["approved_pct"],
                    "approved_rate_unrounded": rate_u["approved_pct"],
                    "bd_rate": rate_q["bd_pct"],
                    "bd_rate_unrounded": rate_u["bd_pct"],
                    "debit_rev_count_mn": rev_cnt_q,
                    "debit_rev_count_mn_unrounded": rev_cnt_u,
                    "debit_rev_success_rate": rev_sr_q,
                    "debit_rev_success_rate_unrounded": rev_sr_u,
                    "excel_row_num": row["excel_row_num"],
                    "has_dq_warning": has_warning,
                    "missing_value_flags": row_missing_flags,
                    "normalized_name_candidate": norm_name,
                    "original_headers": headers,
                    "payment_role": "REMITTER",
                    "pct_format_convention": mc.pct_format_convention,
                    "pct_sum_check": pct_sum_str,
                    "pct_sum_abs_dev": pct_sum_dev_str,
                    "raw_member_name": raw_name_str,
                    "raw_values": raw_values_preserved,
                    "reported_rank": rank_val,
                    "schema_variant": row["schema_variant"],
                    "source_filename": row["source_filename"],
                    "source_relative_path": row["source_relative_path"],
                    "source_sha256": row["source_sha256"],
                    "td_rate": rate_q["td_pct"],
                    "td_rate_unrounded": rate_u["td_pct"],
                    "total_volume_mn": vol_q,
                    "total_volume_mn_unrounded": vol_u,
                    "udir_auto_update_sr": udir_out["udir_auto_update_sr"]["value"],
                    "udir_auto_update_sr_meta": {
                        k: v for k, v in udir_out["udir_auto_update_sr"].items() if k != "value"
                    },
                    "udir_refund_sr": udir_out["udir_refund_sr"]["value"],
                    "udir_refund_sr_meta": {
                        k: v for k, v in udir_out["udir_refund_sr"].items() if k != "value"
                    },
                    "verified_period": period,
                    "worksheet_name": row["worksheet_name"],
                }
            )

        # Accumulate stats
        all_issues.extend(file_issues)
        for iss in file_issues:
            issue_counts_by_code[iss["issue_code"]] += 1
        for k, v in file_parse_modes.items():
            pct_parse_mode_counts[k] += v

        if file_blocked:
            disposition_counts["file_blocked_row"] += len(period_rows)
            file_statuses.append(
                {
                    "verified_period": period,
                    "source_filename": mc.filename,
                    "status": "BLOCKED",
                    "input_rows": len(period_rows),
                    "accepted_rows": 0,
                    "blocked_rows": len(period_rows),
                    "max_pct_sum_abs_dev": format(file_max_dev.normalize(), "f") if file_max_dev != ZERO else "0",
                    "block_reasons": sorted(set(file_block_reasons)),
                }
            )
        else:
            accepted_records.extend(file_records)
            disposition_counts["transformed_accepted"] += len(file_records)
            for rec in file_records:
                for fn in (
                    "reported_rank",
                    "total_volume_mn",
                    "approved_rate",
                    "bd_rate",
                    "td_rate",
                    "debit_rev_count_mn",
                    "debit_rev_success_rate",
                    "udir_auto_update_sr",
                    "udir_refund_sr",
                ):
                    if rec[fn] is None:
                        null_counts_by_field[fn] += 1
                for uf_out in ("udir_auto_update_sr", "udir_refund_sr"):
                    if rec[f"{uf_out}_meta"]["status"] == "SCHEMA_ABSENT":
                        optional_absent_accepted_by_field[uf_out] += 1
            file_statuses.append(
                {
                    "verified_period": period,
                    "source_filename": mc.filename,
                    "status": "ACCEPTED",
                    "input_rows": len(period_rows),
                    "accepted_rows": len(file_records),
                    "blocked_rows": 0,
                    "max_pct_sum_abs_dev": format(file_max_dev.normalize(), "f") if file_max_dev != ZERO else "0",
                    "block_reasons": [],
                }
            )

    accepted_records.sort(key=lambda r: (r["verified_period"], r["excel_row_num"]))
    all_issues.sort(
        key=lambda i: (
            str(i["verified_period"] or ""),
            int(i["excel_row_num"] or 0),
            str(i["canonical_field"] or ""),
            str(i["issue_code"] or ""),
        )
    )

    files_accepted = sum(1 for fs in file_statuses if fs["status"] == "ACCEPTED")
    files_blocked = sum(1 for fs in file_statuses if fs["status"] == "BLOCKED")

    applied_exceptions.sort(
        key=lambda e: (
            str(e["verified_period"] or ""),
            int(e["excel_row_num"] or 0),
            str(e["canonical_field"] or ""),
            str(e["issue_code"] or ""),
        )
    )

    summary: dict[str, Any] = {
        "stage": "phase_3b_transformation",
        "decimal_rate_precision": "DECIMAL(14,12)",
        "decimal_volume_precision": "DECIMAL(14,6)",
        "rate_identity_tolerance_fraction": str(PCT_SUM_TOLERANCE),
        "input_rows": len(extracted_rows),
        "accepted_rows": len(accepted_records),
        "files_total": len(file_statuses),
        "files_accepted": files_accepted,
        "files_blocked": files_blocked,
        "reconciled_row_sum": sum(disposition_counts.values()),
        "reconciliation_exact_match": (sum(disposition_counts.values()) == len(extracted_rows)),
        "counts_by_disposition": dict(sorted(disposition_counts.items())),
        "pct_parse_mode_counts_all_input_rows": dict(sorted(pct_parse_mode_counts.items())),
        "null_counts_accepted_rows_by_field": dict(sorted(null_counts_by_field.items())),
        "optional_schema_absent_counts_all_input_rows_by_field": dict(sorted(optional_absent_all_input_by_field.items())),
        "optional_schema_absent_counts_accepted_rows_by_field": dict(sorted(optional_absent_accepted_by_field.items())),
        "diagnostic_denominators": {
            "pct_parse_mode_counts_all_input_rows": "all evaluated percentage cells across all input rows (incl. blocked files)",
            "null_counts_accepted_rows_by_field": "accepted_rows only (includes both SCHEMA_ABSENT and PRESENT_MISSING_OR_UNRESOLVED for optional UDIR fields)",
            "optional_schema_absent_counts_all_input_rows_by_field": "all input_rows (incl. blocked files)",
            "optional_schema_absent_counts_accepted_rows_by_field": "accepted_rows only",
            "issue_counts_by_code": "all DQ issues emitted across all input_rows (incl. blocked files)",
        },
        "authorized_cell_exceptions_loaded": len(cell_exceptions) if cell_exceptions else 0,
        "authorized_cell_exceptions_applied_count": len(applied_exceptions),
        "authorized_cell_exceptions_applied": applied_exceptions,
        "issue_counts_by_code": dict(sorted(issue_counts_by_code.items())),
        "rate_identity_check": {
            "rows_checked": rate_identity_checked,
            "rows_failed": rate_identity_failed,
            "max_abs_dev_fraction": format(rate_identity_max_dev.normalize(), "f") if rate_identity_max_dev != ZERO else "0",
        },
        "file_statuses": file_statuses,
    }
    return accepted_records, all_issues, summary
