-- ============================================================================
-- UPI Sentinel — Phase 5A (Task 020): Q4 Burden Concentration Analysis
-- File: sql/analysis/03_q4_concentration.sql
-- Account: upi_sentinel_ro (SELECT on approved views ONLY — zero writes!)
--
-- Scope: FILTERED VERIFIED TOP-50 REMITTER SUBSET (NOT complete NPCI ecosystem)
-- Descriptive historical concentration ONLY — NOT watchlist selections!
-- ============================================================================

USE upi_sentinel;

-- Q4a. Full 33-month cumulative concentration curve (TD burden & excess TD burden)
WITH monthly_bench AS (
    SELECT
        calendar_month_id,
        SUM(total_volume_mn * td_rate) / NULLIF(SUM(total_volume_mn), 0) AS bench_td_rate
    FROM vw_verified_bank_observations
    GROUP BY calendar_month_id
),
bank_totals AS (
    SELECT
        b.member_id,
        b.canonical_name,
        COUNT(*) AS months_observed,
        SUM(b.total_volume_mn) AS vol_mn,
        SUM(b.total_volume_mn * b.td_rate) AS td_burden_mn,
        SUM(b.total_volume_mn * GREATEST(0, b.td_rate - mb.bench_td_rate)) AS excess_td_mn
    FROM vw_verified_bank_observations AS b
    INNER JOIN monthly_bench AS mb
        ON mb.calendar_month_id = b.calendar_month_id
    GROUP BY b.member_id, b.canonical_name
),
ranked_td AS (
    SELECT
        member_id,
        canonical_name,
        months_observed,
        vol_mn,
        td_burden_mn,
        ROW_NUMBER() OVER (ORDER BY td_burden_mn DESC, member_id ASC) AS td_rn,
        SUM(td_burden_mn) OVER () AS total_td_mn,
        SUM(td_burden_mn) OVER (ORDER BY td_burden_mn DESC, member_id ASC ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS cum_td_mn,
        SUM(vol_mn) OVER () AS total_vol_mn,
        SUM(vol_mn) OVER (ORDER BY td_burden_mn DESC, member_id ASC ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS cum_vol_mn
    FROM bank_totals
)
SELECT
    td_rn AS rank_by_td_burden,
    member_id,
    canonical_name,
    months_observed,
    CAST(td_burden_mn AS DECIMAL(14, 4)) AS td_burden_mn,
    CAST(100 * td_burden_mn / NULLIF(total_td_mn, 0) AS DECIMAL(7, 3)) AS share_td_pct,
    CAST(100 * cum_td_mn / NULLIF(total_td_mn, 0) AS DECIMAL(7, 3))    AS cum_share_td_pct,
    CAST(100 * cum_vol_mn / NULLIF(total_vol_mn, 0) AS DECIMAL(7, 3))  AS cum_share_vol_pct
FROM ranked_td
WHERE td_rn <= 10
ORDER BY td_rn;

-- Q4b. Summary Top-3 / Top-5 / Top-10 concentration (full 33-month window)
WITH monthly_bench AS (
    SELECT
        calendar_month_id,
        SUM(total_volume_mn * td_rate) / NULLIF(SUM(total_volume_mn), 0) AS bench_td_rate
    FROM vw_verified_bank_observations
    GROUP BY calendar_month_id
),
bank_totals AS (
    SELECT
        b.member_id,
        SUM(b.total_volume_mn) AS vol_mn,
        SUM(b.total_volume_mn * b.td_rate) AS td_burden_mn,
        SUM(b.total_volume_mn * GREATEST(0, b.td_rate - mb.bench_td_rate)) AS excess_td_mn
    FROM vw_verified_bank_observations AS b
    INNER JOIN monthly_bench AS mb
        ON mb.calendar_month_id = b.calendar_month_id
    GROUP BY b.member_id
),
r_td AS (
    SELECT
        td_burden_mn,
        vol_mn,
        ROW_NUMBER() OVER (ORDER BY td_burden_mn DESC, member_id ASC) AS rn
    FROM bank_totals
),
r_ex AS (
    SELECT
        excess_td_mn,
        ROW_NUMBER() OVER (ORDER BY excess_td_mn DESC, member_id ASC) AS rn
    FROM bank_totals
)
SELECT
    k_tier.top_k,
    CAST(100 * (SELECT SUM(td_burden_mn) FROM r_td WHERE rn <= k_tier.top_k) / NULLIF((SELECT SUM(td_burden_mn) FROM r_td), 0) AS DECIMAL(7, 3)) AS top_k_td_burden_share_pct,
    CAST(100 * (SELECT SUM(vol_mn) FROM r_td WHERE rn <= k_tier.top_k) / NULLIF((SELECT SUM(vol_mn) FROM r_td), 0) AS DECIMAL(7, 3)) AS same_k_volume_share_pct,
    CAST(100 * (SELECT SUM(excess_td_mn) FROM r_ex WHERE rn <= k_tier.top_k) / NULLIF((SELECT SUM(excess_td_mn) FROM r_ex), 0) AS DECIMAL(7, 3)) AS top_k_excess_burden_share_pct
FROM (
    SELECT 3 AS top_k UNION ALL SELECT 5 UNION ALL SELECT 10
) AS k_tier
ORDER BY k_tier.top_k;

-- Q4c. Monthly concentration stability (Top-3 / Top-5 / Top-10 per calendar month)
WITH monthly_bench AS (
    SELECT
        calendar_month_id,
        month_label,
        month_seq,
        SUM(total_volume_mn * td_rate) / NULLIF(SUM(total_volume_mn), 0) AS bench_td_rate
    FROM vw_verified_bank_observations
    GROUP BY calendar_month_id, month_label, month_seq
),
scored AS (
    SELECT
        mb.month_label,
        mb.month_seq,
        b.member_id,
        (b.total_volume_mn * b.td_rate) AS td_burden_mn,
        (b.total_volume_mn * GREATEST(0, b.td_rate - mb.bench_td_rate)) AS excess_td_mn,
        ROW_NUMBER() OVER (PARTITION BY mb.calendar_month_id ORDER BY (b.total_volume_mn * b.td_rate) DESC, b.member_id ASC) AS rn_td,
        ROW_NUMBER() OVER (PARTITION BY mb.calendar_month_id ORDER BY (b.total_volume_mn * GREATEST(0, b.td_rate - mb.bench_td_rate)) DESC, b.member_id ASC) AS rn_ex
    FROM vw_verified_bank_observations AS b
    INNER JOIN monthly_bench AS mb
        ON mb.calendar_month_id = b.calendar_month_id
)
SELECT
    month_label,
    CAST(100 * SUM(CASE WHEN rn_td <= 3  THEN td_burden_mn ELSE 0 END) / NULLIF(SUM(td_burden_mn), 0) AS DECIMAL(6, 2)) AS top3_td_pct,
    CAST(100 * SUM(CASE WHEN rn_td <= 5  THEN td_burden_mn ELSE 0 END) / NULLIF(SUM(td_burden_mn), 0) AS DECIMAL(6, 2)) AS top5_td_pct,
    CAST(100 * SUM(CASE WHEN rn_td <= 10 THEN td_burden_mn ELSE 0 END) / NULLIF(SUM(td_burden_mn), 0) AS DECIMAL(6, 2)) AS top10_td_pct,
    CAST(100 * SUM(CASE WHEN rn_ex <= 3  THEN excess_td_mn ELSE 0 END) / NULLIF(SUM(excess_td_mn), 0) AS DECIMAL(6, 2)) AS top3_excess_pct,
    CAST(100 * SUM(CASE WHEN rn_ex <= 5  THEN excess_td_mn ELSE 0 END) / NULLIF(SUM(excess_td_mn), 0) AS DECIMAL(6, 2)) AS top5_excess_pct,
    CAST(100 * SUM(CASE WHEN rn_ex <= 10 THEN excess_td_mn ELSE 0 END) / NULLIF(SUM(excess_td_mn), 0) AS DECIMAL(6, 2)) AS top10_excess_pct
FROM scored
GROUP BY month_label, month_seq
ORDER BY month_seq;
