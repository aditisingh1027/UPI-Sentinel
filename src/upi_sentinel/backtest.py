"""Leakage-controlled walk-forward watchlist backtesting core (Phase 6A/6B, Tasks 021 & 022B).

Design guarantees:
- Exact `decimal.Decimal` arithmetic throughout (zero binary float conversions;
  rejects `float` and `bool` inputs inside `Observation`).
- Strict config validation (`validate_backtest_config`): rejects unknown keys,
  invalid values, and binds `history_window_months == 6`,
  `future_membership_filter == False`, and `backfill_unobservable_slots == False`.
- Structural leakage prevention: `select_watchlist_at_cutoff()` receives ONLY
  historical records with `month_seq <= cutoff_seq` (`t - pub_lag_months`).
  Future records and target-month membership are physically inaccessible to it.
- Strict calendar continuity: missing months (2026-05, 2026-09) and Top-50
  absences NEVER bridge eligibility windows or turnover calculations.
- Fail-closed capacity rule: raises `BacktestError` if `|eligible_pool| < K`
  (frozen methodology does not authorize reduced-size watchlists).
- Missing target-month outcomes stay `outcome_observable = 0` (`NULL` metrics),
  never zero failures, never backfilled.
- Zero-volume month note: if total target-month volume is 0, `bench` is `None`,
  coverage ratios return `None`, and hit count is 0 with `precision_*` reported
  relative to the `bench is not None` guard (documented in Phase 6B report).
- Zero production MySQL writes.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Mapping, Sequence

STRATEGIES = ("S1", "S2", "S3", "S4", "S5", "S6")
PCT_QUANT = Decimal("0.0001")  # SA-5 common 2-decimal-percent precision (0.01% = 0.0001 fraction)

_ALLOWED_TOP_KEYS = frozenset({
    "schema_version", "methodology_version", "pre_registration_status",
    "primary_scope", "primary_window", "strategies", "principal_baseline",
    "simple_control", "tie_breaks", "eligibility_rule", "primary_metric",
    "reference_baselines", "rounding_rules", "sensitivity_runs",
})
_ALLOWED_WINDOW_KEYS = frozenset({
    "label", "start_month", "end_month", "expected_target_months",
    "pub_lag_months", "history_window_months", "k_capacity",
    "benchmark_method", "precision_mode", "stability_halves",
})
_ALLOWED_SENS_KEYS = frozenset({
    "run_label", "population_scope", "benchmark_method", "pub_lag_months",
    "k_capacity", "precision_mode", "start_month", "end_month",
    "expected_target_months", "history_window_months",
})
_ALLOWED_ELIG_KEYS = frozenset({
    "description", "future_membership_filter", "backfill_unobservable_slots",
    "missing_outcome_treatment",
})
_ALLOWED_SCOPES = frozenset({"BANKS_ONLY", "ALL_MEMBERS"})
_ALLOWED_BENCHES = frozenset({"VOL_WEIGHTED_TD", "MEDIAN_TD"})
_ALLOWED_PREC_MODES = frozenset({"NATIVE", "ROUND_2DP_PCT"})


class BacktestError(RuntimeError):
    """Raised on configuration, data-contract, capacity, or leakage violation."""


def _is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def validate_backtest_config(cfg: Mapping[str, Any]) -> None:
    """Strictly validate backtest_config.json keys and frozen values (fail closed)."""
    if not isinstance(cfg, Mapping):
        raise BacktestError("Backtest config must be a JSON object.")
    unknown_top = set(cfg.keys()) - _ALLOWED_TOP_KEYS
    if unknown_top:
        raise BacktestError(f"Unknown top-level config keys: {sorted(unknown_top)}")
    missing_top = _ALLOWED_TOP_KEYS - set(cfg.keys())
    if missing_top:
        raise BacktestError(f"Missing required top-level config keys: {sorted(missing_top)}")

    if cfg["methodology_version"] != "1.1-frozen":
        raise BacktestError(f"Unsupported methodology_version: {cfg['methodology_version']!r}")
    if cfg["primary_scope"] not in _ALLOWED_SCOPES:
        raise BacktestError(f"Invalid primary_scope: {cfg['primary_scope']!r}")
    if cfg["primary_metric"] != "observed_excess_td_coverage":
        raise BacktestError(f"Unsupported primary_metric: {cfg['primary_metric']!r}")
    if cfg["principal_baseline"] != "S4" or cfg["simple_control"] != "S1":
        raise BacktestError("principal_baseline must be 'S4' and simple_control must be 'S1'.")

    pw = cfg["primary_window"]
    if not isinstance(pw, Mapping):
        raise BacktestError("primary_window must be an object.")
    if set(pw.keys()) - _ALLOWED_WINDOW_KEYS:
        raise BacktestError(f"Unknown primary_window keys: {sorted(set(pw.keys()) - _ALLOWED_WINDOW_KEYS)}")
    if not _is_strict_int(pw.get("history_window_months")) or pw["history_window_months"] != 6:
        raise BacktestError("Frozen methodology requires history_window_months == 6 (strict int).")
    if not _is_strict_int(pw.get("k_capacity")) or pw["k_capacity"] <= 0:
        raise BacktestError("k_capacity must be a positive strict int.")
    if pw.get("pub_lag_months") not in (1, 2) or isinstance(pw.get("pub_lag_months"), bool):
        raise BacktestError("pub_lag_months must be 1 or 2.")
    if pw.get("benchmark_method") not in _ALLOWED_BENCHES:
        raise BacktestError(f"Invalid primary benchmark_method: {pw.get('benchmark_method')!r}")
    if pw.get("precision_mode") not in _ALLOWED_PREC_MODES:
        raise BacktestError(f"Invalid primary precision_mode: {pw.get('precision_mode')!r}")
    if not _is_strict_int(pw.get("expected_target_months")) or pw["expected_target_months"] <= 0:
        raise BacktestError("expected_target_months must be a positive strict int.")

    elig = cfg["eligibility_rule"]
    if not isinstance(elig, Mapping):
        raise BacktestError("eligibility_rule must be an object.")
    if set(elig.keys()) - _ALLOWED_ELIG_KEYS:
        raise BacktestError(f"Unknown eligibility_rule keys: {sorted(set(elig.keys()) - _ALLOWED_ELIG_KEYS)}")
    if elig.get("future_membership_filter") is not False:
        raise BacktestError("future_membership_filter must be explicitly false.")
    if elig.get("backfill_unobservable_slots") is not False:
        raise BacktestError("backfill_unobservable_slots must be explicitly false.")
    if elig.get("missing_outcome_treatment") != "REMAIN_UNOBSERVABLE_NULL_NEVER_ZERO":
        raise BacktestError("Unsupported missing_outcome_treatment.")

    sens = cfg["sensitivity_runs"]
    if not isinstance(sens, list) or not sens:
        raise BacktestError("sensitivity_runs must be a non-empty list.")
    seen_labels = {str(pw["label"])}
    for s in sens:
        if not isinstance(s, Mapping):
            raise BacktestError("Each sensitivity run must be an object.")
        if set(s.keys()) - _ALLOWED_SENS_KEYS:
            raise BacktestError(f"Unknown sensitivity run keys: {sorted(set(s.keys()) - _ALLOWED_SENS_KEYS)}")
        lbl = str(s.get("run_label", ""))
        if not lbl or lbl in seen_labels:
            raise BacktestError(f"Invalid or duplicate run_label: {lbl!r}")
        seen_labels.add(lbl)
        if s.get("population_scope") not in _ALLOWED_SCOPES:
            raise BacktestError(f"{lbl}: invalid population_scope {s.get('population_scope')!r}")
        if s.get("benchmark_method") not in _ALLOWED_BENCHES:
            raise BacktestError(f"{lbl}: invalid benchmark_method {s.get('benchmark_method')!r}")
        if s.get("precision_mode") not in _ALLOWED_PREC_MODES:
            raise BacktestError(f"{lbl}: invalid precision_mode {s.get('precision_mode')!r}")
        if s.get("pub_lag_months") not in (1, 2) or isinstance(s.get("pub_lag_months"), bool):
            raise BacktestError(f"{lbl}: pub_lag_months must be 1 or 2.")
        if not _is_strict_int(s.get("k_capacity")) or s["k_capacity"] <= 0:
            raise BacktestError(f"{lbl}: k_capacity must be a positive strict int.")
        if "history_window_months" in s and (not _is_strict_int(s["history_window_months"]) or s["history_window_months"] != 6):
            raise BacktestError(f"{lbl}: frozen history_window_months must be 6.")


@dataclass(frozen=True)
class Observation:
    calendar_month_id: int
    month_label: str
    month_seq: int
    member_id: str
    total_volume_mn: Decimal
    approved_rate: Decimal
    bd_rate: Decimal
    td_rate: Decimal
    pct_format_convention: str = "UNKNOWN"

    def __post_init__(self) -> None:
        if not _is_strict_int(self.calendar_month_id) or not _is_strict_int(self.month_seq):
            raise BacktestError("calendar_month_id and month_seq must be strict ints.")
        for fname in ("total_volume_mn", "approved_rate", "bd_rate", "td_rate"):
            val = getattr(self, fname)
            if not isinstance(val, Decimal):
                raise BacktestError(f"{fname} must be Decimal (got {type(val).__name__}).")


@dataclass(frozen=True)
class SelectionRecord:
    strategy_code: str
    target_month_label: str
    target_month_seq: int
    decision_month_label: str
    decision_month_seq: int
    k_capacity: int
    member_id: str
    strategy_rank: int
    selection_score: Decimal
    tie_broken_flag: int
    s6_boundary_tie: int
    s6_final_id_tie: int


def _round_rate_sa5(rate: Decimal) -> Decimal:
    return rate.quantize(PCT_QUANT, rounding=ROUND_HALF_UP)


def apply_precision_mode_with_stats(
    obs_list: Sequence[Observation],
    precision_mode: str,
) -> tuple[list[Observation], dict[str, Any]]:
    """Apply SA-5 rounding strictly to 2025-2026 float-origin observations."""
    if precision_mode == "NATIVE":
        return list(obs_list), {
            "precision_mode": "NATIVE",
            "eligible_2025_2026_float_rows": 0,
            "modified_rows": 0,
            "sa5_status": "NOT_APPLICABLE",
        }
    if precision_mode == "ROUND_2DP_PCT":
        out: list[Observation] = []
        eligible_rows = 0
        modified_rows = 0
        for o in obs_list:
            is_sa5_scope = (
                o.month_label[:4] in ("2025", "2026")
                and o.pct_format_convention == "EXCEL_DECIMAL_FLOAT_0_1"
            )
            if is_sa5_scope:
                eligible_rows += 1
                ar = _round_rate_sa5(o.approved_rate)
                br = _round_rate_sa5(o.bd_rate)
                tr = _round_rate_sa5(o.td_rate)
                if ar != o.approved_rate or br != o.bd_rate or tr != o.td_rate:
                    modified_rows += 1
                out.append(Observation(
                    calendar_month_id=o.calendar_month_id,
                    month_label=o.month_label,
                    month_seq=o.month_seq,
                    member_id=o.member_id,
                    total_volume_mn=o.total_volume_mn,
                    approved_rate=ar,
                    bd_rate=br,
                    td_rate=tr,
                    pct_format_convention=o.pct_format_convention,
                ))
            else:
                out.append(o)
        status = (
            "VACUOUS_NO_PRECISION_DIFFERENCE"
            if modified_rows == 0
            else "APPLIED_PRECISION_MODIFIED"
        )
        return out, {
            "precision_mode": "ROUND_2DP_PCT",
            "scope_rule": "year IN (2025, 2026) AND pct_format_convention == EXCEL_DECIMAL_FLOAT_0_1",
            "eligible_2025_2026_float_rows": eligible_rows,
            "modified_rows": modified_rows,
            "sa5_status": status,
        }
    raise BacktestError(f"Unsupported precision_mode: {precision_mode!r}")


def apply_precision_mode(obs_list: Sequence[Observation], precision_mode: str) -> list[Observation]:
    out, _ = apply_precision_mode_with_stats(obs_list, precision_mode)
    return out


def _median_decimal(values: Sequence[Decimal]) -> Decimal | None:
    n = len(values)
    if n == 0:
        return None
    s = sorted(values)
    mid = n // 2
    if n % 2 == 1:
        return s[mid]
    return (s[mid - 1] + s[mid]) / Decimal(2)


def compute_month_stats(
    obs_in_month: Sequence[Observation],
    benchmark_method: str,
) -> tuple[Decimal | None, dict[str, Decimal], dict[str, Decimal], Decimal, Decimal, Decimal]:
    """Compute peer benchmark, per-member F & E, and totals using exact Decimal."""
    if not obs_in_month:
        return None, {}, {}, Decimal(0), Decimal(0), Decimal(0)
    tot_vol = sum((o.total_volume_mn for o in obs_in_month), Decimal(0))
    tot_f = sum((o.total_volume_mn * o.td_rate for o in obs_in_month), Decimal(0))
    if benchmark_method == "VOL_WEIGHTED_TD":
        bench = (tot_f / tot_vol) if tot_vol > 0 else None
    elif benchmark_method == "MEDIAN_TD":
        bench = _median_decimal([o.td_rate for o in obs_in_month])
    else:
        raise BacktestError(f"Unsupported benchmark_method: {benchmark_method!r}")

    f_map: dict[str, Decimal] = {}
    e_map: dict[str, Decimal] = {}
    tot_e = Decimal(0)
    for o in obs_in_month:
        f_val = o.total_volume_mn * o.td_rate
        f_map[o.member_id] = f_val
        if bench is None:
            e_val = Decimal(0)
        else:
            gap = o.td_rate - bench
            e_val = o.total_volume_mn * gap if gap > 0 else Decimal(0)
        e_map[o.member_id] = e_val
        tot_e += e_val
    return bench, f_map, e_map, tot_vol, tot_f, tot_e


def index_observations(obs_list: Sequence[Observation]) -> dict[int, dict[str, Observation]]:
    by_seq: dict[int, dict[str, Observation]] = {}
    for o in obs_list:
        m = by_seq.setdefault(o.month_seq, {})
        if o.member_id in m:
            raise BacktestError(f"Duplicate observation for month_seq={o.month_seq}, member_id={o.member_id}")
        m[o.member_id] = o
    return by_seq


def select_watchlist_at_cutoff(
    *,
    history_by_seq: Mapping[int, Mapping[str, Observation]],
    cutoff_seq: int,
    target_month_label: str,
    target_month_seq: int,
    cutoff_month_label: str,
    k_capacity: int,
    benchmark_method: str,
    history_window_months: int = 6,
) -> tuple[list[str], dict[str, list[SelectionRecord]], dict[str, Any]]:
    """Select S1-S6 watchlists using STRICTLY observations with `month_seq <= cutoff_seq`.

    Structural leakage guard: raises BacktestError if caller passes ANY key > cutoff_seq!
    Capacity guard: fails closed if `|eligible_pool| < k_capacity`.
    """
    if not _is_strict_int(history_window_months) or history_window_months != 6:
        raise BacktestError(f"Frozen methodology requires history_window_months == 6 (got {history_window_months!r}).")
    if not _is_strict_int(k_capacity) or k_capacity <= 0:
        raise BacktestError(f"k_capacity must be positive strict int (got {k_capacity!r}).")

    leaked = [seq for seq in history_by_seq if seq > cutoff_seq]
    if leaked:
        raise BacktestError(f"LEAKAGE DETECTED: history contains future month_seq > {cutoff_seq}: {leaked}")

    req_seqs = list(range(cutoff_seq - history_window_months + 1, cutoff_seq + 1))
    missing_seqs = [seq for seq in req_seqs if seq not in history_by_seq]
    if missing_seqs:
        raise BacktestError(
            f"MISSING_HISTORY_MONTH: target={target_month_label} cutoff={cutoff_month_label} missing seqs={missing_seqs}"
        )

    hist_stats: dict[int, tuple[Decimal | None, dict[str, Decimal], dict[str, Decimal]]] = {}
    for seq in req_seqs:
        obs_list = list(history_by_seq[seq].values())
        bench, f_map, e_map, _, _, _ = compute_month_stats(obs_list, benchmark_method)
        if bench is None:
            raise BacktestError(f"UNDEFINED_HISTORICAL_BENCHMARK at month_seq={seq}")
        hist_stats[seq] = (bench, f_map, e_map)

    eligible_set = set(history_by_seq[req_seqs[0]].keys())
    for seq in req_seqs[1:]:
        eligible_set &= set(history_by_seq[seq].keys())
    eligible_pool = sorted(eligible_set)
    if not eligible_pool:
        raise BacktestError(f"EMPTY_ELIGIBLE_POOL: target={target_month_label} cutoff={cutoff_month_label}")
    if len(eligible_pool) < k_capacity:
        raise BacktestError(
            f"ELIGIBLE_POOL_SMALLER_THAN_K: target={target_month_label} pool={len(eligible_pool)} < K={k_capacity}"
        )

    last3_seqs = req_seqs[-3:]
    cutoff_bench, cutoff_f, cutoff_e = hist_stats[cutoff_seq]
    assert cutoff_bench is not None

    features: dict[str, dict[str, Decimal]] = {}
    for mid in eligible_pool:
        o_cut = history_by_seq[cutoff_seq][mid]
        v_cut = o_cut.total_volume_mn
        td_cut = o_cut.td_rate
        f_cut = cutoff_f[mid]
        e_cut = cutoff_e[mid]
        e_3m = sum((hist_stats[s][2][mid] for s in last3_seqs), Decimal(0))
        p_6m = Decimal(
            sum(1 for s in req_seqs if history_by_seq[s][mid].td_rate > (hist_stats[s][0] or Decimal(0)))
        )
        mean_gap_6m = sum(
            (history_by_seq[s][mid].td_rate - (hist_stats[s][0] or Decimal(0)) for s in req_seqs),
            Decimal(0),
        ) / Decimal(history_window_months)
        features[mid] = {
            "S1": v_cut,
            "S2": td_cut,
            "S3": f_cut,
            "S4": e_cut,
            "S5": e_3m,
            "S6": p_6m,
            "e_cut": e_cut,
            "f_cut": f_cut,
            "v_cut": v_cut,
            "mean_gap_6m": mean_gap_6m,
        }

    selections: dict[str, list[SelectionRecord]] = {}
    s6_diag: dict[str, Any] = {"eligible_count": len(eligible_pool)}

    for strat in STRATEGIES:
        if strat == "S6":
            ordered = sorted(
                eligible_pool,
                key=lambda m: (-features[m]["S6"], -features[m]["mean_gap_6m"], m),
            )
            freq_p: dict[Decimal, int] = {}
            for m in eligible_pool:
                val = features[m]["S6"]
                freq_p[val] = freq_p.get(val, 0) + 1
            boundary_tie = (
                1
                if (len(ordered) > k_capacity and features[ordered[k_capacity - 1]]["S6"] == features[ordered[k_capacity]]["S6"])
                else 0
            )
            final_id_tie = (
                1
                if (
                    len(ordered) > k_capacity
                    and features[ordered[k_capacity - 1]]["S6"] == features[ordered[k_capacity]]["S6"]
                    and features[ordered[k_capacity - 1]]["mean_gap_6m"] == features[ordered[k_capacity]]["mean_gap_6m"]
                )
                else 0
            )
            recs = [
                SelectionRecord(
                    strategy_code=strat,
                    target_month_label=target_month_label,
                    target_month_seq=target_month_seq,
                    decision_month_label=cutoff_month_label,
                    decision_month_seq=cutoff_seq,
                    k_capacity=k_capacity,
                    member_id=mid,
                    strategy_rank=rank_i,
                    selection_score=features[mid][strat],
                    tie_broken_flag=1 if freq_p[features[mid]["S6"]] > 1 else 0,
                    s6_boundary_tie=boundary_tie,
                    s6_final_id_tie=final_id_tie,
                )
                for rank_i, mid in enumerate(ordered[:k_capacity], start=1)
            ]
            selections[strat] = recs
            s6_diag["s6_boundary_tie"] = boundary_tie
            s6_diag["s6_final_id_tie"] = final_id_tie
            s6_diag["s6_tie_affected_selections"] = sum(r.tie_broken_flag for r in recs)
            s6_diag["s6_selected_count"] = len(recs)
        else:
            ordered = sorted(
                eligible_pool,
                key=lambda m: (
                    -features[m][strat],
                    -features[m]["e_cut"],
                    -features[m]["f_cut"],
                    -features[m]["v_cut"],
                    m,
                ),
            )
            freq_s: dict[Decimal, int] = {}
            for m in eligible_pool:
                sv = features[m][strat]
                freq_s[sv] = freq_s.get(sv, 0) + 1
            selections[strat] = [
                SelectionRecord(
                    strategy_code=strat,
                    target_month_label=target_month_label,
                    target_month_seq=target_month_seq,
                    decision_month_label=cutoff_month_label,
                    decision_month_seq=cutoff_seq,
                    k_capacity=k_capacity,
                    member_id=mid,
                    strategy_rank=rank_i,
                    selection_score=features[mid][strat],
                    tie_broken_flag=1 if freq_s[features[mid][strat]] > 1 else 0,
                    s6_boundary_tie=0,
                    s6_final_id_tie=0,
                )
                for rank_i, mid in enumerate(ordered[:k_capacity], start=1)
            ]

    return eligible_pool, selections, s6_diag


def compute_pairwise_overlap(
    monthly_selections: Sequence[Mapping[str, Sequence[SelectionRecord]]],
    k_capacity: int,
) -> dict[str, dict[str, str | None]]:
    """Pre-outcome structural diagnostic: mean |W_A ∩ W_B| / K across target months."""
    matrix: dict[str, dict[str, str | None]] = {}
    for s1 in STRATEGIES:
        matrix[s1] = {}
        for s2 in STRATEGIES:
            vals = []
            for ms in monthly_selections:
                w1 = {r.member_id for r in ms.get(s1, ())}
                w2 = {r.member_id for r in ms.get(s2, ())}
                if w1 or w2:
                    vals.append(Decimal(len(w1 & w2)) / Decimal(k_capacity))
            matrix[s1][s2] = str((sum(vals, Decimal(0)) / Decimal(len(vals))).quantize(Decimal("0.0001"))) if vals else None
    return matrix


def _safe_div(num: Decimal, den: Decimal) -> Decimal | None:
    if den == 0:
        return None
    return num / den


def evaluate_target_month(
    *,
    eligible_pool: Sequence[str],
    selections: Mapping[str, Sequence[SelectionRecord]],
    target_obs: Sequence[Observation],
    target_month_label: str,
    target_month_seq: int,
    k_capacity: int,
    benchmark_method: str,
    prev_selections: Mapping[str, Sequence[SelectionRecord]] | None,
    prev_target_seq: int | None,
) -> dict[str, Any]:
    """Evaluate pre-selected watchlists strictly against actual target-month outcomes."""
    bench, f_map, e_map, tot_vol, tot_f, tot_e = compute_month_stats(target_obs, benchmark_method)
    u_set = {o.member_id: o for o in target_obs}
    elig_set = set(eligible_pool)
    e_obs_ids = sorted(elig_set & set(u_set.keys()))
    inelig_obs_ids = sorted(set(u_set.keys()) - elig_set)

    elig_tot_f = sum((f_map[m] for m in e_obs_ids), Decimal(0))
    elig_tot_e = sum((e_map[m] for m in e_obs_ids), Decimal(0))
    inelig_tot_f = sum((f_map[m] for m in inelig_obs_ids), Decimal(0))
    inelig_tot_e = sum((e_map[m] for m in inelig_obs_ids), Decimal(0))

    # Hits inside observed eligible pool E_t (undefined if bench is None -> 0 hits & NULL precision)
    hits_in_e = sum(1 for m in e_obs_ids if bench is not None and u_set[m].td_rate > bench)

    hg_ids = sorted(u_set.keys(), key=lambda m: (-e_map[m], -f_map[m], m))[:k_capacity]
    he_ids = sorted(e_obs_ids, key=lambda m: (-e_map[m], -f_map[m], m))[:k_capacity]
    hg_e = sum((e_map[m] for m in hg_ids), Decimal(0))
    he_e = sum((e_map[m] for m in he_ids), Decimal(0))
    hg_f = sum((f_map[m] for m in hg_ids), Decimal(0))
    he_f = sum((f_map[m] for m in he_ids), Decimal(0))

    n_elig_hist = len(eligible_pool)
    eff_k = min(k_capacity, n_elig_hist)
    rand_frac = _safe_div(Decimal(eff_k), Decimal(n_elig_hist))
    rand_metrics = {
        "obs_excess_coverage": (rand_frac * _safe_div(elig_tot_e, tot_e)) if (rand_frac is not None and tot_e > 0) else None,
        "eligible_excess_coverage": rand_frac if elig_tot_e > 0 else None,
        "obs_td_coverage": (rand_frac * _safe_div(elig_tot_f, tot_f)) if (rand_frac is not None and tot_f > 0) else None,
        "observability": _safe_div(Decimal(len(e_obs_ids)), Decimal(n_elig_hist)),
        "precision_obs": _safe_div(Decimal(hits_in_e), Decimal(len(e_obs_ids))) if bench is not None else None,
        "precision_lower": _safe_div(Decimal(hits_in_e), Decimal(n_elig_hist)) if bench is not None else None,
        "precision_upper": _safe_div(Decimal(hits_in_e + (n_elig_hist - len(e_obs_ids))), Decimal(n_elig_hist)) if bench is not None else None,
    }

    strat_metrics: dict[str, dict[str, Any]] = {}
    outcome_rows: list[dict[str, Any]] = []
    consec_turnover_ok = (prev_selections is not None and prev_target_seq is not None and target_month_seq - prev_target_seq == 1)

    for strat in STRATEGIES:
        recs = selections.get(strat, ())
        if len(recs) != k_capacity:
            raise BacktestError(f"Expected exactly K={k_capacity} selections for {strat}, got {len(recs)}.")
        w_ids = [r.member_id for r in recs]
        obs_picks = [m for m in w_ids if m in u_set]
        sel_e = sum((e_map[m] for m in obs_picks), Decimal(0))
        sel_f = sum((f_map[m] for m in obs_picks), Decimal(0))
        hits = sum(1 for m in obs_picks if bench is not None and u_set[m].td_rate > bench)

        turnover = None
        if consec_turnover_ok and prev_selections is not None:
            prev_ids = {r.member_id for r in prev_selections.get(strat, ())}
            turnover = _safe_div(Decimal(len(set(w_ids) - prev_ids)), Decimal(k_capacity))

        strat_metrics[strat] = {
            "selected_count": len(w_ids),
            "observable_count": len(obs_picks),
            "unobservable_count": len(w_ids) - len(obs_picks),
            "obs_excess_coverage": _safe_div(sel_e, tot_e),
            "eligible_excess_coverage": _safe_div(sel_e, elig_tot_e),
            "obs_td_coverage": _safe_div(sel_f, tot_f),
            "observability": _safe_div(Decimal(len(obs_picks)), Decimal(k_capacity)),
            "hits": hits,
            "precision_obs": _safe_div(Decimal(hits), Decimal(len(obs_picks))) if bench is not None else None,
            "precision_lower": _safe_div(Decimal(hits), Decimal(k_capacity)) if bench is not None else None,
            "precision_upper": _safe_div(Decimal(hits + (k_capacity - len(obs_picks))), Decimal(k_capacity)) if bench is not None else None,
            "turnover": turnover,
            "selected_excess_mn": sel_e,
            "selected_td_mn": sel_f,
        }

        for r in recs:
            is_obs = 1 if r.member_id in u_set else 0
            above = (1 if (is_obs and bench is not None and u_set[r.member_id].td_rate > bench) else (0 if (is_obs and bench is not None) else None))
            outcome_rows.append({
                "strategy_code": r.strategy_code,
                "k_capacity": r.k_capacity,
                "decision_month_label": r.decision_month_label,
                "target_month_label": r.target_month_label,
                "member_id": r.member_id,
                "strategy_rank": r.strategy_rank,
                "selection_score": str(r.selection_score),
                "tie_broken_flag": r.tie_broken_flag,
                "outcome_observable": is_obs,
                "target_td_count_mn": str(f_map[r.member_id]) if is_obs else None,
                "target_excess_fail_mn": str(e_map[r.member_id]) if is_obs else None,
                "target_above_benchmark": above,
            })

    return {
        "target_month_label": target_month_label,
        "target_month_seq": target_month_seq,
        "eligible_pool_count": n_elig_hist,
        "observed_target_count": len(u_set),
        "observed_eligible_count": len(e_obs_ids),
        "unselectable_entrant_count": len(inelig_obs_ids),
        "benchmark_td_rate": bench,
        "total_volume_mn": tot_vol,
        "total_td_burden_mn": tot_f,
        "total_excess_td_mn": tot_e,
        "eligible_excess_td_mn": elig_tot_e,
        "unselectable_entrant_excess_mn": inelig_tot_e,
        "unselectable_entrant_excess_share": _safe_div(inelig_tot_e, tot_e),
        "unselectable_entrant_td_share": _safe_div(inelig_tot_f, tot_f),
        "hindsight_global": {
            "obs_excess_coverage": _safe_div(hg_e, tot_e),
            "obs_td_coverage": _safe_div(hg_f, tot_f),
        },
        "hindsight_eligible": {
            "obs_excess_coverage": _safe_div(he_e, tot_e),
            "eligible_excess_coverage": _safe_div(he_e, elig_tot_e),
            "obs_td_coverage": _safe_div(he_f, tot_f),
        },
        "random_ref": rand_metrics,
        "strategies": strat_metrics,
        "selection_rows": outcome_rows,
    }


def _d_stats(values: Sequence[Decimal | None]) -> dict[str, str | int | None]:
    clean = sorted(v for v in values if v is not None)
    n = len(clean)
    if n == 0:
        return {"n": 0, "mean": None, "median": None, "min": None, "max": None, "iqr": None}
    mean = sum(clean, Decimal(0)) / Decimal(n)
    med = _median_decimal(clean)
    assert med is not None

    def _q(frac: Decimal) -> Decimal:
        pos = frac * Decimal(n - 1)
        lo = int(pos)
        hi = min(lo + 1, n - 1)
        w = pos - Decimal(lo)
        return clean[lo] + (clean[hi] - clean[lo]) * w

    iqr = _q(Decimal("0.75")) - _q(Decimal("0.25"))
    fmt = lambda x: str(x.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP))
    return {"n": n, "mean": fmt(mean), "median": fmt(med), "min": fmt(clean[0]), "max": fmt(clean[-1]), "iqr": fmt(iqr)}


def compute_paired_comparison(
    monthly_results: Sequence[Mapping[str, Any]],
    strat_a: str,
    strat_b: str,
    *,
    metric: str = "obs_excess_coverage",
    stability_halves: Mapping[str, Sequence[str]] | None = None,
) -> dict[str, Any]:
    """Compute descriptive paired monthly differences (strat_a - strat_b)."""
    diffs: list[Decimal] = []
    wins = ties = losses = 0
    for m in monthly_results:
        a = m["strategies"][strat_a][metric]
        b = m["strategies"][strat_b][metric]
        if a is not None and b is not None:
            d = a - b
            diffs.append(d)
            if d > 0:
                wins += 1
            elif d < 0:
                losses += 1
            else:
                ties += 1
    base = _d_stats(diffs)
    stddev = None
    if len(diffs) >= 2:
        mean_d = sum(diffs, Decimal(0)) / Decimal(len(diffs))
        var_d = sum((x - mean_d) ** 2 for x in diffs) / Decimal(len(diffs) - 1)
        stddev = str(Decimal(str(math.sqrt(float(var_d)))).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP))
    out: dict[str, Any] = {
        **base,
        "paired_stddev": stddev,
        "wins": wins,
        "ties": ties,
        "losses": losses,
    }
    if stability_halves:
        halves: dict[str, str | None] = {}
        for h_name, (hs, he) in stability_halves.items():
            h_diffs = [
                m["strategies"][strat_a][metric] - m["strategies"][strat_b][metric]
                for m in monthly_results
                if hs <= m["target_month_label"] <= he
                and m["strategies"][strat_a][metric] is not None
                and m["strategies"][strat_b][metric] is not None
            ]
            halves[h_name] = (
                str((sum(h_diffs, Decimal(0)) / Decimal(len(h_diffs))).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP))
                if h_diffs
                else None
            )
        out["stability_halves_mean_diff"] = halves
    return out


def run_backtest_spec(
    *,
    run_spec: Mapping[str, Any],
    observations: Sequence[Observation],
    month_labels_by_seq: Mapping[int, str],
) -> dict[str, Any]:
    """Execute one complete pre-registered backtest run configuration (deterministic)."""
    label = str(run_spec["run_label"])
    k_cap = int(run_spec["k_capacity"])
    lag = int(run_spec["pub_lag_months"])
    bench_method = str(run_spec["benchmark_method"])
    prec_mode = str(run_spec["precision_mode"])
    hist_win = int(run_spec.get("history_window_months", 6))
    start_m = str(run_spec["start_month"])
    end_m = str(run_spec["end_month"])
    exp_months = int(run_spec["expected_target_months"])

    if not _is_strict_int(hist_win) or hist_win != 6:
        raise BacktestError(f"{label}: frozen methodology requires history_window_months == 6.")

    adj_obs, sa5_diag = apply_precision_mode_with_stats(observations, prec_mode)
    by_seq = index_observations(adj_obs)
    seq_by_label = {lbl: seq for seq, lbl in month_labels_by_seq.items()}
    if start_m not in seq_by_label or end_m not in seq_by_label:
        raise BacktestError(f"{label}: start/end month missing from calendar: {start_m}..{end_m}")

    target_seqs = list(range(seq_by_label[start_m], seq_by_label[end_m] + 1))
    if len(target_seqs) != exp_months:
        raise BacktestError(f"{label}: expected {exp_months} target months, got {len(target_seqs)}")

    # PASS 1: Generate ALL selections BEFORE evaluating ANY target-month outcome!
    selection_packs: list[tuple[int, str, list[str], dict[str, list[SelectionRecord]], dict[str, Any]]] = []
    for t_seq in target_seqs:
        t_lbl = month_labels_by_seq[t_seq]
        cutoff_seq = t_seq - lag
        if cutoff_seq not in month_labels_by_seq:
            raise BacktestError(f"{label}: cutoff seq {cutoff_seq} missing from calendar")
        cutoff_lbl = month_labels_by_seq[cutoff_seq]
        hist_slice = {s: by_seq[s] for s in sorted(by_seq) if s <= cutoff_seq}
        elig_pool, sels, s6_diag = select_watchlist_at_cutoff(
            history_by_seq=hist_slice,
            cutoff_seq=cutoff_seq,
            target_month_label=t_lbl,
            target_month_seq=t_seq,
            cutoff_month_label=cutoff_lbl,
            k_capacity=k_cap,
            benchmark_method=bench_method,
            history_window_months=hist_win,
        )
        selection_packs.append((t_seq, t_lbl, elig_pool, sels, s6_diag))

    overlap_matrix = compute_pairwise_overlap([p[3] for p in selection_packs], k_cap)

    # PASS 2: Evaluate target-month outcomes separately
    monthly_results: list[dict[str, Any]] = []
    all_selection_rows: list[dict[str, Any]] = []
    prev_sels: Mapping[str, Sequence[SelectionRecord]] | None = None
    prev_t_seq: int | None = None
    for t_seq, t_lbl, elig_pool, sels, s6_diag in selection_packs:
        if t_seq not in by_seq:
            raise BacktestError(f"{label}: target month {t_lbl} has no observed records")
        ev = evaluate_target_month(
            eligible_pool=elig_pool,
            selections=sels,
            target_obs=list(by_seq[t_seq].values()),
            target_month_label=t_lbl,
            target_month_seq=t_seq,
            k_capacity=k_cap,
            benchmark_method=bench_method,
            prev_selections=prev_sels,
            prev_target_seq=prev_t_seq,
        )
        ev["s6_tie_diagnostics"] = s6_diag
        monthly_results.append(ev)
        all_selection_rows.extend(ev["selection_rows"])
        prev_sels = sels
        prev_t_seq = t_seq

    halves = run_spec.get("stability_halves")
    summary_strategies: dict[str, Any] = {}
    for strat in STRATEGIES:
        obs_cov = [m["strategies"][strat]["obs_excess_coverage"] for m in monthly_results]
        elig_cov = [m["strategies"][strat]["eligible_excess_coverage"] for m in monthly_results]
        td_cov = [m["strategies"][strat]["obs_td_coverage"] for m in monthly_results]
        obsv = [m["strategies"][strat]["observability"] for m in monthly_results]
        p_obs = [m["strategies"][strat]["precision_obs"] for m in monthly_results]
        p_lo = [m["strategies"][strat]["precision_lower"] for m in monthly_results]
        p_hi = [m["strategies"][strat]["precision_upper"] for m in monthly_results]
        to = [m["strategies"][strat]["turnover"] for m in monthly_results]

        sum_hits = sum(int(m["strategies"][strat]["hits"]) for m in monthly_results)
        sum_obs = sum(int(m["strategies"][strat]["observable_count"]) for m in monthly_results)
        pooled_prec = (
            str((Decimal(sum_hits) / Decimal(sum_obs)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP))
            if sum_obs > 0 and all(m["benchmark_td_rate"] is not None for m in monthly_results)
            else None
        )
        entry: dict[str, Any] = {
            "obs_excess_coverage": _d_stats(obs_cov),
            "eligible_excess_coverage": _d_stats(elig_cov),
            "obs_td_coverage": _d_stats(td_cov),
            "observability": _d_stats(obsv),
            "precision_obs": _d_stats(p_obs),
            "precision_pooled_hits_over_obs": pooled_prec,
            "precision_valid_months": sum(1 for v in p_obs if v is not None),
            "precision_lower": _d_stats(p_lo),
            "precision_upper": _d_stats(p_hi),
            "turnover": _d_stats(to),
            "vs_S4_obs_excess_coverage": compute_paired_comparison(
                monthly_results, strat, "S4", stability_halves=halves
            ),
        }
        if halves:
            halves_out = {}
            for h_name, (hs, he) in halves.items():
                h_vals = [
                    m["strategies"][strat]["obs_excess_coverage"]
                    for m in monthly_results
                    if hs <= m["target_month_label"] <= he
                ]
                halves_out[h_name] = _d_stats(h_vals)
            entry["stability_halves_obs_excess_coverage"] = halves_out
        summary_strategies[strat] = entry

    s5_vs_s3 = compute_paired_comparison(monthly_results, "S5", "S3", stability_halves=halves)

    s6_bt_months = sum(m["s6_tie_diagnostics"]["s6_boundary_tie"] for m in monthly_results)
    s6_id_months = sum(m["s6_tie_diagnostics"]["s6_final_id_tie"] for m in monthly_results)
    s6_tie_sel = sum(m["s6_tie_diagnostics"]["s6_tie_affected_selections"] for m in monthly_results)
    s6_tot_sel = sum(m["s6_tie_diagnostics"]["s6_selected_count"] for m in monthly_results)

    def _s(x: Any) -> Any:
        return str(x) if isinstance(x, Decimal) else x

    compact_months = [
        {
            "target_month_label": m["target_month_label"],
            "eligible_pool_count": m["eligible_pool_count"],
            "observed_target_count": m["observed_target_count"],
            "observed_eligible_count": m["observed_eligible_count"],
            "unselectable_entrant_count": m["unselectable_entrant_count"],
            "benchmark_td_rate": _s(m["benchmark_td_rate"]),
            "total_volume_mn": _s(m["total_volume_mn"]),
            "total_td_burden_mn": _s(m["total_td_burden_mn"]),
            "total_excess_td_mn": _s(m["total_excess_td_mn"]),
            "unselectable_entrant_excess_share": _s(m["unselectable_entrant_excess_share"]),
            "hindsight_global_obs_excess_cov": _s(m["hindsight_global"]["obs_excess_coverage"]),
            "hindsight_eligible_obs_excess_cov": _s(m["hindsight_eligible"]["obs_excess_coverage"]),
            "random_ref_obs_excess_cov": _s(m["random_ref"]["obs_excess_coverage"]),
            "strategies": {
                sc: {k: _s(v) for k, v in sv.items()}
                for sc, sv in m["strategies"].items()
            },
        }
        for m in monthly_results
    ]

    return {
        "run_label": label,
        "run_spec": dict(run_spec),
        "sa5_diagnostics": sa5_diag,
        "sa6_metric_view_note": "SA-6 is reported as eligible_excess_coverage within this run (not a separate run).",
        "target_month_count": len(monthly_results),
        "eligible_pool_stats": _d_stats([Decimal(m["eligible_pool_count"]) for m in monthly_results]),
        "unselectable_entrant_excess_share": _d_stats([m["unselectable_entrant_excess_share"] for m in monthly_results]),
        "hindsight_global_obs_excess_coverage": _d_stats([m["hindsight_global"]["obs_excess_coverage"] for m in monthly_results]),
        "hindsight_eligible_obs_excess_coverage": _d_stats([m["hindsight_eligible"]["obs_excess_coverage"] for m in monthly_results]),
        "random_ref_obs_excess_coverage": _d_stats([m["random_ref"]["obs_excess_coverage"] for m in monthly_results]),
        "random_ref_precision_obs": _d_stats([m["random_ref"]["precision_obs"] for m in monthly_results]),
        "random_ref_observability": _d_stats([m["random_ref"]["observability"] for m in monthly_results]),
        "s6_tie_break_diagnostics": {
            "boundary_tie_months": s6_bt_months,
            "boundary_tie_month_share": str((Decimal(s6_bt_months) / Decimal(len(monthly_results))).quantize(Decimal("0.0001"))),
            "final_member_id_tie_months": s6_id_months,
            "tie_affected_selection_share": str((Decimal(s6_tie_sel) / Decimal(s6_tot_sel)).quantize(Decimal("0.0001"))) if s6_tot_sel else None,
        },
        "pre_outcome_pairwise_overlap": overlap_matrix,
        "paired_S5_vs_S3_obs_excess_coverage": s5_vs_s3,
        "strategies_summary": summary_strategies,
        "monthly_results": compact_months,
        "selections": all_selection_rows,
    }


def deterministic_payload_hash(payload: Mapping[str, Any]) -> str:
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest().upper()
