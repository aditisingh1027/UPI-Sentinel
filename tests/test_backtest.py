"""Synthetic unit & integration tests for Phase 6A backtesting engine (Task 021).

NOTICE: 100% INVENTED, FICTIONAL TEST FIXTURES. Zero NPCI data used.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from upi_sentinel.backtest import (
    BacktestError,
    Observation,
    apply_precision_mode,
    compute_month_stats,
    compute_pairwise_overlap,
    deterministic_payload_hash,
    evaluate_target_month,
    index_observations,
    run_backtest_spec,
    select_watchlist_at_cutoff,
)


def _obs(seq: int, label: str, mid: str, vol: str, td: str) -> Observation:
    t = Decimal(td)
    return Observation(
        calendar_month_id=int(label.replace("-", "")),
        month_label=label,
        month_seq=seq,
        member_id=mid,
        total_volume_mn=Decimal(vol),
        approved_rate=Decimal("1.000000000000") - t,
        bd_rate=Decimal("0.000000000000"),
        td_rate=t,
    )


def _make_6m_fixture() -> tuple[list[Observation], dict[int, str]]:
    """6 consecutive months (seq 1..6 = 2024-01..2024-06) + target seq 7 (2024-07).

    Fictional members:
    - MBR_A: huge volume, low TD (always below bench) -> wins S1
    - MBR_B: tiny volume, huge TD (always above bench) -> wins S2
    - MBR_C: medium-high vol, high TD (above bench all 6m) -> wins S3/S4/S5/S6
    - MBR_D: medium vol, moderate TD (above bench in seq 4..6 only, tied tie-break test)
    - MBR_E: appears ONLY in seq 2..6 (missing seq 1 -> INELIGIBLE for seq 7!)
    - MBR_F: new entrant ONLY in target seq 7 with HUGE excess TD (tests global vs eligible hindsight!)
    """
    labels = {i: f"2024-{i:02d}" for i in range(1, 8)}
    obs: list[Observation] = []
    for s in range(1, 7):
        obs.append(_obs(s, labels[s], "MBR_00000000000A", "1000", "0.005"))
        obs.append(_obs(s, labels[s], "MBR_00000000000B", "10",   "0.200"))
        obs.append(_obs(s, labels[s], "MBR_00000000000C", "300",  "0.050"))
        td_d = "0.030" if s >= 4 else "0.010"
        obs.append(_obs(s, labels[s], "MBR_00000000000D", "100",  td_d))
        if s >= 2:
            obs.append(_obs(s, labels[s], "MBR_00000000000E", "50", "0.100"))
    # Target month seq 7: MBR_B EXITS (unobservable!), MBR_F ENTERS with huge excess!
    obs.append(_obs(7, labels[7], "MBR_00000000000A", "1000", "0.005"))
    obs.append(_obs(7, labels[7], "MBR_00000000000C", "300",  "0.040"))
    obs.append(_obs(7, labels[7], "MBR_00000000000D", "100",  "0.010"))
    obs.append(_obs(7, labels[7], "MBR_00000000000F", "500",  "0.100"))
    return obs, labels


def test_weighted_and_median_benchmark_and_zero_denom_and_sa5() -> None:
    m_obs = [
        _obs(1, "2024-01", "MBR_A", "100", "0.010"),
        _obs(1, "2024-01", "MBR_B", "200", "0.025"),
        _obs(1, "2024-01", "MBR_C", "100", "0.005"),
    ]
    bench, f_map, e_map, tot_v, tot_f, tot_e = compute_month_stats(m_obs, "VOL_WEIGHTED_TD")
    assert tot_v == Decimal("400")
    assert tot_f == Decimal("6.5")
    assert bench == Decimal("0.01625")
    assert e_map["MBR_A"] == Decimal("0")
    assert e_map["MBR_B"] == Decimal("1.75")
    assert e_map["MBR_C"] == Decimal("0")
    assert tot_e == Decimal("1.75")

    # Even-n median benchmark test (4 values: 0.005, 0.010, 0.020, 0.050 -> median = 0.015)
    m_even = m_obs + [_obs(1, "2024-01", "MBR_D", "10", "0.050")]
    med, *_ = compute_month_stats(m_even, "MEDIAN_TD")
    # sorted: 0.005, 0.010, 0.025, 0.050 -> (0.010 + 0.025) / 2 = 0.0175
    assert med == Decimal("0.0175")

    # Zero-volume denominator -> benchmark None (never ZeroDivisionError)
    zb, *_ = compute_month_stats([_obs(1, "2024-01", "MBR_Z", "0", "0.02")], "VOL_WEIGHTED_TD")
    assert zb is None

    # SA-5 rounding mode applies strictly to 2025-2026 float-origin rows (ROUND_HALF_UP to 4 dp = 2 dp pct)
    r_obs = apply_precision_mode([
        Observation(202501, "2025-01", 13, "MBR_R", Decimal("10"), Decimal("0.98765"), Decimal("0"), Decimal("0.01235"), "EXCEL_DECIMAL_FLOAT_0_1")
    ], "ROUND_2DP_PCT")
    assert r_obs[0].td_rate == Decimal("0.0124")


def test_strategies_eligibility_hindsight_random_and_precision_bounds() -> None:
    obs, labels = _make_6m_fixture()
    by_seq = index_observations(obs)
    hist = {s: by_seq[s] for s in range(1, 7)}

    elig, sels, s6_diag = select_watchlist_at_cutoff(
        history_by_seq=hist, cutoff_seq=6, target_month_label="2024-07",
        target_month_seq=7, cutoff_month_label="2024-06", k_capacity=2,
        benchmark_method="VOL_WEIGHTED_TD",
    )
    # MBR_E missed seq 1 -> EXCLUDED! Only A, B, C, D eligible.
    assert elig == ["MBR_00000000000A", "MBR_00000000000B", "MBR_00000000000C", "MBR_00000000000D"]
    assert sels["S1"][0].member_id == "MBR_00000000000A"  # biggest volume
    assert sels["S2"][0].member_id == "MBR_00000000000B"  # highest TD rate
    assert sels["S3"][0].member_id == "MBR_00000000000C"  # biggest F
    assert sels["S4"][0].member_id == "MBR_00000000000C"  # biggest E
    assert sels["S5"][0].member_id == "MBR_00000000000C"  # biggest 3m E
    # S6: B and C both have 6/6 months above bench; B has much bigger mean TD gap -> B ranks #1!
    assert [r.member_id for r in sels["S6"]] == ["MBR_00000000000B", "MBR_00000000000C"]
    assert s6_diag["s6_boundary_tie"] == 0
    assert s6_diag["s6_tie_affected_selections"] == 2  # B and C tied on P(6)=6!

    # Evaluate target month seq 7 (MBR_B exited -> unobservable! MBR_F entered -> global hindsight > eligible!)
    ev = evaluate_target_month(
        eligible_pool=elig, selections=sels, target_obs=list(by_seq[7].values()),
        target_month_label="2024-07", target_month_seq=7, k_capacity=2,
        benchmark_method="VOL_WEIGHTED_TD", prev_selections=None, prev_target_seq=None,
    )
    s2 = ev["strategies"]["S2"]
    assert s2["selected_count"] == 2
    assert s2["unobservable_count"] == 1  # MBR_B exited (no backfilling!)
    assert s2["observability"] == Decimal("0.5")
    # Check bounds bracket observed precision or handle missing pick conservatively
    assert s2["precision_lower"] <= s2["precision_upper"]
    assert s2["precision_upper"] - s2["precision_lower"] == Decimal("0.5")
    # Global hindsight includes ineligible entrant MBR_F -> strictly higher than eligible hindsight!
    assert ev["hindsight_global"]["obs_excess_coverage"] > ev["hindsight_eligible"]["obs_excess_coverage"]
    # Random reference uses historical eligible pool (K=2 / 4 = 0.5) * (elig_excess / total_excess)
    expected_rand = Decimal("0.5") * (ev["eligible_excess_td_mn"] / ev["total_excess_td_mn"])
    assert ev["random_ref"]["obs_excess_coverage"] == expected_rand
    # First month turnover MUST be None
    assert s2["turnover"] is None


def test_future_data_invariance_and_leakage_guard() -> None:
    obs, labels = _make_6m_fixture()
    by_seq = index_observations(obs)
    hist_clean = {s: by_seq[s] for s in range(1, 7)}

    # Passing future month_seq > cutoff_seq MUST raise BacktestError!
    with pytest.raises(BacktestError, match="LEAKAGE DETECTED"):
        select_watchlist_at_cutoff(
            history_by_seq=by_seq, cutoff_seq=6, target_month_label="2024-07",
            target_month_seq=7, cutoff_month_label="2024-06", k_capacity=2,
            benchmark_method="VOL_WEIGHTED_TD",
        )

    # Full run vs mutated target month seq 7 (wild TD change + added/removed members) -> IDENTICAL selections!
    spec = {
        "run_label": "SYNTH", "population_scope": "BANKS_ONLY", "benchmark_method": "VOL_WEIGHTED_TD",
        "pub_lag_months": 1, "k_capacity": 2, "precision_mode": "NATIVE",
        "start_month": "2024-07", "end_month": "2024-07", "expected_target_months": 1,
    }
    r1 = run_backtest_spec(run_spec=spec, observations=obs, month_labels_by_seq=labels)
    mutated = [o for o in obs if o.month_seq <= 6] + [_obs(7, "2024-07", "MBR_00000000000A", "9999", "0.990")]
    r2 = run_backtest_spec(run_spec=spec, observations=mutated, month_labels_by_seq=labels)

    keys1 = [(x["strategy_code"], x["member_id"], x["strategy_rank"], x["selection_score"]) for x in r1["selections"]]
    keys2 = [(x["strategy_code"], x["member_id"], x["strategy_rank"], x["selection_score"]) for x in r2["selections"]]
    assert keys1 == keys2
    # Determinism check
    assert deterministic_payload_hash(r1) == deterministic_payload_hash(
        run_backtest_spec(run_spec=spec, observations=obs, month_labels_by_seq=labels)
    )


def test_deterministic_tie_break_turnover_gap_and_lag2_june_scenario() -> None:
    # Build identical members to force full tie-break down to member_id ASC
    labels = {i: f"2025-{i:02d}" for i in range(1, 13)}
    labels.update({13: "2026-01", 14: "2026-02", 15: "2026-03", 16: "2026-04", 17: "2026-05", 18: "2026-06"})
    obs: list[Observation] = []
    # Populate 2025-11..2026-04 (seq 11..16), LEAVE 2026-05 (seq 17) MISSING, populate 2026-06 (seq 18)!
    for s in range(11, 17):
        obs.append(_obs(s, labels[s], "MBR_00000000000Z", "100", "0.020"))
        obs.append(_obs(s, labels[s], "MBR_00000000000M", "100", "0.020"))
        obs.append(_obs(s, labels[s], "MBR_00000000000A", "100", "0.020"))
    obs.append(_obs(18, labels[18], "MBR_00000000000A", "100", "0.030"))
    obs.append(_obs(18, labels[18], "MBR_00000000000M", "100", "0.010"))

    # Lag-2 June 2026 uses 2025-11..2026-04 (seq 11..16) without touching missing 2026-05 (seq 17)!
    spec_jun = {
        "run_label": "LAG2_JUN", "population_scope": "BANKS_ONLY", "benchmark_method": "VOL_WEIGHTED_TD",
        "pub_lag_months": 2, "k_capacity": 2, "precision_mode": "NATIVE",
        "start_month": "2026-06", "end_month": "2026-06", "expected_target_months": 1,
    }
    res = run_backtest_spec(run_spec=spec_jun, observations=obs, month_labels_by_seq=labels)
    assert res["target_month_count"] == 1
    assert res["s6_tie_break_diagnostics"]["final_member_id_tie_months"] == 1
    s6_picks = [r["member_id"] for r in res["selections"] if r["strategy_code"] == "S6"]
    assert s6_picks == ["MBR_00000000000A", "MBR_00000000000M"]  # deterministic member_id ASC!
    # Missing 2026-05 breaks turnover -> MUST be None!
    assert res["monthly_results"][0]["strategies"]["S6"]["turnover"] is None

    # Lag-1 June 2026 requires missing 2026-05 -> empty pool -> MUST fail closed!
    spec_lag1_jun = {**spec_jun, "pub_lag_months": 1}
    with pytest.raises(BacktestError, match="MISSING_HISTORY_MONTH"):
        run_backtest_spec(run_spec=spec_lag1_jun, observations=obs, month_labels_by_seq=labels)

    # Zero-denominator target month (all volume = 0) -> coverage ratios None, never error!
    z_obs = list(obs[:-2]) + [_obs(18, labels[18], "MBR_00000000000A", "0", "0.020")]
    rz = run_backtest_spec(run_spec=spec_jun, observations=z_obs, month_labels_by_seq=labels)
    assert rz["monthly_results"][0]["strategies"]["S4"]["obs_excess_coverage"] is None

    # Overlap helper sanity
    by_seq = index_observations(obs)
    _, sels, _ = select_watchlist_at_cutoff(
        history_by_seq={s: by_seq[s] for s in range(11, 17)}, cutoff_seq=16,
        target_month_label="2026-06", target_month_seq=18, cutoff_month_label="2026-04",
        k_capacity=2, benchmark_method="VOL_WEIGHTED_TD",
    )
    ov = compute_pairwise_overlap([sels], 2)
    assert ov["S1"]["S6"] == "1.0000"


def test_turnover_does_not_bridge_calendar_gaps() -> None:
    obs, labels = _make_6m_fixture()
    by_seq = index_observations(obs)
    _, sels, _ = select_watchlist_at_cutoff(
        history_by_seq={s: by_seq[s] for s in range(1, 7)}, cutoff_seq=6,
        target_month_label="2024-07", target_month_seq=7, cutoff_month_label="2024-06",
        k_capacity=2, benchmark_method="VOL_WEIGHTED_TD",
    )
    # prev_target_seq=5 vs target_month_seq=7 (gap of 2) -> turnover MUST be None!
    ev_gap = evaluate_target_month(
        eligible_pool=["MBR_00000000000A", "MBR_00000000000B", "MBR_00000000000C", "MBR_00000000000D"],
        selections=sels, target_obs=list(by_seq[7].values()), target_month_label="2024-07",
        target_month_seq=7, k_capacity=2, benchmark_method="VOL_WEIGHTED_TD",
        prev_selections=sels, prev_target_seq=5,
    )
    assert ev_gap["strategies"]["S4"]["turnover"] is None
    # prev_target_seq=6 vs target_month_seq=7 (consecutive!) -> turnover == 0.0!
    ev_ok = evaluate_target_month(
        eligible_pool=["MBR_00000000000A", "MBR_00000000000B", "MBR_00000000000C", "MBR_00000000000D"],
        selections=sels, target_obs=list(by_seq[7].values()), target_month_label="2024-07",
        target_month_seq=7, k_capacity=2, benchmark_method="VOL_WEIGHTED_TD",
        prev_selections=sels, prev_target_seq=6,
    )
    assert ev_ok["strategies"]["S4"]["turnover"] == Decimal("0")


# ============================================================================
# Task 022B Part H — 15 Focused Audit Remediation Regression Tests
# ============================================================================

def test_01_lag2_invariance_when_t_minus_1_modified() -> None:
    labels = {i: f"2024-{i:02d}" for i in range(1, 9)}
    obs: list[Observation] = []
    for s in range(1, 9):
        obs.append(_obs(s, labels[s], "MBR_00000000000A", "1000", "0.01"))
        obs.append(_obs(s, labels[s], "MBR_00000000000B", "100", "0.05"))
        obs.append(_obs(s, labels[s], "MBR_00000000000C", "50", "0.08"))
    spec = {
        "run_label": "LAG2_INV", "population_scope": "BANKS_ONLY", "benchmark_method": "VOL_WEIGHTED_TD",
        "pub_lag_months": 2, "history_window_months": 6, "k_capacity": 2, "precision_mode": "NATIVE",
        "start_month": "2024-08", "end_month": "2024-08", "expected_target_months": 1,
    }
    r1 = run_backtest_spec(run_spec=spec, observations=obs, month_labels_by_seq=labels)
    # Wildly mutate t-1 (seq=7) — lag-2 cutoff is seq=6, so selections MUST NOT change!
    mutated = [o for o in obs if o.month_seq != 7] + [_obs(7, labels[7], "MBR_00000000000A", "99999", "0.95")]
    r2 = run_backtest_spec(run_spec=spec, observations=mutated, month_labels_by_seq=labels)
    k1 = [(x["strategy_code"], x["member_id"], x["strategy_rank"], x["selection_score"]) for x in r1["selections"]]
    k2 = [(x["strategy_code"], x["member_id"], x["strategy_rank"], x["selection_score"]) for x in r2["selections"]]
    assert k1 == k2


def test_02_config_validation_binding_and_hash_tampering(tmp_path: Path) -> None:
    import json
    from upi_sentinel.backtest import validate_backtest_config
    from upi_sentinel.manifest import compute_sha256
    from upi_sentinel.run_backtest import verify_pinned_hashes

    good_cfg = json.loads((Path(__file__).resolve().parents[1] / "config" / "backtest_config.json").read_text("utf-8"))
    validate_backtest_config(good_cfg)

    # Reject unknown top-level key
    with pytest.raises(BacktestError, match="Unknown top-level"):
        validate_backtest_config({**good_cfg, "secret_tuning_knob": 42})

    # Reject wrong history_window_months & bool trap
    bad_pw = {**good_cfg, "primary_window": {**good_cfg["primary_window"], "history_window_months": 3}}
    with pytest.raises(BacktestError, match="history_window_months == 6"):
        validate_backtest_config(bad_pw)
    bad_bool = {**good_cfg, "primary_window": {**good_cfg["primary_window"], "k_capacity": True}}
    with pytest.raises(BacktestError, match="strict int"):
        validate_backtest_config(bad_bool)

    # Reject backfill / future_membership_filter turned on
    bad_elig1 = {**good_cfg, "eligibility_rule": {**good_cfg["eligibility_rule"], "backfill_unobservable_slots": True}}
    with pytest.raises(BacktestError, match="backfill_unobservable_slots"):
        validate_backtest_config(bad_elig1)
    bad_elig2 = {**good_cfg, "eligibility_rule": {**good_cfg["eligibility_rule"], "future_membership_filter": True}}
    with pytest.raises(BacktestError, match="future_membership_filter"):
        validate_backtest_config(bad_elig2)

    # Release-lock hash tampering detection
    for rel in (
        "config/baseline_registry.json", "docs/ACQUISITION_MANIFEST.json",
        "config/transform_exceptions.json", "config/transform_policy.json",
        "data/intermediate/identity/entity_mapping_private.json",
        "config/backtest_config.json", "src/upi_sentinel/backtest.py", "src/upi_sentinel/run_backtest.py",
    ):
        fp = tmp_path / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text('{"x": 1}', encoding="utf-8")
    up = {
        "acquisition_manifest": compute_sha256(tmp_path / "docs/ACQUISITION_MANIFEST.json"),
        "transform_exceptions": compute_sha256(tmp_path / "config/transform_exceptions.json"),
        "transform_policy": compute_sha256(tmp_path / "config/transform_policy.json"),
        "identity_config_private": compute_sha256(tmp_path / "data/intermediate/identity/entity_mapping_private.json"),
    }
    (tmp_path / "config/baseline_registry.json").write_text(json.dumps({"pinned_config_sha256": up}), encoding="utf-8")
    lock = {
        "lock_type": "RETROSPECTIVE_RELEASE_INTEGRITY_LOCK",
        "pinned_sha256": {
            "backtest_config": compute_sha256(tmp_path / "config/backtest_config.json"),
            "backtest_py": compute_sha256(tmp_path / "src/upi_sentinel/backtest.py"),
            "run_backtest_py": compute_sha256(tmp_path / "src/upi_sentinel/run_backtest.py"),
        },
    }
    (tmp_path / "config/backtest_release_lock.json").write_text(json.dumps(lock), encoding="utf-8")
    verify_pinned_hashes(tmp_path, check_release_lock=True)
    # Tamper backtest.py -> MUST fail closed!
    (tmp_path / "src/upi_sentinel/backtest.py").write_text('{"x": 999}', encoding="utf-8")
    with pytest.raises(BacktestError, match="Release-lock hash mismatch for backtest_py"):
        verify_pinned_hashes(tmp_path, check_release_lock=True)


def test_03_intermediate_s1_to_s5_tie_breakers() -> None:
    """Exercise E_cut, F_cut, V_cut, and member_id tie-breakers on S2 (tied TD rate!)."""
    labels = {i: f"2024-{i:02d}" for i in range(1, 7)}
    obs: list[Observation] = []
    # For S2 (tie on td_rate=0.05 at seq 6):
    #   A: V=100 -> F=5, E>0 (wins on E_cut)
    #   B: V=50  -> F=2.5 (loses to A on E_cut)
    # For S1 (tie on V=200 at seq 6):
    #   C: V=200, TD=0.001 (below bench -> E=0, F=0.2)
    #   D: V=200, TD=0.002 (below bench -> E=0, F=0.4 -> wins on F_cut!)
    for s in range(1, 7):
        obs.append(_obs(s, labels[s], "MBR_00000000000A", "100", "0.050"))
        obs.append(_obs(s, labels[s], "MBR_00000000000B", "50", "0.050"))
        obs.append(_obs(s, labels[s], "MBR_00000000000C", "200", "0.001"))
        obs.append(_obs(s, labels[s], "MBR_00000000000D", "200", "0.002"))
    by_seq = index_observations(obs)
    _, sels, _ = select_watchlist_at_cutoff(
        history_by_seq=by_seq, cutoff_seq=6, target_month_label="2024-07",
        target_month_seq=7, cutoff_month_label="2024-06", k_capacity=2,
        benchmark_method="VOL_WEIGHTED_TD",
    )
    assert [r.member_id for r in sels["S2"]] == ["MBR_00000000000A", "MBR_00000000000B"]
    assert [r.member_id for r in sels["S1"]] == ["MBR_00000000000D", "MBR_00000000000C"]


def test_04_and_13_exact_precision_zero_observed_and_null_target_values() -> None:
    obs, labels = _make_6m_fixture()
    by_seq = index_observations(obs)
    elig, sels, _ = select_watchlist_at_cutoff(
        history_by_seq={s: by_seq[s] for s in range(1, 7)}, cutoff_seq=6,
        target_month_label="2024-07", target_month_seq=7, cutoff_month_label="2024-06",
        k_capacity=2, benchmark_method="VOL_WEIGHTED_TD",
    )
    # Normal target: verify exact precision numbers AND explicit None target_* on exited MBR_B!
    ev = evaluate_target_month(
        eligible_pool=elig, selections=sels, target_obs=list(by_seq[7].values()),
        target_month_label="2024-07", target_month_seq=7, k_capacity=2,
        benchmark_method="VOL_WEIGHTED_TD", prev_selections=None, prev_target_seq=None,
    )
    b_rows = [r for r in ev["selection_rows"] if r["strategy_code"] == "S2" and r["member_id"] == "MBR_00000000000B"]
    assert len(b_rows) == 1
    assert b_rows[0]["outcome_observable"] == 0
    assert b_rows[0]["target_td_count_mn"] is None
    assert b_rows[0]["target_excess_fail_mn"] is None
    assert b_rows[0]["target_above_benchmark"] is None
    # S2 picks B (unobs) & C (TD=0.04 vs bench -> check exact hit!)
    s2 = ev["strategies"]["S2"]
    assert s2["precision_obs"] == Decimal(s2["hits"]) / Decimal(1)
    assert s2["precision_lower"] == Decimal(s2["hits"]) / Decimal(2)
    assert s2["precision_upper"] == Decimal(s2["hits"] + 1) / Decimal(2)

    # Zero observed selections (only unpicked MBR_F observed!) -> precision_obs MUST be None!
    ev0 = evaluate_target_month(
        eligible_pool=elig, selections=sels, target_obs=[_obs(7, "2024-07", "MBR_00000000000F", "100", "0.02")],
        target_month_label="2024-07", target_month_seq=7, k_capacity=2,
        benchmark_method="VOL_WEIGHTED_TD", prev_selections=None, prev_target_seq=None,
    )
    assert ev0["strategies"]["S2"]["observable_count"] == 0
    assert ev0["strategies"]["S2"]["precision_obs"] is None
    assert ev0["strategies"]["S2"]["precision_lower"] == Decimal(0)
    assert ev0["strategies"]["S2"]["precision_upper"] == Decimal(1)


def test_05_pool_smaller_than_k_fails_closed_and_overlap_denom() -> None:
    obs, _ = _make_6m_fixture()
    by_seq = index_observations(obs)
    with pytest.raises(BacktestError, match="ELIGIBLE_POOL_SMALLER_THAN_K"):
        select_watchlist_at_cutoff(
            history_by_seq={s: by_seq[s] for s in range(1, 7)}, cutoff_seq=6,
            target_month_label="2024-07", target_month_seq=7, cutoff_month_label="2024-06",
            k_capacity=5, benchmark_method="VOL_WEIGHTED_TD",  # only 4 eligible!
        )
    # Empty pool distinct from missing history
    empty_hist = {s: {} for s in range(1, 7)}
    with pytest.raises(BacktestError, match="UNDEFINED_HISTORICAL_BENCHMARK"):
        select_watchlist_at_cutoff(
            history_by_seq=empty_hist, cutoff_seq=6,
            target_month_label="2024-07", target_month_seq=7, cutoff_month_label="2024-06",
            k_capacity=2, benchmark_method="VOL_WEIGHTED_TD",
        )


def test_06_and_08_paired_comparison_and_stability_half_boundaries() -> None:
    from upi_sentinel.backtest import compute_paired_comparison

    months = [
        {"target_month_label": "2025-05", "strategies": {"S5": {"obs_excess_coverage": Decimal("0.60")}, "S3": {"obs_excess_coverage": Decimal("0.50")}}},
        {"target_month_label": "2025-06", "strategies": {"S5": {"obs_excess_coverage": Decimal("0.40")}, "S3": {"obs_excess_coverage": Decimal("0.50")}}},
        {"target_month_label": "2025-07", "strategies": {"S5": {"obs_excess_coverage": Decimal("0.50")}, "S3": {"obs_excess_coverage": Decimal("0.50")}}},
    ]
    pc = compute_paired_comparison(
        months, "S5", "S3", stability_halves={"H1": ["2024-07", "2025-05"], "H2": ["2025-06", "2026-04"]}
    )
    assert pc["wins"] == 1 and pc["ties"] == 1 and pc["losses"] == 1
    assert pc["mean"] == "0.0000" and pc["median"] == "0.0000"
    assert pc["paired_stddev"] == "0.1000"
    assert pc["stability_halves_mean_diff"]["H1"] == "0.1000"
    assert pc["stability_halves_mean_diff"]["H2"] == "-0.0500"


def test_07_sa5_scope_and_vacuity() -> None:
    from upi_sentinel.backtest import apply_precision_mode_with_stats

    obs_list = [
        Observation(202401, "2024-01", 1, "MBR_A", Decimal("10"), Decimal("0.90005"), Decimal("0.05"), Decimal("0.04995"), "EXCEL_DECIMAL_FLOAT_0_1"),
        Observation(202501, "2025-01", 13, "MBR_A", Decimal("10"), Decimal("0.90000"), Decimal("0.05"), Decimal("0.05000"), "EXCEL_DECIMAL_FLOAT_0_1"),
        Observation(202508, "2025-08", 20, "MBR_A", Decimal("10"), Decimal("0.90005"), Decimal("0.05"), Decimal("0.04995"), "TEXT_PCT_STRING_0_100"),
    ]
    # None of the in-scope (2025-2026 float) rows change -> VACUOUS!
    out_v, st_v = apply_precision_mode_with_stats(obs_list, "ROUND_2DP_PCT")
    assert st_v["eligible_2025_2026_float_rows"] == 1
    assert st_v["modified_rows"] == 0
    assert st_v["sa5_status"] == "VACUOUS_NO_PRECISION_DIFFERENCE"
    assert out_v[0].td_rate == Decimal("0.04995")  # 2024 untouched!
    assert out_v[2].td_rate == Decimal("0.04995")  # TEXT untouched!

    # Now include a 2025 float row with >4 dp -> APPLIED_PRECISION_MODIFIED!
    obs_mod = obs_list + [
        Observation(202502, "2025-02", 14, "MBR_A", Decimal("10"), Decimal("0.90000"), Decimal("0.05"), Decimal("0.01235"), "EXCEL_DECIMAL_FLOAT_0_1"),
    ]
    out_m, st_m = apply_precision_mode_with_stats(obs_mod, "ROUND_2DP_PCT")
    assert st_m["modified_rows"] == 1
    assert st_m["sa5_status"] == "APPLIED_PRECISION_MODIFIED"
    assert out_m[3].td_rate == Decimal("0.0124")


def test_09_10_11_12_14_15_signed_s6_rand_outlier_decimal_odd_median_and_distinct_s3_s4_s5() -> None:
    # 12: Decimal-compatible input validation rejects float and bool!
    with pytest.raises(BacktestError, match="must be Decimal"):
        Observation(202401, "2024-01", 1, "MBR_A", 10.5, Decimal("0.9"), Decimal("0.05"), Decimal("0.05"))  # type: ignore[arg-type]
    with pytest.raises(BacktestError, match="must be Decimal"):
        Observation(202401, "2024-01", 1, "MBR_A", True, Decimal("0.9"), Decimal("0.05"), Decimal("0.05"))  # type: ignore[arg-type]

    # 14: Odd-sized median benchmark (3 values: 0.005, 0.010, 0.025 -> exact 0.010)
    odd_med, *_ = compute_month_stats([
        _obs(1, "2024-01", "A", "100", "0.025"),
        _obs(1, "2024-01", "B", "100", "0.005"),
        _obs(1, "2024-01", "C", "100", "0.010"),
    ], "MEDIAN_TD")
    assert odd_med == Decimal("0.010")

    # 09: Signed S6 mean_gap_6m tie-breaker (A slightly better than B, both P(6)=0)
    labels = {i: f"2024-{i:02d}" for i in range(1, 8)}
    obs9: list[Observation] = []
    for s in range(1, 7):
        obs9.append(_obs(s, labels[s], "MBR_00000000000H", "100", "0.050"))  # pushes bench up
        obs9.append(_obs(s, labels[s], "MBR_00000000000A", "100", "0.020"))  # less negative gap
        obs9.append(_obs(s, labels[s], "MBR_00000000000B", "100", "0.001"))  # more negative gap
    _, sels9, _ = select_watchlist_at_cutoff(
        history_by_seq=index_observations(obs9), cutoff_seq=6, target_month_label="2024-07",
        target_month_seq=7, cutoff_month_label="2024-06", k_capacity=2, benchmark_method="VOL_WEIGHTED_TD",
    )
    assert [r.member_id for r in sels9["S6"]] == ["MBR_00000000000H", "MBR_00000000000A"]

    # 10: Random-reference precision & observability exact check
    obs_f, _ = _make_6m_fixture()
    by_seq_f = index_observations(obs_f)
    elig_f, sels_f, _ = select_watchlist_at_cutoff(
        history_by_seq={s: by_seq_f[s] for s in range(1, 7)}, cutoff_seq=6,
        target_month_label="2024-07", target_month_seq=7, cutoff_month_label="2024-06",
        k_capacity=2, benchmark_method="VOL_WEIGHTED_TD",
    )
    ev_f = evaluate_target_month(
        eligible_pool=elig_f, selections=sels_f, target_obs=list(by_seq_f[7].values()),
        target_month_label="2024-07", target_month_seq=7, k_capacity=2,
        benchmark_method="VOL_WEIGHTED_TD", prev_selections=None, prev_target_seq=None,
    )
    # 3 of 4 eligible observed (A, C, D) -> observability = 0.75; only C exceeds target bench -> prec_obs = 1/3
    assert ev_f["random_ref"]["observability"] == Decimal("0.75")
    assert ev_f["random_ref"]["precision_obs"] == Decimal(1) / Decimal(3)
    assert ev_f["random_ref"]["precision_lower"] == Decimal(1) / Decimal(4)
    assert ev_f["random_ref"]["precision_upper"] == Decimal(2) / Decimal(4)

    # 11: Fictional outlier shifts benchmark & S6 mean gap
    b_no, *_ = compute_month_stats([_obs(1, "2024-01", "A", "100", "0.01"), _obs(1, "2024-01", "B", "100", "0.01")], "VOL_WEIGHTED_TD")
    b_yes, *_ = compute_month_stats([_obs(1, "2024-01", "A", "100", "0.01"), _obs(1, "2024-01", "B", "100", "0.01"), _obs(1, "2024-01", "OUT", "50", "0.40")], "VOL_WEIGHTED_TD")
    assert b_yes is not None and b_no is not None and b_yes > b_no

    # 15: Distinct S3, S4, S5 top-1 picks in same eligible pool!
    obs15: list[Observation] = []
    for s in range(1, 7):
        # X: huge vol, tiny above-bench rate -> HUGE F_cut (wins S3!), tiny E_cut
        obs15.append(_obs(s, labels[s], "MBR_X", "10000", "0.010"))
        # Y: medium vol, BIG spike ONLY in seq 6 -> wins S4 (E_cut)!
        obs15.append(_obs(s, labels[s], "MBR_Y", "500", "0.080" if s == 6 else "0.001"))
        # Z: medium vol, steady high TD in seq 4,5,6 -> wins S5 (3-mo rolling E)!
        obs15.append(_obs(s, labels[s], "MBR_Z", "500", "0.060" if s in (4, 5) else ("0.025" if s == 6 else "0.001")))
    _, sels15, _ = select_watchlist_at_cutoff(
        history_by_seq=index_observations(obs15), cutoff_seq=6, target_month_label="2024-07",
        target_month_seq=7, cutoff_month_label="2024-06", k_capacity=2, benchmark_method="VOL_WEIGHTED_TD",
    )
    assert sels15["S3"][0].member_id == "MBR_X"
    assert sels15["S4"][0].member_id == "MBR_Y"
    assert sels15["S5"][0].member_id == "MBR_Z"

