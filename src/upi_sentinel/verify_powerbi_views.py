"""Read-only parity validator for Phase 7A Power BI views (Task 024).

- Executes the exact SELECT bodies extracted from `sql/05_powerbi_views.sql`
  WITHOUT running any CREATE VIEW / DDL / DML!
- Verifies live `input_snapshot_sha256` matches approved Task 022B snapshot
  before validating dashboard refresh readiness.
- Compares every monthly strategy metric (924 rows) and reference metric
  (154 rows) against the audited Task 022B Python JSON artifacts and reports
  exact maximum absolute numerical differences.
- Strictly read-only (rolled back; refuses `root`).
"""

from __future__ import annotations

import json
import re
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

import mysql.connector

from upi_sentinel.run_backtest import load_views_readonly, verify_pinned_hashes
from upi_sentinel.run_persist_backtest import APPROVED_SNAPSHOT_SHA256
from upi_sentinel.verify_mysql_schema import _cfg, _load_dotenv

ROOT = Path(__file__).resolve().parents[2]
SQL_FILE = ROOT / "sql" / "05_powerbi_views.sql"
ART_DIR = ROOT / "data" / "intermediate" / "backtest_results_v2_run1"


def _extract_view_select(sql_text: str, view_name: str) -> str:
    pat = re.compile(
        rf"CREATE\s+OR\s+REPLACE\s+VIEW\s+{re.escape(view_name)}\s+AS\s*(.*?);",
        re.S | re.I,
    )
    m = pat.search(sql_text)
    if not m:
        raise RuntimeError(f"View definition not found for {view_name}")
    return m.group(1).strip()


def _d(v: Any) -> Decimal | None:
    if v is None:
        return None
    return Decimal(str(v))


def _update_max(diffs: dict[str, Decimal], key: str, sql_v: Any, py_v: Any) -> None:
    a, b = _d(sql_v), _d(py_v)
    if (a is None) != (b is None):
        raise RuntimeError(f"NULL parity mismatch on {key}: sql={a!r}, py={b!r}")
    if a is None or b is None:
        return
    ad = abs(a - b)
    if key not in diffs or ad > diffs[key]:
        diffs[key] = ad


def main() -> int:
    # 1. Pre-refresh snapshot guard
    verify_pinned_hashes(ROOT, check_release_lock=True)
    _, _, _, live_snap = load_views_readonly(ROOT)
    if live_snap != APPROVED_SNAPSHOT_SHA256:
        raise RuntimeError("INPUT_SNAPSHOT_MISMATCH: live DB facts differ from approved backtest snapshot!")

    sql_text = SQL_FILE.read_text(encoding="utf-8")
    q_sel = _extract_view_select(sql_text, "vw_bt_selections_detail")
    q_ref = _extract_view_select(sql_text, "vw_bt_monthly_references")
    q_eval = _extract_view_select(sql_text, "vw_bt_monthly_eval_summary")
    # Substitute internal view reference inside vw_bt_monthly_eval_summary with inline CTE/subquery (NO DDL!)
    q_eval_ro = q_eval.replace("FROM bt_selections AS s\n    INNER JOIN vw_bt_monthly_references AS ref",
                               f"FROM bt_selections AS s\n    INNER JOIN ({q_ref}) AS ref")

    # 2. Load audited Python JSONs
    run_names = [
        "PRIMARY_22M_LAG1", "SA1_K3", "SA1_K10", "SA2_ALL_MEMBERS",
        "SA3_LAG2_PAIRED_21M", "SA3_LAG2_JUN2026_STANDALONE",
        "SA4_MEDIAN_BENCH", "SA5_ROUND_2DP_PCT",
    ]
    py_ref: dict[tuple[str, str], dict[str, Any]] = {}
    py_eval: dict[tuple[str, str, str], dict[str, Any]] = {}
    for rn in run_names:
        data = json.loads((ART_DIR / f"{rn}.json").read_text(encoding="utf-8"))
        for m in data["monthly_results"]:
            ml = m["target_month_label"]
            py_ref[(rn, ml)] = m
            for sc, sv in m["strategies"].items():
                py_eval[(rn, ml, sc)] = sv

    env = _load_dotenv(ROOT / ".env")
    etl_user = _cfg(env, "MYSQL_USER")
    if not etl_user or etl_user.lower() == "root":
        raise RuntimeError("Refusing to run parity check as root.")

    conn = mysql.connector.connect(
        host=_cfg(env, "MYSQL_HOST", "127.0.0.1"),
        port=int(_cfg(env, "MYSQL_PORT", "3306")),
        database=_cfg(env, "MYSQL_DATABASE", "upi_sentinel"),
        user=etl_user,
        password=_cfg(env, "MYSQL_PASSWORD"),
        charset="utf8mb4",
        autocommit=False,
    )
    try:
        cur = conn.cursor(dictionary=True)

        # View 1: selections detail
        cur.execute(q_sel)
        sel_rows = cur.fetchall()

        # View 2: monthly references
        cur.execute(q_ref)
        ref_rows = cur.fetchall()

        # View 3: monthly eval summary (read-only expanded query)
        cur.execute(q_eval_ro)
        eval_rows = cur.fetchall()

        conn.rollback()
    finally:
        conn.close()

    # Check exact row counts
    if len(sel_rows) != 5016:
        raise RuntimeError(f"vw_bt_selections_detail expected 5016, got {len(sel_rows)}")
    if len(ref_rows) != 154:
        raise RuntimeError(f"vw_bt_monthly_references expected 154, got {len(ref_rows)}")
    if len(eval_rows) != 924:
        raise RuntimeError(f"vw_bt_monthly_eval_summary expected 924, got {len(eval_rows)}")

    # Compare every reference metric
    ref_diffs: dict[str, Decimal] = {}
    for r in ref_rows:
        key = (r["run_label"], r["target_month_label"])
        pm = py_ref[key]
        if int(r["eligible_pool_count"]) != int(pm["eligible_pool_count"]):
            raise RuntimeError(f"eligible_pool_count mismatch at {key}")
        _update_max(ref_diffs, "benchmark_td_rate", r["benchmark_td_rate"], pm["benchmark_td_rate"])
        _update_max(ref_diffs, "total_volume_mn", r["total_volume_mn"], pm["total_volume_mn"])
        _update_max(ref_diffs, "total_td_burden_mn", r["total_td_burden_mn"], pm["total_td_burden_mn"])
        _update_max(ref_diffs, "total_excess_td_mn", r["total_excess_td_mn"], pm["total_excess_td_mn"])
        _update_max(ref_diffs, "unselectable_entrant_excess_share", r["unselectable_entrant_excess_share"], pm["unselectable_entrant_excess_share"])
        _update_max(ref_diffs, "hindsight_global_obs_excess_cov", r["hindsight_global_obs_excess_cov"], pm["hindsight_global_obs_excess_cov"])
        _update_max(ref_diffs, "hindsight_eligible_obs_excess_cov", r["hindsight_eligible_obs_excess_cov"], pm["hindsight_eligible_obs_excess_cov"])
        _update_max(ref_diffs, "random_ref_obs_excess_cov", r["random_ref_obs_excess_cov"], pm["random_ref_obs_excess_cov"])

    # Compare every monthly strategy metric
    eval_diffs: dict[str, Decimal] = {}
    for r in eval_rows:
        key = (r["run_label"], r["target_month_label"], r["strategy_code"])
        pm = py_eval[key]
        for col in (
            "obs_excess_coverage", "eligible_excess_coverage", "obs_td_coverage",
            "observability", "precision_obs", "precision_lower", "precision_upper", "turnover",
        ):
            _update_max(eval_diffs, col, r[col], pm[col])
        if int(r["hits"]) != int(pm["hits"]):
            raise RuntimeError(f"hits mismatch at {key}")
        if int(r["observable_count"]) != int(pm["observable_count"]):
            raise RuntimeError(f"observable_count mismatch at {key}")

    # Enforce strict tolerance (< 1e-9 on coverage/rates, < 1e-5 on millions)
    for k, d in {**ref_diffs, **eval_diffs}.items():
        tol = Decimal("1E-5") if k.endswith("_mn") else Decimal("1E-9")
        if d > tol:
            raise RuntimeError(f"Parity tolerance exceeded on {k}: max_abs_diff={d} > {tol}")

    # Summarize primary S1-S6 mean obs_excess_coverage from SQL view output
    prim_means = {}
    for sc in ("S1", "S2", "S3", "S4", "S5", "S6"):
        vals = [Decimal(str(r["obs_excess_coverage"])) for r in eval_rows if r["run_label"] == "PRIMARY_22M_LAG1" and r["strategy_code"] == sc]
        prim_means[sc] = str((sum(vals) / Decimal(len(vals))).quantize(Decimal("0.0001")))

    out = {
        "input_snapshot_sha256_match": True,
        "ddl_executed": False,
        "row_counts": {
            "vw_bt_selections_detail": len(sel_rows),
            "vw_bt_monthly_references": len(ref_rows),
            "vw_bt_monthly_eval_summary": len(eval_rows),
        },
        "ref_max_abs_diff": {k: format(v, "e") for k, v in sorted(ref_diffs.items())},
        "eval_max_abs_diff": {k: format(v, "e") for k, v in sorted(eval_diffs.items())},
        "primary_sql_means_obs_excess_cov": prim_means,
    }
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
