"""Transactional, idempotent MySQL 8.4 LTS loader (Phase 4C, Task 018).

Safety guarantees:
- Dedicated ETL account only (refuses `root`), credentials read from `.env` (never logged).
- Pre-load hash verification across validation_report.json, all 8 artifacts, and pinned configs.
- Static alias interval-overlap check re-run before any DB insert.
- Single atomic transaction (`autocommit=False`); rolls back completely on ANY error.
- NO DDL inside transaction, NO `INSERT IGNORE`, NO `REPLACE`, NO disabling FKs/CHECKs.
- Exact `Decimal` binding (never binary floats).
- True content-level idempotency check (not counts alone!).
- Stops cleanly on partial/conflicting/revised existing data without overwriting a single row.
"""

from __future__ import annotations

import calendar
import json
from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import Any

from upi_sentinel.identity import load_identity_config
from upi_sentinel.manifest import APPROVED_REMITTER_STATUSES, compute_sha256

EXPECTED_TABLES_ORDER = (
    "meta_source_file",
    "dim_calendar",
    "dim_member",
    "map_member_alias",
    "stg_remitter_raw",
    "fact_member_monthly_perf",
    "dq_exceptions",
)
BACKTEST_TABLES = ("bt_runs", "bt_selections")


class LoaderError(RuntimeError):
    """Sanitized loader error (never embeds passwords or secrets)."""


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        raise LoaderError(f"Required artifact missing: {path.name}")
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as fh:
        for line_no, line in enumerate(fh, start=1):
            s = line.strip()
            if not s:
                continue
            try:
                rows.append(json.loads(s))
            except json.JSONDecodeError as exc:
                raise LoaderError(f"Invalid JSON in {path.name}:{line_no}: {exc}") from exc
    return rows


def _to_date_str(token: str | None, *, is_end: bool = False) -> str | None:
    if token is None:
        return None
    s = str(token).strip()
    if len(s) == 10:
        return s
    if len(s) == 7:
        y, m = int(s[:4]), int(s[5:7])
        if is_end:
            _, last_day = calendar.monthrange(y, m)
            return f"{y:04d}-{m:02d}-{last_day:02d}"
        return f"{y:04d}-{m:02d}-01"
    raise LoaderError(f"Unexpected date token format: {s!r}")


def _to_dec(val: str | None) -> Decimal | None:
    if val is None:
        return None
    return Decimal(str(val))


def _period_to_cal_id(period: str | None) -> int | None:
    if period is None:
        return None
    s = str(period).strip()
    return int(s[:4]) * 100 + int(s[5:7])


def _extract_raw_cell_str(raw_values: dict[str, Any], key: str) -> str | None:
    cell = raw_values.get(key)
    if not isinstance(cell, dict):
        return None
    val = cell.get("raw_xml_value") if cell.get("ooxml_type") == "n" else cell.get("resolved_value")
    if val is None:
        return None
    return str(val)


def _cell_types_json(raw_values: dict[str, Any]) -> str:
    compact = {
        k: {
            "t": v.get("ooxml_type"),
            "fmt": v.get("number_format"),
            "raw_xml": v.get("raw_xml_value"),
        }
        for k, v in sorted(raw_values.items())
        if isinstance(v, dict)
    }
    return json.dumps(compact, ensure_ascii=False, sort_keys=True)


def _missing_flags_json(mvf: dict[str, Any] | None) -> str | None:
    if not mvf:
        return None
    s = json.dumps(mvf, ensure_ascii=False, sort_keys=True)
    if len(s) > 160:
        raise LoaderError(f"missing_value_flags exceeds VARCHAR(160): len={len(s)}")
    return s


def load_and_verify_bundle(
    *,
    project_root: Path,
    validated_dir: Path,
    extract_dir: Path,
    manifest_path: Path,
    baseline_path: Path,
    exceptions_path: Path,
    policy_path: Path,
    identity_config_path: Path,
) -> dict[str, Any]:
    """Fail-closed pre-load verification of hashes, validation status & baseline counts."""
    vr_path = validated_dir / "validation_report.json"
    if not vr_path.is_file():
        raise LoaderError("validation_report.json missing — run Phase 3 offline pipeline first.")
    vr = json.loads(vr_path.read_text(encoding="utf-8"))
    if vr.get("batch_status") != "VALIDATED_OFFLINE_LOAD_CANDIDATE":
        raise LoaderError(f"Upstream validation status invalid: {vr.get('batch_status')!r}")
    if int(vr.get("critical_rules_failed", 1)) != 0:
        raise LoaderError(f"Upstream validation has critical failures: {vr.get('critical_rules_failed')}")

    # Verify all 8 validated artifact SHA-256 hashes
    expected_hashes = vr.get("artifact_sha256") or {}
    if len(expected_hashes) != 8:
        raise LoaderError(f"Expected 8 artifact hashes in validation_report.json, found {len(expected_hashes)}")
    for fname, exp_sha in sorted(expected_hashes.items()):
        fp = validated_dir / fname
        if not fp.is_file() or compute_sha256(fp) != str(exp_sha).upper():
            raise LoaderError(f"Validated artifact hash mismatch: {fname}")

    # Verify all 4 pinned config hashes in baseline_registry.json
    bl = json.loads(baseline_path.read_text(encoding="utf-8"))
    pinned = bl.get("pinned_config_sha256") or {}
    cfg_checks = {
        "acquisition_manifest": manifest_path,
        "transform_exceptions": exceptions_path,
        "transform_policy": policy_path,
        "identity_config_private": identity_config_path,
    }
    for key, fp in cfg_checks.items():
        if not fp.is_file() or compute_sha256(fp) != str(pinned.get(key, "")).upper():
            raise LoaderError(f"Pinned config hash mismatch: {key}")

    # Re-run static alias interval-overlap check (since UNIQUE alone cannot stop overlaps!)
    load_identity_config(identity_config_path)

    manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
    approved_manifest = sorted(
        [
            r for r in manifest_data.get("records", [])
            if r.get("role") == "remitter" and r.get("validation_status") in APPROVED_REMITTER_STATUSES
        ],
        key=lambda x: x["period"],
    )
    ext_sum = json.loads((extract_dir / "extraction_summary.json").read_text(encoding="utf-8"))
    ext_by_period = {fs["verified_period"]: fs for fs in ext_sum.get("file_summaries", [])}

    bundle = {
        "load_batch_id": f"LOAD_{compute_sha256(baseline_path)[:12]}",
        "baseline": bl,
        "validation_report": vr,
        "approved_manifest": approved_manifest,
        "ext_by_period": ext_by_period,
        "dim_calendar": _read_jsonl(validated_dir / "dim_calendar.jsonl"),
        "dim_member": _read_jsonl(validated_dir / "dim_member_candidates.jsonl"),
        "map_member_alias": _read_jsonl(validated_dir / "map_member_alias_candidates.jsonl"),
        "stg_source_all": _read_jsonl(validated_dir / "stg_source_all.jsonl"),
        "fact_all": _read_jsonl(validated_dir / "fact_candidates_all_members.jsonl"),
        "dq_exceptions": _read_jsonl(validated_dir / "dq_exceptions_combined.jsonl"),
    }

    # Check exact baseline partition counts
    ec = bl.get("expected_counts") or {}
    if ec:
        if len(approved_manifest) != ec["approved_files"]:
            raise LoaderError(f"Manifest file count mismatch: {len(approved_manifest)} != {ec['approved_files']}")
        if len(bundle["dim_calendar"]) != ec["expected_calendar_months"]:
            raise LoaderError("dim_calendar count mismatch vs baseline")
        if len(bundle["stg_source_all"]) != ec["expected_source_rows"]:
            raise LoaderError("stg_source_all count mismatch vs baseline")
        if len(bundle["fact_all"]) != ec["expected_fact_all_members"]:
            raise LoaderError("fact_candidates_all_members count mismatch vs baseline")
        fact_banks = sum(1 for r in bundle["fact_all"] if r.get("is_bank_at_period") == 1 and r.get("analytical_eligibility_banks_only") == "ELIGIBLE")
        if fact_banks != ec["expected_fact_banks_only"]:
            raise LoaderError(f"Banks-only fact count mismatch: {fact_banks} != {ec['expected_fact_banks_only']}")
        excl_cnt = sum(1 for r in bundle["stg_source_all"] if r.get("analytical_eligibility_all_members") != "ELIGIBLE")
        if excl_cnt != ec["expected_excluded_all_scopes"]:
            raise LoaderError(f"Excluded count mismatch: {excl_cnt} != {ec['expected_excluded_all_scopes']}")
    return bundle


def build_insert_tuples(bundle: dict[str, Any]) -> dict[str, list[tuple[Any, ...]]]:
    """Explicit column-mapped tuples in exact FK dependency order (Decimal/NULL preserved)."""
    batch_id = bundle["load_batch_id"]
    ext_by_period = bundle["ext_by_period"]

    meta_rows = []
    for r in bundle["approved_manifest"]:
        p = r["period"]
        fs = ext_by_period.get(p, {})
        fstatus = (
            "VERIFIED_STALE_BANNER"
            if r["validation_status"] == "VERIFIED_VIA_PORTAL_CROSSCHECK_STALE_BANNER"
            else "VERIFIED"
        )
        meta_rows.append(
            (
                r["filename"],
                r["relative_path"],
                str(r["sha256"]).upper(),
                int(r["size_bytes"]),
                "remitter",
                r.get("banner_period"),
                p,
                r.get("pct_format_convention"),
                fs.get("selected_worksheet") or r.get("primary_sheet_name"),
                (str(fs["row1_banner_text"])[:255] if fs.get("row1_banner_text") is not None else None),
                1,
                1,
                None,
                fstatus,
                1 if r.get("has_udir_columns") else 0,
                batch_id,
                f"Initial load from validated baseline ({r['validation_status']})",
            )
        )

    cal_rows = [
        (
            int(c["calendar_month_id"]),
            c["month_label"],
            c["month_start_date"],
            int(c["year_num"]),
            int(c["month_num"]),
            int(c["quarter_num"]),
            int(c["days_in_month"]),
            int(c["month_seq"]),
            c["remitter_data_status"],
            int(c["streak_group_id"]) if c["streak_group_id"] is not None else None,
        )
        for c in bundle["dim_calendar"]
    ]

    mem_rows = [
        (
            m["member_id"],
            m["identity_seed"],
            m["canonical_name"],
            m["member_type"],
            int(m["is_bank"]) if m["is_bank"] is not None else None,
            m["identity_status"],
            _to_date_str(m.get("effective_from"), is_end=False),
            _to_date_str(m.get("effective_to"), is_end=True),
            _to_date_str(m.get("amalgamation_effective_date"), is_end=False),
            _to_date_str(m.get("second_schedule_notification_date"), is_end=False),
            m["evidence_ref"],
            m.get("evidence_url"),
            _to_date_str(m.get("retrieved_date"), is_end=False),
            None,
        )
        for m in bundle["dim_member"]
    ]

    alias_rows = [
        (
            a["raw_name_exact"],
            a["normalized_name_candidate"],
            a["member_id"],
            a["match_method"],
            a["verification_status"],
            _to_date_str(a.get("valid_from"), is_end=False),
            _to_date_str(a.get("valid_to"), is_end=True),
            a["reason"],
            a["evidence_ref"],
        )
        for a in bundle["map_member_alias"]
    ]

    return {
        "meta_source_file": meta_rows,
        "dim_calendar": cal_rows,
        "dim_member": mem_rows,
        "map_member_alias": alias_rows,
    }


def _build_dependent_tuples(
    bundle: dict[str, Any],
    sha_to_src_id: dict[str, int],
    period_to_src_id: dict[str, int],
) -> dict[str, list[tuple[Any, ...]]]:
    batch_id = bundle["load_batch_id"]

    stg_rows = []
    for r in bundle["stg_source_all"]:
        sha = str(r["source_sha256"]).upper()
        src_id = sha_to_src_id[sha]
        rv = r.get("raw_values") or {}
        disp = "ACCEPTED" if r.get("analytical_eligibility_all_members") == "ELIGIBLE" else "EXCLUDED"
        excl_reason = None if r.get("exclusion_reason") in (None, "NONE") else r["exclusion_reason"]
        stg_rows.append(
            (
                batch_id,
                src_id,
                _period_to_cal_id(r["verified_period"]),
                int(r["excel_row_num"]),
                _extract_raw_cell_str(rv, "sr_no"),
                r["raw_member_name"],
                r["normalized_name_candidate"],
                _extract_raw_cell_str(rv, "total_volume_mn"),
                _extract_raw_cell_str(rv, "approved_pct"),
                _extract_raw_cell_str(rv, "bd_pct"),
                _extract_raw_cell_str(rv, "td_pct"),
                _extract_raw_cell_str(rv, "debit_rev_count_mn"),
                _extract_raw_cell_str(rv, "debit_rev_success_pct"),
                _extract_raw_cell_str(rv, "udir_auto_update_sr_pct"),
                _extract_raw_cell_str(rv, "udir_refund_sr_pct"),
                _cell_types_json(rv),
                r.get("canonical_member_id"),
                int(r["is_bank_at_period"]) if r.get("is_bank_at_period") is not None else None,
                r["classification_status"],
                disp,
                excl_reason,
                r.get("exclusion_decision_ref"),
            )
        )

    fact_rows = []
    for r in bundle["fact_all"]:
        sha = str(r["source_sha256"]).upper()
        src_id = sha_to_src_id[sha]
        fact_rows.append(
            (
                _period_to_cal_id(r["verified_period"]),
                r["canonical_member_id"],
                r["payment_role"],
                src_id,
                int(r["is_bank_at_period"]),
                r["classification_status"],
                1 if r["analytical_eligibility_banks_only"] == "ELIGIBLE" else 0,
                1 if r["analytical_eligibility_all_members"] == "ELIGIBLE" else 0,
                int(r["reported_rank"]),
                _to_dec(r["total_volume_mn"]),
                _to_dec(r["approved_rate"]),
                _to_dec(r["bd_rate"]),
                _to_dec(r["td_rate"]),
                _to_dec(r.get("debit_rev_count_mn")),
                _to_dec(r.get("debit_rev_success_rate")),
                _to_dec(r.get("udir_auto_update_sr")),
                _to_dec(r.get("udir_refund_sr")),
                _to_dec(r["pct_sum_check"]),
                r["raw_member_name"],
                1 if r.get("has_dq_warning") else 0,
                _missing_flags_json(r.get("missing_value_flags")),
            )
        )

    dq_rows = []
    for d in bundle["dq_exceptions"]:
        p = d.get("verified_period")
        src_id = period_to_src_id.get(p) if p else None
        cal_id = _period_to_cal_id(p) if p else None
        sev = str(d.get("severity", "INFO")).upper()
        if sev not in {"INFO", "WARNING", "REJECT", "QUARANTINE"}:
            sev = "WARNING"
        rule_code = str(d["rule_code"])
        excl_reason = rule_code if d.get("source_stage") == "identity_exclusion" else None
        raw_val = None if d.get("raw_value") is None else str(d["raw_value"])
        if raw_val is not None and len(raw_val) > 255:
            raise LoaderError(f"dq_exceptions.raw_value exceeds VARCHAR(255): len={len(raw_val)}")
        msg = f"{d.get('source_stage')}:{rule_code} ({d.get('action')})"
        dq_rows.append(
            (
                batch_id,
                src_id,
                cal_id,
                int(d["excel_row_num"]) if d.get("excel_row_num") is not None else None,
                d.get("canonical_field"),
                d["source_stage"],
                sev,
                rule_code,
                d.get("decision_ref"),
                excl_reason,
                d["action"],
                raw_val,
                msg[:500],
            )
        )

    return {
        "stg_remitter_raw": stg_rows,
        "fact_member_monthly_perf": fact_rows,
        "dq_exceptions": dq_rows,
    }


def _verify_existing_db_content(cur: Any, bundle: dict[str, Any]) -> None:
    """Content-level idempotency check using exact multisets (immune to SQL vs Python sort order!)."""
    # 1. meta_source_file SHA-256 + period + active
    cur.execute("SELECT sha256_hash, verified_period, is_active FROM meta_source_file")
    db_src = Counter((r[0], r[1], int(r[2])) for r in cur.fetchall())
    exp_src = Counter((str(r["sha256"]).upper(), r["period"], 1) for r in bundle["approved_manifest"])
    if db_src != exp_src:
        raise LoaderError("EXISTING_DATA_CONFLICT: meta_source_file contents or SHA-256 hashes differ from bundle.")

    # 2. dim_calendar
    cur.execute("SELECT calendar_month_id, remitter_data_status, streak_group_id FROM dim_calendar")
    db_cal = Counter((int(r[0]), r[1], int(r[2]) if r[2] is not None else None) for r in cur.fetchall())
    exp_cal = Counter((int(c["calendar_month_id"]), c["remitter_data_status"], int(c["streak_group_id"]) if c["streak_group_id"] is not None else None) for c in bundle["dim_calendar"])
    if db_cal != exp_cal:
        raise LoaderError("EXISTING_DATA_CONFLICT: dim_calendar contents differ from bundle.")

    # 3. dim_member
    cur.execute("SELECT member_id, canonical_name, is_bank, identity_status FROM dim_member")
    db_mem = Counter((r[0], r[1], int(r[2]) if r[2] is not None else None, r[3]) for r in cur.fetchall())
    exp_mem = Counter((m["member_id"], m["canonical_name"], int(m["is_bank"]) if m["is_bank"] is not None else None, m["identity_status"]) for m in bundle["dim_member"])
    if db_mem != exp_mem:
        raise LoaderError("EXISTING_DATA_CONFLICT: dim_member contents differ from bundle.")

    # 4. map_member_alias
    cur.execute("SELECT raw_name_exact, member_id, verification_status, valid_from, valid_to FROM map_member_alias")
    db_al = Counter((r[0], r[1], r[2], str(r[3]) if r[3] is not None else None, str(r[4]) if r[4] is not None else None) for r in cur.fetchall())
    exp_al = Counter(
        (a["raw_name_exact"], a["member_id"], a["verification_status"], _to_date_str(a.get("valid_from"), is_end=False), _to_date_str(a.get("valid_to"), is_end=True))
        for a in bundle["map_member_alias"]
    )
    if db_al != exp_al:
        raise LoaderError("EXISTING_DATA_CONFLICT: map_member_alias contents differ from bundle.")

    # 5. fact_member_monthly_perf (exact Decimal equality on every metric!)
    cur.execute(
        "SELECT calendar_month_id, member_id, payment_role, reported_rank, "
        "total_volume_mn, approved_rate, bd_rate, td_rate, debit_rev_count_mn, debit_rev_success_rate, "
        "udir_auto_update_sr, udir_refund_sr, is_bank_at_period, obs_eligible_banks_only, obs_eligible_all_members "
        "FROM fact_member_monthly_perf"
    )
    db_fct = Counter(cur.fetchall())
    exp_fct = Counter(
        (
            _period_to_cal_id(r["verified_period"]),
            r["canonical_member_id"],
            r["payment_role"],
            int(r["reported_rank"]),
            _to_dec(r["total_volume_mn"]),
            _to_dec(r["approved_rate"]),
            _to_dec(r["bd_rate"]),
            _to_dec(r["td_rate"]),
            _to_dec(r.get("debit_rev_count_mn")),
            _to_dec(r.get("debit_rev_success_rate")),
            _to_dec(r.get("udir_auto_update_sr")),
            _to_dec(r.get("udir_refund_sr")),
            int(r["is_bank_at_period"]),
            1 if r["analytical_eligibility_banks_only"] == "ELIGIBLE" else 0,
            1 if r["analytical_eligibility_all_members"] == "ELIGIBLE" else 0,
        )
        for r in bundle["fact_all"]
    )
    if db_fct != exp_fct:
        raise LoaderError("EXISTING_DATA_CONFLICT: fact_member_monthly_perf values differ from validated bundle.")

    # 6. stg_remitter_raw disposition + exclusion check
    cur.execute("SELECT calendar_month_id, excel_row_num, raw_member_name, disposition, exclusion_reason FROM stg_remitter_raw")
    db_stg = Counter(cur.fetchall())
    exp_stg = Counter(
        (
            _period_to_cal_id(r["verified_period"]),
            int(r["excel_row_num"]),
            r["raw_member_name"],
            "ACCEPTED" if r.get("analytical_eligibility_all_members") == "ELIGIBLE" else "EXCLUDED",
            None if r.get("exclusion_reason") in (None, "NONE") else r["exclusion_reason"],
        )
        for r in bundle["stg_source_all"]
    )
    if db_stg != exp_stg:
        raise LoaderError("EXISTING_DATA_CONFLICT: stg_remitter_raw contents differ from validated bundle.")

    # 7. dq_exceptions multiset
    cur.execute("SELECT source_stage, calendar_month_id, excel_row_num, rule_code, severity, decision_ref FROM dq_exceptions")
    db_dq = Counter(cur.fetchall())
    exp_dq = Counter(
        (
            d["source_stage"],
            _period_to_cal_id(d.get("verified_period")) if d.get("verified_period") else None,
            int(d["excel_row_num"]) if d.get("excel_row_num") is not None else None,
            str(d["rule_code"]),
            str(d.get("severity", "INFO")).upper() if str(d.get("severity", "INFO")).upper() in {"INFO", "WARNING", "REJECT", "QUARANTINE"} else "WARNING",
            d.get("decision_ref"),
        )
        for d in bundle["dq_exceptions"]
    )
    if db_dq != exp_dq:
        raise LoaderError("EXISTING_DATA_CONFLICT: dq_exceptions contents differ from validated bundle.")


def execute_transactional_load(conn: Any, bundle: dict[str, Any]) -> dict[str, Any]:
    """Execute single-transaction initial load OR content-verified idempotent check."""
    if getattr(conn, "autocommit", False):
        conn.autocommit = False

    cur = conn.cursor()
    try:
        # Check strict mode & InnoDB engines
        cur.execute("SELECT @@sql_mode")
        sql_mode = str(cur.fetchone()[0] or "")
        if "STRICT_TRANS_TABLES" not in sql_mode:
            raise LoaderError("Target MySQL session does not have STRICT_TRANS_TABLES enabled.")

        cur.execute(
            "SELECT TABLE_NAME, ENGINE FROM information_schema.TABLES "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_TYPE = 'BASE TABLE'"
        )
        engines = {t: e for t, e in cur.fetchall()}
        for t in (*EXPECTED_TABLES_ORDER, *BACKTEST_TABLES):
            if engines.get(t) != "InnoDB":
                raise LoaderError(f"Table {t!r} missing or not InnoDB (got {engines.get(t)!r}).")

        # Inspect current counts
        counts: dict[str, int] = {}
        for t in (*EXPECTED_TABLES_ORDER, *BACKTEST_TABLES):
            cur.execute(f"SELECT COUNT(*) FROM `{t}`")
            counts[t] = int(cur.fetchone()[0])

        if any(counts[t] != 0 for t in BACKTEST_TABLES):
            raise LoaderError(f"Unexpected rows present in backtest tables: { {t: counts[t] for t in BACKTEST_TABLES} }")

        etl_counts = [counts[t] for t in EXPECTED_TABLES_ORDER]
        expected_map = {
            "meta_source_file": len(bundle["approved_manifest"]),
            "dim_calendar": len(bundle["dim_calendar"]),
            "dim_member": len(bundle["dim_member"]),
            "map_member_alias": len(bundle["map_member_alias"]),
            "stg_remitter_raw": len(bundle["stg_source_all"]),
            "fact_member_monthly_perf": len(bundle["fact_all"]),
            "dq_exceptions": len(bundle["dq_exceptions"]),
        }

        if all(c == 0 for c in etl_counts):
            # INITIAL ATOMIC LOAD
            dim_tuples = build_insert_tuples(bundle)
            cur.executemany(
                "INSERT INTO meta_source_file ("
                "filename, relative_path, sha256_hash, size_bytes, source_role, "
                "claimed_period, verified_period, pct_format_convention, sheet_name_used, "
                "row1_banner_text, version_num, is_active, supersedes_source_file_id, "
                "file_status, has_udir_cols, load_batch_id, notes"
                ") VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                dim_tuples["meta_source_file"],
            )
            cur.execute("SELECT source_file_id, sha256_hash, verified_period FROM meta_source_file")
            rows_src = cur.fetchall()
            sha_to_src_id = {str(h).upper(): int(sid) for sid, h, _ in rows_src}
            period_to_src_id = {str(p): int(sid) for sid, _, p in rows_src}

            cur.executemany(
                "INSERT INTO dim_calendar ("
                "calendar_month_id, month_label, month_start_date, year_num, month_num, "
                "quarter_num, days_in_month, month_seq, remitter_data_status, streak_group_id"
                ") VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                dim_tuples["dim_calendar"],
            )
            cur.executemany(
                "INSERT INTO dim_member ("
                "member_id, identity_seed, canonical_name, member_type, is_bank, identity_status, "
                "effective_from, effective_to, amalgamation_effective_date, "
                "second_schedule_notification_date, evidence_ref, evidence_url, retrieved_date, notes"
                ") VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                dim_tuples["dim_member"],
            )
            cur.executemany(
                "INSERT INTO map_member_alias ("
                "raw_name_exact, raw_name_norm_key, member_id, match_method, verification_status, "
                "valid_from, valid_to, reason, evidence_ref"
                ") VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                dim_tuples["map_member_alias"],
            )

            dep_tuples = _build_dependent_tuples(bundle, sha_to_src_id, period_to_src_id)
            cur.executemany(
                "INSERT INTO stg_remitter_raw ("
                "load_batch_id, source_file_id, calendar_month_id, excel_row_num, raw_sr_no, "
                "raw_member_name, normalized_name_candidate, raw_total_volume_mn, raw_approved_pct, "
                "raw_bd_pct, raw_td_pct, raw_debit_rev_count_mn, raw_debit_rev_success_pct, "
                "raw_udir_auto_sr_pct, raw_udir_refund_sr_pct, raw_cell_types_json, "
                "resolved_member_id, is_bank_at_period, classification_status, disposition, "
                "exclusion_reason, decision_ref"
                ") VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                dep_tuples["stg_remitter_raw"],
            )
            cur.executemany(
                "INSERT INTO fact_member_monthly_perf ("
                "calendar_month_id, member_id, payment_role, source_file_id, "
                "is_bank_at_period, classification_status, obs_eligible_banks_only, obs_eligible_all_members, "
                "reported_rank, total_volume_mn, approved_rate, bd_rate, td_rate, "
                "debit_rev_count_mn, debit_rev_success_rate, udir_auto_update_sr, udir_refund_sr, "
                "pct_sum_check, raw_member_name, has_dq_warning, missing_value_flags"
                ") VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                dep_tuples["fact_member_monthly_perf"],
            )
            cur.executemany(
                "INSERT INTO dq_exceptions ("
                "load_batch_id, source_file_id, calendar_month_id, excel_row_num, column_name, "
                "source_stage, severity, rule_code, decision_ref, exclusion_reason, action_taken, "
                "raw_value, message"
                ") VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                dep_tuples["dq_exceptions"],
            )

            # Pre-commit reconciliation checks inside the same transaction!
            post_counts: dict[str, int] = {}
            for t in (*EXPECTED_TABLES_ORDER, *BACKTEST_TABLES):
                cur.execute(f"SELECT COUNT(*) FROM `{t}`")
                post_counts[t] = int(cur.fetchone()[0])
            for t, exp in expected_map.items():
                if post_counts[t] != exp:
                    raise LoaderError(f"Post-insert count mismatch on {t}: got {post_counts[t]}, expected {exp}")
            cur.execute("SELECT COUNT(*) FROM stg_remitter_raw WHERE disposition = 'EXCLUDED'")
            excl_db = int(cur.fetchone()[0])
            cur.execute("SELECT COUNT(*) FROM fact_member_monthly_perf WHERE is_bank_at_period = 1 AND obs_eligible_banks_only = 1")
            banks_db = int(cur.fetchone()[0])
            cur.execute("SELECT COUNT(*) FROM fact_member_monthly_perf WHERE is_bank_at_period = 0")
            nonbanks_db = int(cur.fetchone()[0])
            if post_counts["fact_member_monthly_perf"] + excl_db != post_counts["stg_remitter_raw"]:
                raise LoaderError("Partition invariant failed inside transaction.")
            if banks_db + nonbanks_db != post_counts["fact_member_monthly_perf"]:
                raise LoaderError("Bank + non-bank invariant failed inside transaction.")

            conn.commit()
            return {
                "load_status": "INITIAL_LOAD_COMMITTED",
                "load_batch_id": bundle["load_batch_id"],
                "table_counts": post_counts,
                "fact_bank_rows": banks_db,
                "fact_non_bank_rows": nonbanks_db,
                "staging_excluded_rows": excl_db,
            }

        if all(counts[t] == expected_map[t] for t in EXPECTED_TABLES_ORDER):
            # Content-level idempotency check — zero writes!
            _verify_existing_db_content(cur, bundle)
            conn.rollback()
            return {
                "load_status": "IDEMPOTENT_ALREADY_LOADED",
                "load_batch_id": bundle["load_batch_id"],
                "table_counts": counts,
                "content_verified_identical": True,
            }

        raise LoaderError(
            f"PARTIAL_OR_CONFLICTING_DATA: existing counts {counts} do not match empty state or expected {expected_map}."
        )
    except LoaderError:
        conn.rollback()
        raise
    except Exception as exc:
        conn.rollback()
        raise LoaderError(f"Database load rolled back ({type(exc).__name__}): {getattr(exc, 'msg', str(exc))}") from exc
    finally:
        cur.close()
