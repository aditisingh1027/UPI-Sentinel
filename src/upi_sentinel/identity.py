"""Auditable institution identity resolution & legal classification (Phase 3C, Tasks 013/013A/015B).

Design rules:
- Persisted immutable canonical member IDs (`MBR_<12 HEX>`) validated against `identity_seed`
  (inconsistencies reported loudly — never silently reassigned!).
- Explicit alias & classification config; fuzzy matching ONLY generates review candidates.
- Strict enforcement of alias `verification_status` (`A1`): unapproved aliases pointing to an
  approved bank NEVER become eligible verified facts!
- Strict config checks (`B1`): hash exact bytes read, reject `bool` for `is_bank`, validate
  ISO date format & ordering, reject static alias validity overlaps, reject duplicate/conflicting
  exclusion rules.
- Separates `unexpected_unresolved_rows` from `documented_exclusion_rows` (`A4`): returns
  `VALIDATED_WITH_APPROVED_EXCLUSIONS` when ONLY approved exclusions exist, and
  `REVIEW_STAGE_ONLY` on any unexpected unresolved row or collision.
- Preserves `is_bank` untouched when applying analytical exclusions.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from upi_sentinel.manifest import compute_sha256

MEMBER_ID_RE = re.compile(r"^MBR_[0-9A-F]{12}$")
DATE_MONTH_RE = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")
DATE_DAY_RE = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$")

APPROVED_MATCH_METHODS = frozenset(
    {
        "EXACT",
        "UNICODE_WHITESPACE_CLEAN",
        "CASE_PUNCT_SUFFIX_ALIAS",
        "MANUAL_APPROVED",
        "MANUAL_APPROVED_RENAME",
    }
)
ALLOWED_IDENTITY_STATUSES = frozenset(
    {
        "APPROVED",
        "UNRESOLVED_IDENTITY_AMBIGUITY",
        "UNRESOLVED_REPORTING_LABEL",
    }
)
ALLOWED_ALIAS_VERIFICATION_STATUSES = frozenset(
    {
        "APPROVED",
        "UNRESOLVED_IDENTITY_AMBIGUITY",
        "UNRESOLVED_REPORTING_LABEL",
    }
)
ALLOWED_MEMBER_TYPES = frozenset(
    {
        "COMMERCIAL_BANK",
        "PAYMENT_BANK",
        "SMALL_FINANCE_BANK",
        "RRB",
        "COOPERATIVE_BANK",
        "PPI_NON_BANK",
        "UNKNOWN_REVIEW",
    }
)


class IdentityError(RuntimeError):
    """Raised on fatal schema, integrity, or governance violations in identity resolution."""


def stable_member_id(identity_seed: str) -> str:
    """Compute a deterministic hash ID from an immutable creation seed."""
    norm = " ".join(identity_seed.strip().lower().split())
    if not norm:
        raise IdentityError("Cannot generate stable member_id for empty identity seed.")
    digest = hashlib.sha256(norm.encode("utf-8")).hexdigest()[:12].upper()
    return f"MBR_{digest}"


def _validate_date_token(value: str | None, label: str) -> str | None:
    """Validate optional YYYY-MM or YYYY-MM-DD real calendar date token."""
    if value is None:
        return None
    s = str(value).strip()
    if not s:
        raise IdentityError(f"Empty date string for {label}.")
    if DATE_MONTH_RE.match(s):
        return s
    if DATE_DAY_RE.match(s):
        try:
            date.fromisoformat(s)
        except ValueError as exc:
            raise IdentityError(f"Invalid calendar date for {label}: {s!r}") from exc
        return s
    raise IdentityError(f"Invalid date format for {label}: {s!r} (expected YYYY-MM or YYYY-MM-DD)")


def _month_bound(value: str | None, *, is_start: bool) -> str:
    if value is None:
        return "0000-00" if is_start else "9999-99"
    return value[:7]


def _check_date_order(start: str | None, end: str | None, label: str) -> None:
    if start is None or end is None:
        return
    # Compare day-level if both are YYYY-MM-DD, otherwise month-level
    if len(start) == 10 and len(end) == 10:
        if start > end:
            raise IdentityError(f"Invalid date order for {label}: {start!r} > {end!r}")
    elif start[:7] > end[:7]:
        raise IdentityError(f"Invalid date order for {label}: {start!r} > {end!r}")


def _period_in_range(period: str, start: str | None, end: str | None) -> bool:
    """Check YYYY-MM period inclusion against optional YYYY-MM or YYYY-MM-DD bounds."""
    if start is not None and period < start[:7]:
        return False
    if end is not None and period > end[:7]:
        return False
    return True


@dataclass(frozen=True)
class MemberRecord:
    member_id: str
    identity_seed: str
    canonical_name: str
    member_type: str
    is_bank: int | None
    identity_status: str
    effective_from: str | None
    effective_to: str | None
    amalgamation_effective_date: str | None
    second_schedule_notification_date: str | None
    evidence_ref: str
    evidence_url: str | None
    retrieved_date: str | None
    notes: str


@dataclass(frozen=True)
class AliasRule:
    raw_name_exact: str
    normalized_name_candidate: str
    member_id: str
    match_method: str
    valid_from: str | None
    valid_to: str | None
    reason: str
    evidence_ref: str
    verification_status: str


@dataclass(frozen=True)
class AnalyticalExclusionRule:
    """Conservative period-scoped exclusion rule (never alters is_bank!)."""

    rule_id: str
    verified_period: str
    member_ids: frozenset[str]
    exclusion_reason: str
    decision_ref: str
    rationale: str


@dataclass(frozen=True)
class IdentityConfig:
    schema_version: str
    members: dict[str, MemberRecord]
    aliases_by_raw: dict[str, list[AliasRule]]
    exclusion_rules: list[AnalyticalExclusionRule]
    config_sha256: str | None = None


def load_identity_config(config_path: Path) -> IdentityConfig:
    """Load and strictly validate persisted identity registry, aliases & exclusions."""
    if not config_path.is_file():
        raise IdentityError(f"Identity config not found: {config_path}")
    # Task 015B B1: hash the EXACT bytes that are parsed (no TOCTOU race!)
    raw_bytes = config_path.read_bytes()
    cfg_sha = hashlib.sha256(raw_bytes).hexdigest().upper()
    data = json.loads(raw_bytes.decode("utf-8"))

    if not isinstance(data.get("members"), list) or not isinstance(data.get("aliases"), list):
        raise IdentityError("Identity config must contain 'members' and 'aliases' lists.")

    members: dict[str, MemberRecord] = {}
    seen_canonical_names: set[str] = set()
    for idx, item in enumerate(data["members"]):
        cname = str(item.get("canonical_name", "")).strip()
        mid = str(item.get("member_id", "")).strip()
        seed = str(item.get("identity_seed") or "").strip()
        if not cname:
            raise IdentityError(f"Member #{idx} has empty canonical_name.")
        if not seed:
            seed = cname
        if not MEMBER_ID_RE.match(mid):
            raise IdentityError(
                f"Member #{idx} ({cname!r}) has invalid persisted member_id format: {mid!r}"
            )
        # Task 015B B1: verify persisted ID matches immutable identity_seed (never auto-reassign!)
        expected_mid = stable_member_id(seed)
        if mid != expected_mid:
            raise IdentityError(
                f"Member #{idx} ({cname!r}) persisted member_id {mid!r} inconsistent with "
                f"identity_seed {seed!r} (expected {expected_mid!r}); refusing silent reassignment."
            )
        if mid in members:
            raise IdentityError(
                f"Hash/persisted member_id collision at #{idx}: {mid!r} already assigned to {members[mid].canonical_name!r}"
            )
        if cname.lower() in seen_canonical_names:
            raise IdentityError(f"Duplicate canonical_name at #{idx}: {cname!r}")
        mtype = str(item.get("member_type", "")).strip()
        if mtype not in ALLOWED_MEMBER_TYPES:
            raise IdentityError(f"Invalid member_type {mtype!r} for {cname!r}")
        is_bank = item.get("is_bank")
        # Task 015B B1: reject Python bool (since isinstance(True, int) is True!)
        if isinstance(is_bank, bool) or is_bank not in (0, 1, None):
            raise IdentityError(f"Invalid is_bank {is_bank!r} for {cname!r} (must be int 0, int 1, or null)")
        id_status = str(item.get("identity_status", "")).strip()
        if id_status not in ALLOWED_IDENTITY_STATUSES:
            raise IdentityError(f"Invalid identity_status {id_status!r} for {cname!r}")
        if is_bank is not None and id_status != "APPROVED":
            raise IdentityError(
                f"Unresolved member {cname!r} ({id_status}) must have is_bank=null to fail closed!"
            )

        eff_from = _validate_date_token(item.get("effective_from"), f"member:{cname}.effective_from")
        eff_to = _validate_date_token(item.get("effective_to"), f"member:{cname}.effective_to")
        _check_date_order(eff_from, eff_to, f"member:{cname}.effective")
        amalg_dt = _validate_date_token(item.get("amalgamation_effective_date"), f"member:{cname}.amalgamation_effective_date")
        sched_dt = _validate_date_token(item.get("second_schedule_notification_date"), f"member:{cname}.second_schedule_notification_date")
        retr_dt = _validate_date_token(item.get("retrieved_date"), f"member:{cname}.retrieved_date")

        ev_ref = str(item.get("evidence_ref", "")).strip()
        if not ev_ref:
            raise IdentityError(f"Missing evidence_ref for member {cname!r}")

        members[mid] = MemberRecord(
            member_id=mid,
            identity_seed=seed,
            canonical_name=cname,
            member_type=mtype,
            is_bank=is_bank,
            identity_status=id_status,
            effective_from=eff_from,
            effective_to=eff_to,
            amalgamation_effective_date=amalg_dt,
            second_schedule_notification_date=sched_dt,
            evidence_ref=ev_ref,
            evidence_url=item.get("evidence_url"),
            retrieved_date=retr_dt,
            notes=str(item.get("notes", "")),
        )
        seen_canonical_names.add(cname.lower())

    aliases_by_raw: dict[str, list[AliasRule]] = defaultdict(list)
    seen_alias_tuples: set[tuple[str, str | None, str | None]] = set()
    for idx, item in enumerate(data["aliases"]):
        raw_exact = item.get("raw_name_exact")
        if not isinstance(raw_exact, str) or raw_exact == "":
            raise IdentityError(f"Alias #{idx} has invalid raw_name_exact.")
        norm_cand = str(item.get("normalized_name_candidate", "")).strip()
        mid = str(item.get("member_id", "")).strip()
        if mid not in members:
            raise IdentityError(f"Alias #{idx} ({raw_exact!r}) references unknown member_id {mid!r}")
        method = str(item.get("match_method", "")).strip()
        if method not in APPROVED_MATCH_METHODS:
            raise IdentityError(
                f"Alias #{idx} ({raw_exact!r}) uses disallowed match_method {method!r} (auto-fuzzy forbidden)"
            )
        # Task 015B A1: strictly validate alias verification_status!
        vstatus = str(item.get("verification_status", "")).strip()
        if vstatus not in ALLOWED_ALIAS_VERIFICATION_STATUSES:
            raise IdentityError(
                f"Alias #{idx} ({raw_exact!r}) has unknown or blank verification_status {vstatus!r}"
            )
        vfrom = _validate_date_token(item.get("valid_from"), f"alias:{raw_exact}.valid_from")
        vto = _validate_date_token(item.get("valid_to"), f"alias:{raw_exact}.valid_to")
        _check_date_order(vfrom, vto, f"alias:{raw_exact}.validity")
        dedup_key = (raw_exact, vfrom, vto)
        if dedup_key in seen_alias_tuples:
            raise IdentityError(f"Duplicate alias window key at #{idx}: {dedup_key}")
        seen_alias_tuples.add(dedup_key)
        aliases_by_raw[raw_exact].append(
            AliasRule(
                raw_name_exact=raw_exact,
                normalized_name_candidate=norm_cand,
                member_id=mid,
                match_method=method,
                valid_from=vfrom,
                valid_to=vto,
                reason=str(item.get("reason", "")).strip(),
                evidence_ref=str(item.get("evidence_ref", "")).strip(),
                verification_status=vstatus,
            )
        )

    # Task 015B B1: statically reject overlapping alias validity windows at LOAD time!
    for raw_exact, rules_list in aliases_by_raw.items():
        if len(rules_list) < 2:
            continue
        sorted_rules = sorted(
            rules_list,
            key=lambda r: (_month_bound(r.valid_from, is_start=True), _month_bound(r.valid_to, is_start=False)),
        )
        for i in range(len(sorted_rules) - 1):
            a, b = sorted_rules[i], sorted_rules[i + 1]
            a_end = _month_bound(a.valid_to, is_start=False)
            b_start = _month_bound(b.valid_from, is_start=True)
            if a_end >= b_start:
                raise IdentityError(
                    f"Overlapping alias validity windows for {raw_exact!r}: "
                    f"[{a.valid_from}..{a.valid_to}] overlaps [{b.valid_from}..{b.valid_to}]"
                )

    # Task 015B B1: reject duplicate rule_id & conflicting (period, member_id) exclusion rules!
    exclusion_rules: list[AnalyticalExclusionRule] = []
    seen_rule_ids: set[str] = set()
    seen_excl_keys: dict[tuple[str, str], str] = {}
    for idx, item in enumerate(data.get("analytical_exclusion_rules", [])):
        rid = str(item.get("rule_id", "")).strip()
        if not rid:
            raise IdentityError(f"Exclusion rule #{idx} missing rule_id.")
        if rid in seen_rule_ids:
            raise IdentityError(f"Duplicate exclusion rule_id: {rid!r}")
        seen_rule_ids.add(rid)
        vperiod = _validate_date_token(item.get("verified_period"), f"excl:{rid}.verified_period")
        if vperiod is None or not DATE_MONTH_RE.match(vperiod):
            raise IdentityError(f"Exclusion rule {rid!r} requires YYYY-MM verified_period, got {vperiod!r}")
        mids = frozenset(str(x).strip() for x in item.get("member_ids", []))
        if not mids:
            raise IdentityError(f"Exclusion rule #{idx} ({rid!r}) has empty member_ids.")
        unknown_mids = mids - set(members.keys())
        if unknown_mids:
            raise IdentityError(f"Exclusion rule {rid!r} references unknown member_ids: {sorted(unknown_mids)}")
        for mid in mids:
            ek = (vperiod, mid)
            if ek in seen_excl_keys:
                raise IdentityError(
                    f"Conflicting exclusion rules for {ek}: {seen_excl_keys[ek]!r} and {rid!r}"
                )
            seen_excl_keys[ek] = rid
        exclusion_rules.append(
            AnalyticalExclusionRule(
                rule_id=rid,
                verified_period=vperiod,
                member_ids=mids,
                exclusion_reason=str(item["exclusion_reason"]).strip(),
                decision_ref=str(item["decision_ref"]).strip(),
                rationale=str(item.get("rationale", "")).strip(),
            )
        )

    return IdentityConfig(
        schema_version=str(data.get("schema_version", "2.0")),
        members=members,
        aliases_by_raw=dict(aliases_by_raw),
        exclusion_rules=exclusion_rules,
        config_sha256=cfg_sha,
    )


def generate_fuzzy_candidates(
    normalized_names: list[str],
    *,
    threshold: float = 0.80,
) -> list[dict[str, Any]]:
    """Generate similarity-based REVIEW candidates ONLY — never auto-merges."""
    uniq = sorted(set(normalized_names))
    candidates: list[dict[str, Any]] = []
    for i in range(len(uniq)):
        a = uniq[i]
        al = a.lower()
        for j in range(i + 1, len(uniq)):
            b = uniq[j]
            bl = b.lower()
            if al == bl:
                continue
            ratio = SequenceMatcher(None, al, bl).ratio()
            if ratio >= threshold:
                candidates.append(
                    {
                        "name_a": a,
                        "name_b": b,
                        "similarity_ratio": round(ratio, 4),
                        "auto_merged": False,
                        "status": "REVIEW_CANDIDATE_ONLY",
                    }
                )
    candidates.sort(key=lambda c: (-c["similarity_ratio"], c["name_a"], c["name_b"]))
    return candidates


def load_and_verify_transformed_inputs(
    transformed_jsonl: Path,
    transform_summary_path: Path,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fail closed on missing, stale, or mismatched Task 012A transformed inputs."""
    if not transformed_jsonl.is_file():
        raise IdentityError(f"Transformed JSONL not found: {transformed_jsonl}")
    if not transform_summary_path.is_file():
        raise IdentityError(f"Transformation summary not found: {transform_summary_path}")

    tr_summary = json.loads(transform_summary_path.read_text(encoding="utf-8"))
    if tr_summary.get("batch_status") != "SUCCESS":
        raise IdentityError(
            f"Upstream transformation status is not SUCCESS: {tr_summary.get('batch_status')!r}"
        )
    expected_sha = str(tr_summary.get("output_transformed_jsonl_sha256", "")).strip().upper()
    actual_sha = compute_sha256(transformed_jsonl)
    if not expected_sha or actual_sha != expected_sha:
        raise IdentityError(
            f"Transformed JSONL SHA-256 mismatch: expected={expected_sha}, actual={actual_sha}"
        )

    rows: list[dict[str, Any]] = []
    with transformed_jsonl.open("r", encoding="utf-8") as fh:
        for line_no, line in enumerate(fh, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise IdentityError(f"Invalid JSON at line {line_no}: {exc}") from exc

    expected_rows = tr_summary.get("accepted_rows")
    if expected_rows is not None and len(rows) != int(expected_rows):
        raise IdentityError(
            f"Row count mismatch vs transformation summary: summary={expected_rows}, jsonl={len(rows)}"
        )
    return rows, tr_summary


def resolve_identities(
    transformed_rows: list[dict[str, Any]],
    config: IdentityConfig,
    *,
    fuzzy_threshold: float = 0.80,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    """Resolve identities, enforce alias verification, apply scoped exclusions, and reconcile."""
    enriched: list[dict[str, Any]] = []
    raw_names_seen: set[str] = set()
    norm_names_seen: set[str] = set()

    excl_lookup: dict[tuple[str, str], AnalyticalExclusionRule] = {}
    for er in config.exclusion_rules:
        for mid in er.member_ids:
            excl_lookup[(er.verified_period, mid)] = er

    for row in transformed_rows:
        raw_name = row["raw_member_name"]
        norm_name = row["normalized_name_candidate"]
        period = row["verified_period"]
        role = row.get("payment_role", "REMITTER")
        raw_names_seen.add(raw_name)
        norm_names_seen.add(norm_name)

        candidate_aliases = [
            ar
            for ar in config.aliases_by_raw.get(raw_name, [])
            if _period_in_range(period, ar.valid_from, ar.valid_to)
        ]

        if len(candidate_aliases) == 1:
            ar = candidate_aliases[0]
            mem = config.members[ar.member_id]
            cls_active = _period_in_range(period, mem.effective_from, mem.effective_to)

            # Task 015B A1: unapproved alias pointing to an approved bank MUST fail closed!
            if ar.verification_status != "APPROVED":
                is_bank_at_period: int | None = None
                cls_status = "UNRESOLVED_IDENTITY"
                eff_identity_status = ar.verification_status
            elif mem.identity_status != "APPROVED":
                is_bank_at_period = None
                cls_status = "UNRESOLVED_IDENTITY"
                eff_identity_status = mem.identity_status
            elif mem.is_bank is None:
                is_bank_at_period = None
                cls_status = "UNRESOLVED_CLASSIFICATION"
                eff_identity_status = mem.identity_status
            elif not cls_active:
                is_bank_at_period = None
                cls_status = "CLASSIFICATION_OUTSIDE_EFFECTIVE_DATES"
                eff_identity_status = mem.identity_status
            else:
                is_bank_at_period = mem.is_bank
                cls_status = "VERIFIED_BANK" if mem.is_bank == 1 else "VERIFIED_NON_BANK"
                eff_identity_status = mem.identity_status

            rec_out = {
                **row,
                "canonical_member_id": mem.member_id,
                "canonical_name": mem.canonical_name,
                "match_method": ar.match_method,
                "alias_reason": ar.reason,
                "alias_verification_status": ar.verification_status,
                "identity_status": eff_identity_status,
                "member_type": mem.member_type,
                "is_bank_static": mem.is_bank,
                "is_bank_at_period": is_bank_at_period,
                "classification_status": cls_status,
                "classification_effective_from": mem.effective_from,
                "classification_effective_to": mem.effective_to,
                "amalgamation_effective_date": mem.amalgamation_effective_date,
                "second_schedule_notification_date": mem.second_schedule_notification_date,
                "evidence_ref": mem.evidence_ref,
                "evidence_url": mem.evidence_url,
                "collision_flag": False,
                "collision_group_size": 1,
                "identity_disposition": "PENDING",
                "analytical_eligibility_banks_only": "PENDING",
                "analytical_eligibility_all_members": "PENDING",
                "counts_toward_watchlist_history_banks_only": False,
                "counts_toward_watchlist_history_all_members": False,
                "exclusion_reason": "NONE",
                "exclusion_decision_ref": None,
                "is_documented_exclusion": False,
                "payment_role": role,
            }
        elif len(candidate_aliases) > 1:
            rec_out = {
                **row,
                "canonical_member_id": None,
                "canonical_name": None,
                "match_method": "AMBIGUOUS_OVERLAPPING_ALIAS",
                "alias_reason": f"{len(candidate_aliases)} overlapping alias rules matched",
                "alias_verification_status": "CONFLICT",
                "identity_status": "UNRESOLVED_OVERLAPPING_ALIAS",
                "member_type": "UNKNOWN_REVIEW",
                "is_bank_static": None,
                "is_bank_at_period": None,
                "classification_status": "UNRESOLVED_IDENTITY",
                "classification_effective_from": None,
                "classification_effective_to": None,
                "amalgamation_effective_date": None,
                "second_schedule_notification_date": None,
                "evidence_ref": None,
                "evidence_url": None,
                "collision_flag": False,
                "collision_group_size": 1,
                "identity_disposition": "UNRESOLVED_IDENTITY_REVIEW",
                "analytical_eligibility_banks_only": "PENDING",
                "analytical_eligibility_all_members": "PENDING",
                "counts_toward_watchlist_history_banks_only": False,
                "counts_toward_watchlist_history_all_members": False,
                "exclusion_reason": "NONE",
                "exclusion_decision_ref": None,
                "is_documented_exclusion": False,
                "payment_role": role,
            }
        else:
            rec_out = {
                **row,
                "canonical_member_id": None,
                "canonical_name": None,
                "match_method": "UNMAPPED",
                "alias_reason": "No matching approved alias rule for raw_member_name + period",
                "alias_verification_status": "UNMAPPED",
                "identity_status": "UNRESOLVED_UNMAPPED",
                "member_type": "UNKNOWN_REVIEW",
                "is_bank_static": None,
                "is_bank_at_period": None,
                "classification_status": "UNRESOLVED_IDENTITY",
                "classification_effective_from": None,
                "classification_effective_to": None,
                "amalgamation_effective_date": None,
                "second_schedule_notification_date": None,
                "evidence_ref": None,
                "evidence_url": None,
                "collision_flag": False,
                "collision_group_size": 1,
                "identity_disposition": "UNRESOLVED_IDENTITY_REVIEW",
                "analytical_eligibility_banks_only": "PENDING",
                "analytical_eligibility_all_members": "PENDING",
                "counts_toward_watchlist_history_banks_only": False,
                "counts_toward_watchlist_history_all_members": False,
                "exclusion_reason": "NONE",
                "exclusion_decision_ref": None,
                "is_documented_exclusion": False,
                "payment_role": role,
            }
        enriched.append(rec_out)

    # Pass 2: post-mapping (canonical_member_id, verified_period, payment_role) collisions
    key_to_indices: dict[tuple[str, str, str], list[int]] = defaultdict(list)
    for idx, rec in enumerate(enriched):
        mid = rec["canonical_member_id"]
        if mid is not None:
            key_to_indices[(mid, rec["verified_period"], rec["payment_role"])].append(idx)

    collisions: list[dict[str, Any]] = []
    for (mid, period, role), idxs in sorted(key_to_indices.items()):
        if len(idxs) > 1:
            for idx in idxs:
                enriched[idx]["collision_flag"] = True
                enriched[idx]["collision_group_size"] = len(idxs)
            collisions.append(
                {
                    "canonical_member_id": mid,
                    "canonical_name": enriched[idxs[0]]["canonical_name"],
                    "verified_period": period,
                    "payment_role": role,
                    "row_count": len(idxs),
                    "excel_row_nums": sorted(enriched[idx]["excel_row_num"] for idx in idxs),
                }
            )

    # Pass 3: finalize mutually exclusive dispositions & separate approved exclusions from unexpected issues!
    disp_counts: Counter[str] = Counter()
    cls_x_type: dict[str, Counter[str]] = defaultdict(Counter)
    elig_banks_counts: Counter[str] = Counter()
    elig_all_counts: Counter[str] = Counter()
    excl_reason_month: dict[str, Counter[str]] = defaultdict(Counter)
    excl_reason_totals: Counter[str] = Counter()
    excl_reason_entity: dict[str, Counter[str]] = defaultdict(Counter)
    elig_banks_by_month: Counter[str] = Counter()
    elig_non_bank_all_by_month: Counter[str] = Counter()
    excl_all_scopes_by_month: Counter[str] = Counter()

    observed_member_ids: set[str] = set()
    observed_approved_member_ids: set[str] = set()
    observed_verified_bank_ids: set[str] = set()
    observed_verified_non_bank_ids: set[str] = set()
    observed_unresolved_member_ids: set[str] = set()
    approved_aliases_observed: set[str] = set()
    unresolved_aliases_observed: set[str] = set()
    unresolved_periods_by_member: dict[str, set[str]] = defaultdict(set)
    documented_exclusion_rows = 0
    unexpected_unresolved_rows = 0

    for rec in enriched:
        mid = rec["canonical_member_id"]
        period = rec["verified_period"]
        cls_status = rec["classification_status"]
        mtype = rec["member_type"]
        if mid is not None:
            observed_member_ids.add(mid)

        if rec["collision_flag"]:
            disp = "COLLISION_REVIEW_BLOCKED"
        elif rec["identity_status"] != "APPROVED":
            disp = "UNRESOLVED_IDENTITY_REVIEW"
            lbl = mid or f"UNMAPPED:{rec['raw_member_name']}"
            unresolved_periods_by_member[lbl].add(period)
            if mid:
                observed_unresolved_member_ids.add(mid)
            unresolved_aliases_observed.add(rec["raw_member_name"])
        elif rec["is_bank_at_period"] == 1:
            disp = "RESOLVED_VERIFIED_BANK"
            observed_approved_member_ids.add(mid)
            observed_verified_bank_ids.add(mid)
            approved_aliases_observed.add(rec["raw_member_name"])
        elif rec["is_bank_at_period"] == 0:
            disp = "RESOLVED_VERIFIED_NON_BANK"
            observed_approved_member_ids.add(mid)
            observed_verified_non_bank_ids.add(mid)
            approved_aliases_observed.add(rec["raw_member_name"])
        else:
            disp = "UNRESOLVED_CLASSIFICATION_REVIEW"
            unresolved_periods_by_member[mid].add(period)
            observed_unresolved_member_ids.add(mid)
            approved_aliases_observed.add(rec["raw_member_name"])

        rec["identity_disposition"] = disp
        disp_counts[disp] += 1
        cls_x_type[cls_status][mtype] += 1

        scoped_excl = excl_lookup.get((period, mid)) if mid is not None else None
        is_doc_excl = False
        is_unexpected = False
        if rec["collision_flag"]:
            e_banks, e_all = "EXCLUDED", "EXCLUDED"
            reason, dref = "POST_MAPPING_COLLISION", "DEC-037"
            is_unexpected = True
        elif scoped_excl is not None:
            e_banks, e_all = "EXCLUDED", "EXCLUDED"
            reason, dref = scoped_excl.exclusion_reason, scoped_excl.decision_ref
            is_doc_excl = True
        elif rec["identity_status"] in {"UNRESOLVED_IDENTITY_AMBIGUITY", "UNRESOLVED_REPORTING_LABEL"}:
            # Explicitly declared in config as unresolved identity/reporting label
            e_banks, e_all = "EXCLUDED", "EXCLUDED"
            reason = rec["identity_status"]
            dref = "DEC-037"
            is_doc_excl = True
        elif rec["identity_status"] != "APPROVED":
            # UNMAPPED or OVERLAPPING_ALIAS — unexpected!
            e_banks, e_all = "EXCLUDED", "EXCLUDED"
            reason = rec["identity_status"]
            dref = None
            is_unexpected = True
        elif cls_status == "CLASSIFICATION_OUTSIDE_EFFECTIVE_DATES":
            e_banks, e_all = "EXCLUDED", "EXCLUDED"
            reason, dref = "POST_AMALGAMATION_LEGACY_LABEL", "DEC-037"
            is_doc_excl = True
        elif rec["is_bank_at_period"] is None:
            e_banks, e_all = "EXCLUDED", "EXCLUDED"
            reason, dref = "UNRESOLVED_CLASSIFICATION", None
            is_unexpected = True
        elif rec["is_bank_at_period"] == 0:
            e_banks, e_all = "EXCLUDED", "ELIGIBLE"
            reason, dref = "NON_BANK_PPI_OUT_OF_BANKS_ONLY_SCOPE", "DEC-028"
        else:
            e_banks, e_all = "ELIGIBLE", "ELIGIBLE"
            reason, dref = "NONE", None

        if is_doc_excl:
            documented_exclusion_rows += 1
        if is_unexpected:
            unexpected_unresolved_rows += 1

        rec["analytical_eligibility_banks_only"] = e_banks
        rec["analytical_eligibility_all_members"] = e_all
        rec["counts_toward_watchlist_history_banks_only"] = (e_banks == "ELIGIBLE")
        rec["counts_toward_watchlist_history_all_members"] = (e_all == "ELIGIBLE")
        rec["exclusion_reason"] = reason
        rec["exclusion_decision_ref"] = dref
        rec["is_documented_exclusion"] = is_doc_excl

        elig_banks_counts[e_banks] += 1
        elig_all_counts[e_all] += 1
        if e_banks == "ELIGIBLE":
            elig_banks_by_month[period] += 1
        elif e_all == "ELIGIBLE":
            elig_non_bank_all_by_month[period] += 1
        else:
            excl_all_scopes_by_month[period] += 1
            excl_reason_month[reason][period] += 1
            excl_reason_totals[reason] += 1
            excl_reason_entity[reason][str(rec.get("canonical_name") or rec["raw_member_name"])] += 1

    enriched.sort(key=lambda r: (r["verified_period"], r["excel_row_num"]))
    fuzzy_candidates = generate_fuzzy_candidates(list(norm_names_seen), threshold=fuzzy_threshold)

    # Task 015B A4: separate unexpected unresolved rows from explicitly approved exclusions!
    if unexpected_unresolved_rows > 0 or len(collisions) > 0:
        batch_status = "REVIEW_STAGE_ONLY"
        ready_for_validation = False
    elif documented_exclusion_rows > 0:
        batch_status = "VALIDATED_WITH_APPROVED_EXCLUSIONS"
        ready_for_validation = True
    else:
        batch_status = "VALIDATED_COMPLETE"
        ready_for_validation = True

    configured_approved_aliases = sum(
        1 for rules in config.aliases_by_raw.values() for ar in rules if ar.verification_status == "APPROVED"
    )
    configured_unresolved_aliases = sum(
        1 for rules in config.aliases_by_raw.values() for ar in rules if ar.verification_status != "APPROVED"
    )

    cls_x_type_out = {
        cls_k: {
            "subtotal_rows": sum(cnt.values()),
            "by_member_type": dict(sorted(cnt.items())),
        }
        for cls_k, cnt in sorted(cls_x_type.items())
    }

    summary: dict[str, Any] = {
        "stage": "phase_3c_identity_resolution",
        "batch_status": batch_status,
        "ready_for_validation_gate": ready_for_validation,
        "production_ready_fact_dataset": (unexpected_unresolved_rows == 0 and len(collisions) == 0 and documented_exclusion_rows == 0),
        "input_rows": len(transformed_rows),
        "output_rows": len(enriched),
        "reconciled_row_sum": sum(disp_counts.values()),
        "reconciliation_exact_match": (sum(disp_counts.values()) == len(transformed_rows)),
        "documented_exclusion_rows": documented_exclusion_rows,
        "unexpected_unresolved_rows": unexpected_unresolved_rows,
        "distinct_raw_names": len(raw_names_seen),
        "distinct_normalized_candidates": len(norm_names_seen),
        "entity_counts": {
            "configured_canonical_entities": len(config.members),
            "observed_canonical_entities": len(observed_member_ids),
            "observed_approved_canonical_entities_active": len(observed_approved_member_ids),
            "observed_verified_bank_entities_active": len(observed_verified_bank_ids),
            "observed_verified_non_bank_entities_active": len(observed_verified_non_bank_ids),
            "observed_entities_with_any_unresolved_or_expired_row": len(observed_unresolved_member_ids),
        },
        "alias_counts": {
            "configured_total_alias_rules": configured_approved_aliases + configured_unresolved_aliases,
            "configured_approved_alias_rules": configured_approved_aliases,
            "configured_unresolved_alias_rules": configured_unresolved_aliases,
            "observed_approved_raw_names": len(approved_aliases_observed),
            "observed_unresolved_raw_names": len(unresolved_aliases_observed),
        },
        "post_mapping_collision_groups": len(collisions),
        "post_mapping_collision_rows": disp_counts["COLLISION_REVIEW_BLOCKED"],
        "collisions": collisions,
        "counts_by_disposition_mutually_exclusive": dict(sorted(disp_counts.items())),
        "counts_by_classification_and_member_type": cls_x_type_out,
        "unresolved_periods_by_member_id": {
            k: sorted(v) for k, v in sorted(unresolved_periods_by_member.items())
        },
        "fuzzy_review_candidates_count": len(fuzzy_candidates),
    }

    eligibility_summary: dict[str, Any] = {
        "stage": "phase_3c_analytical_eligibility_summary",
        "coverage_label": "FILTERED_VERIFIED_TOP50_SUBSET_NOT_COMPLETE_NPCI_ECOSYSTEM",
        "total_source_rows_preserved": len(enriched),
        "banks_only_scope": {
            "eligible_rows": elig_banks_counts["ELIGIBLE"],
            "excluded_rows": elig_banks_counts["EXCLUDED"],
        },
        "all_members_scope": {
            "eligible_rows": elig_all_counts["ELIGIBLE"],
            "excluded_rows": elig_all_counts["EXCLUDED"],
            "eligible_verified_bank_rows": elig_banks_counts["ELIGIBLE"],
            "eligible_verified_non_bank_rows": elig_all_counts["ELIGIBLE"] - elig_banks_counts["ELIGIBLE"],
        },
        "exclusions_all_scopes_by_reason_total": dict(sorted(excl_reason_totals.items())),
        "exclusions_all_scopes_by_reason_and_entity": {
            reason: dict(sorted(ec.items()))
            for reason, ec in sorted(excl_reason_entity.items())
        },
        "exclusions_all_scopes_by_reason_and_month": {
            reason: dict(sorted(mc.items()))
            for reason, mc in sorted(excl_reason_month.items())
        },
        "monthly_coverage_counts": {
            p: {
                "eligible_banks": elig_banks_by_month[p],
                "eligible_non_banks": elig_non_bank_all_by_month[p],
                "eligible_all_members": elig_banks_by_month[p] + elig_non_bank_all_by_month[p],
                "excluded_all_scopes": excl_all_scopes_by_month[p],
            }
            for p in sorted({r["verified_period"] for r in enriched})
        },
    }
    return enriched, fuzzy_candidates, summary, eligibility_summary
