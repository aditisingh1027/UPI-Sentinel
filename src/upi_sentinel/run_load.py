"""CLI entry point for Phase 4C transactional MySQL data loading & RO view verification.

Usage (from project root using .venv):
    $env:PYTHONPATH = "src"
    & ".\\.venv\\Scripts\\python.exe" -m upi_sentinel.run_load
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import mysql.connector
from mysql.connector import Error as MySQLError

from upi_sentinel.load_mysql import (
    LoaderError,
    execute_transactional_load,
    load_and_verify_bundle,
)
from upi_sentinel.verify_mysql_schema import _cfg, _load_dotenv


def _default_project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def verify_views_as_ro(root: Path) -> dict[str, Any]:
    """Verify semantics & read-only enforcement of all 4 approved views using upi_sentinel_ro."""
    env = _load_dotenv(root / ".env")
    host = _cfg(env, "MYSQL_HOST", "127.0.0.1")
    port = int(_cfg(env, "MYSQL_PORT", "3306"))
    db = _cfg(env, "MYSQL_DATABASE", "upi_sentinel")
    ro_user = _cfg(env, "MYSQL_RO_USER")
    ro_pw = _cfg(env, "MYSQL_RO_PASSWORD")
    if not ro_user or not ro_pw or "REPLACE_WITH" in ro_pw:
        return {"status": "SKIPPED_NO_RO_CREDS"}
    if ro_user.lower() == "root":
        raise LoaderError("Refusing to verify views with 'root'.")

    conn = mysql.connector.connect(host=host, port=port, database=db, user=ro_user, password=ro_pw, charset="utf8mb4")
    try:
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*), SUM(CASE WHEN is_bank_at_period != 1 OR obs_eligible_banks_only != 1 THEN 1 ELSE 0 END) FROM vw_verified_bank_observations")
        bank_cnt, bank_bad = cur.fetchone()
        cur.execute("SELECT COUNT(*), SUM(CASE WHEN is_bank_at_period = 1 THEN 1 ELSE 0 END), SUM(CASE WHEN is_bank_at_period = 0 THEN 1 ELSE 0 END) FROM vw_verified_all_member_observations")
        all_cnt, all_banks, all_nonbanks = cur.fetchone()
        cur.execute(
            "SELECT COUNT(*), SUM(CASE WHEN remitter_data_status='AVAILABLE' THEN 1 ELSE 0 END), "
            "SUM(CASE WHEN remitter_data_status='MISSING_REPORT' THEN 1 ELSE 0 END), "
            "SUM(staging_row_count), SUM(excluded_row_count), SUM(verified_bank_fact_count), "
            "SUM(verified_nonbank_fact_count), SUM(all_member_fact_count) "
            "FROM vw_monthly_source_coverage"
        )
        cov = cur.fetchone()
        cur.execute("SELECT SUM(event_count) FROM vw_dq_and_exclusion_summary")
        dq_sum = cur.fetchone()[0]

        base_denied = False
        try:
            cur.execute("SELECT COUNT(*) FROM fact_member_monthly_perf")
            cur.fetchall()
        except MySQLError:
            base_denied = True

        write_denied = False
        try:
            cur.execute("DELETE FROM fact_member_monthly_perf WHERE 1 = 0")
        except MySQLError:
            write_denied = True

        return {
            "status": "OK",
            "vw_verified_bank_observations": int(bank_cnt),
            "vw_verified_bank_invalid_rows": int(bank_bad or 0),
            "vw_verified_all_member_observations": int(all_cnt),
            "vw_all_member_banks": int(all_banks or 0),
            "vw_all_member_nonbanks": int(all_nonbanks or 0),
            "vw_monthly_source_coverage": {
                "total_months": int(cov[0]),
                "available_months": int(cov[1] or 0),
                "missing_months": int(cov[2] or 0),
                "sum_staging": int(cov[3] or 0),
                "sum_excluded": int(cov[4] or 0),
                "sum_bank_facts": int(cov[5] or 0),
                "sum_nonbank_facts": int(cov[6] or 0),
                "sum_all_member_facts": int(cov[7] or 0),
            },
            "vw_dq_and_exclusion_summary_total": int(dq_sum or 0),
            "base_table_select_denied": base_denied,
            "dml_write_denied": write_denied,
        }
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Transactional idempotent loader for MySQL 8.4 LTS.")
    parser.add_argument("--project-root", type=Path, default=_default_project_root())
    parser.add_argument("--verify-views", action="store_true", help="Also verify all 4 views as upi_sentinel_ro.")
    args = parser.parse_args(argv)

    root = args.project_root.resolve()
    try:
        bundle = load_and_verify_bundle(
            project_root=root,
            validated_dir=root / "data/intermediate/validated",
            extract_dir=root / "data/intermediate/extraction",
            manifest_path=root / "docs/ACQUISITION_MANIFEST.json",
            baseline_path=root / "config/baseline_registry.json",
            exceptions_path=root / "config/transform_exceptions.json",
            policy_path=root / "config/transform_policy.json",
            identity_config_path=root / "data/intermediate/identity/entity_mapping_private.json",
        )
        env = _load_dotenv(root / ".env")
        host = _cfg(env, "MYSQL_HOST", "127.0.0.1")
        port = int(_cfg(env, "MYSQL_PORT", "3306"))
        db = _cfg(env, "MYSQL_DATABASE", "upi_sentinel")
        etl_user = _cfg(env, "MYSQL_USER")
        etl_pw = _cfg(env, "MYSQL_PASSWORD")
        if not etl_user or not etl_pw or "REPLACE_WITH" in etl_pw:
            raise LoaderError("Missing local .env credentials for upi_sentinel_etl.")
        if etl_user.lower() == "root":
            raise LoaderError("Refusing to load data using 'root' account.")

        conn = mysql.connector.connect(
            host=host, port=port, database=db, user=etl_user, password=etl_pw,
            charset="utf8mb4", autocommit=False,
        )
        try:
            result = execute_transactional_load(conn, bundle)
        finally:
            conn.close()

        if args.verify_views:
            result["ro_view_verification"] = verify_views_as_ro(root)

        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    except MySQLError as exc:
        print(json.dumps({"load_status": "ERROR", "errno": exc.errno, "sqlstate": exc.sqlstate, "error": str(exc.msg)}))
        return 2
    except LoaderError as exc:
        print(json.dumps({"load_status": "ERROR", "error": str(exc)}))
        return 2


if __name__ == "__main__":
    sys.exit(main())
