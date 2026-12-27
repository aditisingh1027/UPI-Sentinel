"""Manifest loading, allowlist filtering, and SHA-256 integrity checks.

Phase 3A (Task 011): strictly read-only and fail-closed.
Never modifies source files or the acquisition manifest.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

APPROVED_REMITTER_STATUSES = frozenset(
    {
        "VALID",
        "VALID_WITH_SCHEMA_OR_SENTINEL_FLAGS",
        "VALID_WITH_QUALITY_FLAGS",
        "VERIFIED_VIA_PORTAL_CROSSCHECK_STALE_BANNER",
    }
)

KNOWN_EXCLUDED_REMITTER_STATUSES = frozenset(
    {
        "QUARANTINED_DUPLICATE_OF_2026_04",
        "QUARANTINED_INVALID_HTML_SHELL",
    }
)

SENTINEL_PATH_PARTS = frozenset({"quarantine"})


class ManifestError(RuntimeError):
    """Raised when the manifest or an approved source file fails validation."""


@dataclass(frozen=True)
class ApprovedSourceFile:
    """Validated metadata for one approved remitter workbook."""

    period: str
    role: str
    filename: str
    relative_path: str
    absolute_path: Path
    sha256: str
    size_bytes: int
    validation_status: str
    primary_sheet_name: str | None
    primary_col_count: int | None
    has_udir_columns: bool | None
    banner_period: str | None
    pct_format_convention: str | None
    manifest_anomalies: tuple[str, ...]


@dataclass(frozen=True)
class ManifestSelection:
    """Partitioned manifest records ready for extraction and reconciliation."""

    manifest_version: str
    approved: tuple[ApprovedSourceFile, ...]
    excluded: tuple[dict[str, Any], ...]


def compute_sha256(path: Path) -> str:
    """Return uppercase hexadecimal SHA-256 digest of a file (read-only)."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def _resolve_safe_path(project_root: Path, relative_path: str) -> Path:
    root_resolved = project_root.resolve()
    target = (root_resolved / Path(relative_path)).resolve()
    try:
        target.relative_to(root_resolved)
    except ValueError as exc:
        raise ManifestError(
            f"Path escapes project root: {relative_path!r}"
        ) from exc
    return target


def load_approved_remitter_sources(
    project_root: Path,
    manifest_path: Path,
) -> ManifestSelection:
    """Load manifest, select strictly approved remitter files, and verify hashes.

    Fails closed on:
    - Missing manifest fields
    - Unknown remitter validation_status (unknown source version/state)
    - Duplicate approved records for the same reporting month
    - Quarantine path referenced by an approved record
    - Path traversal outside project root
    - Missing file on disk or SHA-256 mismatch
    """
    if not manifest_path.is_file():
        raise ManifestError(f"Manifest not found: {manifest_path}")

    with manifest_path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)

    records = data.get("records")
    if not isinstance(records, list):
        raise ManifestError("Manifest 'records' must be a list.")

    approved: list[ApprovedSourceFile] = []
    excluded: list[dict[str, Any]] = []
    seen_periods: dict[str, str] = {}
    seen_hashes: dict[str, str] = {}

    for rec in records:
        role = str(rec.get("role", "")).strip()
        status = str(rec.get("validation_status", "")).strip()
        rel_path = str(rec.get("relative_path", "")).strip()
        period = str(rec.get("period", "")).strip()
        filename = str(rec.get("filename", "")).strip()

        if role != "remitter":
            excluded.append(
                {
                    "period": period or None,
                    "role": role,
                    "filename": filename,
                    "relative_path": rel_path,
                    "validation_status": status,
                    "exclusion_reason": f"non_remitter_role:{role}",
                }
            )
            continue

        if status in KNOWN_EXCLUDED_REMITTER_STATUSES:
            excluded.append(
                {
                    "period": period or None,
                    "role": role,
                    "filename": filename,
                    "relative_path": rel_path,
                    "validation_status": status,
                    "exclusion_reason": "quarantined_in_manifest",
                }
            )
            continue

        if status not in APPROVED_REMITTER_STATUSES:
            raise ManifestError(
                f"Unknown remitter validation_status {status!r} for {filename!r}"
            )

        if not period or not rel_path or not filename:
            raise ManifestError(f"Approved record missing required fields: {rec!r}")

        expected_hash = str(rec.get("sha256", "")).strip().upper()
        if len(expected_hash) != 64:
            raise ManifestError(
                f"Invalid or missing SHA-256 for approved record {filename!r}"
            )

        if any(part.lower() in SENTINEL_PATH_PARTS for part in Path(rel_path).parts):
            raise ManifestError(
                f"Approved record points inside quarantine folder: {rel_path!r}"
            )

        if period in seen_periods:
            raise ManifestError(
                f"Duplicate approved remitter period {period!r}: "
                f"{seen_periods[period]!r} and {filename!r}"
            )
        seen_periods[period] = filename

        if expected_hash in seen_hashes:
            raise ManifestError(
                f"Duplicate SHA-256 among approved files: "
                f"{seen_hashes[expected_hash]!r} and {filename!r}"
            )
        seen_hashes[expected_hash] = filename

        abs_path = _resolve_safe_path(project_root, rel_path)
        if not abs_path.is_file():
            raise ManifestError(
                f"Approved source file missing on disk: {rel_path} ({abs_path})"
            )

        actual_hash = compute_sha256(abs_path)
        if actual_hash != expected_hash:
            raise ManifestError(
                f"SHA-256 mismatch for {filename!r}: "
                f"expected={expected_hash}, actual={actual_hash}"
            )

        approved.append(
            ApprovedSourceFile(
                period=period,
                role=role,
                filename=filename,
                relative_path=rel_path,
                absolute_path=abs_path,
                sha256=expected_hash,
                size_bytes=int(rec.get("size_bytes", abs_path.stat().st_size)),
                validation_status=status,
                primary_sheet_name=rec.get("primary_sheet_name"),
                primary_col_count=rec.get("primary_col_count"),
                has_udir_columns=rec.get("has_udir_columns"),
                banner_period=rec.get("banner_period"),
                pct_format_convention=rec.get("pct_format_convention"),
                manifest_anomalies=tuple(str(a) for a in rec.get("anomalies", [])),
            )
        )

    approved.sort(key=lambda s: (s.period, s.filename))
    excluded.sort(key=lambda r: (r["period"] or "", r["role"], r["filename"]))

    return ManifestSelection(
        manifest_version=str(data.get("manifest_version", "unknown")),
        approved=tuple(approved),
        excluded=tuple(excluded),
    )
