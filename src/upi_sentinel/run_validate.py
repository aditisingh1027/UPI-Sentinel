"""CLI entry point for Phase 3D final offline validation & load-candidate packaging.

Usage (from project root using .venv):
    $env:PYTHONPATH = "src"
    & ".\\.venv\\Scripts\\python.exe" -m upi_sentinel.run_validate
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from upi_sentinel.identity import load_identity_config
from upi_sentinel.manifest import compute_sha256
from upi_sentinel.validate import load_baseline_config, validate_offline_pipeline

REPORT_FILENAME = "validation_report.json"
LOAD_CANDIDATE_FILENAMES = (
    "stg_source_all.jsonl",
    "fact_candidates_all_members.jsonl",
    "fact_candidates_banks_only.jsonl",
    "excluded_observations.jsonl",
    "dim_calendar.jsonl",
    "dim_member_candidates.jsonl",
    "map_member_alias_candidates.jsonl",
    "dq_exceptions_combined.jsonl",
)


def _default_project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def invalidate_validation_outputs(output_dir: Path) -> None:
    """Remove strictly known generated validation outputs (never touches raw/config files)."""
    for fname in (*LOAD_CANDIDATE_FILENAMES, REPORT_FILENAME):
        stale = output_dir / fname
        if stale.exists():
            stale.unlink()


def run_validation(
    *,
    project_root: Path,
    manifest_path: Path,
    exceptions_path: Path | None,
    extract_dir: Path,
    transform_dir: Path,
    identity_dir: Path,
    identity_config_path: Path,
    output_dir: Path,
    baseline_path: Path | None = None,
) -> dict[str, Any]:
    """Run centralized validation with start-of-run stale invalidation & atomic staging."""
    # Task 015B A5: invalidate previous outputs BEFORE reading inputs that might fail!
    invalidate_validation_outputs(output_dir)

    started_at = datetime.now(timezone.utc).isoformat()
    identity_config = load_identity_config(identity_config_path)
    baseline = load_baseline_config(baseline_path)

    artifacts, report = validate_offline_pipeline(
        project_root=project_root,
        manifest_path=manifest_path,
        exceptions_path=exceptions_path,
        extract_dir=extract_dir,
        transform_dir=transform_dir,
        identity_dir=identity_dir,
        identity_config=identity_config,
        identity_config_path=identity_config_path,
        baseline=baseline,
    )

    staging_dir = output_dir / ".tmp_staging"
    if staging_dir.exists():
        shutil.rmtree(staging_dir)
    staging_dir.mkdir(parents=True, exist_ok=True)

    try:
        artifact_hashes: dict[str, str] = {}
        for fname, rows in sorted(artifacts.items()):
            p = staging_dir / fname
            with p.open("w", encoding="utf-8", newline="\n") as fh:
                for rec in rows:
                    fh.write(json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n")
            artifact_hashes[fname] = compute_sha256(p)

        finished_at = datetime.now(timezone.utc).isoformat()
        report["artifact_sha256"] = artifact_hashes
        report["volatile_runtime_metadata"] = {
            "started_at_utc": started_at,
            "finished_at_utc": finished_at,
        }

        rep_path = staging_dir / REPORT_FILENAME
        rep_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

        output_dir.mkdir(parents=True, exist_ok=True)
        shutil.move(str(rep_path), str(output_dir / REPORT_FILENAME))

        if report["critical_rules_failed"] == 0:
            for fname in sorted(artifacts):
                shutil.move(str(staging_dir / fname), str(output_dir / fname))
    finally:
        if staging_dir.exists():
            shutil.rmtree(staging_dir)

    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="UPI Sentinel Phase 3D: final offline DQ validation & load-candidate packaging."
    )
    parser.add_argument("--project-root", type=Path, default=_default_project_root())
    parser.add_argument("--extract-dir", type=Path, default=None)
    parser.add_argument("--transform-dir", type=Path, default=None)
    parser.add_argument("--identity-dir", type=Path, default=None)
    parser.add_argument("--identity-config", type=Path, default=None)
    parser.add_argument("--baseline", type=Path, default=None)
    parser.add_argument("--output-dir", type=Path, default=None)
    args = parser.parse_args(argv)

    root = args.project_root.resolve()
    exc_default = root / "config" / "transform_exceptions.json"
    bl_default = root / "config" / "baseline_registry.json"
    report = run_validation(
        project_root=root,
        manifest_path=root / "docs" / "ACQUISITION_MANIFEST.json",
        exceptions_path=exc_default if exc_default.is_file() else None,
        extract_dir=(args.extract_dir or (root / "data/intermediate/extraction")).resolve(),
        transform_dir=(args.transform_dir or (root / "data/intermediate/transformation")).resolve(),
        identity_dir=(args.identity_dir or (root / "data/intermediate/identity")).resolve(),
        identity_config_path=(args.identity_config or (root / "data/intermediate/identity/entity_mapping_private.json")).resolve(),
        output_dir=(args.output_dir or (root / "data/intermediate/validated")).resolve(),
        baseline_path=args.baseline.resolve() if args.baseline else (bl_default.resolve() if bl_default.is_file() else None),
    )
    rec = report["reconciliation"]
    print(
        f"Validation complete: status={report['batch_status']}, "
        f"critical_failed={report['critical_rules_failed']}, "
        f"warnings={report['warning_rules_triggered']}, "
        f"fact_all={rec['fact_candidates_all_members']}, "
        f"fact_banks={rec['fact_candidates_banks_only']}, "
        f"excluded={rec['excluded_observations_all_scopes']}, "
        f"fact_all_sha256={report['artifact_sha256']['fact_candidates_all_members.jsonl']}"
    )
    return 0 if report["critical_rules_failed"] == 0 else 2


if __name__ == "__main__":
    sys.exit(main())
