"""Read-only verification of empty MySQL 8.4 LTS schema & least-privilege accounts.

Phase 4B (Task 017):
- Reads credentials strictly from local `.env` or environment variables (never prints passwords).
- Connects ONLY with dedicated project accounts (`upi_sentinel_etl` / `upi_sentinel_ro`), NEVER `root`.
- Verifies 9 base tables, 4 views, PKs, FKs, CHECK constraints, UNIQUE indexes, collations,
  empty row counts, view SELECT access, and absence of write/admin privileges on `upi_sentinel_ro`.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import mysql.connector
from mysql.connector import Error as MySQLError

EXPECTED_TABLES = (
    "meta_source_file",
    "dim_calendar",
    "dim_member",
    "map_member_alias",
    "stg_remitter_raw",
    "fact_member_monthly_perf",
    "dq_exceptions",
    "bt_runs",
    "bt_selections",
)
EXPECTED_VIEWS = (
    "vw_verified_bank_observations",
    "vw_verified_all_member_observations",
    "vw_monthly_source_coverage",
    "vw_dq_and_exclusion_summary",
)
EXPECTED_BINARY_ID_COLS = (
    ("dim_member", "member_id"),
    ("map_member_alias", "member_id"),
    ("stg_remitter_raw", "resolved_member_id"),
    ("fact_member_monthly_perf", "member_id"),
    ("bt_selections", "member_id"),
)


def _load_dotenv(env_path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not env_path.is_file():
        return values
    for line in env_path.read_text(encoding="utf-8-sig").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        k = k.strip()
        # Preserve exact password characters (incl. random ASCII symbols like #, !, ', ")
        v = v.rstrip("\r\n")
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ('"', "'"):
            v = v[1:-1]
        values[k] = v
    return values


def _cfg(env: dict[str, str], key: str, default: str = "") -> str:
    return os.environ.get(key) or env.get(key) or default


def verify_schema(root: Path) -> dict[str, Any]:
    env = _load_dotenv(root / ".env")
    host = _cfg(env, "MYSQL_HOST", "127.0.0.1")
    port = int(_cfg(env, "MYSQL_PORT", "3306"))
    db = _cfg(env, "MYSQL_DATABASE", "upi_sentinel")
    etl_user = _cfg(env, "MYSQL_USER")
    etl_pw = _cfg(env, "MYSQL_PASSWORD")
    ro_user = _cfg(env, "MYSQL_RO_USER")
    ro_pw = _cfg(env, "MYSQL_RO_PASSWORD")

    if not etl_user or not etl_pw or "REPLACE_WITH" in etl_pw:
        raise RuntimeError("Local .env missing valid MYSQL_USER / MYSQL_PASSWORD for upi_sentinel_etl.")
    if etl_user.lower() == "root":
        raise RuntimeError("Refusing to run verification with 'root' — configure upi_sentinel_etl in .env.")

    report: dict[str, Any] = {"database": db, "host": host, "port": port}

    # 1. Verify ETL account connectivity & full schema metadata
    try:
        conn = mysql.connector.connect(
            host=host,
            port=port,
            database=db,
            user=etl_user,
            password=etl_pw,
            charset="utf8mb4",
        )
    except MySQLError as exc:
        report["etl_connection"] = {
            "status": "FAILED",
            "errno": exc.errno,
            "sqlstate": exc.sqlstate,
            "error": str(exc.msg),
        }
        conn = None

    if conn is not None:
        try:
            cur = conn.cursor()
            cur.execute("SELECT VERSION(), @@sql_mode, CURRENT_USER()")
            ver, sql_mode, cur_user = cur.fetchone()
            report["etl_connection"] = {
                "status": "OK",
                "version": ver,
                "current_user": cur_user,
                "sql_mode": sql_mode,
            }

            cur.execute(
                "SELECT TABLE_NAME, TABLE_TYPE FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA = %s ORDER BY TABLE_TYPE, TABLE_NAME",
                (db,),
            )
            objs = cur.fetchall()
            actual_tables = sorted(n for n, t in objs if t == "BASE TABLE")
            actual_views = sorted(n for n, t in objs if t == "VIEW")
            report["base_tables"] = actual_tables
            report["views"] = actual_views
            report["tables_match_expected"] = (actual_tables == sorted(EXPECTED_TABLES))
            report["views_match_expected"] = (actual_views == sorted(EXPECTED_VIEWS))

            cur.execute(
                "SELECT TABLE_NAME, CONSTRAINT_TYPE, COUNT(*) "
                "FROM information_schema.TABLE_CONSTRAINTS "
                "WHERE TABLE_SCHEMA = %s "
                "GROUP BY TABLE_NAME, CONSTRAINT_TYPE ORDER BY TABLE_NAME, CONSTRAINT_TYPE",
                (db,),
            )
            constraints: dict[str, dict[str, int]] = {}
            for tname, ctype, cnt in cur.fetchall():
                constraints.setdefault(tname, {})[ctype] = int(cnt)
            report["constraints_by_table"] = constraints

            cur.execute(
                "SELECT TABLE_NAME, COLUMN_NAME, COLUMN_TYPE, COLLATION_NAME "
                "FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA = %s AND (COLUMN_NAME LIKE '%%member_id' OR COLUMN_NAME IN ('raw_name_exact','raw_member_name','sha256_hash')) "
                "ORDER BY TABLE_NAME, COLUMN_NAME",
                (db,),
            )
            collations = [
                {"table": t, "column": c, "type": ct, "collation": col}
                for t, c, ct, col in cur.fetchall()
            ]
            report["key_collations"] = collations
            col_map = {(x["table"], x["column"]): x["collation"] for x in collations}
            report["binary_id_collations_ok"] = all(
                col_map.get(pair) == "utf8mb4_0900_bin" for pair in EXPECTED_BINARY_ID_COLS
            )

            row_counts: dict[str, int] = {}
            for t in actual_tables:
                cur.execute(f"SELECT COUNT(*) FROM `{t}`")
                row_counts[t] = int(cur.fetchone()[0])
            report["row_counts"] = row_counts
            report["all_tables_empty"] = all(v == 0 for v in row_counts.values())

            cur.execute("SHOW GRANTS")
            report["etl_grants"] = [r[0] for r in cur.fetchall()]
        finally:
            conn.close()

    # 2. Verify read-only account (view SELECT allowed; base-table write/SELECT denied!)
    if ro_user and ro_pw and "REPLACE_WITH" not in ro_pw:
        if ro_user.lower() == "root":
            raise RuntimeError("Refusing to verify read-only account using 'root'.")
        try:
            ro_conn = mysql.connector.connect(
                host=host,
                port=port,
                database=db,
                user=ro_user,
                password=ro_pw,
                charset="utf8mb4",
            )
        except MySQLError as exc:
            report["ro_connection"] = {
                "status": "FAILED",
                "errno": exc.errno,
                "sqlstate": exc.sqlstate,
                "error": str(exc.msg),
            }
            ro_conn = None

        if ro_conn is not None:
            try:
                rcur = ro_conn.cursor()
                rcur.execute("SELECT CURRENT_USER()")
                ro_cur_user = rcur.fetchone()[0]
                rcur.execute("SHOW GRANTS")
                ro_grants = [r[0] for r in rcur.fetchall()]

                view_checks: dict[str, int] = {}
                for v in EXPECTED_VIEWS:
                    rcur.execute(f"SELECT COUNT(*) FROM `{v}`")
                    view_checks[v] = int(rcur.fetchone()[0])

                base_select_denied = False
                try:
                    rcur.execute("SELECT COUNT(*) FROM `fact_member_monthly_perf`")
                    rcur.fetchall()
                except MySQLError:
                    base_select_denied = True

                write_denied = False
                try:
                    rcur.execute("DELETE FROM `fact_member_monthly_perf` WHERE 1 = 0")
                except MySQLError:
                    write_denied = True

                report["ro_connection"] = {
                    "status": "OK",
                    "current_user": ro_cur_user,
                    "grants": ro_grants,
                    "view_select_counts": view_checks,
                    "base_table_select_denied": base_select_denied,
                    "dml_write_denied": write_denied,
                }
            finally:
                ro_conn.close()
    else:
        report["ro_connection"] = {"status": "SKIPPED_NO_RO_CREDS_IN_ENV"}

    return report


def main() -> int:
    root = Path(__file__).resolve().parents[2]
    rep = verify_schema(root)
    print(json.dumps(rep, indent=2, ensure_ascii=False))
    ok = (
        rep.get("etl_connection", {}).get("status") == "OK"
        and rep.get("tables_match_expected") is True
        and rep.get("views_match_expected") is True
        and rep.get("binary_id_collations_ok") is True
        and rep.get("all_tables_empty") is True
    )
    ro = rep.get("ro_connection")
    if isinstance(ro, dict) and ro.get("status") != "SKIPPED_NO_RO_CREDS_IN_ENV":
        ok = (
            ok
            and ro.get("status") == "OK"
            and ro.get("base_table_select_denied") is True
            and ro.get("dml_write_denied") is True
        )
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
