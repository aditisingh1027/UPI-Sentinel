"""CLI entry point for Task 023 transactional persistence of audited backtest results.

- Reads live analytical view snapshot via `upi_sentinel_ro`.
- Persists approved `bt_runs` (8) + `bt_selections` (5,016) via `upi_sentinel_etl`.
- Refuses `root`, never prints `.env` or passwords.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import mysql.connector
from mysql.connector import Error as MySQLError

from upi_sentinel.persist_backtest import (
    BacktestPersistError,
    execute_transactional_bt_load,
    load_and_verify_backtest_bundle,
)
from upi_sentinel.run_backtest import load_views_readonly, verify_pinned_hashes
from upi_sentinel.verify_mysql_schema import _cfg, _load_dotenv

APPROVED_BUNDLE_SHA256 = "SET_YOUR_LOCAL_APPROVED_BUNDLE_SHA256"
APPROVED_SNAPSHOT_SHA256 = "SET_YOUR_LOCAL_APPROVED_SNAPSHOT_SHA256"


def _default_root() -> Path:
    return Path(__file__).resolve().parents[2]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Persist audited Task 022B backtest results to MySQL.")
    parser.add_argument("--project-root", type=Path, default=_default_root())
    parser.add_argument("--artifact-dir", type=Path, default=None)
    args = parser.parse_args(argv)

    root = args.project_root.resolve()
    art_dir = (args.artifact_dir or (root / "data/intermediate/backtest_results_v2_run1")).resolve()
    try:
        up_hashes, lock_hashes = verify_pinned_hashes(root, check_release_lock=True)
        assert lock_hashes is not None
        _, _, _, live_snap = load_views_readonly(root)
        bundle = load_and_verify_backtest_bundle(
            artifact_dir=art_dir,
            expected_bundle_sha256=APPROVED_BUNDLE_SHA256,
            expected_snapshot_sha256=APPROVED_SNAPSHOT_SHA256,
            live_snapshot_sha256=live_snap,
            verified_upstream_hashes=up_hashes,
            verified_release_lock_hashes=lock_hashes,
        )

        env = _load_dotenv(root / ".env")
        etl_user = _cfg(env, "MYSQL_USER")
        etl_pw = _cfg(env, "MYSQL_PASSWORD")
        if not etl_user or not etl_pw or "REPLACE_WITH" in etl_pw:
            raise BacktestPersistError("Missing local .env credentials for upi_sentinel_etl.")
        if etl_user.lower() == "root":
            raise BacktestPersistError("Refusing to persist backtest results using 'root'.")

        conn = mysql.connector.connect(
            host=_cfg(env, "MYSQL_HOST", "127.0.0.1"),
            port=int(_cfg(env, "MYSQL_PORT", "3306")),
            database=_cfg(env, "MYSQL_DATABASE", "upi_sentinel"),
            user=etl_user,
            password=etl_pw,
            charset="utf8mb4",
            autocommit=False,
        )
        try:
            res = execute_transactional_bt_load(conn, bundle)
        finally:
            conn.close()

        print(json.dumps(res, indent=2))
        return 0
    except MySQLError as exc:
        print(json.dumps({"persist_status": "ERROR", "errno": exc.errno, "sqlstate": exc.sqlstate, "error": str(exc.msg)}))
        return 2
    except Exception as exc:
        print(json.dumps({"persist_status": "ERROR", "error": str(exc)}))
        return 2


if __name__ == "__main__":
    sys.exit(main())
