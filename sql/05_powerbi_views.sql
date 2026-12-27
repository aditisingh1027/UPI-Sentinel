-- ============================================================================
-- UPI Sentinel — Phase 7A (Task 024): Power BI Analytical Views (STATIC SQL)
-- File: sql/05_powerbi_views.sql
--
-- DO NOT EXECUTE WITHOUT ARCHITECT APPROVAL!
-- Target Engine: MySQL Community Server 8.4 LTS (InnoDB, utf8mb4)
--
-- Views defined:
--   1. vw_bt_selections_detail      (5,016 rows) — member-level selections
--   2. vw_bt_monthly_references     (154 rows)   — 1 row per run-month
--   3. vw_bt_monthly_eval_summary   (924 rows)   — 154 run-months x 6 strategies
--
-- Precision & Correctness Design:
--   * Computes monthly burdens, benchmarks, coverage ratios, hindsight ceilings,
--     and analytical RANDOM_REF directly from unrounded `fact_member_monthly_perf`
--     (`DECIMAL(14,6)` volume x `DECIMAL(14,12)` rate) so long-lived metrics
--     never drift from persisted rounded `bt_selections` columns.
--   * Reconstructs exact 6-consecutive-month historical eligible pool strictly
--     at `cutoff_seq = target_month_seq - pub_lag_months` (never bridging
--     missing `2026-05` / `2026-09`!).
--   * Zero fabricated operational rows for RANDOM_REF / HINDSIGHT_*.
--   * Unobservable selections remain SQL NULL (never zero-filled).
--   * Scope notice: FILTERED VERIFIED TOP-50 REMITTER SUBSET — NOT the
--     complete NPCI UPI ecosystem.
-- ============================================================================

USE upi_sentinel;

-- ----------------------------------------------------------------------------
-- 1. vw_bt_selections_detail (expected: 5,016 rows)
--    Grain: (run_id, strategy_code, k_capacity, target_month_id, member_id)
-- ----------------------------------------------------------------------------
CREATE OR REPLACE VIEW vw_bt_selections_detail AS
SELECT
    s.selection_id,
    r.run_id,
    r.run_label,
    r.population_scope,
    r.benchmark_method,
    r.pub_lag_months,
    r.rounding_mode,
    CASE
        WHEN r.rounding_mode = 'ROUND_2DP_PCT' THEN 'VACUOUS_NO_PRECISION_DIFFERENCE'
        ELSE 'NOT_APPLICABLE'
    END AS sa5_status,
    CASE
        WHEN r.run_label = 'SA3_LAG2_JUN2026_STANDALONE' THEN 1
        ELSE 0
    END AS is_standalone_jun2026,
    s.strategy_code,
    s.k_capacity,
    s.decision_month_id,
    dc.month_label AS decision_month_label,
    dc.month_seq   AS decision_month_seq,
    s.target_month_id,
    tc.month_label AS target_month_label,
    tc.month_seq   AS target_month_seq,
    s.member_id,
    m.canonical_name,
    m.member_type,
    s.strategy_rank,
    s.selection_score,
    s.tie_broken_flag,
    s.outcome_observable,
    f.total_volume_mn AS target_volume_mn,
    f.td_rate         AS target_td_rate,
    s.target_td_count_mn,
    s.target_excess_fail_mn,
    s.target_above_benchmark,
    'FILTERED_VERIFIED_TOP50_SUBSET_NOT_COMPLETE_NPCI_ECOSYSTEM' AS coverage_scope_label
FROM bt_selections AS s
INNER JOIN bt_runs AS r
    ON r.run_id = s.run_id
INNER JOIN dim_calendar AS dc
    ON dc.calendar_month_id = s.decision_month_id
INNER JOIN dim_calendar AS tc
    ON tc.calendar_month_id = s.target_month_id
INNER JOIN dim_member AS m
    ON m.member_id = s.member_id
LEFT JOIN fact_member_monthly_perf AS f
    ON f.calendar_month_id = s.target_month_id
   AND f.member_id = s.member_id
   AND f.payment_role = 'REMITTER'
   AND (
        (r.population_scope = 'BANKS_ONLY' AND f.is_bank_at_period = 1 AND f.obs_eligible_banks_only = 1)
        OR (r.population_scope = 'ALL_MEMBERS' AND f.obs_eligible_all_members = 1)
   );

-- ----------------------------------------------------------------------------
-- 2. vw_bt_monthly_references (expected: 154 rows)
--    Grain: (run_id, target_month_id)
--    NOTE: Do NOT join directly to strategy-grain bars with SUM() without
--          controlling grain — relate 1-to-many or display via explicit measures!
-- ----------------------------------------------------------------------------
CREATE OR REPLACE VIEW vw_bt_monthly_references AS
WITH run_meta AS (
    SELECT
        r.run_id,
        r.run_label,
        r.population_scope,
        r.benchmark_method,
        r.pub_lag_months,
        r.rounding_mode,
        MAX(s.k_capacity) AS k_capacity,
        CASE
            WHEN r.rounding_mode = 'ROUND_2DP_PCT' THEN 'VACUOUS_NO_PRECISION_DIFFERENCE'
            ELSE 'NOT_APPLICABLE'
        END AS sa5_status,
        CASE
            WHEN r.run_label = 'SA3_LAG2_JUN2026_STANDALONE' THEN 1
            ELSE 0
        END AS is_standalone_jun2026
    FROM bt_runs AS r
    INNER JOIN bt_selections AS s
        ON s.run_id = r.run_id
    GROUP BY
        r.run_id, r.run_label, r.population_scope,
        r.benchmark_method, r.pub_lag_months, r.rounding_mode
),
run_months AS (
    SELECT DISTINCT
        rm.run_id,
        rm.run_label,
        rm.population_scope,
        rm.benchmark_method,
        rm.pub_lag_months,
        rm.rounding_mode,
        rm.k_capacity,
        rm.sa5_status,
        rm.is_standalone_jun2026,
        s.decision_month_id,
        dc.month_label AS decision_month_label,
        dc.month_seq   AS decision_month_seq,
        s.target_month_id,
        tc.month_label AS target_month_label,
        tc.month_seq   AS target_month_seq
    FROM run_meta AS rm
    INNER JOIN bt_selections AS s
        ON s.run_id = rm.run_id
    INNER JOIN dim_calendar AS dc
        ON dc.calendar_month_id = s.decision_month_id
    INNER JOIN dim_calendar AS tc
        ON tc.calendar_month_id = s.target_month_id
),
hist_eligible AS (
    SELECT
        rm.run_id,
        rm.target_month_id,
        fh.member_id
    FROM run_months AS rm
    INNER JOIN dim_calendar AS ch
        ON ch.month_seq BETWEEN (rm.decision_month_seq - 5) AND rm.decision_month_seq
    INNER JOIN fact_member_monthly_perf AS fh
        ON fh.calendar_month_id = ch.calendar_month_id
       AND fh.payment_role = 'REMITTER'
       AND (
            (rm.population_scope = 'BANKS_ONLY' AND fh.is_bank_at_period = 1 AND fh.obs_eligible_banks_only = 1)
            OR (rm.population_scope = 'ALL_MEMBERS' AND fh.obs_eligible_all_members = 1)
       )
    GROUP BY rm.run_id, rm.target_month_id, fh.member_id
    HAVING COUNT(DISTINCT ch.month_seq) = 6
),
elig_pool_counts AS (
    SELECT
        run_id,
        target_month_id,
        COUNT(*) AS eligible_pool_count
    FROM hist_eligible
    GROUP BY run_id, target_month_id
),
target_obs AS (
    SELECT
        rm.run_id,
        rm.target_month_id,
        rm.benchmark_method,
        rm.k_capacity,
        f.member_id,
        f.total_volume_mn,
        f.td_rate,
        (f.total_volume_mn * f.td_rate) AS est_td_mn,
        CASE WHEN he.member_id IS NOT NULL THEN 1 ELSE 0 END AS is_hist_eligible,
        ROW_NUMBER() OVER (PARTITION BY rm.run_id, rm.target_month_id ORDER BY f.td_rate ASC, f.member_id ASC) AS med_rn,
        COUNT(*)     OVER (PARTITION BY rm.run_id, rm.target_month_id) AS obs_cnt
    FROM run_months AS rm
    INNER JOIN fact_member_monthly_perf AS f
        ON f.calendar_month_id = rm.target_month_id
       AND f.payment_role = 'REMITTER'
       AND (
            (rm.population_scope = 'BANKS_ONLY' AND f.is_bank_at_period = 1 AND f.obs_eligible_banks_only = 1)
            OR (rm.population_scope = 'ALL_MEMBERS' AND f.obs_eligible_all_members = 1)
       )
    LEFT JOIN hist_eligible AS he
        ON he.run_id = rm.run_id
       AND he.target_month_id = rm.target_month_id
       AND he.member_id = f.member_id
),
month_bench AS (
    SELECT
        run_id,
        target_month_id,
        COUNT(*) AS observed_target_count,
        SUM(is_hist_eligible) AS observed_eligible_count,
        SUM(CASE WHEN is_hist_eligible = 0 THEN 1 ELSE 0 END) AS unselectable_entrant_count,
        SUM(total_volume_mn) AS total_volume_mn,
        SUM(est_td_mn)       AS total_td_burden_mn,
        SUM(CASE WHEN is_hist_eligible = 1 THEN est_td_mn ELSE 0 END) AS eligible_td_burden_mn,
        CASE
            WHEN MAX(benchmark_method) = 'VOL_WEIGHTED_TD'
                THEN SUM(est_td_mn) / NULLIF(SUM(total_volume_mn), 0)
            WHEN MAX(benchmark_method) = 'MEDIAN_TD'
                THEN AVG(CASE WHEN med_rn IN (FLOOR((obs_cnt + 1) / 2), FLOOR((obs_cnt + 2) / 2)) THEN td_rate ELSE NULL END)
            ELSE NULL
        END AS benchmark_td_rate
    FROM target_obs
    GROUP BY run_id, target_month_id
),
scored_target AS (
    SELECT
        t.run_id,
        t.target_month_id,
        t.k_capacity,
        t.member_id,
        t.is_hist_eligible,
        t.est_td_mn,
        (t.total_volume_mn * GREATEST(0, t.td_rate - mb.benchmark_td_rate)) AS excess_td_mn,
        CASE WHEN mb.benchmark_td_rate IS NOT NULL AND t.td_rate > mb.benchmark_td_rate THEN 1 ELSE 0 END AS is_hit,
        ROW_NUMBER() OVER (
            PARTITION BY t.run_id, t.target_month_id
            ORDER BY (t.total_volume_mn * GREATEST(0, t.td_rate - mb.benchmark_td_rate)) DESC, t.est_td_mn DESC, t.member_id ASC
        ) AS hg_rn,
        ROW_NUMBER() OVER (
            PARTITION BY t.run_id, t.target_month_id, t.is_hist_eligible
            ORDER BY (t.total_volume_mn * GREATEST(0, t.td_rate - mb.benchmark_td_rate)) DESC, t.est_td_mn DESC, t.member_id ASC
        ) AS he_rn
    FROM target_obs AS t
    INNER JOIN month_bench AS mb
        ON mb.run_id = t.run_id
       AND mb.target_month_id = t.target_month_id
),
agg_scored AS (
    SELECT
        run_id,
        target_month_id,
        SUM(excess_td_mn) AS total_excess_td_mn,
        SUM(CASE WHEN is_hist_eligible = 1 THEN excess_td_mn ELSE 0 END) AS eligible_excess_td_mn,
        SUM(CASE WHEN is_hist_eligible = 0 THEN excess_td_mn ELSE 0 END) AS unselectable_entrant_excess_mn,
        SUM(CASE WHEN is_hist_eligible = 1 THEN is_hit ELSE 0 END) AS hits_in_elig_obs,
        SUM(CASE WHEN hg_rn <= k_capacity THEN excess_td_mn ELSE 0 END) AS hg_excess_mn,
        SUM(CASE WHEN hg_rn <= k_capacity THEN est_td_mn    ELSE 0 END) AS hg_td_mn,
        SUM(CASE WHEN is_hist_eligible = 1 AND he_rn <= k_capacity THEN excess_td_mn ELSE 0 END) AS he_excess_mn,
        SUM(CASE WHEN is_hist_eligible = 1 AND he_rn <= k_capacity THEN est_td_mn    ELSE 0 END) AS he_td_mn
    FROM scored_target
    GROUP BY run_id, target_month_id
)
SELECT
    rm.run_id,
    rm.run_label,
    rm.population_scope,
    rm.benchmark_method,
    rm.pub_lag_months,
    rm.rounding_mode,
    rm.k_capacity,
    rm.sa5_status,
    rm.is_standalone_jun2026,
    rm.decision_month_id,
    rm.decision_month_label,
    rm.target_month_id,
    rm.target_month_label,
    rm.target_month_seq,
    ep.eligible_pool_count,
    mb.observed_target_count,
    mb.observed_eligible_count,
    mb.unselectable_entrant_count,
    CAST(mb.benchmark_td_rate AS DECIMAL(20, 14)) AS benchmark_td_rate,
    CAST(mb.total_volume_mn AS DECIMAL(18, 6))    AS total_volume_mn,
    CAST(mb.total_td_burden_mn AS DECIMAL(20, 10)) AS total_td_burden_mn,
    CAST(ags.total_excess_td_mn AS DECIMAL(20, 10)) AS total_excess_td_mn,
    CAST(ags.eligible_excess_td_mn AS DECIMAL(20, 10)) AS eligible_excess_td_mn,
    CAST(ags.unselectable_entrant_excess_mn AS DECIMAL(20, 10)) AS unselectable_entrant_excess_mn,
    CAST(ags.unselectable_entrant_excess_mn / NULLIF(ags.total_excess_td_mn, 0) AS DECIMAL(16, 12)) AS unselectable_entrant_excess_share,
    CAST(ags.hg_excess_mn / NULLIF(ags.total_excess_td_mn, 0) AS DECIMAL(16, 12)) AS hindsight_global_obs_excess_cov,
    CAST(ags.hg_td_mn / NULLIF(mb.total_td_burden_mn, 0) AS DECIMAL(16, 12))      AS hindsight_global_obs_td_cov,
    CAST(ags.he_excess_mn / NULLIF(ags.total_excess_td_mn, 0) AS DECIMAL(16, 12)) AS hindsight_eligible_obs_excess_cov,
    CAST(ags.he_excess_mn / NULLIF(ags.eligible_excess_td_mn, 0) AS DECIMAL(16, 12)) AS hindsight_eligible_elig_excess_cov,
    CAST(ags.he_td_mn / NULLIF(mb.total_td_burden_mn, 0) AS DECIMAL(16, 12))      AS hindsight_eligible_obs_td_cov,
    CAST((LEAST(rm.k_capacity, ep.eligible_pool_count) / NULLIF(ep.eligible_pool_count, 0))
         * (ags.eligible_excess_td_mn / NULLIF(ags.total_excess_td_mn, 0)) AS DECIMAL(16, 12)) AS random_ref_obs_excess_cov,
    CAST(CASE WHEN ags.eligible_excess_td_mn > 0
              THEN LEAST(rm.k_capacity, ep.eligible_pool_count) / NULLIF(ep.eligible_pool_count, 0)
              ELSE NULL END AS DECIMAL(16, 12)) AS random_ref_eligible_excess_cov,
    CAST((LEAST(rm.k_capacity, ep.eligible_pool_count) / NULLIF(ep.eligible_pool_count, 0))
         * (mb.eligible_td_burden_mn / NULLIF(mb.total_td_burden_mn, 0)) AS DECIMAL(16, 12)) AS random_ref_obs_td_cov,
    CAST(mb.observed_eligible_count / NULLIF(ep.eligible_pool_count, 0) AS DECIMAL(16, 12)) AS random_ref_observability,
    CAST(CASE WHEN mb.benchmark_td_rate IS NOT NULL
              THEN ags.hits_in_elig_obs / NULLIF(mb.observed_eligible_count, 0)
              ELSE NULL END AS DECIMAL(16, 12)) AS random_ref_precision_obs,
    CAST(CASE WHEN mb.benchmark_td_rate IS NOT NULL
              THEN ags.hits_in_elig_obs / NULLIF(ep.eligible_pool_count, 0)
              ELSE NULL END AS DECIMAL(16, 12)) AS random_ref_precision_lower,
    CAST(CASE WHEN mb.benchmark_td_rate IS NOT NULL
              THEN (ags.hits_in_elig_obs + (ep.eligible_pool_count - mb.observed_eligible_count)) / NULLIF(ep.eligible_pool_count, 0)
              ELSE NULL END AS DECIMAL(16, 12)) AS random_ref_precision_upper,
    'FILTERED_VERIFIED_TOP50_SUBSET_NOT_COMPLETE_NPCI_ECOSYSTEM' AS coverage_scope_label
FROM run_months AS rm
INNER JOIN elig_pool_counts AS ep
    ON ep.run_id = rm.run_id AND ep.target_month_id = rm.target_month_id
INNER JOIN month_bench AS mb
    ON mb.run_id = rm.run_id AND mb.target_month_id = rm.target_month_id
INNER JOIN agg_scored AS ags
    ON ags.run_id = rm.run_id AND ags.target_month_id = rm.target_month_id;

-- ----------------------------------------------------------------------------
-- 3. vw_bt_monthly_eval_summary (expected: 924 rows = 154 run-months x 6)
--    Grain: (run_id, strategy_code, k_capacity, target_month_id)
--    NOTE: Equal-month mean coverage in Power BI MUST average monthly ratio:
--          AVERAGEX(VALUES(target_month_id), [obs_excess_coverage])
-- ----------------------------------------------------------------------------
CREATE OR REPLACE VIEW vw_bt_monthly_eval_summary AS
WITH strat_agg AS (
    SELECT
        s.run_id,
        ref.run_label,
        ref.population_scope,
        ref.benchmark_method,
        ref.pub_lag_months,
        ref.rounding_mode,
        ref.sa5_status,
        ref.is_standalone_jun2026,
        s.strategy_code,
        s.k_capacity,
        ref.decision_month_id,
        ref.decision_month_label,
        s.target_month_id,
        ref.target_month_label,
        ref.target_month_seq,
        ref.eligible_pool_count,
        ref.benchmark_td_rate,
        ref.total_volume_mn,
        ref.total_td_burden_mn,
        ref.total_excess_td_mn,
        ref.eligible_excess_td_mn,
        ref.unselectable_entrant_excess_mn,
        ref.unselectable_entrant_excess_share,
        COUNT(*) AS selected_count,
        SUM(CASE WHEN f.fact_id IS NOT NULL THEN 1 ELSE 0 END) AS observable_count,
        SUM(CASE WHEN f.fact_id IS NULL THEN 1 ELSE 0 END)     AS unobservable_count,
        SUM(CASE WHEN f.fact_id IS NOT NULL THEN (f.total_volume_mn * f.td_rate) ELSE 0 END) AS selected_td_mn,
        SUM(CASE WHEN f.fact_id IS NOT NULL THEN (f.total_volume_mn * GREATEST(0, f.td_rate - ref.benchmark_td_rate)) ELSE 0 END) AS selected_excess_mn,
        SUM(CASE WHEN f.fact_id IS NOT NULL AND ref.benchmark_td_rate IS NOT NULL AND f.td_rate > ref.benchmark_td_rate THEN 1 ELSE 0 END) AS hits
    FROM bt_selections AS s
    INNER JOIN vw_bt_monthly_references AS ref
        ON ref.run_id = s.run_id
       AND ref.target_month_id = s.target_month_id
    LEFT JOIN fact_member_monthly_perf AS f
        ON f.calendar_month_id = s.target_month_id
       AND f.member_id = s.member_id
       AND f.payment_role = 'REMITTER'
       AND (
            (ref.population_scope = 'BANKS_ONLY' AND f.is_bank_at_period = 1 AND f.obs_eligible_banks_only = 1)
            OR (ref.population_scope = 'ALL_MEMBERS' AND f.obs_eligible_all_members = 1)
       )
    GROUP BY
        s.run_id, ref.run_label, ref.population_scope, ref.benchmark_method,
        ref.pub_lag_months, ref.rounding_mode, ref.sa5_status, ref.is_standalone_jun2026,
        s.strategy_code, s.k_capacity, ref.decision_month_id, ref.decision_month_label,
        s.target_month_id, ref.target_month_label, ref.target_month_seq,
        ref.eligible_pool_count, ref.benchmark_td_rate, ref.total_volume_mn,
        ref.total_td_burden_mn, ref.total_excess_td_mn, ref.eligible_excess_td_mn,
        ref.unselectable_entrant_excess_mn, ref.unselectable_entrant_excess_share
),
with_prev_seq AS (
    SELECT
        sa.*,
        LAG(sa.target_month_id)  OVER (PARTITION BY sa.run_id, sa.strategy_code, sa.k_capacity ORDER BY sa.target_month_seq) AS prev_target_month_id,
        LAG(sa.target_month_seq) OVER (PARTITION BY sa.run_id, sa.strategy_code, sa.k_capacity ORDER BY sa.target_month_seq) AS prev_target_month_seq
    FROM strat_agg AS sa
)
SELECT
    w.run_id,
    w.run_label,
    w.population_scope,
    w.benchmark_method,
    w.pub_lag_months,
    w.rounding_mode,
    w.sa5_status,
    w.is_standalone_jun2026,
    w.strategy_code,
    w.k_capacity,
    w.decision_month_id,
    w.decision_month_label,
    w.target_month_id,
    w.target_month_label,
    w.target_month_seq,
    w.eligible_pool_count,
    w.selected_count,
    w.observable_count,
    w.unobservable_count,
    CAST(w.selected_excess_mn AS DECIMAL(20, 10))    AS selected_excess_mn,
    CAST(w.total_excess_td_mn AS DECIMAL(20, 10))    AS total_excess_td_mn,
    CAST(w.eligible_excess_td_mn AS DECIMAL(20, 10)) AS eligible_excess_td_mn,
    CAST(w.selected_td_mn AS DECIMAL(20, 10))        AS selected_td_mn,
    CAST(w.total_td_burden_mn AS DECIMAL(20, 10))    AS total_td_burden_mn,
    CAST(w.unselectable_entrant_excess_mn AS DECIMAL(20, 10)) AS unselectable_entrant_excess_mn,
    w.unselectable_entrant_excess_share,
    CAST(w.selected_excess_mn / NULLIF(w.total_excess_td_mn, 0) AS DECIMAL(16, 12))    AS obs_excess_coverage,
    CAST(w.selected_excess_mn / NULLIF(w.eligible_excess_td_mn, 0) AS DECIMAL(16, 12)) AS eligible_excess_coverage,
    CAST(w.selected_td_mn / NULLIF(w.total_td_burden_mn, 0) AS DECIMAL(16, 12))        AS obs_td_coverage,
    CAST(w.observable_count / NULLIF(w.k_capacity, 0) AS DECIMAL(16, 12))              AS observability,
    w.hits,
    CAST(CASE WHEN w.benchmark_td_rate IS NOT NULL
              THEN w.hits / NULLIF(w.observable_count, 0) ELSE NULL END AS DECIMAL(16, 12)) AS precision_obs,
    CAST(CASE WHEN w.benchmark_td_rate IS NOT NULL
              THEN w.hits / NULLIF(w.k_capacity, 0) ELSE NULL END AS DECIMAL(16, 12))       AS precision_lower,
    CAST(CASE WHEN w.benchmark_td_rate IS NOT NULL
              THEN (w.hits + (w.k_capacity - w.observable_count)) / NULLIF(w.k_capacity, 0)
              ELSE NULL END AS DECIMAL(16, 12))                                             AS precision_upper,
    CAST(
        CASE
            WHEN w.prev_target_month_seq IS NOT NULL AND (w.target_month_seq - w.prev_target_month_seq) = 1 THEN
                (
                    SELECT COUNT(*)
                    FROM bt_selections AS cur_s
                    WHERE cur_s.run_id = w.run_id
                      AND cur_s.strategy_code = w.strategy_code
                      AND cur_s.k_capacity = w.k_capacity
                      AND cur_s.target_month_id = w.target_month_id
                      AND NOT EXISTS (
                          SELECT 1
                          FROM bt_selections AS prv_s
                          WHERE prv_s.run_id = w.run_id
                            AND prv_s.strategy_code = w.strategy_code
                            AND prv_s.k_capacity = w.k_capacity
                            AND prv_s.target_month_id = w.prev_target_month_id
                            AND prv_s.member_id = cur_s.member_id
                      )
                ) / NULLIF(w.k_capacity, 0)
            ELSE NULL
        END AS DECIMAL(16, 12)
    ) AS turnover,
    'FILTERED_VERIFIED_TOP50_SUBSET_NOT_COMPLETE_NPCI_ECOSYSTEM' AS coverage_scope_label
FROM with_prev_seq AS w;
