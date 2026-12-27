-- ============================================================================
-- UPI Sentinel — Step 4: Least-Privilege Accounts & Grants TEMPLATE
-- File: sql/03_security_setup_template.sql
--
-- RUN ONLY AFTER:
--   1. sql/00_create_database.sql  (database `upi_sentinel` exists)
--   2. sql/01_schema_ddl.sql       (all 9 base tables exist)
--   3. sql/02_views.sql            (all 4 views exist)
--
-- WARNING: Replace <STRONG_ETL_PASSWORD> and <STRONG_RO_PASSWORD> locally in
-- MySQL Workbench ONLY. Do NOT save real passwords into this tracked file,
-- chat, logs, or Git!
-- ============================================================================

-- 1. Dedicated ETL loader user (scoped ONLY to `upi_sentinel` on localhost)
CREATE USER IF NOT EXISTS 'upi_sentinel_etl'@'localhost'
    IDENTIFIED BY '<STRONG_ETL_PASSWORD>';

GRANT SELECT, INSERT, UPDATE, DELETE, CREATE TEMPORARY TABLES
    ON upi_sentinel.* TO 'upi_sentinel_etl'@'localhost';

-- 2. Dedicated read-only analytical / Power BI user (SELECT on views ONLY!)
CREATE USER IF NOT EXISTS 'upi_sentinel_ro'@'localhost'
    IDENTIFIED BY '<STRONG_RO_PASSWORD>';

GRANT SELECT ON upi_sentinel.vw_verified_bank_observations       TO 'upi_sentinel_ro'@'localhost';
GRANT SELECT ON upi_sentinel.vw_verified_all_member_observations TO 'upi_sentinel_ro'@'localhost';
GRANT SELECT ON upi_sentinel.vw_monthly_source_coverage          TO 'upi_sentinel_ro'@'localhost';
GRANT SELECT ON upi_sentinel.vw_dq_and_exclusion_summary         TO 'upi_sentinel_ro'@'localhost';

-- NOTE: MySQL 8.4 updates privileges automatically after CREATE USER / GRANT.
-- Run SHOW GRANTS FOR 'upi_sentinel_etl'@'localhost';
--     SHOW GRANTS FOR 'upi_sentinel_ro'@'localhost';
-- to verify least privilege.
