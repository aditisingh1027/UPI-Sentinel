"""CLI entry point for Phase 3A raw NPCI remitter extraction.

Usage (from project root using .venv):
    & ".\\.venv\\Scripts\\python.exe" -m upi_sentinel.run_extract
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from upi_sentinel.extract import extract_remitter_workbook
from upi_sentinel.manifest import (
    ManifestError,
    compute_sha256,
    load_approved_remitter_sources,
)

DEFAULT_OUTPUT_SUBDIR = Path("data/intermediate/extraction")
RAW_JSONL_FILENAME = "stg_remitter_raw.jsonl"
SUMMARY_FILENAME = "extraction_summary.json"
FORMAT_NAME = "jsonl_utf8_sorted_keys"


def _default_project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def run_extraction(
    project_root: Path,
    manifest_path: Path,
    output_dir: Path,
) -> dict[str, Any]:
    """Execute deterministic, read-only extraction for approved manifest files."""
    # Task 015B A5: invalidate previous known outputs at start of every run
    for known_name in (RAW_JSONL_FILENAME, SUMMARY_FILENAME):
        stale = output_dir / known_name
        if stale.exists():
            stale.unlink()

    started_at = datetime.now(timezone.utc).isoformat()
    selection = load_approved_remitter_sources(project_root, manifest_path)

    pre_hashes = {src.relative_path: src.sha256 for src in selection.approved}
    all_records: list[dict[str, Any]] = []
    file_summaries: list[dict[str, Any]] = []

    counts_by_month: Counter[str] = Counter()
    counts_by_schema: Counter[str] = Counter()
    counts_by_cell_type: Counter[str] = Counter()
    counts_by_anomaly: Counter[str] = Counter()
    counts_by_disposition: Counter[str] = Counter()
    counts_by_worksheet: Counter[str] = Counter()

    for src in selection.approved:
        records, fsum = extract_remitter_workbook(src)
        all_records.extend(records)
        file_summaries.append(fsum)

        counts_by_month[src.period] += len(records)
        counts_by_schema[fsum["schema_variant"]] += 1
        counts_by_worksheet[fsum["selected_worksheet"]] += len(records)
        for k, v in fsum["cell_type_counts"].items():
            counts_by_cell_type[k] += v
        for k, v in fsum["anomaly_counts"].items():
            counts_by_anomaly[k] += v
        for k, v in fsum["disposition_counts"].items():
            counts_by_disposition[k] += v

    # Deterministic ordering — NO volatile timestamps inside row records!
    all_records.sort(key=lambda r: (r["verified_period"], r["excel_row_num"]))

    output_dir.mkdir(parents=True, exist_ok=True)
    raw_jsonl_path = output_dir / RAW_JSONL_FILENAME
    summary_path = output_dir / SUMMARY_FILENAME

    # Write LF line endings and sorted keys for cross-run byte determinism
    with raw_jsonl_path.open("w", encoding="utf-8", newline="\n") as fh:
        for rec in all_records:
            fh.write(json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n")

    output_content_sha256 = compute_sha256(raw_jsonl_path)

    # Post-extraction source immutability check
    hash_mismatches_after: list[str] = []
    for src in selection.approved:
        after_hash = compute_sha256(src.absolute_path)
        if after_hash != pre_hashes[src.relative_path]:
            hash_mismatches_after.append(src.relative_path)

    if hash_mismatches_after:
        raise ManifestError(
            f"Source file SHA-256 changed during extraction: {hash_mismatches_after}"
        )

    finished_at = datetime.now(timezone.utc).isoformat()
    summary: dict[str, Any] = {
        "stage": "phase_3a_raw_extraction",
        "output_format": FORMAT_NAME,
        "manifest_version": selection.manifest_version,
        "output_jsonl_path": str(raw_jsonl_path),
        "output_jsonl_sha256": output_content_sha256,
        "expected_approved_files": 33,
        "actual_approved_files": len(selection.approved),
        "unique_source_months": len(counts_by_month),
        "expected_source_rows": 1650,
        "actual_extracted_rows": len(all_records),
        "excluded_manifest_records_count": len(selection.excluded),
        "excluded_manifest_records": list(selection.excluded),
        "counts_by_month": dict(sorted(counts_by_month.items())),
        "counts_by_schema_variant_files": dict(sorted(counts_by_schema.items())),
        "counts_by_selected_worksheet_rows": dict(sorted(counts_by_worksheet.items())),
        "counts_by_disposition": dict(sorted(counts_by_disposition.items())),
        "counts_by_cell_type": dict(sorted(counts_by_cell_type.items())),
        "counts_by_anomaly": dict(sorted(counts_by_anomaly.items())),
        "post_extraction_hashes_unchanged": True,
        "file_summaries": file_summaries,
        "volatile_runtime_metadata": {
            "started_at_utc": started_at,
            "finished_at_utc": finished_at,
        },
    }

    with summary_path.open("w", encoding="utf-8", newline="\n") as fh:
        json.dump(summary, fh, indent=2, ensure_ascii=False, sort_keys=False)
        fh.write("\n")

    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="UPI Sentinel Phase 3A: read-only manifest-driven raw extraction."
    )
    parser.add_argument(
        "--project-root",
        type=Path,
        default=_default_project_root(),
        help="Path to UPI-Sentinel project root.",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=None,
        help="Path to ACQUISITION_MANIFEST.json (default: <project-root>/docs/ACQUISITION_MANIFEST.json).",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Output folder for local JSONL staging artifact (default: <project-root>/data/intermediate/extraction).",
    )
    args = parser.parse_args(argv)
    root = args.project_root.resolve()
    manifest_path = (args.manifest or (root / "docs" / "ACQUISITION_MANIFEST.json")).resolve()
    output_dir = (args.output_dir or (root / DEFAULT_OUTPUT_SUBDIR)).resolve()

    summary = run_extraction(root, manifest_path, output_dir)
    print(
        f"Extraction complete: files={summary['actual_approved_files']}, "
        f"months={summary['unique_source_months']}, "
        f"rows={summary['actual_extracted_rows']}, "
        f"output_sha256={summary['output_jsonl_sha256']}, "
        f"hashes_unchanged={summary['post_extraction_hashes_unchanged']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
