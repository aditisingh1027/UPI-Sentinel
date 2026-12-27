-- ============================================================================
-- UPI Sentinel — Phase 7A (Task 024): Least-Privilege Power BI Grants TEMPLATE
-- File: sql/06_powerbi_grants_template.sql
--
-- DO NOT EXECUTE WITHOUT ARCHITECT APPROVAL!
-- Execute ONLY AFTER `sql/05_powerbi_views.sql` has been run by the owner in
-- MySQL Workbench using a local administrator connection.
--
-- Security design:
--   * Grants SELECT ONLY on the 3 new approved Power BI analytical views.
--   * Does NOT grant access to stg_remitter_raw, map_member_alias, dq_exceptions,
--     meta_source_file, bt_runs, bt_selections, or fact_member_monthly_perf.
--   * Contains ZERO passwords and ZERO CREATE USER modifications.
-- ============================================================================

GRANT SELECT ON upi_sentinel.vw_bt_selections_detail    TO 'upi_sentinel_ro'@'localhost';
GRANT SELECT ON upi_sentinel.vw_bt_monthly_references   TO 'upi_sentinel_ro'@'localhost';
GRANT SELECT ON upi_sentinel.vw_bt_monthly_eval_summary TO 'upi_sentinel_ro'@'localhost';

-- Verify exact least-privilege grants afterwards:
-- SHOW GRANTS FOR 'upi_sentinel_ro'@'localhost';
