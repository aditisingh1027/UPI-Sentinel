-- ============================================================================
-- UPI Sentinel — Essential Schema-Level Views (MySQL 8.4 LTS)
-- File: sql/02_views.sql
-- Phase: Phase 4A (Task 016) — STATIC SQL FILE (NOT EXECUTED IN TASK 016)
--
-- Scope notice:
--   * NO strategy rankings, technical failure burdens, excess failure formulas,
--     or business insights are implemented here (reserved for Phase 5).
--   * Views expose ONLY the filtered verified Top-50 subset — NOT the complete
--     NPCI UPI ecosystem.
--   * Bank-only view uses historical `fact_member_monthly_perf.is_bank_at_period`
--     (NEVER static `dim_member.is_bank`).
-- ============================================================================

USE upi_sentinel;

-- 1. Verified bank analytical observations (primary BANKS_ONLY scope)
CREATE OR REPLACE VIEW vw_verified_bank_observations AS
SELECT
    f.fact_id,
    c.calendar_month_id,
    c.month_label,
    c.month_seq,
    c.streak_group_id,
    f.member_id,
    m.canonical_name,
    m.member_type,
    f.payment_role,
    f.is_bank_at_period,
    f.classification_status,
    f.obs_eligible_banks_only,
    f.reported_rank,
    f.total_volume_mn,
    f.approved_rate,
    f.bd_rate,
    f.td_rate,
    f.debit_rev_count_mn,
    f.debit_rev_success_rate,
    f.udir_auto_update_sr,
    f.udir_refund_sr,
    f.pct_sum_check,
    f.has_dq_warning,
    f.missing_value_flags,
    f.source_file_id,
    'FILTERED_VERIFIED_TOP50_SUBSET_NOT_COMPLETE_NPCI_ECOSYSTEM' AS coverage_scope_label
FROM fact_member_monthly_perf AS f
INNER JOIN dim_calendar AS c ON c.calendar_month_id = f.calendar_month_id
INNER JOIN dim_member AS m ON m.member_id = f.member_id
WHERE f.payment_role = 'REMITTER'
  AND f.is_bank_at_period = 1
  AND f.obs_eligible_banks_only = 1;

-- 2. Verified all-member analytical observations (ALL_MEMBERS sensitivity scope)
CREATE OR REPLACE VIEW vw_verified_all_member_observations AS
SELECT
    f.fact_id,
    c.calendar_month_id,
    c.month_label,
    c.month_seq,
    c.streak_group_id,
    f.member_id,
    m.canonical_name,
    m.member_type,
    f.payment_role,
    f.is_bank_at_period,
    f.classification_status,
    f.obs_eligible_banks_only,
    f.obs_eligible_all_members,
    f.reported_rank,
    f.total_volume_mn,
    f.approved_rate,
    f.bd_rate,
    f.td_rate,
    f.debit_rev_count_mn,
    f.debit_rev_success_rate,
    f.udir_auto_update_sr,
    f.udir_refund_sr,
    f.pct_sum_check,
    f.has_dq_warning,
    f.missing_value_flags,
    f.source_file_id,
    'FILTERED_VERIFIED_TOP50_SUBSET_NOT_COMPLETE_NPCI_ECOSYSTEM' AS coverage_scope_label
FROM fact_member_monthly_perf AS f
INNER JOIN dim_calendar AS c ON c.calendar_month_id = f.calendar_month_id
INNER JOIN dim_member AS m ON m.member_id = f.member_id
WHERE f.payment_role = 'REMITTER'
  AND f.obs_eligible_all_members = 1;

-- 3. Monthly source & filtered observation coverage across full 35-month calendar
CREATE OR REPLACE VIEW vw_monthly_source_coverage AS
SELECT
    c.calendar_month_id,
    c.month_label,
    c.month_seq,
    c.remitter_data_status,
    c.streak_group_id,
    COALESCE(stg.staging_row_count, 0)         AS staging_row_count,
    COALESCE(stg.excluded_row_count, 0)        AS excluded_row_count,
    COALESCE(fct.verified_bank_fact_count, 0)  AS verified_bank_fact_count,
    COALESCE(fct.verified_nonbank_fact_count, 0) AS verified_nonbank_fact_count,
    COALESCE(fct.all_member_fact_count, 0)     AS all_member_fact_count,
    'FILTERED_VERIFIED_TOP50_SUBSET_NOT_COMPLETE_NPCI_ECOSYSTEM' AS coverage_scope_label
FROM dim_calendar AS c
LEFT JOIN (
    SELECT
        calendar_month_id,
        COUNT(*) AS staging_row_count,
        SUM(CASE WHEN disposition = 'EXCLUDED' THEN 1 ELSE 0 END) AS excluded_row_count
    FROM stg_remitter_raw
    GROUP BY calendar_month_id
) AS stg ON stg.calendar_month_id = c.calendar_month_id
LEFT JOIN (
    SELECT
        calendar_month_id,
        SUM(CASE WHEN is_bank_at_period = 1 AND obs_eligible_banks_only = 1 THEN 1 ELSE 0 END) AS verified_bank_fact_count,
        SUM(CASE WHEN is_bank_at_period = 0 AND obs_eligible_all_members = 1 THEN 1 ELSE 0 END) AS verified_nonbank_fact_count,
        SUM(CASE WHEN obs_eligible_all_members = 1 THEN 1 ELSE 0 END) AS all_member_fact_count
    FROM fact_member_monthly_perf
    WHERE payment_role = 'REMITTER'
    GROUP BY calendar_month_id
) AS fct ON fct.calendar_month_id = c.calendar_month_id;

-- 4. Data-quality & exclusion summary roll-up
CREATE OR REPLACE VIEW vw_dq_and_exclusion_summary AS
SELECT
    source_stage,
    severity,
    rule_code,
    decision_ref,
    exclusion_reason,
    action_taken,
    COUNT(*) AS event_count
FROM dq_exceptions
GROUP BY source_stage, severity, rule_code, decision_ref, exclusion_reason, action_taken;
