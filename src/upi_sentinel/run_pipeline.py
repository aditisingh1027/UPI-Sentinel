"""Single reproducible command to run the complete offline ETL pipeline.

Stages executed sequentially (fails fast & invalidates downstream validated outputs):
    1. Extraction      (Phase 3A, run_extract)
    2. Transformation  (Phase 3B, run_transform)
    3. Identity        (Phase 3C, run_identity)
    4. Validation      (Phase 3D, run_validate)

Usage (from project root using .venv):
    $env:PYTHONPATH = "src"
    & ".\\.venv\\Scripts\\python.exe" -m upi_sentinel.run_pipeline --intermediate-root "data/intermediate"
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from upi_sentinel.run_extract import main as extract_main
from upi_sentinel.run_identity import main as identity_main
from upi_sentinel.run_transform import main as transform_main
from upi_sentinel.run_validate import (
    invalidate_validation_outputs,
    main as validate_main,
)


def _default_project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run full offline UPI Sentinel ETL: Extract -> Transform -> Identity -> Validate."
    )
    parser.add_argument("--project-root", type=Path, default=_default_project_root())
    parser.add_argument("--intermediate-root", type=Path, default=None)
    parser.add_argument("--identity-config", type=Path, default=None)
    parser.add_argument("--baseline", type=Path, default=None)
    args = parser.parse_args(argv)

    root = args.project_root.resolve()
    inter = (args.intermediate_root or (root / "data/intermediate")).resolve()
    ext_dir = inter / "extraction"
    tr_dir = inter / "transformation"
    id_dir = inter / "identity"
    val_dir = inter / "validated"
    id_cfg = (args.identity_config or (root / "data/intermediate/identity/entity_mapping_private.json")).resolve()

    # Task 015B A5: invalidate previous validated readiness at start of pipeline run
    invalidate_validation_outputs(val_dir)

    print("=== [1/4] Extraction ===")
    rc = extract_main(["--project-root", str(root), "--output-dir", str(ext_dir)])
    if rc != 0:
        invalidate_validation_outputs(val_dir)
        print(f"Pipeline FAILED at Extraction (exit={rc}); downstream validated outputs invalidated.")
        return rc

    print("=== [2/4] Transformation ===")
    rc = transform_main(
        [
            "--project-root", str(root),
            "--extract-dir", str(ext_dir),
            "--output-dir", str(tr_dir),
        ]
    )
    if rc != 0:
        invalidate_validation_outputs(val_dir)
        print(f"Pipeline FAILED at Transformation (exit={rc}); downstream validated outputs invalidated.")
        return rc

    print("=== [3/4] Identity Resolution ===")
    rc = identity_main(
        [
            "--project-root", str(root),
            "--transform-dir", str(tr_dir),
            "--config", str(id_cfg),
            "--output-dir", str(id_dir),
        ]
    )
    if rc != 0:
        invalidate_validation_outputs(val_dir)
        print(f"Pipeline FAILED at Identity Resolution (exit={rc}); downstream validated outputs invalidated.")
        return rc

    print("=== [4/4] Final DQ Validation ===")
    val_args = [
        "--project-root", str(root),
        "--extract-dir", str(ext_dir),
        "--transform-dir", str(tr_dir),
        "--identity-dir", str(id_dir),
        "--identity-config", str(id_cfg),
        "--output-dir", str(val_dir),
    ]
    if args.baseline is not None:
        val_args.extend(["--baseline", str(args.baseline.resolve())])
    rc = validate_main(val_args)
    if rc != 0:
        invalidate_validation_outputs(val_dir)
        print(f"Pipeline FAILED at Validation (exit={rc}); validated outputs invalidated.")
        return rc

    print("=== Offline ETL pipeline COMPLETE (0 blocking errors) ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
