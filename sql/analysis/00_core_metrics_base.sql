-- ============================================================================
-- UPI Sentinel — Phase 5A (Task 020): Core Exploratory Metric Calculations
-- File: sql/analysis/00_core_metrics_base.sql
-- Account: upi_sentinel_ro (SELECT on approved views ONLY — zero writes!)
--
-- Scope: FILTERED VERIFIED TOP-50 REMITTER SUBSET (NOT complete NPCI ecosystem)
-- Primary population: vw_verified_bank_observations (1,543 rows, 58 banks, 33 mo)
--
-- Units:
--   * Volume / TD burden / excess TD burden: MILLIONS of payment attempts
--   * Rates (*_rate, bench_td_rate): fractions in [0, 1]
--   * Percentages (*_pct) & gaps (*_pp): percent / percentage points (0..100)
-- Disclaimers:
--   * Estimated TD burden = volume * td_rate (attempt-level estimate, NOT
--     unique customers, money lost, or solely bank-attributable fault).
--   * Descriptive EDA only — NOT S1-S6 watchlist strategy results!
-- ============================================================================

USE upi_sentinel;

-- 0.1 Core bank-month panel with peer benchmark, gaps, excess burden & shares
WITH monthly_bench AS (
    SELECT
        calendar_month_id,
        month_label,
        month_seq,
        COUNT(*) AS obs_bank_count,
        SUM(total_volume_mn) AS subset_volume_mn,
        SUM(total_volume_mn * td_rate) AS subset_td_burden_mn,
        SUM(total_volume_mn * approved_rate) / NULLIF(SUM(total_volume_mn), 0) AS bench_approved_rate,
        SUM(total_volume_mn * bd_rate) / NULLIF(SUM(total_volume_mn), 0)       AS bench_bd_rate,
        SUM(total_volume_mn * td_rate) / NULLIF(SUM(total_volume_mn), 0)       AS bench_td_rate
    FROM vw_verified_bank_observations
    GROUP BY calendar_month_id, month_label, month_seq
),
bank_metrics AS (
    SELECT
        b.calendar_month_id,
        b.month_label,
        b.month_seq,
        b.streak_group_id,
        b.member_id,
        b.canonical_name,
        b.member_type,
        b.reported_rank,
        b.total_volume_mn,
        b.approved_rate,
        b.bd_rate,
        b.td_rate,
        (b.total_volume_mn * b.td_rate) AS est_td_burden_mn,
        mb.obs_bank_count,
        mb.subset_volume_mn,
        mb.subset_td_burden_mn,
        mb.bench_approved_rate,
        mb.bench_bd_rate,
        mb.bench_td_rate,
        (b.td_rate - mb.bench_td_rate) * 100 AS td_gap_pp,
        (b.total_volume_mn * GREATEST(0, b.td_rate - mb.bench_td_rate)) AS est_excess_td_burden_mn
    FROM vw_verified_bank_observations AS b
    INNER JOIN monthly_bench AS mb
        ON mb.calendar_month_id = b.calendar_month_id
)
SELECT
    calendar_month_id,
    month_label,
    month_seq,
    member_id,
    canonical_name,
    member_type,
    reported_rank,
    CAST(total_volume_mn AS DECIMAL(14, 6)) AS total_volume_mn,
    CAST(approved_rate * 100 AS DECIMAL(8, 4)) AS approved_pct,
    CAST(bd_rate * 100 AS DECIMAL(8, 4))       AS bd_pct,
    CAST(td_rate * 100 AS DECIMAL(8, 4))       AS td_pct,
    CAST(est_td_burden_mn AS DECIMAL(14, 6))   AS est_td_burden_mn,
    CAST(bench_td_rate * 100 AS DECIMAL(8, 4)) AS bench_td_pct,
    CAST(td_gap_pp AS DECIMAL(9, 4))           AS td_gap_pp,
    CAST(est_excess_td_burden_mn AS DECIMAL(14, 6)) AS est_excess_td_burden_mn,
    CAST(100 * est_td_burden_mn / NULLIF(subset_td_burden_mn, 0) AS DECIMAL(8, 4)) AS td_burden_share_pct,
    CAST(100 * est_excess_td_burden_mn / NULLIF(SUM(est_excess_td_burden_mn) OVER (PARTITION BY calendar_month_id), 0) AS DECIMAL(8, 4)) AS excess_burden_share_pct,
    obs_bank_count,
    CAST(100 * total_volume_mn / NULLIF(subset_volume_mn, 0) AS DECIMAL(8, 4)) AS volume_share_pct
FROM bank_metrics
ORDER BY month_seq, est_excess_td_burden_mn DESC, member_id;
