"""CLI entry point for Phase 3B offline transformation & standardization.

Usage (from project root using .venv):
    $env:PYTHONPATH = "src"
    & ".\\.venv\\Scripts\\python.exe" -m upi_sentinel.run_transform
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from upi_sentinel.manifest import compute_sha256
from upi_sentinel.transform import (
    load_and_verify_extraction_inputs,
    load_cell_exceptions,
    load_manifest_conventions,
    load_transform_policy,
    transform_rows,
)

TRANSFORMED_JSONL_FILENAME = "transformed_remitter.jsonl"
DQ_ISSUES_JSONL_FILENAME = "dq_issues.jsonl"
SUMMARY_FILENAME = "transformation_summary.json"


def _default_project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def run_transformation(
    project_root: Path,
    manifest_path: Path,
    extract_dir: Path,
    output_dir: Path,
    *,
    exceptions_path: Path | None = None,
    policy_path: Path | None = None,
    fail_on_blocked_file: bool = True,
) -> dict[str, Any]:
    """Run deterministic offline transformation with atomic output staging."""
    # Task 015B A5: invalidate previous generated outputs at start of every run
    for known_name in (TRANSFORMED_JSONL_FILENAME, DQ_ISSUES_JSONL_FILENAME, SUMMARY_FILENAME):
        stale = output_dir / known_name
        if stale.exists():
            stale.unlink()

    started_at = datetime.now(timezone.utc).isoformat()
    extract_jsonl = extract_dir / "stg_remitter_raw.jsonl"
    extract_summary_path = extract_dir / "extraction_summary.json"

    conventions = load_manifest_conventions(manifest_path)
    cell_exceptions = load_cell_exceptions(exceptions_path)
    transform_policy = load_transform_policy(policy_path)
    extracted_rows, ext_summary = load_and_verify_extraction_inputs(
        extract_jsonl, extract_summary_path, conventions
    )
    pre_ext_hash = compute_sha256(extract_jsonl)
    pre_manifest_hash = compute_sha256(manifest_path)
    pre_exc_hash = (
        compute_sha256(exceptions_path)
        if exceptions_path is not None and exceptions_path.is_file()
        else None
    )
    pre_pol_hash = (
        compute_sha256(policy_path)
        if policy_path is not None and policy_path.is_file()
        else None
    )

    accepted_records, all_issues, summary = transform_rows(
        extracted_rows,
        conventions,
        cell_exceptions=cell_exceptions,
        transform_policy=transform_policy or None,
    )

    # Atomic staging directory — never publish partial output on fatal errors!
    staging_dir = output_dir / ".tmp_staging"
    if staging_dir.exists():
        shutil.rmtree(staging_dir)
    staging_dir.mkdir(parents=True, exist_ok=True)

    try:
        stg_jsonl = staging_dir / TRANSFORMED_JSONL_FILENAME
        stg_dq = staging_dir / DQ_ISSUES_JSONL_FILENAME
        stg_sum = staging_dir / SUMMARY_FILENAME

        with stg_jsonl.open("w", encoding="utf-8", newline="\n") as fh:
            for rec in accepted_records:
                fh.write(json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n")

        with stg_dq.open("w", encoding="utf-8", newline="\n") as fh:
            for iss in all_issues:
                fh.write(json.dumps(iss, ensure_ascii=False, sort_keys=True) + "\n")

        out_sha = compute_sha256(stg_jsonl)
        dq_sha = compute_sha256(stg_dq)

        post_ext_hash = compute_sha256(extract_jsonl)
        post_manifest_hash = compute_sha256(manifest_path)
        post_exc_hash = (
            compute_sha256(exceptions_path)
            if exceptions_path is not None and exceptions_path.is_file()
            else None
        )
        post_pol_hash = (
            compute_sha256(policy_path)
            if policy_path is not None and policy_path.is_file()
            else None
        )
        if (
            post_ext_hash != pre_ext_hash
            or post_manifest_hash != pre_manifest_hash
            or post_exc_hash != pre_exc_hash
            or post_pol_hash != pre_pol_hash
        ):
            raise RuntimeError("Input artifact, manifest, exceptions, or policy file changed during transformation!")

        finished_at = datetime.now(timezone.utc).isoformat()
        summary["input_extraction_jsonl_sha256"] = pre_ext_hash
        summary["input_manifest_sha256"] = pre_manifest_hash
        summary["input_exceptions_sha256"] = pre_exc_hash
        summary["input_policy_sha256"] = pre_pol_hash
        summary["output_transformed_jsonl_sha256"] = out_sha
        summary["output_dq_issues_jsonl_sha256"] = dq_sha
        summary["inputs_unchanged"] = True
        summary["output_format"] = "jsonl_utf8_sorted_keys_decimal_strings"
        summary["batch_status"] = (
            "SUCCESS" if summary["files_blocked"] == 0 else "BLOCKED_FILES_DETECTED"
        )
        summary["volatile_runtime_metadata"] = {
            "started_at_utc": started_at,
            "finished_at_utc": finished_at,
        }

        with stg_sum.open("w", encoding="utf-8", newline="\n") as fh:
            json.dump(summary, fh, indent=2, ensure_ascii=False, sort_keys=False)
            fh.write("\n")

        # Never publish transformed_remitter.jsonl as a successful batch if blocked!
        output_dir.mkdir(parents=True, exist_ok=True)
        if summary["files_blocked"] > 0 and fail_on_blocked_file:
            # Publish DQ report & summary for diagnosis ONLY — do NOT promote transformed JSONL!
            shutil.move(str(stg_dq), str(output_dir / DQ_ISSUES_JSONL_FILENAME))
            shutil.move(str(stg_sum), str(output_dir / SUMMARY_FILENAME))
            stale_out = output_dir / TRANSFORMED_JSONL_FILENAME
            if stale_out.exists():
                stale_out.unlink()
        else:
            shutil.move(str(stg_jsonl), str(output_dir / TRANSFORMED_JSONL_FILENAME))
            shutil.move(str(stg_dq), str(output_dir / DQ_ISSUES_JSONL_FILENAME))
            shutil.move(str(stg_sum), str(output_dir / SUMMARY_FILENAME))
    finally:
        if staging_dir.exists():
            shutil.rmtree(staging_dir)

    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="UPI Sentinel Phase 3B: offline Decimal transformation & DQ validation."
    )
    parser.add_argument("--project-root", type=Path, default=_default_project_root())
    parser.add_argument("--manifest", type=Path, default=None)
    parser.add_argument("--extract-dir", type=Path, default=None)
    parser.add_argument("--exceptions", type=Path, default=None)
    parser.add_argument("--policy", type=Path, default=None)
    parser.add_argument("--output-dir", type=Path, default=None)
    args = parser.parse_args(argv)

    root = args.project_root.resolve()
    manifest_path = (args.manifest or (root / "docs" / "ACQUISITION_MANIFEST.json")).resolve()
    extract_dir = (args.extract_dir or (root / "data/intermediate/extraction")).resolve()
    default_exc = root / "config" / "transform_exceptions.json"
    exceptions_path = (
        args.exceptions.resolve()
        if args.exceptions is not None
        else (default_exc.resolve() if default_exc.is_file() else None)
    )
    default_pol = root / "config" / "transform_policy.json"
    policy_path = (
        args.policy.resolve()
        if args.policy is not None
        else (default_pol.resolve() if default_pol.is_file() else None)
    )
    output_dir = (args.output_dir or (root / "data/intermediate/transformation")).resolve()

    summary = run_transformation(
        root,
        manifest_path,
        extract_dir,
        output_dir,
        exceptions_path=exceptions_path,
        policy_path=policy_path,
    )
    print(
        f"Transform complete: status={summary['batch_status']}, "
        f"files_accepted={summary['files_accepted']}/{summary['files_total']}, "
        f"files_blocked={summary['files_blocked']}, "
        f"input_rows={summary['input_rows']}, "
        f"accepted_rows={summary['accepted_rows']}, "
        f"transformed_sha256={summary['output_transformed_jsonl_sha256']}, "
        f"dq_sha256={summary['output_dq_issues_jsonl_sha256']}"
    )
    return 0 if summary["files_blocked"] == 0 else 2


if __name__ == "__main__":
    sys.exit(main())
