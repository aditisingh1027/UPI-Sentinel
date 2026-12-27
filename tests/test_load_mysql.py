"""Synthetic unit tests for Phase 4C transactional MySQL loader (zero production DB writes!).

NOTICE: 100% INVENTED, FICTIONAL TEST FIXTURES. Zero NPCI data used.
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from upi_sentinel.identity import stable_member_id
from upi_sentinel.load_mysql import (
    LoaderError,
    build_insert_tuples,
    execute_transactional_load,
    load_and_verify_bundle,
)
from upi_sentinel.manifest import compute_sha256


class _FakeCursor:
    """In-memory mock cursor simulating MySQL 8.4 transactional commit/rollback."""

    def __init__(self, conn: "_FakeConn") -> None:
        self.conn = conn
        self._last_rows: list[tuple[Any, ...]] = []

    def execute(self, sql: str, params: Any = None) -> None:
        s = " ".join(sql.split())
        if s == "SELECT @@sql_mode":
            self._last_rows = [(self.conn.sql_mode,)]
        elif "FROM information_schema.TABLES" in s:
            self._last_rows = [(t, "InnoDB") for t in self.conn.tables]
        elif s.startswith("SELECT COUNT(*) FROM `"):
            t = s.split("`")[1]
            self._last_rows = [(len(self.conn.tables[t]),)]
        elif s == "SELECT source_file_id, sha256_hash, verified_period FROM meta_source_file":
            self._last_rows = [(i + 1, r[2], r[6]) for i, r in enumerate(self.conn.tables["meta_source_file"])]
        elif s == "SELECT COUNT(*) FROM stg_remitter_raw WHERE disposition = 'EXCLUDED'":
            self._last_rows = [(sum(1 for r in self.conn.tables["stg_remitter_raw"] if r[19] == "EXCLUDED"),)]
        elif s == "SELECT COUNT(*) FROM fact_member_monthly_perf WHERE is_bank_at_period = 1 AND obs_eligible_banks_only = 1":
            self._last_rows = [(sum(1 for r in self.conn.tables["fact_member_monthly_perf"] if r[4] == 1 and r[6] == 1),)]
        elif s == "SELECT COUNT(*) FROM fact_member_monthly_perf WHERE is_bank_at_period = 0":
            self._last_rows = [(sum(1 for r in self.conn.tables["fact_member_monthly_perf"] if r[4] == 0),)]
        elif "FROM meta_source_file" in s:
            self._last_rows = [(r[2], r[6], r[11]) for r in self.conn.tables["meta_source_file"]]
        elif "FROM dim_calendar" in s:
            self._last_rows = [(r[0], r[8], r[9]) for r in self.conn.tables["dim_calendar"]]
        elif "FROM dim_member" in s:
            self._last_rows = [(r[0], r[2], r[4], r[5]) for r in self.conn.tables["dim_member"]]
        elif "FROM map_member_alias" in s:
            self._last_rows = [(r[0], r[2], r[4], r[5], r[6]) for r in self.conn.tables["map_member_alias"]]
        elif "FROM fact_member_monthly_perf" in s:
            self._last_rows = [
                (r[0], r[1], r[2], r[8], r[9], r[10], r[11], r[12], r[13], r[14], r[15], r[16], r[4], r[6], r[7])
                for r in self.conn.tables["fact_member_monthly_perf"]
            ]
        elif "FROM stg_remitter_raw" in s:
            self._last_rows = [(r[2], r[3], r[5], r[19], r[20]) for r in self.conn.tables["stg_remitter_raw"]]
        elif "FROM dq_exceptions" in s:
            self._last_rows = [(r[5], r[2], r[3], r[7], r[6], r[8]) for r in self.conn.tables["dq_exceptions"]]
        else:
            raise AssertionError(f"Unhandled SQL in fake cursor: {s}")

    def executemany(self, sql: str, seq: list[tuple[Any, ...]]) -> None:
        table = sql.split("INSERT INTO ", 1)[1].split("(", 1)[0].strip()
        if self.conn.fail_on_table == table:
            raise RuntimeError(f"Simulated duplicate-key error on {table}")
        self.conn.insert_order.append(table)
        self.conn.pending[table].extend(seq)
        self.conn.tables[table].extend(seq)

    def fetchone(self) -> tuple[Any, ...]:
        return self._last_rows[0]

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._last_rows)

    def close(self) -> None:
        pass


class _FakeConn:
    def __init__(self, *, fail_on_table: str | None = None) -> None:
        self.autocommit = False
        self.sql_mode = "STRICT_TRANS_TABLES,NO_ZERO_DATE"
        self.fail_on_table = fail_on_table
        self.committed = False
        self.rolled_back = False
        self.insert_order: list[str] = []
        names = (
            "meta_source_file", "dim_calendar", "dim_member", "map_member_alias",
            "stg_remitter_raw", "fact_member_monthly_perf", "dq_exceptions",
            "bt_runs", "bt_selections",
        )
        self.tables: dict[str, list[tuple[Any, ...]]] = {n: [] for n in names}
        self._snapshot: dict[str, list[tuple[Any, ...]]] = {n: [] for n in names}
        self.pending: dict[str, list[tuple[Any, ...]]] = {n: [] for n in names}

    def cursor(self) -> _FakeCursor:
        return _FakeCursor(self)

    def commit(self) -> None:
        self.committed = True
        self._snapshot = {k: list(v) for k, v in self.tables.items()}

    def rollback(self) -> None:
        self.rolled_back = True
        self.tables = {k: list(v) for k, v in self._snapshot.items()}


def _make_synth_bundle() -> dict[str, Any]:
    mid = stable_member_id("Fictional Bank Alpha")
    sha = "A" * 64
    return {
        "load_batch_id": "LOAD_SYNTH0000001",
        "approved_manifest": [
            {
                "filename": "synth.xlsx", "relative_path": "data/raw/remitter/synth.xlsx",
                "sha256": sha, "size_bytes": 123, "period": "2024-06", "banner_period": "2024-06",
                "pct_format_convention": "TEXT_PCT_STRING_0_100", "primary_sheet_name": "Sheet1",
                "has_udir_columns": False, "validation_status": "VALID_WITH_QUALITY_FLAGS",
            }
        ],
        "ext_by_period": {"2024-06": {"selected_worksheet": "Sheet1", "row1_banner_text": "Synth Jun'24"}},
        "dim_calendar": [
            {
                "calendar_month_id": 202406, "month_label": "2024-06", "month_start_date": "2024-06-01",
                "year_num": 2024, "month_num": 6, "quarter_num": 2, "days_in_month": 30,
                "month_seq": 6, "remitter_data_status": "AVAILABLE", "streak_group_id": 1,
            }
        ],
        "dim_member": [
            {
                "member_id": mid, "identity_seed": "Fictional Bank Alpha", "canonical_name": "Fictional Bank Alpha",
                "member_type": "COMMERCIAL_BANK", "is_bank": 1, "identity_status": "APPROVED",
                "effective_from": None, "effective_to": None, "amalgamation_effective_date": None,
                "second_schedule_notification_date": None, "evidence_ref": "Synth Doc",
                "evidence_url": "https://example.invalid", "retrieved_date": "2099-01-01",
            }
        ],
        "map_member_alias": [
            {
                "raw_name_exact": "Fictional Bank Alpha", "normalized_name_candidate": "Fictional Bank Alpha",
                "member_id": mid, "match_method": "EXACT", "verification_status": "APPROVED",
                "valid_from": "2024-01", "valid_to": "2024-12", "reason": "Exact", "evidence_ref": "Synth Doc",
            }
        ],
        "stg_source_all": [
            {
                "source_sha256": sha, "verified_period": "2024-06", "excel_row_num": 3,
                "raw_member_name": "Fictional Bank Alpha", "normalized_name_candidate": "Fictional Bank Alpha",
                "canonical_member_id": mid, "is_bank_at_period": 1, "classification_status": "VERIFIED_BANK",
                "analytical_eligibility_all_members": "ELIGIBLE", "analytical_eligibility_banks_only": "ELIGIBLE",
                "exclusion_reason": "NONE", "exclusion_decision_ref": None,
                "raw_values": {"sr_no": {"ooxml_type": "s", "resolved_value": "1", "number_format": "@"}},
            }
        ],
        "fact_all": [
            {
                "source_sha256": sha, "verified_period": "2024-06", "canonical_member_id": mid,
                "payment_role": "REMITTER", "is_bank_at_period": 1, "classification_status": "VERIFIED_BANK",
                "analytical_eligibility_banks_only": "ELIGIBLE", "analytical_eligibility_all_members": "ELIGIBLE",
                "reported_rank": 1, "total_volume_mn": "12.345678",
                "approved_rate": "0.950000000000", "bd_rate": "0.040000000000", "td_rate": "0.010000000000",
                "debit_rev_count_mn": None, "debit_rev_success_rate": None,
                "udir_auto_update_sr": None, "udir_refund_sr": None,
                "pct_sum_check": "1.000000000000", "raw_member_name": "Fictional Bank Alpha",
                "has_dq_warning": False, "missing_value_flags": {"debit_rev_count_mn": "SENTINEL_HYPHEN"},
            }
        ],
        "dq_exceptions": [],
    }


def test_mapping_decimal_null_and_fk_order() -> None:
    bundle = _make_synth_bundle()
    dims = build_insert_tuples(bundle)
    assert dims["map_member_alias"][0][5] == "2024-01-01"
    assert dims["map_member_alias"][0][6] == "2024-12-31"

    conn = _FakeConn()
    res = execute_transactional_load(conn, bundle)
    assert res["load_status"] == "INITIAL_LOAD_COMMITTED"
    assert conn.committed is True
    assert conn.insert_order == [
        "meta_source_file", "dim_calendar", "dim_member", "map_member_alias",
        "stg_remitter_raw", "fact_member_monthly_perf", "dq_exceptions",
    ]
    fact = conn.tables["fact_member_monthly_perf"][0]
    assert isinstance(fact[9], Decimal) and fact[9] == Decimal("12.345678")
    assert fact[13] is None  # NULL preserved!


def test_rollback_on_failure_and_idempotent_rerun_and_conflict() -> None:
    bundle = _make_synth_bundle()
    bad_conn = _FakeConn(fail_on_table="fact_member_monthly_perf")
    with pytest.raises(LoaderError, match="rolled back"):
        execute_transactional_load(bad_conn, bundle)
    assert bad_conn.rolled_back is True
    assert bad_conn.committed is False
    assert all(len(v) == 0 for v in bad_conn.tables.values())

    # Successful load followed by identical idempotent rerun
    ok_conn = _FakeConn()
    r1 = execute_transactional_load(ok_conn, bundle)
    assert r1["load_status"] == "INITIAL_LOAD_COMMITTED"
    r2 = execute_transactional_load(ok_conn, bundle)
    assert r2["load_status"] == "IDEMPOTENT_ALREADY_LOADED"
    assert r2["content_verified_identical"] is True

    # Mutate one Decimal value in bundle -> SAME row count, DIFFERENT content -> MUST raise conflict!
    mutated = _make_synth_bundle()
    mutated["fact_all"][0]["total_volume_mn"] = "99.999999"
    with pytest.raises(LoaderError, match="EXISTING_DATA_CONFLICT"):
        execute_transactional_load(ok_conn, mutated)

    # Partial table state -> MUST refuse without truncating!
    partial = _FakeConn()
    partial.tables["meta_source_file"].append(("x",))
    with pytest.raises(LoaderError, match="PARTIAL_OR_CONFLICTING_DATA"):
        execute_transactional_load(partial, bundle)


def test_missing_artifact_and_invalid_validation_status_blocked(tmp_path: Path) -> None:
    val_dir = tmp_path / "val"
    val_dir.mkdir()
    (val_dir / "validation_report.json").write_text(
        json.dumps({"batch_status": "VALIDATION_FAILED_BLOCKED", "critical_rules_failed": 1}),
        encoding="utf-8",
    )
    with pytest.raises(LoaderError, match="validation status invalid"):
        load_and_verify_bundle(
            project_root=tmp_path, validated_dir=val_dir, extract_dir=tmp_path,
            manifest_path=tmp_path / "m.json", baseline_path=tmp_path / "b.json",
            exceptions_path=tmp_path / "e.json", policy_path=tmp_path / "p.json",
            identity_config_path=tmp_path / "i.json",
        )


def test_tampered_artifact_hash_and_nonempty_backtest_blocked(tmp_path: Path) -> None:
    val_dir = tmp_path / "val"
    val_dir.mkdir()
    names = [f"a{i}.jsonl" for i in range(8)]
    hashes = {}
    for n in names:
        fp = val_dir / n
        fp.write_text('{"k": 1}\n', encoding="utf-8")
        hashes[n] = compute_sha256(fp)
    # Tamper one artifact after hash recording
    (val_dir / "a0.jsonl").write_text('{"k": 2}\n', encoding="utf-8")
    (val_dir / "validation_report.json").write_text(
        json.dumps({
            "batch_status": "VALIDATED_OFFLINE_LOAD_CANDIDATE",
            "critical_rules_failed": 0,
            "artifact_sha256": hashes,
        }),
        encoding="utf-8",
    )
    with pytest.raises(LoaderError, match="Validated artifact hash mismatch: a0.jsonl"):
        load_and_verify_bundle(
            project_root=tmp_path, validated_dir=val_dir, extract_dir=tmp_path,
            manifest_path=tmp_path / "m.json", baseline_path=tmp_path / "b.json",
            exceptions_path=tmp_path / "e.json", policy_path=tmp_path / "p.json",
            identity_config_path=tmp_path / "i.json",
        )

    # Non-empty bt_runs must block load without touching any table
    bundle = _make_synth_bundle()
    conn = _FakeConn()
    conn.tables["bt_runs"].append(("existing_run",))
    with pytest.raises(LoaderError, match="Unexpected rows present in backtest tables"):
        execute_transactional_load(conn, bundle)
    assert conn.rolled_back is True
    assert conn.committed is False


def test_idempotent_check_ignores_sql_row_order_permutation() -> None:
    """Guards against Task 018 SQL ORDER BY vs Python sorted() false-positive conflict."""
    bundle = _make_synth_bundle()
    mid = bundle["dim_member"][0]["member_id"]
    # Add a second alias with None valid_from to exercise NULL vs date ordering
    bundle["map_member_alias"].append({
        "raw_name_exact": "Fictional Bank Alpha Alt",
        "normalized_name_candidate": "Fictional Bank Alpha Alt",
        "member_id": mid,
        "match_method": "EXACT",
        "verification_status": "APPROVED",
        "valid_from": None,
        "valid_to": None,
        "reason": "Alt exact",
        "evidence_ref": "Synth Doc",
    })
    conn = _FakeConn()
    r1 = execute_transactional_load(conn, bundle)
    assert r1["load_status"] == "INITIAL_LOAD_COMMITTED"

    # Reverse the stored DB rows to simulate a different SQL scan/sort order
    conn.tables["map_member_alias"].reverse()
    r2 = execute_transactional_load(conn, bundle)
    assert r2["load_status"] == "IDEMPOTENT_ALREADY_LOADED"
    assert r2["content_verified_identical"] is True

