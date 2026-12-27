"""Synthetic unit tests for Task 023 transactional backtest persistence.

NOTICE: 100% INVENTED, FICTIONAL TEST FIXTURES. Zero NPCI data or live DB writes.
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from upi_sentinel.backtest import deterministic_payload_hash
from upi_sentinel.persist_backtest import (
    BacktestPersistError,
    build_bt_tuples,
    execute_transactional_bt_load,
    load_and_verify_backtest_bundle,
)


class _FakeBtCursor:
    def __init__(self, conn: "_FakeBtConn") -> None:
        self.conn = conn
        self._last: list[tuple[Any, ...]] = []

    def execute(self, sql: str, params: Any = None) -> None:
        s = " ".join(sql.split())
        if s == "SELECT @@sql_mode":
            self._last = [(self.conn.sql_mode,)]
        elif "information_schema.TABLES" in s:
            self._last = [("bt_runs", "InnoDB"), ("bt_selections", "InnoDB")]
        elif s == "SELECT COUNT(*) FROM bt_runs":
            self._last = [(len(self.conn.runs),)]
        elif s == "SELECT COUNT(*) FROM bt_selections":
            self._last = [(len(self.conn.sels),)]
        elif s == "SELECT run_id, run_label FROM bt_runs":
            self._last = [(i + 1, r[0]) for i, r in enumerate(self.conn.runs)]
        elif "FROM bt_runs" in s:
            self._last = list(self.conn.runs)
        elif "FROM bt_selections" in s:
            self._last = list(self.conn.sels)
        else:
            raise AssertionError(f"Unhandled SQL: {s}")

    def executemany(self, sql: str, seq: list[tuple[Any, ...]]) -> None:
        if "INSERT INTO bt_runs" in sql:
            if self.conn.fail_on == "bt_runs":
                raise RuntimeError("Simulated unique key failure on bt_runs")
            self.conn.runs.extend(seq)
        elif "INSERT INTO bt_selections" in sql:
            if self.conn.fail_on == "bt_selections":
                raise RuntimeError("Simulated FK failure on bt_selections")
            self.conn.sels.extend(seq)
        else:
            raise AssertionError(f"Unhandled executemany: {sql}")

    def fetchone(self) -> tuple[Any, ...]:
        return self._last[0]

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._last)

    def close(self) -> None:
        pass


class _FakeBtConn:
    def __init__(self, *, fail_on: str | None = None) -> None:
        self.autocommit = False
        self.sql_mode = "STRICT_TRANS_TABLES"
        self.fail_on = fail_on
        self.committed = False
        self.rolled_back = False
        self.runs: list[tuple[Any, ...]] = []
        self.sels: list[tuple[Any, ...]] = []
        self._snap_runs: list[tuple[Any, ...]] = []
        self._snap_sels: list[tuple[Any, ...]] = []

    def cursor(self) -> _FakeBtCursor:
        return _FakeBtCursor(self)

    def commit(self) -> None:
        self.committed = True
        self._snap_runs = list(self.runs)
        self._snap_sels = list(self.sels)

    def rollback(self) -> None:
        self.rolled_back = True
        self.runs = list(self._snap_runs)
        self.sels = list(self._snap_sels)


def _synth_artifact_dir(tmp_path: Path, *, run_label: str = "SYNTH_PRIMARY") -> tuple[Path, str, str, dict[str, str], dict[str, str]]:
    art = tmp_path / "art"
    art.mkdir(parents=True)
    up = {"acquisition_manifest": "A" * 64}
    lk = {"backtest_config": "B" * 64, "backtest_py": "C" * 64, "run_backtest_py": "D" * 64}
    snap = "E" * 64
    run_obj = {
        "run_label": run_label,
        "run_spec": {
            "population_scope": "BANKS_ONLY",
            "benchmark_method": "VOL_WEIGHTED_TD",
            "pub_lag_months": 1,
            "precision_mode": "NATIVE",
            "start_month": "2024-07",
            "end_month": "2024-07",
        },
        "sa5_diagnostics": {"sa5_status": "NOT_APPLICABLE", "modified_rows": 0},
        "selections": [
            {
                "strategy_code": "S5", "k_capacity": 2, "decision_month_label": "2024-06",
                "target_month_label": "2024-07", "member_id": "MBR_00000000000A", "strategy_rank": 1,
                "selection_score": "12.345678905", "tie_broken_flag": 0, "outcome_observable": 1,
                "target_td_count_mn": "1.2345678", "target_excess_fail_mn": "0.5555555", "target_above_benchmark": 1,
            },
            {
                "strategy_code": "S5", "k_capacity": 2, "decision_month_label": "2024-06",
                "target_month_label": "2024-07", "member_id": "MBR_00000000000B", "strategy_rank": 2,
                "selection_score": "5.000000000", "tie_broken_flag": 1, "outcome_observable": 0,
                "target_td_count_mn": None, "target_excess_fail_mn": None, "target_above_benchmark": None,
            },
        ],
    }
    rhash = deterministic_payload_hash(run_obj)
    bhash = deterministic_payload_hash({"runs": {run_label: run_obj}, "release_lock": lk, "input_snapshot": snap})
    (art / f"{run_label}.json").write_text(json.dumps(run_obj), encoding="utf-8")
    man = {
        "methodology_version": "1.1-frozen",
        "lock_type": "RETROSPECTIVE_RELEASE_INTEGRITY_LOCK",
        "pinned_upstream_sha256": up,
        "release_lock_sha256": lk,
        "input_snapshot_sha256": snap,
        "bundle_payload_sha256": bhash,
        "run_payload_sha256": {run_label: rhash},
    }
    (art / "backtest_manifest.json").write_text(json.dumps(man), encoding="utf-8")
    return art, bhash, snap, up, lk


def test_persist_success_decimal_null_rollback_idempotent_and_conflict(tmp_path: Path) -> None:
    art, bhash, snap, up, lk = _synth_artifact_dir(tmp_path)
    bundle = load_and_verify_backtest_bundle(
        artifact_dir=art, expected_bundle_sha256=bhash, expected_snapshot_sha256=snap,
        live_snapshot_sha256=snap, verified_upstream_hashes=up, verified_release_lock_hashes=lk,
        official_counts={"SYNTH_PRIMARY": 2},
    )
    run_rows, sel_map = build_bt_tuples(bundle)
    assert len(run_rows) == 1 and len(run_rows[0][9]) <= 500
    s0, s1 = sel_map["SYNTH_PRIMARY"]
    # Exact ROUND_HALF_UP quantization to DECIMAL(18,8) / DECIMAL(14,6) + NULL preservation!
    assert s0[6] == Decimal("12.34567891")
    assert s0[9] == Decimal("1.234568")
    assert s0[10] == Decimal("0.555556")
    assert s1[9] is None and s1[10] is None and s1[11] is None

    # Rollback on partial failure (bt_selections fails -> bt_runs rolled back to 0!)
    bad_conn = _FakeBtConn(fail_on="bt_selections")
    with pytest.raises(BacktestPersistError, match="rolled back"):
        execute_transactional_bt_load(bad_conn, bundle)
    assert bad_conn.rolled_back is True and bad_conn.committed is False
    assert len(bad_conn.runs) == 0 and len(bad_conn.sels) == 0

    # Successful commit + idempotent rerun (even when SQL rows are reversed!)
    ok_conn = _FakeBtConn()
    r1 = execute_transactional_bt_load(ok_conn, bundle)
    assert r1["persist_status"] == "INITIAL_PERSIST_COMMITTED"
    assert r1["rows_inserted_this_run"] == 3
    ok_conn.sels.reverse()
    r2 = execute_transactional_bt_load(ok_conn, bundle)
    assert r2["persist_status"] == "IDEMPOTENT_ALREADY_PERSISTED"
    assert r2["rows_inserted_this_run"] == 0
    assert r2["content_verified_identical"] is True

    # Conflicting existing data (same row count, mutated score) -> refused!
    mut_bundle = dict(bundle)
    mut_runs = json.loads(json.dumps(bundle["runs"]))
    mut_runs["SYNTH_PRIMARY"]["selections"][0]["selection_score"] = "99.00000000"
    mut_bundle["runs"] = mut_runs
    with pytest.raises(BacktestPersistError, match="EXISTING_DATA_CONFLICT"):
        execute_transactional_bt_load(ok_conn, mut_bundle)

    # Partial table state -> refused!
    partial = _FakeBtConn()
    partial.runs.append(("x",))
    with pytest.raises(BacktestPersistError, match="PARTIAL_OR_CONFLICTING_DATA"):
        execute_transactional_bt_load(partial, bundle)


def test_tampered_artifact_bad_lock_bad_snapshot_and_post_hoc_rejected(tmp_path: Path) -> None:
    art, bhash, snap, up, lk = _synth_artifact_dir(tmp_path)

    # Bad live snapshot
    with pytest.raises(BacktestPersistError, match="Live MySQL analytical input snapshot differs"):
        load_and_verify_backtest_bundle(
            artifact_dir=art, expected_bundle_sha256=bhash, expected_snapshot_sha256=snap,
            live_snapshot_sha256="F" * 64, verified_upstream_hashes=up, verified_release_lock_hashes=lk,
            official_counts={"SYNTH_PRIMARY": 2},
        )

    # Bad release lock hash
    with pytest.raises(BacktestPersistError, match="release-lock hashes do not match"):
        load_and_verify_backtest_bundle(
            artifact_dir=art, expected_bundle_sha256=bhash, expected_snapshot_sha256=snap,
            live_snapshot_sha256=snap, verified_upstream_hashes=up,
            verified_release_lock_hashes={**lk, "backtest_py": "0" * 64},
            official_counts={"SYNTH_PRIMARY": 2},
        )

    # Tampered artifact JSON
    p = art / "SYNTH_PRIMARY.json"
    tampered = json.loads(p.read_text("utf-8"))
    tampered["selections"][0]["strategy_rank"] = 9
    p.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(BacktestPersistError, match="Run payload hash mismatch"):
        load_and_verify_backtest_bundle(
            artifact_dir=art, expected_bundle_sha256=bhash, expected_snapshot_sha256=snap,
            live_snapshot_sha256=snap, verified_upstream_hashes=up, verified_release_lock_hashes=lk,
            official_counts={"SYNTH_PRIMARY": 2},
        )

    # Post-hoc diagnostic label explicitly rejected even if hashes match!
    art2, bhash2, snap2, up2, lk2 = _synth_artifact_dir(tmp_path / "ph", run_label="POST_HOC_NO_OUTLIER")
    with pytest.raises(BacktestPersistError, match="post-hoc diagnostic"):
        load_and_verify_backtest_bundle(
            artifact_dir=art2, expected_bundle_sha256=bhash2, expected_snapshot_sha256=snap2,
            live_snapshot_sha256=snap2, verified_upstream_hashes=up2, verified_release_lock_hashes=lk2,
            official_counts={"POST_HOC_NO_OUTLIER": 2},
        )
