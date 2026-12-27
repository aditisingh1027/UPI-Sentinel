"""CLI runner for Phase 6A/6B offline leakage-controlled watchlist backtesting.

- Reads strictly via `upi_sentinel_ro` (SELECT on approved views ONLY — zero DB writes!).
- Verifies all 4 upstream pinned config SHA-256 hashes (`baseline_registry.json`).
- Verifies retrospective release-integrity lock (`config/backtest_release_lock.json`)
  covering `backtest_config.json`, `backtest.py`, and `run_backtest.py`.
- Validates `backtest_config.json` strictly (rejects unknown/unsupported keys).
- Runs PRIMARY + all 7 pre-specified sensitivity runs (SA-6 = eligible-only metric view).
- Writes deterministic JSON outputs to Git-ignored `data/intermediate/backtest_results/`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

import mysql.connector

from upi_sentinel.backtest import (
    BacktestError,
    Observation,
    deterministic_payload_hash,
    run_backtest_spec,
    validate_backtest_config,
)
from upi_sentinel.manifest import APPROVED_REMITTER_STATUSES, compute_sha256
from upi_sentinel.verify_mysql_schema import _cfg, _load_dotenv


def _default_root() -> Path:
    return Path(__file__).resolve().parents[2]


def verify_pinned_hashes(root: Path, *, check_release_lock: bool = True) -> tuple[dict[str, str], dict[str, str] | None]:
    bl = json.loads((root / "config/baseline_registry.json").read_text(encoding="utf-8"))
    pinned = bl["pinned_config_sha256"]
    targets = {
        "acquisition_manifest": root / "docs/ACQUISITION_MANIFEST.json",
        "transform_exceptions": root / "config/transform_exceptions.json",
        "transform_policy": root / "config/transform_policy.json",
        "identity_config_private": root / "data/intermediate/identity/entity_mapping_private.json",
    }
    verified_up: dict[str, str] = {}
    for k, fp in targets.items():
        if not fp.is_file():
            raise BacktestError(f"Pinned upstream config file missing: {k}")
        actual = compute_sha256(fp)
        exp = str(pinned[k]).upper()
        if actual != exp:
            raise BacktestError(f"Pinned upstream config hash mismatch for {k}: {actual} != {exp}")
        verified_up[k] = actual

    verified_lock: dict[str, str] | None = None
    if check_release_lock:
        lock_path = root / "config/backtest_release_lock.json"
        if not lock_path.is_file():
            raise BacktestError("Missing retrospective release lock: config/backtest_release_lock.json")
        lock = json.loads(lock_path.read_text(encoding="utf-8"))
        if lock.get("lock_type") != "RETROSPECTIVE_RELEASE_INTEGRITY_LOCK":
            raise BacktestError(f"Unexpected lock_type: {lock.get('lock_type')!r}")
        lock_targets = {
            "backtest_config": root / "config/backtest_config.json",
            "backtest_py": root / "src/upi_sentinel/backtest.py",
            "run_backtest_py": root / "src/upi_sentinel/run_backtest.py",
        }
        verified_lock = {}
        pinned_lock = lock.get("pinned_sha256") or {}
        for k, fp in lock_targets.items():
            if not fp.is_file():
                raise BacktestError(f"Release-locked file missing: {k}")
            actual = compute_sha256(fp)
            exp = str(pinned_lock.get(k, "")).upper()
            if actual != exp:
                raise BacktestError(f"Release-lock hash mismatch for {k}: {actual} != {exp}")
            verified_lock[k] = actual
    return verified_up, verified_lock


def _load_period_conventions(root: Path) -> dict[str, str]:
    manifest = json.loads((root / "docs/ACQUISITION_MANIFEST.json").read_text(encoding="utf-8"))
    out: dict[str, str] = {}
    for r in manifest.get("records", []):
        if r.get("role") == "remitter" and r.get("validation_status") in APPROVED_REMITTER_STATUSES:
            out[str(r["period"])] = str(r.get("pct_format_convention") or "UNKNOWN")
    return out


def load_views_readonly(root: Path) -> tuple[list[Observation], list[Observation], dict[int, str], str]:
    env = _load_dotenv(root / ".env")
    ro_user = _cfg(env, "MYSQL_RO_USER")
    ro_pw = _cfg(env, "MYSQL_RO_PASSWORD")
    if not ro_user or not ro_pw or "REPLACE_WITH" in ro_pw:
        raise BacktestError("Missing local .env read-only credentials (upi_sentinel_ro).")
    if ro_user.lower() == "root":
        raise BacktestError("Refusing to run backtest using 'root' account.")

    conventions = _load_period_conventions(root)
    conn = mysql.connector.connect(
        host=_cfg(env, "MYSQL_HOST", "127.0.0.1"),
        port=int(_cfg(env, "MYSQL_PORT", "3306")),
        database=_cfg(env, "MYSQL_DATABASE", "upi_sentinel"),
        user=ro_user,
        password=ro_pw,
        charset="utf8mb4",
        autocommit=False,
    )
    try:
        cur = conn.cursor()
        cur.execute("SELECT month_seq, month_label FROM vw_monthly_source_coverage ORDER BY month_seq")
        month_labels_by_seq = {int(seq): str(lbl) for seq, lbl in cur.fetchall()}

        def _fetch_obs(view_name: str) -> list[Observation]:
            cur.execute(
                f"SELECT calendar_month_id, month_label, month_seq, member_id, "
                f"total_volume_mn, approved_rate, bd_rate, td_rate "
                f"FROM {view_name} ORDER BY month_seq, member_id"
            )
            raw_rows = cur.fetchall()
            out: list[Observation] = []
            for r in raw_rows:
                mlbl = str(r[1])
                for idx in (4, 5, 6, 7):
                    if not isinstance(r[idx], Decimal):
                        raise BacktestError(f"{view_name} col[{idx}] expected Decimal, got {type(r[idx]).__name__}")
                out.append(
                    Observation(
                        calendar_month_id=int(r[0]),
                        month_label=mlbl,
                        month_seq=int(r[2]),
                        member_id=str(r[3]),
                        total_volume_mn=r[4],
                        approved_rate=r[5],
                        bd_rate=r[6],
                        td_rate=r[7],
                        pct_format_convention=conventions.get(mlbl, "UNKNOWN"),
                    )
                )
            return out

        banks_obs = _fetch_obs("vw_verified_bank_observations")
        all_obs = _fetch_obs("vw_verified_all_member_observations")
        conn.rollback()

        snap_blob = json.dumps(
            [
                (o.calendar_month_id, o.member_id, str(o.total_volume_mn), str(o.approved_rate), str(o.bd_rate), str(o.td_rate), o.pct_format_convention)
                for o in all_obs
            ],
            separators=(",", ":"),
        ).encode("utf-8")
        snapshot_sha = hashlib.sha256(snap_blob).hexdigest().upper()
        return banks_obs, all_obs, month_labels_by_seq, snapshot_sha
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Offline leakage-controlled watchlist backtester (Phase 6A/6B).")
    parser.add_argument("--project-root", type=Path, default=_default_root())
    parser.add_argument("--out-dir", type=Path, default=None)
    args = parser.parse_args(argv)

    root = args.project_root.resolve()
    out_dir = (args.out_dir or (root / "data/intermediate/backtest_results")).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    upstream_hashes, lock_hashes = verify_pinned_hashes(root, check_release_lock=True)
    cfg_path = root / "config/backtest_config.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    validate_backtest_config(cfg)

    banks_obs, all_obs, month_labels_by_seq, input_snapshot_sha = load_views_readonly(root)
    if len(banks_obs) != 1543 or len(all_obs) != 1583:
        raise BacktestError(f"Unexpected view counts: banks={len(banks_obs)}, all={len(all_obs)}")

    primary_spec = {
        "run_label": cfg["primary_window"]["label"],
        "population_scope": cfg["primary_scope"],
        "benchmark_method": cfg["primary_window"]["benchmark_method"],
        "pub_lag_months": cfg["primary_window"]["pub_lag_months"],
        "history_window_months": cfg["primary_window"]["history_window_months"],
        "k_capacity": cfg["primary_window"]["k_capacity"],
        "precision_mode": cfg["primary_window"]["precision_mode"],
        "start_month": cfg["primary_window"]["start_month"],
        "end_month": cfg["primary_window"]["end_month"],
        "expected_target_months": cfg["primary_window"]["expected_target_months"],
        "stability_halves": cfg["primary_window"]["stability_halves"],
    }
    specs = [primary_spec, *cfg["sensitivity_runs"]]

    all_runs: dict[str, dict[str, Any]] = {}
    run_hashes: dict[str, str] = {}
    run_statuses: dict[str, Any] = {}
    for spec in specs:
        obs = banks_obs if spec["population_scope"] == "BANKS_ONLY" else all_obs
        res = run_backtest_spec(run_spec=spec, observations=obs, month_labels_by_seq=month_labels_by_seq)
        all_runs[spec["run_label"]] = res
        run_hashes[spec["run_label"]] = deterministic_payload_hash(res)
        run_statuses[spec["run_label"]] = {
            "target_months": res["target_month_count"],
            "selection_rows": len(res["selections"]),
            "sa5_status": res["sa5_diagnostics"]["sa5_status"],
            "sa5_modified_rows": res["sa5_diagnostics"]["modified_rows"],
        }
        (out_dir / f"{spec['run_label']}.json").write_text(
            json.dumps(res, indent=2, sort_keys=True, ensure_ascii=False), encoding="utf-8"
        )

    bundle_hash = deterministic_payload_hash({"runs": all_runs, "release_lock": lock_hashes, "input_snapshot": input_snapshot_sha})
    manifest = {
        "methodology_version": cfg["methodology_version"],
        "lock_type": "RETROSPECTIVE_RELEASE_INTEGRITY_LOCK",
        "lock_note": "These hashes lock the final remediated release artifacts; they do NOT claim retrospective hashes prove historical prospective pre-registration.",
        "release_lock_sha256": lock_hashes,
        "pinned_upstream_sha256": upstream_hashes,
        "input_snapshot_sha256": input_snapshot_sha,
        "view_counts": {"banks_only": len(banks_obs), "all_members": len(all_obs)},
        "run_count": len(specs),
        "sa6_note": "SA-6 is reported as the eligible_excess_coverage metric view within PRIMARY_22M_LAG1 (not a separate run).",
        "run_statuses": run_statuses,
        "run_payload_sha256": run_hashes,
        "bundle_payload_sha256": bundle_hash,
    }
    (out_dir / "backtest_manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
    print(json.dumps(manifest, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
