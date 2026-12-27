-- ============================================================================
-- UPI Sentinel — Phase 5A (Task 020): Q5 Persistence & Volatility Profiling
-- File: sql/analysis/04_q5_persistence_and_volatility.sql
-- Account: upi_sentinel_ro (SELECT on approved views ONLY — zero writes!)
--
-- Scope: FILTERED VERIFIED TOP-50 REMITTER SUBSET (NOT complete NPCI ecosystem)
-- Gaps-and-islands uses calendar `month_seq` so missing reports (2026-05,
-- 2026-09) and Top-50 absences ALWAYS break consecutive streaks!
-- Descriptive profiling ONLY — NOT S6 watchlist strategy scoring!
-- ============================================================================

USE upi_sentinel;

-- Q5a. Persistence summary & volatility per bank (strictly consecutive calendar streaks!)
WITH monthly_bench AS (
    SELECT
        calendar_month_id,
        SUM(total_volume_mn * td_rate) / NULLIF(SUM(total_volume_mn), 0) AS bench_td_rate
    FROM vw_verified_bank_observations
    GROUP BY calendar_month_id
),
bank_panel AS (
    SELECT
        b.member_id,
        b.canonical_name,
        b.member_type,
        b.month_seq,
        b.month_label,
        b.td_rate,
        mb.bench_td_rate,
        (b.td_rate - mb.bench_td_rate) * 100 AS td_gap_pp,
        CASE WHEN b.td_rate > mb.bench_td_rate THEN 1 ELSE 0 END AS above_bench_flag
    FROM vw_verified_bank_observations AS b
    INNER JOIN monthly_bench AS mb
        ON mb.calendar_month_id = b.calendar_month_id
),
above_only AS (
    SELECT
        member_id,
        month_seq,
        month_seq - ROW_NUMBER() OVER (PARTITION BY member_id ORDER BY month_seq) AS island_id
    FROM bank_panel
    WHERE above_bench_flag = 1
),
max_streaks AS (
    SELECT
        member_id,
        MAX(streak_len) AS max_consec_above_bench
    FROM (
        SELECT member_id, island_id, COUNT(*) AS streak_len
        FROM above_only
        GROUP BY member_id, island_id
    ) AS islands
    GROUP BY member_id
)
SELECT
    p.member_id,
    p.canonical_name,
    p.member_type,
    COUNT(*) AS months_observed,
    SUM(p.above_bench_flag) AS months_above_bench,
    CAST(100 * SUM(p.above_bench_flag) / NULLIF(COUNT(*), 0) AS DECIMAL(6, 2)) AS pct_obs_months_above_bench,
    COALESCE(ms.max_consec_above_bench, 0) AS max_consec_months_above_bench,
    CAST(AVG(p.td_rate) * 100 AS DECIMAL(8, 4))          AS avg_td_pct,
    CAST(STDDEV_SAMP(p.td_rate) * 100 AS DECIMAL(8, 4))  AS stddev_td_pct,
    CAST(MIN(p.td_rate) * 100 AS DECIMAL(8, 4))          AS min_td_pct,
    CAST(MAX(p.td_rate) * 100 AS DECIMAL(8, 4))          AS max_td_pct,
    CAST((MAX(p.td_rate) - MIN(p.td_rate)) * 100 AS DECIMAL(8, 4)) AS range_td_pp,
    CAST(AVG(p.td_gap_pp) AS DECIMAL(8, 4))              AS avg_td_gap_pp,
    CASE
        WHEN COUNT(*) < 6 THEN 'INSUFFICIENT_OBSERVATIONS_LT6'
        WHEN 100 * SUM(p.above_bench_flag) / NULLIF(COUNT(*), 0) >= 75 AND COALESCE(ms.max_consec_above_bench, 0) >= 6 THEN 'PERSISTENT_ABOVE_BENCH'
        WHEN SUM(p.above_bench_flag) BETWEEN 1 AND 3 THEN 'ISOLATED_SPIKE_PROFILE'
        WHEN SUM(p.above_bench_flag) = 0 THEN 'ALWAYS_AT_OR_BELOW_BENCH'
        ELSE 'INTERMITTENT_ABOVE_BENCH'
    END AS descriptive_pattern
FROM bank_panel AS p
LEFT JOIN max_streaks AS ms
    ON ms.member_id = p.member_id
GROUP BY p.member_id, p.canonical_name, p.member_type, ms.max_consec_above_bench
ORDER BY months_above_bench DESC, max_consec_months_above_bench DESC, avg_td_gap_pp DESC, p.member_id;

-- Q5b. Calendar-guarded descriptive 3-month & 6-month rolling TD metrics
--      (returns NULL whenever ANY intermediate calendar month is missing!)
WITH monthly_bench AS (
    SELECT
        calendar_month_id,
        SUM(total_volume_mn * td_rate) / NULLIF(SUM(total_volume_mn), 0) AS bench_td_rate
    FROM vw_verified_bank_observations
    GROUP BY calendar_month_id
),
panel AS (
    SELECT
        b.member_id,
        b.canonical_name,
        b.month_seq,
        b.month_label,
        b.td_rate,
        (b.td_rate - mb.bench_td_rate) * 100 AS td_gap_pp,
        COUNT(*)       OVER (PARTITION BY b.member_id ORDER BY b.month_seq ROWS BETWEEN 2 PRECEDING AND CURRENT ROW) AS cnt_3m,
        MIN(b.month_seq) OVER (PARTITION BY b.member_id ORDER BY b.month_seq ROWS BETWEEN 2 PRECEDING AND CURRENT ROW) AS min_seq_3m,
        AVG(b.td_rate) OVER (PARTITION BY b.member_id ORDER BY b.month_seq ROWS BETWEEN 2 PRECEDING AND CURRENT ROW) AS raw_roll3_td,
        COUNT(*)       OVER (PARTITION BY b.member_id ORDER BY b.month_seq ROWS BETWEEN 5 PRECEDING AND CURRENT ROW) AS cnt_6m,
        MIN(b.month_seq) OVER (PARTITION BY b.member_id ORDER BY b.month_seq ROWS BETWEEN 5 PRECEDING AND CURRENT ROW) AS min_seq_6m,
        AVG(b.td_rate) OVER (PARTITION BY b.member_id ORDER BY b.month_seq ROWS BETWEEN 5 PRECEDING AND CURRENT ROW) AS raw_roll6_td,
        AVG((b.td_rate - mb.bench_td_rate) * 100) OVER (PARTITION BY b.member_id ORDER BY b.month_seq ROWS BETWEEN 5 PRECEDING AND CURRENT ROW) AS raw_roll6_gap_pp
    FROM vw_verified_bank_observations AS b
    INNER JOIN monthly_bench AS mb
        ON mb.calendar_month_id = b.calendar_month_id
)
SELECT
    month_label,
    COUNT(*) AS obs_banks,
    SUM(CASE WHEN cnt_3m = 3 AND month_seq - min_seq_3m = 2 THEN 1 ELSE 0 END) AS banks_with_valid_3m_history,
    SUM(CASE WHEN cnt_6m = 6 AND month_seq - min_seq_6m = 5 THEN 1 ELSE 0 END) AS banks_with_valid_6m_history
FROM panel
GROUP BY month_label, month_seq
ORDER BY month_seq;
