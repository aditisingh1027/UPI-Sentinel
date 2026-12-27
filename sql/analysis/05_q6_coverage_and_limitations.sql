-- ============================================================================
-- UPI Sentinel — Phase 5A (Task 020): Q6 Coverage, Scope & Limitations Audit
-- File: sql/analysis/05_q6_coverage_and_limitations.sql
--
-- Part A account: upi_sentinel_ro  (views only — zero writes!)
-- Part B account: upi_sentinel_etl (EXPLICITLY READ-ONLY on stg_remitter_raw!)
--
-- Scope: FILTERED VERIFIED TOP-50 REMITTER SUBSET (NOT complete NPCI ecosystem)
-- ============================================================================

USE upi_sentinel;

-- ----------------------------------------------------------------------------
-- PART A (upi_sentinel_ro): Monthly observation coverage & bank vs. all-member
--                           weighted TD benchmark composition
-- ----------------------------------------------------------------------------
WITH bank_m AS (
    SELECT
        calendar_month_id,
        COUNT(*) AS bank_obs,
        SUM(total_volume_mn) AS bank_vol_mn,
        SUM(total_volume_mn * td_rate) / NULLIF(SUM(total_volume_mn), 0) AS bank_w_td_rate
    FROM vw_verified_bank_observations
    GROUP BY calendar_month_id
),
all_m AS (
    SELECT
        calendar_month_id,
        COUNT(*) AS all_obs,
        SUM(total_volume_mn) AS all_vol_mn,
        SUM(total_volume_mn * td_rate) / NULLIF(SUM(total_volume_mn), 0) AS all_w_td_rate
    FROM vw_verified_all_member_observations
    GROUP BY calendar_month_id
)
SELECT
    c.month_label,
    c.remitter_data_status,
    c.streak_group_id,
    c.staging_row_count,
    c.excluded_row_count,
    c.verified_bank_fact_count,
    c.verified_nonbank_fact_count,
    c.all_member_fact_count,
    CAST(b.bank_vol_mn AS DECIMAL(14, 4)) AS bank_vol_mn,
    CAST(a.all_vol_mn - b.bank_vol_mn AS DECIMAL(14, 4)) AS nonbank_vol_mn,
    CAST(100 * (a.all_vol_mn - b.bank_vol_mn) / NULLIF(a.all_vol_mn, 0) AS DECIMAL(7, 4)) AS nonbank_vol_share_pct,
    CAST(b.bank_w_td_rate * 100 AS DECIMAL(8, 4)) AS bank_bench_td_pct,
    CAST(a.all_w_td_rate * 100 AS DECIMAL(8, 4))  AS all_member_bench_td_pct,
    CAST((a.all_w_td_rate - b.bank_w_td_rate) * 100 AS DECIMAL(8, 4)) AS scope_diff_all_minus_bank_pp
FROM vw_monthly_source_coverage AS c
LEFT JOIN bank_m AS b ON b.calendar_month_id = c.calendar_month_id
LEFT JOIN all_m  AS a ON a.calendar_month_id = c.calendar_month_id
ORDER BY c.month_seq;

-- ----------------------------------------------------------------------------
-- PART B (upi_sentinel_etl READ-ONLY): Approved exclusions by month & reason
-- ----------------------------------------------------------------------------
SELECT
    c.month_label,
    s.exclusion_reason,
    COUNT(*) AS excluded_rows,
    COUNT(DISTINCT s.resolved_member_id) AS distinct_members
FROM stg_remitter_raw AS s
INNER JOIN dim_calendar AS c
    ON c.calendar_month_id = s.calendar_month_id
WHERE s.disposition = 'EXCLUDED'
GROUP BY c.month_label, c.month_seq, s.exclusion_reason
ORDER BY c.month_seq, s.exclusion_reason;
