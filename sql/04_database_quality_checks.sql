-- ============================================================================
-- UPI Sentinel — Reusable Read-Only Database Quality & Reconciliation Checks
-- File: sql/04_database_quality_checks.sql
-- Phase: Phase 4D (Task 019)
--
-- SAFETY:
--   * Strictly READ-ONLY (SELECT / information_schema only).
--   * Zero DDL, zero DML, zero destructive statements.
--   * Execute as `upi_sentinel_etl` (base tables) or adapt Section 7 for
--     `upi_sentinel_ro` (views only).
--   * Scope notice: views cover the filtered verified Top-50 subset only —
--     NOT the complete NPCI UPI ecosystem.
-- ============================================================================

USE upi_sentinel;

-- ----------------------------------------------------------------------------
-- 1. Production base-table row counts (expected Phase 4 baseline)
-- ----------------------------------------------------------------------------
SELECT 'meta_source_file'         AS table_name, COUNT(*) AS row_count, 33   AS expected_count FROM meta_source_file
UNION ALL
SELECT 'dim_calendar',                            COUNT(*),              35                     FROM dim_calendar
UNION ALL
SELECT 'dim_member',                              COUNT(*),              65                     FROM dim_member
UNION ALL
SELECT 'map_member_alias',                        COUNT(*),              160                    FROM map_member_alias
UNION ALL
SELECT 'stg_remitter_raw',                        COUNT(*),              1650                   FROM stg_remitter_raw
UNION ALL
SELECT 'fact_member_monthly_perf',                COUNT(*),              1583                   FROM fact_member_monthly_perf
UNION ALL
SELECT 'dq_exceptions',                           COUNT(*),              706                    FROM dq_exceptions
UNION ALL
SELECT 'bt_runs',                                 COUNT(*),              0                      FROM bt_runs
UNION ALL
SELECT 'bt_selections',                           COUNT(*),              0                      FROM bt_selections;

-- ----------------------------------------------------------------------------
-- 2. Staging <-> Fact <-> Exclusion partition & key-level reconciliation
-- ----------------------------------------------------------------------------
-- 2a. Partition breakdown by staging disposition
SELECT
    disposition,
    COUNT(*) AS row_count
FROM stg_remitter_raw
GROUP BY disposition
ORDER BY disposition;

-- 2b. Accepted staging keys missing from fact_member_monthly_perf (expect 0)
SELECT COUNT(*) AS accepted_stg_missing_from_fact
FROM stg_remitter_raw AS s
LEFT JOIN fact_member_monthly_perf AS f
    ON f.calendar_month_id = s.calendar_month_id
   AND f.member_id         = s.resolved_member_id
   AND f.payment_role      = 'REMITTER'
WHERE s.disposition = 'ACCEPTED'
  AND f.fact_id IS NULL;

-- 2c. Fact keys missing from accepted staging (expect 0)
SELECT COUNT(*) AS fact_missing_from_accepted_stg
FROM fact_member_monthly_perf AS f
LEFT JOIN stg_remitter_raw AS s
    ON s.calendar_month_id  = f.calendar_month_id
   AND s.resolved_member_id = f.member_id
   AND s.disposition        = 'ACCEPTED'
   AND f.payment_role       = 'REMITTER'
WHERE s.stg_id IS NULL;

-- 2d. Excluded staging rows leaking into fact by raw key (expect 0)
SELECT COUNT(*) AS excluded_in_fact_by_raw_key
FROM stg_remitter_raw AS s
INNER JOIN fact_member_monthly_perf AS f
    ON f.calendar_month_id = s.calendar_month_id
   AND f.source_file_id    = s.source_file_id
   AND f.raw_member_name   = s.raw_member_name
WHERE s.disposition = 'EXCLUDED';

-- 2e. Excluded staging rows leaking into fact by member + month (expect 0)
SELECT COUNT(*) AS excluded_in_fact_by_member_month
FROM stg_remitter_raw AS s
INNER JOIN fact_member_monthly_perf AS f
    ON f.calendar_month_id = s.calendar_month_id
   AND f.member_id         = s.resolved_member_id
WHERE s.disposition = 'EXCLUDED'
  AND s.resolved_member_id IS NOT NULL;

-- 2f. Exclusion counts by reason (expect 60 + 2 + 2 + 3 = 67)
SELECT
    exclusion_reason,
    COUNT(*) AS excluded_rows,
    COUNT(DISTINCT resolved_member_id) AS distinct_members
FROM stg_remitter_raw
WHERE disposition = 'EXCLUDED'
GROUP BY exclusion_reason
ORDER BY exclusion_reason;

-- 2g. DQ identity exclusion events match excluded staging rows (expect 67)
SELECT
    (SELECT COUNT(*) FROM stg_remitter_raw WHERE disposition = 'EXCLUDED')                 AS stg_excluded,
    (SELECT COUNT(*) FROM dq_exceptions WHERE source_stage = 'identity_exclusion')         AS dq_identity_exclusions;

-- ----------------------------------------------------------------------------
-- 3. Uniqueness & referential integrity checks (expect all 0)
-- ----------------------------------------------------------------------------
SELECT 'dup_fact_member_month_role' AS check_name, COUNT(*) AS violation_count
FROM (
    SELECT member_id, calendar_month_id, payment_role
    FROM fact_member_monthly_perf
    GROUP BY member_id, calendar_month_id, payment_role
    HAVING COUNT(*) > 1
) AS t
UNION ALL
SELECT 'dup_fact_month_role_rank', COUNT(*)
FROM (
    SELECT calendar_month_id, payment_role, reported_rank
    FROM fact_member_monthly_perf
    GROUP BY calendar_month_id, payment_role, reported_rank
    HAVING COUNT(*) > 1
) AS t
UNION ALL
SELECT 'orphan_fact_member', COUNT(*)
FROM fact_member_monthly_perf AS f
LEFT JOIN dim_member AS m ON m.member_id = f.member_id
WHERE m.member_id IS NULL
UNION ALL
SELECT 'orphan_fact_calendar', COUNT(*)
FROM fact_member_monthly_perf AS f
LEFT JOIN dim_calendar AS c ON c.calendar_month_id = f.calendar_month_id
WHERE c.calendar_month_id IS NULL
UNION ALL
SELECT 'orphan_fact_source', COUNT(*)
FROM fact_member_monthly_perf AS f
LEFT JOIN meta_source_file AS s ON s.source_file_id = f.source_file_id
WHERE s.source_file_id IS NULL
UNION ALL
SELECT 'orphan_stg_source', COUNT(*)
FROM stg_remitter_raw AS r
LEFT JOIN meta_source_file AS s ON s.source_file_id = r.source_file_id
WHERE s.source_file_id IS NULL
UNION ALL
SELECT 'unresolved_member_in_fact', COUNT(*)
FROM fact_member_monthly_perf AS f
INNER JOIN dim_member AS m ON m.member_id = f.member_id
WHERE m.identity_status <> 'APPROVED';

-- ----------------------------------------------------------------------------
-- 4. Historical classification vs. static dim_member.is_bank audit
-- ----------------------------------------------------------------------------
-- 4a. Fact breakdown by period-specific bank flag (expect 1,543 banks, 40 non-banks)
SELECT
    is_bank_at_period,
    COUNT(*) AS fact_rows,
    COUNT(DISTINCT member_id) AS distinct_members
FROM fact_member_monthly_perf
GROUP BY is_bank_at_period
ORDER BY is_bank_at_period;

-- 4b. Staging rows where period-specific classification differs from static dim_member
--     (expected: 60 post-amalgamation legacy rows with is_bank_at_period IS NULL)
SELECT
    m.is_bank AS static_dim_is_bank,
    s.is_bank_at_period,
    s.classification_status,
    s.disposition,
    COUNT(*) AS stg_rows
FROM stg_remitter_raw AS s
INNER JOIN dim_member AS m ON m.member_id = s.resolved_member_id
WHERE (s.is_bank_at_period IS NULL AND m.is_bank IS NOT NULL)
   OR (s.is_bank_at_period IS NOT NULL AND m.is_bank IS NULL)
   OR (s.is_bank_at_period <> m.is_bank)
GROUP BY m.is_bank, s.is_bank_at_period, s.classification_status, s.disposition;

-- 4c. Explain dim_member is_bank=1 (59) vs observed fact banks (58)
SELECT
    m.member_id,
    m.member_type,
    m.identity_status,
    m.effective_to,
    m.amalgamation_effective_date,
    COUNT(s.stg_id) AS stg_rows,
    SUM(CASE WHEN s.disposition = 'EXCLUDED' THEN 1 ELSE 0 END) AS stg_excluded_rows,
    (SELECT COUNT(*) FROM fact_member_monthly_perf AS f WHERE f.member_id = m.member_id) AS fact_rows
FROM dim_member AS m
LEFT JOIN stg_remitter_raw AS s ON s.resolved_member_id = m.member_id
WHERE m.is_bank = 1
  AND NOT EXISTS (
      SELECT 1
      FROM fact_member_monthly_perf AS f
      WHERE f.member_id = m.member_id
        AND f.is_bank_at_period = 1
  )
GROUP BY
    m.member_id, m.member_type, m.identity_status,
    m.effective_to, m.amalgamation_effective_date;

-- ----------------------------------------------------------------------------
-- 5. Calendar coverage, missing months & consecutive streak integrity
-- ----------------------------------------------------------------------------
SELECT
    remitter_data_status,
    streak_group_id,
    COUNT(*)         AS month_count,
    MIN(month_label) AS start_month,
    MAX(month_label) AS end_month
FROM dim_calendar
GROUP BY remitter_data_status, streak_group_id
ORDER BY MIN(month_seq);

-- Confirm missing months (2026-05, 2026-09) have zero active files, staging, or facts
SELECT
    c.month_label,
    c.remitter_data_status,
    c.streak_group_id,
    (SELECT COUNT(*) FROM meta_source_file AS s WHERE s.verified_period = c.month_label AND s.is_active = 1) AS active_files,
    (SELECT COUNT(*) FROM stg_remitter_raw AS r WHERE r.calendar_month_id = c.calendar_month_id)               AS stg_rows,
    (SELECT COUNT(*) FROM fact_member_monthly_perf AS f WHERE f.calendar_month_id = c.calendar_month_id)       AS fact_rows
FROM dim_calendar AS c
WHERE c.remitter_data_status <> 'AVAILABLE'
ORDER BY c.month_seq;

-- ----------------------------------------------------------------------------
-- 6. Schema engine, constraint & alias-date integrity summary
-- ----------------------------------------------------------------------------
SELECT CONSTRAINT_TYPE, COUNT(*) AS constraint_count
FROM information_schema.TABLE_CONSTRAINTS
WHERE TABLE_SCHEMA = DATABASE()
GROUP BY CONSTRAINT_TYPE
ORDER BY CONSTRAINT_TYPE;

SELECT TABLE_NAME, ENGINE
FROM information_schema.TABLES
WHERE TABLE_SCHEMA = DATABASE()
  AND TABLE_TYPE = 'BASE TABLE'
  AND ENGINE <> 'InnoDB';

SELECT COUNT(*) AS invalid_alias_date_ranges
FROM map_member_alias
WHERE valid_from IS NOT NULL
  AND valid_to IS NOT NULL
  AND valid_from > valid_to;

-- ----------------------------------------------------------------------------
-- 7. Analytical view checks (runnable directly as `upi_sentinel_ro`)
-- ----------------------------------------------------------------------------
SELECT
    'vw_verified_bank_observations' AS view_name,
    COUNT(*) AS row_count,
    COUNT(DISTINCT member_id) AS distinct_members
FROM vw_verified_bank_observations
UNION ALL
SELECT
    'vw_verified_all_member_observations',
    COUNT(*),
    COUNT(DISTINCT member_id)
FROM vw_verified_all_member_observations;

SELECT
    COUNT(*)                               AS total_months,
    SUM(remitter_data_status = 'AVAILABLE')      AS available_months,
    SUM(remitter_data_status = 'MISSING_REPORT') AS missing_months,
    SUM(staging_row_count)                 AS sum_staging,
    SUM(excluded_row_count)                AS sum_excluded,
    SUM(verified_bank_fact_count)          AS sum_bank_facts,
    SUM(verified_nonbank_fact_count)       AS sum_nonbank_facts,
    SUM(all_member_fact_count)             AS sum_all_member_facts
FROM vw_monthly_source_coverage;

SELECT COUNT(*) AS dq_group_rows, SUM(event_count) AS dq_total_events
FROM vw_dq_and_exclusion_summary;
