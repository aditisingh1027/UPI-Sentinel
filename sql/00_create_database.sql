-- ============================================================================
-- UPI Sentinel — Step 1: Safe Database Creation (MySQL 8.4 LTS)
-- File: sql/00_create_database.sql
--
-- IMPORTANT: BEFORE running CREATE DATABASE, run:
--     SHOW DATABASES LIKE 'upi_sentinel';
-- If `upi_sentinel` already exists unexpectedly, STOP and confirm with the
-- project owner. Never drop or overwrite an existing database!
-- ============================================================================

CREATE DATABASE IF NOT EXISTS upi_sentinel
    CHARACTER SET utf8mb4
    COLLATE utf8mb4_0900_ai_ci;

SHOW CREATE DATABASE upi_sentinel;
