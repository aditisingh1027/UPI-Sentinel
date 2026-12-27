"""CLI entry point for Phase 3C offline identity resolution & classification.

Usage (from project root using .venv):
    $env:PYTHONPATH = "src"
    & ".\\.venv\\Scripts\\python.exe" -m upi_sentinel.run_identity
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from upi_sentinel.identity import (
    load_and_verify_transformed_inputs,
    load_identity_config,
    resolve_identities,
)
from upi_sentinel.manifest import compute_sha256

REVIEW_JSONL_FILENAME = "identity_enriched_review.jsonl"
VALIDATED_JSONL_FILENAME = "identity_enriched_validated.jsonl"
FUZZY_CANDIDATES_FILENAME = "fuzzy_review_candidates_private.json"
SUMMARY_FILENAME = "identity_resolution_summary.json"
ELIGIBILITY_SUMMARY_FILENAME = "analytical_eligibility_summary.json"

ALL_GENERATED_FILENAMES = (
    REVIEW_JSONL_FILENAME,
    VALIDATED_JSONL_FILENAME,
    FUZZY_CANDIDATES_FILENAME,
    SUMMARY_FILENAME,
    ELIGIBILITY_SUMMARY_FILENAME,
)


def _default_project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def run_identity_resolution(
    transform_dir: Path,
    config_path: Path,
    output_dir: Path,
    *,
    fuzzy_threshold: float = 0.80,
) -> dict[str, Any]:
    """Run deterministic identity resolution with fail-closed stale-output invalidation."""
    # Task 015B A5: invalidate previous known outputs at start of every run
    # (never deletes entity_mapping_private.json or entity_inventory_private.json!).
    for known_name in ALL_GENERATED_FILENAMES:
        stale = output_dir / known_name
        if stale.exists():
            stale.unlink()

    started_at = datetime.now(timezone.utc).isoformat()
    tr_jsonl = transform_dir / "transformed_remitter.jsonl"
    tr_summary_path = transform_dir / "transformation_summary.json"

    rows, _ = load_and_verify_transformed_inputs(tr_jsonl, tr_summary_path)
    config = load_identity_config(config_path)

    pre_tr_sha = compute_sha256(tr_jsonl)
    pre_cfg_sha = compute_sha256(config_path)

    enriched, fuzzy_candidates, summary, eligibility_summary = resolve_identities(
        rows, config, fuzzy_threshold=fuzzy_threshold
    )

    # Task 015B A4: emit review filename whenever unresolved OR approved exclusions exist,
    # while ready_for_validation_gate distinguishes expected approved exclusions vs unexpected issues!
    out_filename = (
        VALIDATED_JSONL_FILENAME
        if summary["production_ready_fact_dataset"]
        else REVIEW_JSONL_FILENAME
    )

    staging_dir = output_dir / ".tmp_staging"
    if staging_dir.exists():
        shutil.rmtree(staging_dir)
    staging_dir.mkdir(parents=True, exist_ok=True)

    try:
        stg_out = staging_dir / out_filename
        stg_fuzzy = staging_dir / FUZZY_CANDIDATES_FILENAME
        stg_elig = staging_dir / ELIGIBILITY_SUMMARY_FILENAME
        stg_sum = staging_dir / SUMMARY_FILENAME

        with stg_out.open("w", encoding="utf-8", newline="\n") as fh:
            for rec in enriched:
                fh.write(json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n")

        with stg_fuzzy.open("w", encoding="utf-8", newline="\n") as fh:
            json.dump(fuzzy_candidates, fh, indent=2, ensure_ascii=False)
            fh.write("\n")

        with stg_elig.open("w", encoding="utf-8", newline="\n") as fh:
            json.dump(eligibility_summary, fh, indent=2, ensure_ascii=False)
            fh.write("\n")

        out_sha = compute_sha256(stg_out)
        fuzzy_sha = compute_sha256(stg_fuzzy)
        elig_sha = compute_sha256(stg_elig)

        post_tr_sha = compute_sha256(tr_jsonl)
        post_cfg_sha = compute_sha256(config_path)
        if post_tr_sha != pre_tr_sha or post_cfg_sha != pre_cfg_sha:
            raise RuntimeError("Input transformed artifact or identity config mutated mid-run!")

        finished_at = datetime.now(timezone.utc).isoformat()
        summary["input_transformed_jsonl_sha256"] = pre_tr_sha
        summary["input_identity_config_sha256"] = pre_cfg_sha
        summary["output_jsonl_filename"] = out_filename
        summary["output_jsonl_sha256"] = out_sha
        summary["output_fuzzy_candidates_sha256"] = fuzzy_sha
        summary["output_eligibility_summary_sha256"] = elig_sha
        summary["inputs_unchanged"] = True
        summary["volatile_runtime_metadata"] = {
            "started_at_utc": started_at,
            "finished_at_utc": finished_at,
        }

        with stg_sum.open("w", encoding="utf-8", newline="\n") as fh:
            json.dump(summary, fh, indent=2, ensure_ascii=False)
            fh.write("\n")

        output_dir.mkdir(parents=True, exist_ok=True)
        shutil.move(str(stg_out), str(output_dir / out_filename))
        shutil.move(str(stg_fuzzy), str(output_dir / FUZZY_CANDIDATES_FILENAME))
        shutil.move(str(stg_elig), str(output_dir / ELIGIBILITY_SUMMARY_FILENAME))
        shutil.move(str(stg_sum), str(output_dir / SUMMARY_FILENAME))
    finally:
        if staging_dir.exists():
            shutil.rmtree(staging_dir)

    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="UPI Sentinel Phase 3C: auditable identity resolution & classification."
    )
    parser.add_argument("--project-root", type=Path, default=_default_project_root())
    parser.add_argument("--transform-dir", type=Path, default=None)
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--output-dir", type=Path, default=None)
    args = parser.parse_args(argv)

    root = args.project_root.resolve()
    transform_dir = (args.transform_dir or (root / "data/intermediate/transformation")).resolve()
    config_path = (args.config or (root / "data/intermediate/identity/entity_mapping_private.json")).resolve()
    output_dir = (args.output_dir or (root / "data/intermediate/identity")).resolve()

    summary = run_identity_resolution(transform_dir, config_path, output_dir)
    print(
        f"Identity resolution complete: status={summary['batch_status']}, "
        f"ready_for_val={summary['ready_for_validation_gate']}, "
        f"rows={summary['output_rows']}/{summary['input_rows']}, "
        f"doc_excl={summary['documented_exclusion_rows']}, "
        f"unexpected={summary['unexpected_unresolved_rows']}, "
        f"collisions={summary['post_mapping_collision_groups']}, "
        f"output={summary['output_jsonl_filename']}, "
        f"sha256={summary['output_jsonl_sha256']}, "
        f"elig_sha256={summary['output_eligibility_summary_sha256']}"
    )
    return 0 if summary["ready_for_validation_gate"] else 2


if __name__ == "__main__":
    sys.exit(main())
