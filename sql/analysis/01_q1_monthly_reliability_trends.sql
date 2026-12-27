-- ============================================================================
-- UPI Sentinel — Phase 5A (Task 020): Q1 Monthly Reliability Trends
-- File: sql/analysis/01_q1_monthly_reliability_trends.sql
-- Account: upi_sentinel_ro (SELECT on approved views ONLY — zero writes!)
--
-- Scope: FILTERED VERIFIED TOP-50 REMITTER SUBSET (NOT complete NPCI ecosystem)
-- Missing months (2026-05, 2026-09) are preserved as explicit rows with NULL
-- metrics; MoM deltas NEVER bridge across missing months!
-- ============================================================================

USE upi_sentinel;

WITH monthly_agg AS (
    SELECT
        calendar_month_id,
        COUNT(*) AS obs_bank_count,
        SUM(total_volume_mn) AS subset_volume_mn,
        SUM(total_volume_mn * approved_rate) / NULLIF(SUM(total_volume_mn), 0) AS w_approved_rate,
        SUM(total_volume_mn * bd_rate) / NULLIF(SUM(total_volume_mn), 0)       AS w_bd_rate,
        SUM(total_volume_mn * td_rate) / NULLIF(SUM(total_volume_mn), 0)       AS w_td_rate,
        SUM(total_volume_mn * td_rate)                                         AS est_td_burden_mn
    FROM vw_verified_bank_observations
    GROUP BY calendar_month_id
),
monthly_with_bench AS (
    SELECT
        c.calendar_month_id,
        c.month_label,
        c.month_seq,
        c.remitter_data_status,
        c.streak_group_id,
        c.verified_bank_fact_count,
        c.excluded_row_count,
        m.subset_volume_mn,
        m.w_approved_rate,
        m.w_bd_rate,
        m.w_td_rate,
        m.est_td_burden_mn,
        (
            SELECT SUM(b.total_volume_mn * GREATEST(0, b.td_rate - m.w_td_rate))
            FROM vw_verified_bank_observations AS b
            WHERE b.calendar_month_id = c.calendar_month_id
        ) AS est_excess_td_burden_mn
    FROM vw_monthly_source_coverage AS c
    LEFT JOIN monthly_agg AS m
        ON m.calendar_month_id = c.calendar_month_id
),
with_lags AS (
    SELECT
        *,
        LAG(month_seq)            OVER (ORDER BY month_seq) AS prev_month_seq,
        LAG(remitter_data_status) OVER (ORDER BY month_seq) AS prev_status,
        LAG(subset_volume_mn)     OVER (ORDER BY month_seq) AS prev_volume_mn,
        LAG(w_td_rate)            OVER (ORDER BY month_seq) AS prev_w_td_rate,
        LAG(est_td_burden_mn)     OVER (ORDER BY month_seq) AS prev_td_burden_mn
    FROM monthly_with_bench
)
SELECT
    month_label,
    remitter_data_status,
    streak_group_id,
    verified_bank_fact_count AS obs_bank_count,
    excluded_row_count,
    CAST(subset_volume_mn AS DECIMAL(14, 4))          AS subset_volume_mn,
    CAST(w_approved_rate * 100 AS DECIMAL(8, 4))      AS weighted_approved_pct,
    CAST(w_bd_rate * 100 AS DECIMAL(8, 4))            AS weighted_bd_pct,
    CAST(w_td_rate * 100 AS DECIMAL(8, 4))            AS weighted_td_pct,
    CAST(est_td_burden_mn AS DECIMAL(14, 4))          AS est_td_burden_mn,
    CAST(est_excess_td_burden_mn AS DECIMAL(14, 4))   AS est_excess_td_burden_mn,
    -- Strictly guard MoM deltas against missing-month bridging!
    CASE
        WHEN remitter_data_status = 'AVAILABLE'
         AND prev_status = 'AVAILABLE'
         AND month_seq - prev_month_seq = 1
        THEN CAST(100 * (subset_volume_mn - prev_volume_mn) / NULLIF(prev_volume_mn, 0) AS DECIMAL(8, 3))
        ELSE NULL
    END AS mom_volume_change_pct,
    CASE
        WHEN remitter_data_status = 'AVAILABLE'
         AND prev_status = 'AVAILABLE'
         AND month_seq - prev_month_seq = 1
        THEN CAST((w_td_rate - prev_w_td_rate) * 100 AS DECIMAL(8, 4))
        ELSE NULL
    END AS mom_td_change_pp,
    CASE
        WHEN remitter_data_status = 'AVAILABLE'
         AND prev_status = 'AVAILABLE'
         AND month_seq - prev_month_seq = 1
        THEN CAST(100 * (est_td_burden_mn - prev_td_burden_mn) / NULLIF(prev_td_burden_mn, 0) AS DECIMAL(8, 3))
        ELSE NULL
    END AS mom_td_burden_change_pct,
    CASE
        WHEN remitter_data_status <> 'AVAILABLE' THEN 'MISSING_REPORT_DO_NOT_BRIDGE'
        WHEN prev_status IS NULL THEN 'FIRST_MONTH_NO_MOM'
        WHEN prev_status <> 'AVAILABLE' OR month_seq - prev_month_seq <> 1 THEN 'PRIOR_MONTH_MISSING_MOM_NULL'
        ELSE 'OK'
    END AS mom_status_flag
FROM with_lags
ORDER BY month_seq;
