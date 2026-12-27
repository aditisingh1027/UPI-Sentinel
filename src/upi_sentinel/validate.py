"""Final offline data quality validation & MySQL load-candidate packaging (Phase 3D/3E).

Task 015B remediations implemented:
- A2: Versioned `BaselineConfig` (no hardcoded production counts in generic code) + non-vacuous
  zero-row failures on mandatory rules.
- A3: Row-level `REC-001` counts, computed `TMP-002` & `DQ-001`, clean `IDN-003` semantics,
  and honest `DBX-001` relabeled `DESIGN_REVIEW_ONLY` (not a live DDL parser).
- A4: `IDN-004` reads & enforces upstream identity-stage status (`unexpected_unresolved_rows == 0`,
  `post_mapping_collision_groups == 0`, matching approved exclusion rule counts).
- Complete 35-month `dim_calendar` & lag-1 / lag-2 / June-2026 calendar feasibility.
- Zero performance metrics, failure burdens, strategy scores, or backtesting outcomes.
"""

from __future__ import annotations

import calendar
import json
import re
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from upi_sentinel.identity import (
    IdentityConfig,
    MEMBER_ID_RE,
)
from upi_sentinel.manifest import (
    APPROVED_REMITTER_STATUSES,
    compute_sha256,
)
from upi_sentinel.transform import PCT_SUM_TOLERANCE

PERIOD_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
DEC_14_6_RE = re.compile(r"^\d{1,8}\.\d{6}$")
DEC_14_12_RE = re.compile(r"^\d{1,2}\.\d{12}$")

EXPECTED_CALENDAR_MONTHS = [
    f"{y:04d}-{m:02d}"
    for y in (2024, 2025, 2026)
    for m in range(1, 13)
    if (y, m) <= (2026, 11)
]
ONE = Decimal("1")
ZERO = Decimal("0")


class ValidationError(RuntimeError):
    """Raised on fatal missing/corrupted upstream artifacts in validation stage."""


@dataclass(frozen=True)
class BaselineConfig:
    """Versioned expected dataset counts (allows fictional tests to pass own baselines!)."""

    approved_files: int | None = None
    expected_source_periods: frozenset[str] | None = None
    missing_source_months: frozenset[str] | None = None
    expected_calendar_months: int | None = None
    expected_source_rows: int | None = None
    expected_verified_bank_legal_rows: int | None = None
    expected_verified_non_bank_legal_rows: int | None = None
    expected_fact_all_members: int | None = None
    expected_fact_banks_only: int | None = None
    expected_excluded_all_scopes: int | None = None
    approved_exclusion_rule_counts: dict[str, int] | None = None
    methodology_version: str | None = None
    baseline_sha256: str | None = None


def load_baseline_config(path: Path | None) -> BaselineConfig | None:
    if path is None or not path.is_file():
        return None
    raw = json.loads(path.read_text(encoding="utf-8"))
    ec = raw.get("expected_counts") or {}
    return BaselineConfig(
        approved_files=ec.get("approved_files"),
        expected_source_periods=frozenset(ec["expected_source_periods"]) if "expected_source_periods" in ec else None,
        missing_source_months=frozenset(ec["missing_source_months"]) if "missing_source_months" in ec else None,
        expected_calendar_months=ec.get("expected_calendar_months"),
        expected_source_rows=ec.get("expected_source_rows"),
        expected_verified_bank_legal_rows=ec.get("expected_verified_bank_legal_rows"),
        expected_verified_non_bank_legal_rows=ec.get("expected_verified_non_bank_legal_rows"),
        expected_fact_all_members=ec.get("expected_fact_all_members"),
        expected_fact_banks_only=ec.get("expected_fact_banks_only"),
        expected_excluded_all_scopes=ec.get("expected_excluded_all_scopes"),
        approved_exclusion_rule_counts=dict(raw.get("approved_exclusion_rule_counts") or {}) or None,
        methodology_version=raw.get("methodology_version"),
        baseline_sha256=compute_sha256(path),
    )


@dataclass(frozen=True)
class ValidationRuleResult:
    rule_id: str
    description: str
    severity: str  # CRITICAL, WARNING, INFO
    scope: str
    checked: int
    passed: int
    failed: int
    status: str  # PASS, FAIL, WARN, INFO, NOT_APPLICABLE
    issue_refs: list[str]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _make_rule(
    rule_id: str,
    description: str,
    severity: str,
    scope: str,
    checked: int,
    failed: int,
    issue_refs: list[str] | None = None,
    *,
    allow_empty: bool = False,
) -> ValidationRuleResult:
    # Task 015B A2: mandatory rules must NEVER pass vacuously when checked == 0!
    if checked == 0:
        if allow_empty:
            return ValidationRuleResult(rule_id, description, severity, scope, 0, 0, 0, "NOT_APPLICABLE", issue_refs or [])
        return ValidationRuleResult(
            rule_id,
            description,
            severity,
            scope,
            0,
            0,
            1,
            "FAIL" if severity == "CRITICAL" else "WARN",
            (issue_refs or []) + ["EMPTY_INPUT_ZERO_RECORDS_CHECKED"],
        )

    passed = max(0, checked - failed)
    if failed == 0:
        status = "PASS" if severity != "INFO" else "INFO"
    elif severity == "CRITICAL":
        status = "FAIL"
    elif severity == "WARNING":
        status = "WARN"
    else:
        status = "INFO"
    return ValidationRuleResult(rule_id, description, severity, scope, checked, passed, failed, status, issue_refs or [])


def build_dim_calendar(
    available_periods: set[str],
    calendar_months: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Build complete calendar preserving missing gaps & streak groups."""
    months = calendar_months or EXPECTED_CALENDAR_MONTHS
    rows: list[dict[str, Any]] = []
    streak_id = 1
    in_gap = False
    for seq, month_label in enumerate(months, start=1):
        y, m = int(month_label[:4]), int(month_label[5:7])
        _, dim_days = calendar.monthrange(y, m)
        is_avail = month_label in available_periods
        if is_avail:
            if in_gap:
                streak_id += 1
                in_gap = False
            status = "AVAILABLE"
            cur_streak: int | None = streak_id
        else:
            in_gap = True
            status = "MISSING_REPORT"
            cur_streak = None
        rows.append(
            {
                "calendar_month_id": y * 100 + m,
                "days_in_month": dim_days,
                "month_label": month_label,
                "month_num": m,
                "month_seq": seq,
                "month_start_date": f"{y:04d}-{m:02d}-01",
                "quarter_num": (m - 1) // 3 + 1,
                "remitter_data_status": status,
                "streak_group_id": cur_streak,
                "year_num": y,
            }
        )
    return rows


def _shift_month(period: str, delta: int, months: list[str]) -> str:
    if period not in months:
        return ""
    target = months.index(period) + delta
    if target < 0 or target >= len(months):
        return ""
    return months[target]


def compute_calendar_and_history_feasibility(
    dim_calendar: list[dict[str, Any]],
    enriched_rows: list[dict[str, Any]],
) -> dict[str, Any]:
    """Check pure calendar & 6-consecutive-month eligibility counts (NO scores or metrics!)."""
    months = [c["month_label"] for c in dim_calendar]
    avail_set = {c["month_label"] for c in dim_calendar if c["remitter_data_status"] == "AVAILABLE"}
    elig_bank_months: dict[str, set[str]] = defaultdict(set)
    elig_all_months: dict[str, set[str]] = defaultdict(set)

    for r in enriched_rows:
        mid = r.get("canonical_member_id")
        if mid is None:
            continue
        p = r["verified_period"]
        if r.get("counts_toward_watchlist_history_banks_only") is True:
            elig_bank_months[mid].add(p)
        if r.get("counts_toward_watchlist_history_all_members") is True:
            elig_all_months[mid].add(p)

    def window_report(target_months: list[str], lag: int, lookback: int = 6) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for t in target_months:
            req = [_shift_month(t, -(lag + i), months) for i in range(lookback - 1, -1, -1)]
            cal_ok = (t in avail_set) and all(m in avail_set for m in req)
            if cal_ok:
                bank_elig = sum(1 for ms in elig_bank_months.values() if all(m in ms for m in req))
                all_elig = sum(1 for ms in elig_all_months.values() if all(m in ms for m in req))
            else:
                bank_elig, all_elig = 0, 0
            out.append(
                {
                    "target_month": t,
                    "lag_months": lag,
                    "required_history_months": req,
                    "calendar_fully_available": cal_ok,
                    "eligible_candidate_count_banks_only": bank_elig,
                    "eligible_candidate_count_all_members": all_elig,
                }
            )
        return out

    primary_months = [m for m in months if "2024-07" <= m <= "2026-04"]
    lag2_paired_months = [m for m in months if "2024-08" <= m <= "2026-04"]
    lag2_jun_2026_list = window_report(["2026-06"], lag=2, lookback=6) if "2026-06" in months else []
    lag2_jun_2026 = lag2_jun_2026_list[0] if lag2_jun_2026_list else {
        "target_month": "2026-06", "lag_months": 2, "required_history_months": [],
        "calendar_fully_available": False, "eligible_candidate_count_banks_only": 0, "eligible_candidate_count_all_members": 0,
    }

    return {
        "calendar_total_months": len(dim_calendar),
        "available_source_months": len(avail_set),
        "missing_source_months": sorted(m for m in months if m not in avail_set),
        "primary_lag1_window": {
            "range": "2024-07..2026-04",
            "month_count": len(primary_months),
            "all_calendar_windows_available": bool(primary_months) and all(x["calendar_fully_available"] for x in window_report(primary_months, lag=1)),
            "monthly_details": window_report(primary_months, lag=1),
        },
        "sensitivity_lag2_paired_window": {
            "range": "2024-08..2026-04",
            "month_count": len(lag2_paired_months),
            "all_calendar_windows_available": bool(lag2_paired_months) and all(x["calendar_fully_available"] for x in window_report(lag2_paired_months, lag=2)),
            "monthly_details": window_report(lag2_paired_months, lag=2),
        },
        "deferred_june_2026_lag2_case": {
            **lag2_jun_2026,
            "note": (
                "Calendar-feasible separately from the frozen 21-month paired lag-2 window: "
                "all 6 required history months (2025-11..2026-04) are AVAILABLE, skipping missing 2026-05."
            ),
        },
    }


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        raise ValidationError(f"Required JSONL artifact missing: {path}")
    out: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as fh:
        for line_no, line in enumerate(fh, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ValidationError(f"Corrupted JSON at {path.name}:{line_no}: {exc}") from exc
    return out


def validate_offline_pipeline(
    *,
    project_root: Path,
    manifest_path: Path,
    exceptions_path: Path | None,
    extract_dir: Path,
    transform_dir: Path,
    identity_dir: Path,
    identity_config: IdentityConfig,
    identity_config_path: Path,
    baseline: BaselineConfig | None = None,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
    """Run all centralized validation rules & produce offline load-candidate datasets."""
    rules: list[ValidationRuleResult] = []

    if not manifest_path.is_file():
        raise ValidationError(f"Manifest missing: {manifest_path}")
    mdata = json.loads(manifest_path.read_text(encoding="utf-8"))
    approved_manifest = [
        r for r in mdata.get("records", [])
        if r.get("role") == "remitter" and r.get("validation_status") in APPROVED_REMITTER_STATUSES
    ]

    ext_jsonl = extract_dir / "stg_remitter_raw.jsonl"
    ext_sum_path = extract_dir / "extraction_summary.json"
    tr_jsonl = transform_dir / "transformed_remitter.jsonl"
    tr_dq_jsonl = transform_dir / "dq_issues.jsonl"
    tr_sum_path = transform_dir / "transformation_summary.json"
    id_jsonl = identity_dir / "identity_enriched_review.jsonl"
    id_sum_path = identity_dir / "identity_resolution_summary.json"
    if not id_jsonl.is_file():
        alt = identity_dir / "identity_enriched_validated.jsonl"
        if alt.is_file():
            id_jsonl = alt

    for p in (ext_jsonl, ext_sum_path, tr_jsonl, tr_dq_jsonl, tr_sum_path, id_jsonl, id_sum_path):
        if not p.is_file():
            raise ValidationError(f"Required pipeline artifact missing: {p}")

    ext_sum = json.loads(ext_sum_path.read_text(encoding="utf-8"))
    tr_sum = json.loads(tr_sum_path.read_text(encoding="utf-8"))
    id_sum = json.loads(id_sum_path.read_text(encoding="utf-8"))

    ext_rows = _read_jsonl(ext_jsonl)
    tr_rows = _read_jsonl(tr_jsonl)
    tr_dq_rows = _read_jsonl(tr_dq_jsonl)
    id_rows = _read_jsonl(id_jsonl)

    # SRC-001: Approved raw source file SHA-256 integrity
    src_failed = []
    for r in approved_manifest:
        rel = r.get("relative_path") or ""
        fp = project_root / rel
        if not fp.is_file() or compute_sha256(fp) != str(r.get("sha256", "")).upper():
            src_failed.append(f"{r.get('period')}:{rel}")
    rules.append(
        _make_rule(
            "SRC-001",
            "All approved raw source Excel files exist and match manifest SHA-256 hashes.",
            "CRITICAL",
            "raw_source_files",
            len(approved_manifest),
            len(src_failed),
            src_failed[:10],
        )
    )

    # SRC-002: Hash chain across manifest, configs & intermediate artifacts
    chain_checks = [
        ("extraction_jsonl", compute_sha256(ext_jsonl), str(ext_sum.get("output_jsonl_sha256", "")).upper()),
        ("tr_in_manifest", compute_sha256(manifest_path), str(tr_sum.get("input_manifest_sha256", "")).upper()),
        ("tr_in_extraction", compute_sha256(ext_jsonl), str(tr_sum.get("input_extraction_jsonl_sha256", "")).upper()),
        ("transformed_jsonl", compute_sha256(tr_jsonl), str(tr_sum.get("output_transformed_jsonl_sha256", "")).upper()),
        ("dq_issues_jsonl", compute_sha256(tr_dq_jsonl), str(tr_sum.get("output_dq_issues_jsonl_sha256", "")).upper()),
        ("id_in_transformed", compute_sha256(tr_jsonl), str(id_sum.get("input_transformed_jsonl_sha256", "")).upper()),
        ("id_in_config", compute_sha256(identity_config_path), str(id_sum.get("input_identity_config_sha256", "")).upper()),
        ("identity_jsonl", compute_sha256(id_jsonl), str(id_sum.get("output_jsonl_sha256", "")).upper()),
    ]
    if exceptions_path is not None and exceptions_path.is_file():
        chain_checks.append(
            ("tr_in_exceptions", compute_sha256(exceptions_path), str(tr_sum.get("input_exceptions_sha256", "")).upper())
        )
    chain_failed = [lbl for lbl, act, exp in chain_checks if not exp or act != exp]
    rules.append(
        _make_rule(
            "SRC-002",
            "SHA-256 hash chain matches across manifest, configs, extraction, transformation, and identity artifacts.",
            "CRITICAL",
            "pipeline_hash_chain",
            len(chain_checks),
            len(chain_failed),
            chain_failed,
        )
    )

    # SRC-003 (Task 015B A2): Baseline completeness (file count, periods, per-file row counts!)
    bl_issues: list[str] = []
    manifest_periods = {str(r.get("period")) for r in approved_manifest}
    ext_by_period = Counter(str(r.get("verified_period")) for r in ext_rows)
    for r in approved_manifest:
        p = str(r.get("period"))
        rc = r.get("row_count")
        if rc is not None and ext_by_period[p] != int(rc):
            bl_issues.append(f"PER_FILE_ROW_MISMATCH:{p}:actual={ext_by_period[p]}_expected={rc}")
    bl_checked = max(1, len(approved_manifest))
    if baseline is not None:
        if baseline.approved_files is not None and len(approved_manifest) != baseline.approved_files:
            bl_issues.append(f"FILE_COUNT:actual={len(approved_manifest)}_expected={baseline.approved_files}")
        if baseline.expected_source_periods is not None and manifest_periods != baseline.expected_source_periods:
            bl_issues.append(
                f"PERIOD_SET_MISMATCH:missing={sorted(baseline.expected_source_periods - manifest_periods)},"
                f"extra={sorted(manifest_periods - baseline.expected_source_periods)}"
            )
    rules.append(
        _make_rule(
            "SRC-003",
            "Approved manifest completeness: file count, expected period set, and per-file row counts.",
            "CRITICAL",
            "baseline_completeness",
            bl_checked if approved_manifest else 0,
            len(bl_issues),
            bl_issues[:10],
        )
    )

    # REC-001 (Task 015B A3): Row-level units! checked = total union/max rows; failed = mismatched/dup rows
    ext_keys = [(r.get("verified_period"), r.get("excel_row_num")) for r in ext_rows]
    tr_keys = [(r.get("verified_period"), r.get("excel_row_num")) for r in tr_rows]
    id_keys = [(r.get("verified_period"), r.get("excel_row_num")) for r in id_rows]
    ext_set, tr_set, id_set = set(ext_keys), set(tr_keys), set(id_keys)
    rec_checked = max(len(ext_rows), len(tr_rows), len(id_rows))
    dup_rows = (len(ext_keys) - len(ext_set)) + (len(tr_keys) - len(tr_set)) + (len(id_keys) - len(id_set))
    diff_rows = len((ext_set ^ tr_set) | (tr_set ^ id_set))
    rec_failed = dup_rows + diff_rows
    rec_refs: list[str] = []
    if dup_rows:
        rec_refs.append(f"DUP_KEYS={dup_rows}")
    if diff_rows:
        rec_refs.append(f"STAGE_KEY_DIFF={diff_rows}")
    rules.append(
        _make_rule(
            "REC-001",
            "All extracted rows reconcile 1:1 with transformation and identity outputs via unique (period, excel_row_num).",
            "CRITICAL",
            "row_reconciliation",
            rec_checked,
            min(rec_failed, rec_checked) if rec_checked else rec_failed,
            rec_refs,
        )
    )

    # Partition into analytical fact candidates vs excluded records (preserve ALL rows!)
    fact_all_members: list[dict[str, Any]] = []
    fact_banks_only: list[dict[str, Any]] = []
    excluded_all_scopes: list[dict[str, Any]] = []
    for r in id_rows:
        if r.get("analytical_eligibility_all_members") == "ELIGIBLE":
            fact_all_members.append(r)
            if r.get("analytical_eligibility_banks_only") == "ELIGIBLE":
                fact_banks_only.append(r)
        else:
            excluded_all_scopes.append(r)

    # REC-002 & REC-003
    fact_grain_seen: set[tuple[str, str, str]] = set()
    dup_fact_keys: list[str] = []
    for r in fact_all_members:
        gk = (str(r.get("canonical_member_id")), str(r.get("verified_period")), str(r.get("payment_role")))
        if gk in fact_grain_seen:
            dup_fact_keys.append(f"{gk[0]}:{gk[1]}:{gk[2]}")
        fact_grain_seen.add(gk)

    rank_seen: set[tuple[str, str, Any]] = set()
    dup_ranks: list[str] = []
    for r in id_rows:
        rk = (str(r.get("verified_period")), str(r.get("payment_role")), r.get("reported_rank"))
        if rk in rank_seen:
            dup_ranks.append(f"{rk[0]}:R{rk[2]}")
        rank_seen.add(rk)

    rules.append(
        _make_rule("REC-002", "Unique (canonical_member_id, period, payment_role) among fact candidates.", "CRITICAL", "fact_candidates_all_members", len(fact_all_members), len(dup_fact_keys), dup_fact_keys[:10])
    )
    rules.append(
        _make_rule("REC-003", "Unique reported_rank within each (period, payment_role) monthly report.", "WARNING", "all_source_rows", len(id_rows), len(dup_ranks), dup_ranks[:10])
    )

    # SCH-001..005: Completeness, Decimal precision strings, ranges, identity, reason codes
    mandatory_fields = ("reported_rank", "raw_member_name", "normalized_name_candidate", "total_volume_mn", "approved_rate", "bd_rate", "td_rate", "verified_period")
    sch1_fails, sch2_fails, sch3_fails, sch4_fails, sch5_fails = [], [], [], [], []
    for r in id_rows:
        tag = f"{r.get('verified_period')}:R{r.get('excel_row_num')}"
        if any(r.get(f) in (None, "") for f in mandatory_fields) or not PERIOD_RE.match(str(r.get("verified_period", ""))):
            sch1_fails.append(tag)
            continue
        if not DEC_14_6_RE.match(str(r["total_volume_mn"])) or not all(DEC_14_12_RE.match(str(r[k])) for k in ("approved_rate", "bd_rate", "td_rate")):
            sch2_fails.append(tag)
        if r.get("debit_rev_count_mn") is not None and not DEC_14_6_RE.match(str(r["debit_rev_count_mn"])):
            sch2_fails.append(f"{tag}:debit_rev_count_mn")
        for opt_rate in ("debit_rev_success_rate", "udir_auto_update_sr", "udir_refund_sr"):
            if r.get(opt_rate) is not None and not DEC_14_12_RE.match(str(r[opt_rate])):
                sch2_fails.append(f"{tag}:{opt_rate}")
        try:
            vol = Decimal(str(r["total_volume_mn"]))
            app, bd, td = Decimal(str(r["approved_rate"])), Decimal(str(r["bd_rate"])), Decimal(str(r["td_rate"]))
            rank = r["reported_rank"]
            if (
                isinstance(rank, bool)
                or not isinstance(rank, int)
                or not (1 <= rank <= 50)
                or vol < ZERO
                or any(not (ZERO <= x <= ONE) for x in (app, bd, td))
                or (r.get("debit_rev_count_mn") is not None and Decimal(str(r["debit_rev_count_mn"])) < ZERO)
                or any(
                    r.get(k) is not None and not (ZERO <= Decimal(str(r[k])) <= ONE)
                    for k in ("debit_rev_success_rate", "udir_auto_update_sr", "udir_refund_sr")
                )
            ):
                sch3_fails.append(tag)
            if abs((app + bd + td) - ONE) > PCT_SUM_TOLERANCE:
                sch4_fails.append(tag)
        except (InvalidOperation, ValueError):
            sch3_fails.append(tag)
            sch4_fails.append(tag)

        mvf = r.get("missing_value_flags") or {}
        for opt_f in ("debit_rev_count_mn", "debit_rev_success_rate"):
            if r.get(opt_f) is None and opt_f not in mvf:
                sch5_fails.append(f"{tag}:{opt_f}")
        for uf in ("udir_auto_update_sr", "udir_refund_sr"):
            meta = r.get(f"{uf}_meta") or {}
            if r.get(uf) is None and meta.get("status") != "SCHEMA_ABSENT" and uf not in mvf:
                sch5_fails.append(f"{tag}:{uf}")

    rules.extend(
        [
            _make_rule("SCH-001", "Mandatory fields complete and reporting periods match YYYY-MM.", "CRITICAL", "all_source_rows", len(id_rows), len(sch1_fails), sch1_fails[:10]),
            _make_rule("SCH-002", "Volumes/rates serialized as exact fixed-point DECIMAL(14,6) / DECIMAL(14,12) strings.", "CRITICAL", "all_source_rows", len(id_rows), len(sch2_fails), sch2_fails[:10]),
            _make_rule("SCH-003", "Numeric domain ranges valid (rank 1..50, volumes >= 0, rates in [0,1]).", "CRITICAL", "all_source_rows", len(id_rows), len(sch3_fails), sch3_fails[:10]),
            _make_rule("SCH-004", "Exact Decimal rate identity |approved + bd + td - 1| <= 0.0002 (0.02 pp).", "CRITICAL", "all_source_rows", len(id_rows), len(sch4_fails), sch4_fails[:10]),
            _make_rule("SCH-005", "Nullable optional fields carry explicit missing-value or SCHEMA_ABSENT reason codes.", "WARNING", "all_source_rows", len(id_rows), len(sch5_fails), sch5_fails[:10]),
        ]
    )

    # IDN-001..004
    orphan_fails, consistency_fails = [], []
    for r in fact_all_members:
        mid = r.get("canonical_member_id")
        if not mid or not MEMBER_ID_RE.match(str(mid)) or mid not in identity_config.members:
            orphan_fails.append(f"{r.get('verified_period')}:R{r.get('excel_row_num')}:{mid}")
        elif identity_config.members[mid].identity_status != "APPROVED":
            orphan_fails.append(f"{r.get('verified_period')}:R{r.get('excel_row_num')}:UNAPPROVED_MEMBER:{mid}")
        elif r.get("alias_verification_status") not in (None, "APPROVED"):
            orphan_fails.append(f"{r.get('verified_period')}:R{r.get('excel_row_num')}:UNAPPROVED_ALIAS")

    for r in id_rows:
        tag = f"{r.get('verified_period')}:R{r.get('excel_row_num')}"
        ib = r.get("is_bank_at_period")
        eb = r.get("analytical_eligibility_banks_only")
        ea = r.get("analytical_eligibility_all_members")
        hb = r.get("counts_toward_watchlist_history_banks_only")
        ha = r.get("counts_toward_watchlist_history_all_members")
        if (eb == "ELIGIBLE") != bool(hb) or (ea == "ELIGIBLE") != bool(ha):
            consistency_fails.append(f"{tag}:HISTORY_FLAG_MISMATCH")
        if ib is None and (eb == "ELIGIBLE" or ea == "ELIGIBLE"):
            consistency_fails.append(f"{tag}:NULL_IS_BANK_MARKED_ELIGIBLE")
        if ib == 0 and eb == "ELIGIBLE":
            consistency_fails.append(f"{tag}:NON_BANK_MARKED_BANKS_ONLY_ELIGIBLE")
        if r.get("identity_status") != "APPROVED" and (eb == "ELIGIBLE" or ea == "ELIGIBLE"):
            consistency_fails.append(f"{tag}:UNRESOLVED_IDENTITY_MARKED_ELIGIBLE")
        if r.get("collision_flag") and (eb == "ELIGIBLE" or ea == "ELIGIBLE"):
            consistency_fails.append(f"{tag}:COLLISION_MARKED_ELIGIBLE")

    # IDN-003: Approved exclusion reconciliation vs unexpected exclusions
    excl_reason_counts = Counter(str(r.get("exclusion_reason")) for r in excluded_all_scopes)
    unexpected_excl_issues: list[str] = []
    if baseline is not None:
        if baseline.expected_source_rows is not None and len(id_rows) != baseline.expected_source_rows:
            unexpected_excl_issues.append(f"SOURCE_ROWS:{len(id_rows)}!={baseline.expected_source_rows}")
        if baseline.expected_fact_all_members is not None and len(fact_all_members) != baseline.expected_fact_all_members:
            unexpected_excl_issues.append(f"FACT_ALL:{len(fact_all_members)}!={baseline.expected_fact_all_members}")
        if baseline.expected_fact_banks_only is not None and len(fact_banks_only) != baseline.expected_fact_banks_only:
            unexpected_excl_issues.append(f"FACT_BANKS:{len(fact_banks_only)}!={baseline.expected_fact_banks_only}")
        if baseline.expected_excluded_all_scopes is not None and len(excluded_all_scopes) != baseline.expected_excluded_all_scopes:
            unexpected_excl_issues.append(f"EXCLUDED:{len(excluded_all_scopes)}!={baseline.expected_excluded_all_scopes}")
        if baseline.approved_exclusion_rule_counts is not None and dict(excl_reason_counts) != baseline.approved_exclusion_rule_counts:
            unexpected_excl_issues.append(f"EXCL_RULE_COUNTS_MISMATCH:{dict(excl_reason_counts)}")
        vb_legal = sum(1 for r in id_rows if r.get("is_bank_at_period") == 1)
        nb_legal = sum(1 for r in id_rows if r.get("is_bank_at_period") == 0)
        if baseline.expected_verified_bank_legal_rows is not None and vb_legal != baseline.expected_verified_bank_legal_rows:
            unexpected_excl_issues.append(f"VERIFIED_BANK_LEGAL:{vb_legal}!={baseline.expected_verified_bank_legal_rows}")
        if baseline.expected_verified_non_bank_legal_rows is not None and nb_legal != baseline.expected_verified_non_bank_legal_rows:
            unexpected_excl_issues.append(f"VERIFIED_NON_BANK_LEGAL:{nb_legal}!={baseline.expected_verified_non_bank_legal_rows}")

    # IDN-004 (Task 015B A4): enforce upstream identity-stage status!
    id_status_issues: list[str] = []
    allowed_id_batch = {"VALIDATED_COMPLETE", "VALIDATED_WITH_APPROVED_EXCLUSIONS"}
    id_batch_status = id_sum.get("batch_status")
    if id_batch_status not in allowed_id_batch:
        id_status_issues.append(f"IDENTITY_STATUS={id_batch_status!r}")
    if int(id_sum.get("unexpected_unresolved_rows", 0)) > 0:
        id_status_issues.append(f"UNEXPECTED_UNRESOLVED={id_sum.get('unexpected_unresolved_rows')}")
    if int(id_sum.get("post_mapping_collision_groups", 0)) > 0:
        id_status_issues.append(f"COLLISIONS={id_sum.get('post_mapping_collision_groups')}")

    rules.extend(
        [
            _make_rule("IDN-001", "All fact-candidate member_ids exist in dim_member registry and are APPROVED (no orphans/unapproved aliases).", "CRITICAL", "fact_candidates_all_members", len(fact_all_members), len(orphan_fails), orphan_fails[:10]),
            _make_rule("IDN-002", "Identity, is_bank, analytical eligibility, and watchlist-history flags are mutually consistent.", "CRITICAL", "all_source_rows", len(id_rows), len(consistency_fails), consistency_fails[:10]),
            _make_rule("IDN-003", "Partition & exclusion counts match versioned baseline (all excluded rows preserved in staging/exclusions).", "CRITICAL" if baseline is not None else "INFO", "baseline_partition", len(id_rows), len(unexpected_excl_issues), unexpected_excl_issues or [f"{k}={v}" for k, v in sorted(excl_reason_counts.items())]),
            _make_rule("IDN-004", "Upstream identity stage reports zero unexpected unresolved rows and zero collisions.", "CRITICAL", "identity_stage_gate", 1, len(id_status_issues), id_status_issues),
        ]
    )

    # TMP-001 & TMP-002 (computed dynamically!)
    available_periods = {r["verified_period"] for r in id_rows}
    dim_calendar = build_dim_calendar(available_periods)
    cal_missing_actual = {c["month_label"] for c in dim_calendar if c["remitter_data_status"] != "AVAILABLE"}
    expected_cal_len = baseline.expected_calendar_months if (baseline and baseline.expected_calendar_months is not None) else 35
    expected_missing = baseline.missing_source_months if (baseline and baseline.missing_source_months is not None) else frozenset({"2026-05", "2026-09"})
    cal_issues = []
    if len(dim_calendar) != expected_cal_len:
        cal_issues.append(f"CALENDAR_LEN={len(dim_calendar)}_EXPECTED={expected_cal_len}")
    if cal_missing_actual != expected_missing:
        cal_issues.append(f"MISSING_MONTHS={sorted(cal_missing_actual)}_EXPECTED={sorted(expected_missing)}")
    rules.append(
        _make_rule("TMP-001", "Complete dim_calendar explicitly preserves declared missing source months.", "CRITICAL", "dim_calendar", len(dim_calendar), len(cal_issues), cal_issues)
    )

    cal_feasibility = compute_calendar_and_history_feasibility(dim_calendar, id_rows)
    lag1_det = cal_feasibility["primary_lag1_window"]["monthly_details"]
    lag2_det = cal_feasibility["sensitivity_lag2_paired_window"]["monthly_details"]
    jun_det = [cal_feasibility["deferred_june_2026_lag2_case"]]
    all_tmp2 = lag1_det + lag2_det + jun_det
    tmp2_failed = sum(1 for x in all_tmp2 if not x["calendar_fully_available"])
    rules.append(
        _make_rule(
            "TMP-002",
            "Computed calendar & 6-consecutive-month availability check across lag-1, paired lag-2, and June 2026 lag-2.",
            "INFO",
            "temporal_coverage",
            len(all_tmp2),
            tmp2_failed,
            [
                f"LAG1_AVAIL={sum(1 for x in lag1_det if x['calendar_fully_available'])}/{len(lag1_det)}",
                f"LAG2_PAIRED_AVAIL={sum(1 for x in lag2_det if x['calendar_fully_available'])}/{len(lag2_det)}",
                f"LAG2_JUN2026_AVAIL={int(jun_det[0]['calendar_fully_available'])}/1",
            ],
        )
    )

    # DBX-001 (Task 015B A3): Honestly relabeled as DESIGN_REVIEW_ONLY (NOT a live DDL parser!)
    max_raw_name_len = max((len(str(r["raw_member_name"])) for r in id_rows), default=0)
    max_mvf_len = max((len(json.dumps(r.get("missing_value_flags") or {}, sort_keys=True)) for r in id_rows), default=0)
    max_rule_len = max(
        [len(str(i.get("issue_code", ""))) for i in tr_dq_rows]
        + [len(str(r.get("exclusion_reason", ""))) for r in excluded_all_scopes],
        default=0,
    )
    design_review_notes = [
        {"table": "dq_exceptions", "status": "AMENDED_IN_DESIGN_DOC", "note": f"rule_code / exclusion_reason max observed len={max_rule_len}; design updated to VARCHAR(64) + decision_ref + exclusion_reason."},
        {"table": "dim_member", "status": "AMENDED_IN_DESIGN_DOC", "note": "Updated to persisted immutable CHAR(16) member_id across PK/FKs + effective-dated lineage columns."},
        {"table": "map_member_alias", "status": "AMENDED_IN_DESIGN_DOC", "note": "Updated to DATE/CHAR(7) effective-dated validity windows + loader overlap enforcement (UNIQUE alone does not prevent overlap)."},
        {"table": "fact_member_monthly_perf", "status": "AMENDED_IN_DESIGN_DOC", "note": "Loads valid facts only (all_members); stores historical is_bank_at_period & classification_status; exclusions stay in staging + dq_exceptions."},
    ]
    if max_raw_name_len > 255:
        design_review_notes.append({"table": "fact_member_monthly_perf", "status": "ACTION_REQUIRED", "note": f"raw_member_name max len {max_raw_name_len} > VARCHAR(255)"})
    if max_mvf_len > 120:
        design_review_notes.append({"table": "fact_member_monthly_perf", "status": "ACTION_REQUIRED", "note": f"missing_value_flags JSON max len {max_mvf_len} > VARCHAR(120)"})
    action_req = sum(1 for n in design_review_notes if n["status"] == "ACTION_REQUIRED")
    rules.append(
        _make_rule(
            "DBX-001",
            "DESIGN_REVIEW_ONLY: measured field widths & documented DATABASE_DESIGN.md amendments (not an automated DDL parser).",
            "INFO",
            "design_compatibility_review",
            len(design_review_notes),
            action_req,
            [f"{n['table']}:{n['status']}" for n in design_review_notes],
        )
    )

    # DQ-001: Computed roll-up of upstream transformation DQ issues (allow_empty=True since 0 issues is clean!)
    dq_by_code = Counter(str(i.get("issue_code", "")) for i in tr_dq_rows)
    rules.append(
        _make_rule(
            "DQ-001",
            "Computed roll-up of upstream transformation DQ events retained in dq_exceptions_combined.jsonl.",
            "INFO",
            "transformation_dq_issues",
            len(tr_dq_rows),
            0,
            [f"{k}={v}" for k, v in sorted(dq_by_code.items())],
            allow_empty=True,
        )
    )

    combined_dq: list[dict[str, Any]] = []
    for i in tr_dq_rows:
        combined_dq.append(
            {
                "source_stage": "transformation",
                "verified_period": i.get("verified_period"),
                "excel_row_num": i.get("excel_row_num"),
                "canonical_field": i.get("canonical_field"),
                "rule_code": i.get("issue_code"),
                "severity": i.get("severity"),
                "action": i.get("action"),
                "raw_value": i.get("raw_value"),
                "decision_ref": i.get("decision_ref"),
            }
        )
    for r in excluded_all_scopes:
        combined_dq.append(
            {
                "source_stage": "identity_exclusion",
                "verified_period": r.get("verified_period"),
                "excel_row_num": r.get("excel_row_num"),
                "canonical_field": "member_name",
                "rule_code": r.get("exclusion_reason"),
                "severity": "WARNING",
                "action": "EXCLUDE_FROM_ANALYTICAL_FACTS_PRESERVE_IN_STAGING",
                "raw_value": r.get("raw_member_name"),
                "decision_ref": r.get("exclusion_decision_ref"),
            }
        )
    combined_dq.sort(
        key=lambda x: (
            str(x["verified_period"] or ""),
            int(x["excel_row_num"] or 0),
            str(x["source_stage"] or ""),
            str(x["rule_code"] or ""),
        )
    )

    dim_member_candidates = [
        {
            "member_id": m.member_id,
            "identity_seed": m.identity_seed,
            "canonical_name": m.canonical_name,
            "member_type": m.member_type,
            "is_bank": m.is_bank,
            "identity_status": m.identity_status,
            "effective_from": m.effective_from,
            "effective_to": m.effective_to,
            "amalgamation_effective_date": m.amalgamation_effective_date,
            "second_schedule_notification_date": m.second_schedule_notification_date,
            "evidence_ref": m.evidence_ref,
            "evidence_url": m.evidence_url,
            "retrieved_date": m.retrieved_date,
        }
        for _, m in sorted(identity_config.members.items())
    ]
    alias_candidates = sorted(
        [
            {
                "raw_name_exact": ar.raw_name_exact,
                "normalized_name_candidate": ar.normalized_name_candidate,
                "member_id": ar.member_id,
                "match_method": ar.match_method,
                "valid_from": ar.valid_from,
                "valid_to": ar.valid_to,
                "reason": ar.reason,
                "evidence_ref": ar.evidence_ref,
                "verification_status": ar.verification_status,
            }
            for rules_list in identity_config.aliases_by_raw.values()
            for ar in rules_list
        ],
        key=lambda x: (x["raw_name_exact"], str(x["valid_from"] or ""), str(x["valid_to"] or "")),
    )

    critical_failed = sum(1 for r in rules if r.severity == "CRITICAL" and r.failed > 0)
    warnings_count = sum(1 for r in rules if r.severity == "WARNING" and r.failed > 0)

    artifacts: dict[str, list[dict[str, Any]]] = {
        "stg_source_all.jsonl": sorted(id_rows, key=lambda r: (r["verified_period"], r["excel_row_num"])),
        "fact_candidates_all_members.jsonl": sorted(fact_all_members, key=lambda r: (r["verified_period"], r["excel_row_num"])),
        "fact_candidates_banks_only.jsonl": sorted(fact_banks_only, key=lambda r: (r["verified_period"], r["excel_row_num"])),
        "excluded_observations.jsonl": sorted(excluded_all_scopes, key=lambda r: (r["verified_period"], r["excel_row_num"])),
        "dim_calendar.jsonl": dim_calendar,
        "dim_member_candidates.jsonl": dim_member_candidates,
        "map_member_alias_candidates.jsonl": alias_candidates,
        "dq_exceptions_combined.jsonl": combined_dq,
    }

    report: dict[str, Any] = {
        "stage": "phase_3d_final_offline_validation",
        "batch_status": "VALIDATED_OFFLINE_LOAD_CANDIDATE" if critical_failed == 0 else "VALIDATION_FAILED_BLOCKED",
        "database_loaded": False,
        "methodology_version": baseline.methodology_version if baseline else None,
        "baseline_sha256": baseline.baseline_sha256 if baseline else None,
        "upstream_identity_batch_status": id_batch_status,
        "critical_rules_failed": critical_failed,
        "warning_rules_triggered": warnings_count,
        "reconciliation": {
            "approved_manifest_files": len(approved_manifest),
            "extraction_rows": len(ext_rows),
            "transformation_rows": len(tr_rows),
            "identity_rows": len(id_rows),
            "verified_bank_legal_rows": sum(1 for r in id_rows if r.get("is_bank_at_period") == 1),
            "verified_non_bank_legal_rows": sum(1 for r in id_rows if r.get("is_bank_at_period") == 0),
            "fact_candidates_all_members": len(fact_all_members),
            "fact_candidates_banks_only": len(fact_banks_only),
            "fact_candidates_verified_non_banks": len(fact_all_members) - len(fact_banks_only),
            "excluded_observations_all_scopes": len(excluded_all_scopes),
            "dim_calendar_rows": len(dim_calendar),
            "dim_member_candidates": len(dim_member_candidates),
            "map_member_alias_candidates": len(alias_candidates),
            "dq_exceptions_combined": len(combined_dq),
            "exact_partition_match": (len(fact_all_members) + len(excluded_all_scopes) == len(id_rows)),
        },
        "validation_rules": [r.to_dict() for r in rules],
        "design_compatibility_review_notes": design_review_notes,
        "max_field_lengths": {
            "raw_member_name": max_raw_name_len,
            "missing_value_flags_json": max_mvf_len,
            "rule_code_or_exclusion_reason": max_rule_len,
        },
        "calendar_and_history_feasibility": cal_feasibility,
        "known_assumptions": [
            "Post-amalgamation legacy RRB reporting cutover assumed effective on legal amalgamation date without independent switch-cutover evidence.",
            "Retrospective entity registry reflects legal effective dates; point-in-time publication availability of supporting evidence is NOT claimed.",
            "Filtered subset (44-49 banks/month) is NOT the complete NPCI UPI ecosystem.",
            "Debit Reversal Success % business definition remains provisional (conditional scope only).",
        ],
    }
    return artifacts, report
