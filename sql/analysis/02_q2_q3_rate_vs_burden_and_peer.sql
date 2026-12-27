-- ============================================================================
-- UPI Sentinel — Phase 5A (Task 020): Q2 Rate vs. Burden & Q3 Peer Comparison
-- File: sql/analysis/02_q2_q3_rate_vs_burden_and_peer.sql
-- Account: upi_sentinel_ro (SELECT on approved views ONLY — zero writes!)
--
-- Scope: FILTERED VERIFIED TOP-50 REMITTER SUBSET (NOT complete NPCI ecosystem)
-- Descriptive historical rankings ONLY — NOT S1-S6 watchlist selections!
-- ============================================================================

USE upi_sentinel;

-- Q2a. Bank-level full-window comparison: volume-weighted TD rate rank vs. total TD burden rank
WITH monthly_bench AS (
    SELECT
        calendar_month_id,
        SUM(total_volume_mn * td_rate) / NULLIF(SUM(total_volume_mn), 0) AS bench_td_rate
    FROM vw_verified_bank_observations
    GROUP BY calendar_month_id
),
bank_summary AS (
    SELECT
        b.member_id,
        b.canonical_name,
        b.member_type,
        COUNT(*) AS months_observed,
        SUM(b.total_volume_mn) AS total_volume_mn,
        SUM(b.total_volume_mn * b.td_rate) AS total_td_burden_mn,
        SUM(b.total_volume_mn * b.td_rate) / NULLIF(SUM(b.total_volume_mn), 0) AS weighted_td_rate,
        AVG(b.td_rate) AS simple_avg_td_rate,
        SUM(b.total_volume_mn * GREATEST(0, b.td_rate - mb.bench_td_rate)) AS total_excess_td_burden_mn,
        SUM(CASE WHEN b.td_rate > mb.bench_td_rate THEN 1 ELSE 0 END) AS months_above_bench
    FROM vw_verified_bank_observations AS b
    INNER JOIN monthly_bench AS mb
        ON mb.calendar_month_id = b.calendar_month_id
    GROUP BY b.member_id, b.canonical_name, b.member_type
),
ranked AS (
    SELECT
        *,
        SUM(total_td_burden_mn) OVER () AS grand_td_burden_mn,
        SUM(total_volume_mn) OVER ()    AS grand_volume_mn,
        SUM(total_excess_td_burden_mn) OVER () AS grand_excess_td_burden_mn,
        RANK() OVER (ORDER BY weighted_td_rate DESC, member_id ASC)    AS td_rate_rank,
        RANK() OVER (ORDER BY total_td_burden_mn DESC, member_id ASC)  AS td_burden_rank,
        RANK() OVER (ORDER BY total_excess_td_burden_mn DESC, member_id ASC) AS excess_burden_rank
    FROM bank_summary
)
SELECT
    member_id,
    canonical_name,
    member_type,
    months_observed,
    months_above_bench,
    CAST(total_volume_mn AS DECIMAL(14, 4))             AS total_volume_mn,
    CAST(100 * total_volume_mn / NULLIF(grand_volume_mn, 0) AS DECIMAL(7, 3)) AS volume_share_pct,
    CAST(weighted_td_rate * 100 AS DECIMAL(8, 4))       AS weighted_td_pct,
    CAST(total_td_burden_mn AS DECIMAL(14, 4))          AS total_td_burden_mn,
    CAST(100 * total_td_burden_mn / NULLIF(grand_td_burden_mn, 0) AS DECIMAL(7, 3)) AS td_burden_share_pct,
    CAST(total_excess_td_burden_mn AS DECIMAL(14, 4))   AS total_excess_td_burden_mn,
    CAST(100 * total_excess_td_burden_mn / NULLIF(grand_excess_td_burden_mn, 0) AS DECIMAL(7, 3)) AS excess_burden_share_pct,
    td_rate_rank,
    td_burden_rank,
    excess_burden_rank,
    CAST(CAST(td_rate_rank AS SIGNED) - CAST(td_burden_rank AS SIGNED) AS SIGNED) AS rate_minus_burden_rank
FROM ranked
ORDER BY total_td_burden_mn DESC, member_id;

-- Q2b. Summary of rank divergence across banks (Top-10 by TD rate vs Top-10 by TD burden)
WITH monthly_bench AS (
    SELECT
        calendar_month_id,
        SUM(total_volume_mn * td_rate) / NULLIF(SUM(total_volume_mn), 0) AS bench_td_rate
    FROM vw_verified_bank_observations
    GROUP BY calendar_month_id
),
bank_summary AS (
    SELECT
        b.member_id,
        SUM(b.total_volume_mn) AS total_volume_mn,
        SUM(b.total_volume_mn * b.td_rate) AS total_td_burden_mn,
        SUM(b.total_volume_mn * b.td_rate) / NULLIF(SUM(b.total_volume_mn), 0) AS weighted_td_rate,
        SUM(b.total_volume_mn * GREATEST(0, b.td_rate - mb.bench_td_rate)) AS total_excess_td_burden_mn
    FROM vw_verified_bank_observations AS b
    INNER JOIN monthly_bench AS mb
        ON mb.calendar_month_id = b.calendar_month_id
    GROUP BY b.member_id
),
ranked AS (
    SELECT
        *,
        ROW_NUMBER() OVER (ORDER BY weighted_td_rate DESC, member_id ASC) AS rate_rn,
        ROW_NUMBER() OVER (ORDER BY total_td_burden_mn DESC, member_id ASC) AS burden_rn,
        ROW_NUMBER() OVER (ORDER BY total_excess_td_burden_mn DESC, member_id ASC) AS excess_rn
    FROM bank_summary
)
SELECT
    SUM(CASE WHEN rate_rn <= 10 AND burden_rn <= 10 THEN 1 ELSE 0 END) AS overlap_top10_rate_vs_burden,
    SUM(CASE WHEN rate_rn <= 10 AND excess_rn <= 10 THEN 1 ELSE 0 END) AS overlap_top10_rate_vs_excess,
    SUM(CASE WHEN burden_rn <= 10 AND excess_rn <= 10 THEN 1 ELSE 0 END) AS overlap_top10_burden_vs_excess,
    COUNT(*) AS total_distinct_banks
FROM ranked;

-- Q3. Monthly peer-benchmark dispersion summary (bank-level spread above/below benchmark)
WITH monthly_bench AS (
    SELECT
        calendar_month_id,
        month_label,
        month_seq,
        SUM(total_volume_mn) AS subset_volume_mn,
        SUM(total_volume_mn * td_rate) / NULLIF(SUM(total_volume_mn), 0) AS bench_td_rate
    FROM vw_verified_bank_observations
    GROUP BY calendar_month_id, month_label, month_seq
),
bank_gaps AS (
    SELECT
        mb.month_label,
        mb.month_seq,
        mb.bench_td_rate,
        mb.subset_volume_mn,
        b.total_volume_mn,
        b.td_rate,
        (b.td_rate - mb.bench_td_rate) * 100 AS td_gap_pp,
        (b.total_volume_mn * GREATEST(0, b.td_rate - mb.bench_td_rate)) AS excess_td_mn
    FROM vw_verified_bank_observations AS b
    INNER JOIN monthly_bench AS mb
        ON mb.calendar_month_id = b.calendar_month_id
)
SELECT
    month_label,
    COUNT(*) AS obs_banks,
    SUM(CASE WHEN td_gap_pp > 0 THEN 1 ELSE 0 END) AS banks_above_bench,
    CAST(100 * SUM(CASE WHEN td_gap_pp > 0 THEN 1 ELSE 0 END) / NULLIF(COUNT(*), 0) AS DECIMAL(6, 2)) AS pct_banks_above_bench,
    CAST(bench_td_rate * 100 AS DECIMAL(8, 4)) AS bench_td_pct,
    CAST(MIN(td_gap_pp) AS DECIMAL(8, 4))     AS min_gap_pp,
    CAST(MAX(td_gap_pp) AS DECIMAL(8, 4))     AS max_gap_pp,
    CAST(SUM(excess_td_mn) AS DECIMAL(14, 4)) AS total_excess_td_mn,
    CAST(100 * SUM(excess_td_mn) / NULLIF(SUM(total_volume_mn * td_rate), 0) AS DECIMAL(7, 3)) AS excess_as_pct_of_total_td
FROM bank_gaps
GROUP BY month_label, month_seq, bench_td_rate
ORDER BY month_seq;
