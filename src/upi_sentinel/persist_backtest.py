"""Transactional, idempotent MySQL 8.4 LTS loader for audited backtest results (Task 023).

Guarantees:
- Verifies all 4 upstream pinned hashes, retrospective release-lock hashes,
  manifest bundle SHA-256, per-run SHA-256s, and live view input_snapshot_sha256.
- Rejects ANY post-hoc diagnostic or unapproved run_label (allows ONLY the 8
  official pre-specified evaluation configurations).
- Exact `Decimal` quantization (`ROUND_HALF_UP` to DDL `DECIMAL(18,8)` / `DECIMAL(14,6)`)
  and SQL `NULL` preservation for unobservable outcomes.
- Single `autocommit=False` transaction; rolls back completely on ANY failure.
- Content-level `Counter`-based idempotent rerun check (zero writes on identical rerun).
- NO DDL, NO `INSERT IGNORE`, NO `REPLACE`, NO disabling FKs or strict SQL mode, NO `root`.
- Random/hindsight references are NOT inserted as fake operational selections.
"""

from __future__ import annotations

import json
from collections import Counter
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Mapping

from upi_sentinel.backtest import deterministic_payload_hash

OFFICIAL_RUN_SELECTION_COUNTS: dict[str, int] = {
    "PRIMARY_22M_LAG1": 660,
    "SA1_K3": 396,
    "SA1_K10": 1320,
    "SA2_ALL_MEMBERS": 660,
    "SA3_LAG2_PAIRED_21M": 630,
    "SA3_LAG2_JUN2026_STANDALONE": 30,
    "SA4_MEDIAN_BENCH": 660,
    "SA5_ROUND_2DP_PCT": 660,
}
OFFICIAL_RUN_ORDER = tuple(OFFICIAL_RUN_SELECTION_COUNTS.keys())
SCORE_QUANT = Decimal("0.00000001")   # DECIMAL(18, 8)
COUNT_QUANT = Decimal("0.000001")     # DECIMAL(14, 6)
OFFICIAL_STRATEGIES = frozenset({"S1", "S2", "S3", "S4", "S5", "S6"})


class BacktestPersistError(RuntimeError):
    """Sanitized persistence error (never exposes passwords or secrets)."""


def _period_to_id(lbl: str) -> int:
    s = str(lbl).strip()
    return int(s[:4]) * 100 + int(s[5:7])


def _q_score(val: str | None) -> Decimal | None:
    if val is None:
        return None
    return Decimal(str(val)).quantize(SCORE_QUANT, rounding=ROUND_HALF_UP)


def _q_count(val: str | None) -> Decimal | None:
    if val is None:
        return None
    return Decimal(str(val)).quantize(COUNT_QUANT, rounding=ROUND_HALF_UP)


def _build_notes(manifest: Mapping[str, Any], run_label: str, run_payload: Mapping[str, Any]) -> str:
    lk = manifest["release_lock_sha256"]
    sa5 = run_payload["sa5_diagnostics"]
    rhash = manifest["run_payload_sha256"][run_label]
    note = (
        f"mv={manifest['methodology_version']};"
        f"lock={manifest['lock_type']};"
        f"cfg={lk['backtest_config'][:12]};"
        f"bp={lk['backtest_py'][:12]};"
        f"rp={lk['run_backtest_py'][:12]};"
        f"snap={manifest['input_snapshot_sha256'][:12]};"
        f"sa5={sa5['sa5_status']};"
        f"mod={sa5['modified_rows']};"
        f"rhash={rhash[:12]}"
    )
    if len(note) > 500:
        raise BacktestPersistError(f"bt_runs.notes exceeds VARCHAR(500): len={len(note)}")
    return note


def load_and_verify_backtest_bundle(
    *,
    artifact_dir: Path,
    expected_bundle_sha256: str,
    expected_snapshot_sha256: str,
    live_snapshot_sha256: str,
    verified_upstream_hashes: Mapping[str, str],
    verified_release_lock_hashes: Mapping[str, str],
    official_counts: Mapping[str, int] = OFFICIAL_RUN_SELECTION_COUNTS,
) -> dict[str, Any]:
    """Fail-closed validation of audited artifacts, hashes, snapshot & run allowlist."""
    man_path = artifact_dir / "backtest_manifest.json"
    if not man_path.is_file():
        raise BacktestPersistError(f"Missing backtest_manifest.json in {artifact_dir.name}")
    manifest = json.loads(man_path.read_text(encoding="utf-8"))

    if manifest.get("lock_type") != "RETROSPECTIVE_RELEASE_INTEGRITY_LOCK":
        raise BacktestPersistError(f"Unexpected lock_type: {manifest.get('lock_type')!r}")
    if manifest.get("methodology_version") != "1.1-frozen":
        raise BacktestPersistError(f"Unexpected methodology_version: {manifest.get('methodology_version')!r}")

    if dict(manifest.get("pinned_upstream_sha256") or {}) != dict(verified_upstream_hashes):
        raise BacktestPersistError("Manifest upstream hashes do not match live pinned configs.")
    if dict(manifest.get("release_lock_sha256") or {}) != dict(verified_release_lock_hashes):
        raise BacktestPersistError("Manifest release-lock hashes do not match live code/config.")

    man_snap = str(manifest.get("input_snapshot_sha256", "")).upper()
    if man_snap != expected_snapshot_sha256.upper():
        raise BacktestPersistError("Manifest input_snapshot_sha256 does not match approved Task 022B snapshot.")
    if live_snapshot_sha256.upper() != expected_snapshot_sha256.upper():
        raise BacktestPersistError("Live MySQL analytical input snapshot differs from approved Task 022B snapshot.")

    man_bundle = str(manifest.get("bundle_payload_sha256", "")).upper()
    if man_bundle != expected_bundle_sha256.upper():
        raise BacktestPersistError("Manifest bundle_payload_sha256 does not match approved Task 022B bundle.")

    man_run_hashes = manifest.get("run_payload_sha256") or {}
    if set(man_run_hashes.keys()) != set(official_counts.keys()):
        raise BacktestPersistError(
            f"Run set mismatch or unauthorized/post-hoc run present: {sorted(man_run_hashes.keys())}"
        )

    runs: dict[str, dict[str, Any]] = {}
    for run_label in official_counts:
        if "POST_HOC" in run_label.upper():
            raise BacktestPersistError(f"Refusing to persist post-hoc diagnostic as official run: {run_label}")
        fp = artifact_dir / f"{run_label}.json"
        if not fp.is_file():
            raise BacktestPersistError(f"Missing run artifact: {fp.name}")
        data = json.loads(fp.read_text(encoding="utf-8"))
        if data.get("run_label") != run_label:
            raise BacktestPersistError(f"run_label mismatch inside {fp.name}: {data.get('run_label')!r}")
        actual_hash = deterministic_payload_hash(data)
        if actual_hash != str(man_run_hashes[run_label]).upper():
            raise BacktestPersistError(f"Run payload hash mismatch for {run_label}")
        sels = data.get("selections") or []
        if len(sels) != official_counts[run_label]:
            raise BacktestPersistError(f"{run_label}: selection count {len(sels)} != expected {official_counts[run_label]}")
        for sr in sels:
            sc = sr.get("strategy_code")
            if sc not in OFFICIAL_STRATEGIES:
                raise BacktestPersistError(f"{run_label}: disallowed non-operational strategy_code {sc!r}")
            obs_flag = int(sr["outcome_observable"])
            if obs_flag == 0:
                if sr["target_td_count_mn"] is not None or sr["target_excess_fail_mn"] is not None or sr["target_above_benchmark"] is not None:
                    raise BacktestPersistError(f"{run_label}: unobservable selection must have NULL target outcomes.")
        runs[run_label] = data

    # Recompute overall bundle payload hash independently!
    recomputed_bundle = deterministic_payload_hash({
        "runs": runs,
        "release_lock": dict(verified_release_lock_hashes),
        "input_snapshot": man_snap,
    })
    if recomputed_bundle != expected_bundle_sha256.upper():
        raise BacktestPersistError("Recomputed bundle_payload_sha256 mismatch — artifact bundle tampered.")

    return {
        "manifest": manifest,
        "runs": runs,
        "expected_run_count": len(official_counts),
        "expected_selection_count": sum(official_counts.values()),
    }


def build_bt_tuples(bundle: Mapping[str, Any]) -> tuple[list[tuple[Any, ...]], dict[str, list[tuple[Any, ...]]]]:
    """Build parameterized insert tuples for bt_runs and bt_selections."""
    manifest = bundle["manifest"]
    runs = bundle["runs"]
    run_rows: list[tuple[Any, ...]] = []
    sel_by_label: dict[str, list[tuple[Any, ...]]] = {}

    for label in sorted(runs.keys()):
        r = runs[label]
        spec = r["run_spec"]
        rhash = str(manifest["run_payload_sha256"][label]).upper()
        run_rows.append((
            label,
            spec["population_scope"],
            spec["benchmark_method"],
            int(spec["pub_lag_months"]),
            spec["precision_mode"],
            _period_to_id(spec["start_month"]),
            _period_to_id(spec["end_month"]),
            None,  # random_seed is NULL because RANDOM_REF is exact analytical
            rhash,
            _build_notes(manifest, label, r),
        ))
        s_rows: list[tuple[Any, ...]] = []
        for sr in r["selections"]:
            s_rows.append((
                sr["strategy_code"],
                int(sr["k_capacity"]),
                _period_to_id(sr["decision_month_label"]),
                _period_to_id(sr["target_month_label"]),
                sr["member_id"],
                int(sr["strategy_rank"]),
                _q_score(sr["selection_score"]),
                int(sr["tie_broken_flag"]),
                int(sr["outcome_observable"]),
                _q_count(sr["target_td_count_mn"]),
                _q_count(sr["target_excess_fail_mn"]),
                None if sr["target_above_benchmark"] is None else int(sr["target_above_benchmark"]),
            ))
        sel_by_label[label] = s_rows

    return run_rows, sel_by_label


def _verify_existing_bt_content(
    cur: Any,
    run_rows: list[tuple[Any, ...]],
    sel_by_label: Mapping[str, list[tuple[Any, ...]]],
) -> None:
    """Zero-write exact Counter content verification across bt_runs and bt_selections."""
    cur.execute(
        "SELECT run_label, population_scope, benchmark_method, pub_lag_months, rounding_mode, "
        "eval_window_start, eval_window_end, random_seed, config_hash, notes FROM bt_runs"
    )
    db_runs = Counter(cur.fetchall())
    exp_runs = Counter(run_rows)
    if db_runs != exp_runs:
        raise BacktestPersistError("EXISTING_DATA_CONFLICT: bt_runs contents differ from approved bundle.")

    cur.execute("SELECT run_id, run_label FROM bt_runs")
    id_to_label = {int(rid): str(lbl) for rid, lbl in cur.fetchall()}

    cur.execute(
        "SELECT run_id, strategy_code, k_capacity, decision_month_id, target_month_id, "
        "member_id, strategy_rank, selection_score, tie_broken_flag, outcome_observable, "
        "target_td_count_mn, target_excess_fail_mn, target_above_benchmark FROM bt_selections"
    )
    db_sels = Counter(
        (id_to_label[int(r[0])], *r[1:])
        for r in cur.fetchall()
    )
    exp_sels = Counter(
        (lbl, *row)
        for lbl, rows in sel_by_label.items()
        for row in rows
    )
    if db_sels != exp_sels:
        raise BacktestPersistError("EXISTING_DATA_CONFLICT: bt_selections contents differ from approved bundle.")


def execute_transactional_bt_load(conn: Any, bundle: Mapping[str, Any]) -> dict[str, Any]:
    """Atomically persist 8 bt_runs + 5,016 bt_selections OR verify identical idempotency."""
    if getattr(conn, "autocommit", False):
        conn.autocommit = False

    run_rows, sel_by_label = build_bt_tuples(bundle)
    exp_runs_cnt = len(run_rows)
    exp_sels_cnt = sum(len(v) for v in sel_by_label.values())

    cur = conn.cursor()
    try:
        cur.execute("SELECT @@sql_mode")
        sql_mode = str(cur.fetchone()[0] or "")
        if "STRICT_TRANS_TABLES" not in sql_mode:
            raise BacktestPersistError("Session lacks STRICT_TRANS_TABLES.")

        cur.execute(
            "SELECT TABLE_NAME, ENGINE FROM information_schema.TABLES "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME IN ('bt_runs', 'bt_selections')"
        )
        engines = {t: e for t, e in cur.fetchall()}
        for t in ("bt_runs", "bt_selections"):
            if engines.get(t) != "InnoDB":
                raise BacktestPersistError(f"Table {t!r} missing or not InnoDB.")

        cur.execute("SELECT COUNT(*) FROM bt_runs")
        cur_runs = int(cur.fetchone()[0])
        cur.execute("SELECT COUNT(*) FROM bt_selections")
        cur_sels = int(cur.fetchone()[0])

        if cur_runs == 0 and cur_sels == 0:
            cur.executemany(
                "INSERT INTO bt_runs ("
                "run_label, population_scope, benchmark_method, pub_lag_months, rounding_mode, "
                "eval_window_start, eval_window_end, random_seed, config_hash, notes"
                ") VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                run_rows,
            )
            cur.execute("SELECT run_id, run_label FROM bt_runs")
            label_to_id = {str(lbl): int(rid) for rid, lbl in cur.fetchall()}
            if len(label_to_id) != exp_runs_cnt:
                raise BacktestPersistError("Inserted bt_runs count mismatch.")

            flat_sels = [
                (label_to_id[lbl], *row)
                for lbl in sorted(sel_by_label.keys())
                for row in sel_by_label[lbl]
            ]
            cur.executemany(
                "INSERT INTO bt_selections ("
                "run_id, strategy_code, k_capacity, decision_month_id, target_month_id, "
                "member_id, strategy_rank, selection_score, tie_broken_flag, outcome_observable, "
                "target_td_count_mn, target_excess_fail_mn, target_above_benchmark"
                ") VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                flat_sels,
            )
            cur.execute("SELECT COUNT(*) FROM bt_runs")
            post_runs = int(cur.fetchone()[0])
            cur.execute("SELECT COUNT(*) FROM bt_selections")
            post_sels = int(cur.fetchone()[0])
            if post_runs != exp_runs_cnt or post_sels != exp_sels_cnt:
                raise BacktestPersistError(
                    f"Post-insert reconciliation failed: runs={post_runs}/{exp_runs_cnt}, sels={post_sels}/{exp_sels_cnt}"
                )
            conn.commit()
            return {
                "persist_status": "INITIAL_PERSIST_COMMITTED",
                "bt_runs_count": post_runs,
                "bt_selections_count": post_sels,
                "rows_inserted_this_run": post_runs + post_sels,
            }

        if cur_runs == exp_runs_cnt and cur_sels == exp_sels_cnt:
            _verify_existing_bt_content(cur, run_rows, sel_by_label)
            conn.rollback()
            return {
                "persist_status": "IDEMPOTENT_ALREADY_PERSISTED",
                "bt_runs_count": cur_runs,
                "bt_selections_count": cur_sels,
                "rows_inserted_this_run": 0,
                "content_verified_identical": True,
            }

        raise BacktestPersistError(
            f"PARTIAL_OR_CONFLICTING_DATA: existing bt_runs={cur_runs}, bt_selections={cur_sels}."
        )
    except BacktestPersistError:
        conn.rollback()
        raise
    except Exception as exc:
        conn.rollback()
        raise BacktestPersistError(f"Backtest persistence rolled back ({type(exc).__name__}): {getattr(exc, 'msg', str(exc))}") from exc
    finally:
        cur.close()
