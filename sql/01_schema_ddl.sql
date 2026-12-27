-- ============================================================================
-- UPI Sentinel — MySQL Community Server 8.4 LTS Core Schema DDL (9 Tables)
-- File: sql/01_schema_ddl.sql
-- Phase: Phase 4A (Task 016) — STATIC SCHEMA FILE (NOT EXECUTED IN TASK 016)
--
-- Requirements:
--   * Target engine: MySQL Community Server 8.4 LTS (InnoDB, utf8mb4)
--   * Enable strict SQL mode on session/server:
--       STRICT_TRANS_TABLES,NO_ZERO_IN_DATE,NO_ZERO_DATE,
--       ERROR_FOR_DIVISION_BY_ZERO,NO_ENGINE_SUBSTITUTION
--   * Do NOT run as application code; review & execute under Task 017 approval.
--   * Effective-dated alias OVERLAP prevention cannot be enforced by UNIQUE
--     alone — enforced statically in Python `identity.load_identity_config()`.
-- ============================================================================

SET NAMES utf8mb4 COLLATE utf8mb4_0900_ai_ci;
USE upi_sentinel;

-- ----------------------------------------------------------------------------
-- 1. meta_source_file — Source file provenance & atomic version tracking
-- ----------------------------------------------------------------------------
CREATE TABLE meta_source_file (
    source_file_id            INT AUTO_INCREMENT NOT NULL,
    filename                  VARCHAR(255) NOT NULL,
    relative_path             VARCHAR(500) NOT NULL,
    sha256_hash               CHAR(64) COLLATE utf8mb4_0900_bin NOT NULL,
    size_bytes                BIGINT NOT NULL,
    source_role               VARCHAR(30) NOT NULL,
    claimed_period            CHAR(7) NULL,
    verified_period           CHAR(7) NULL,
    pct_format_convention     VARCHAR(40) NULL,
    sheet_name_used           VARCHAR(100) NULL,
    row1_banner_text          VARCHAR(255) NULL,
    version_num               SMALLINT NOT NULL DEFAULT 1,
    is_active                 TINYINT(1) NOT NULL DEFAULT 0,
    supersedes_source_file_id INT NULL,
    active_period_key         VARCHAR(40) GENERATED ALWAYS AS (
        IF(is_active = 1 AND verified_period IS NOT NULL,
           CONCAT(source_role, ':', verified_period),
           NULL)
    ) STORED,
    file_status               VARCHAR(40) NOT NULL,
    has_udir_cols             TINYINT(1) NOT NULL DEFAULT 0,
    load_batch_id             VARCHAR(40) NOT NULL,
    loaded_at                 DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    notes                     VARCHAR(500) NULL,
    PRIMARY KEY (source_file_id),
    UNIQUE KEY uq_src_sha256 (sha256_hash),
    UNIQUE KEY uq_active_role_period (active_period_key),
    KEY idx_src_role_period (source_role, verified_period),
    CONSTRAINT fk_src_supersedes
        FOREIGN KEY (supersedes_source_file_id) REFERENCES meta_source_file (source_file_id),
    CONSTRAINT chk_src_size CHECK (size_bytes >= 0),
    CONSTRAINT chk_src_role CHECK (source_role IN ('remitter', 'beneficiary', 'chargeback_out_of_scope')),
    CONSTRAINT chk_src_version CHECK (version_num >= 1),
    CONSTRAINT chk_src_active CHECK (is_active IN (0, 1)),
    CONSTRAINT chk_src_udir CHECK (has_udir_cols IN (0, 1)),
    CONSTRAINT chk_src_status CHECK (file_status IN (
        'VERIFIED', 'VERIFIED_STALE_BANNER', 'QUARANTINED', 'OUT_OF_SCOPE', 'SUPERSEDED'
    )),
    CONSTRAINT chk_src_sha_hex CHECK (REGEXP_LIKE(sha256_hash, '^[0-9A-F]{64}$'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- ----------------------------------------------------------------------------
-- 2. dim_calendar — Complete 35-month calendar (incl. missing 2026-05, 2026-09)
-- ----------------------------------------------------------------------------
CREATE TABLE dim_calendar (
    calendar_month_id    INT NOT NULL,
    month_label          CHAR(7) NOT NULL,
    month_start_date     DATE NOT NULL,
    year_num             SMALLINT NOT NULL,
    month_num            TINYINT NOT NULL,
    quarter_num          TINYINT NOT NULL,
    days_in_month        TINYINT NOT NULL,
    month_seq            SMALLINT NOT NULL,
    remitter_data_status VARCHAR(25) NOT NULL,
    streak_group_id      TINYINT NULL,
    PRIMARY KEY (calendar_month_id),
    UNIQUE KEY uq_cal_label (month_label),
    UNIQUE KEY uq_cal_start_date (month_start_date),
    UNIQUE KEY uq_cal_seq (month_seq),
    CONSTRAINT chk_cal_month_num CHECK (month_num BETWEEN 1 AND 12),
    CONSTRAINT chk_cal_quarter CHECK (quarter_num BETWEEN 1 AND 4),
    CONSTRAINT chk_cal_days CHECK (days_in_month BETWEEN 28 AND 31),
    CONSTRAINT chk_cal_status CHECK (remitter_data_status IN (
        'AVAILABLE', 'MISSING_REPORT', 'NOT_PUBLISHED'
    )),
    CONSTRAINT chk_cal_label_fmt CHECK (REGEXP_LIKE(month_label, '^[0-9]{4}-(0[1-9]|1[0-2])$'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- ----------------------------------------------------------------------------
-- 3. dim_member — Persisted immutable CHAR(16) IDs + effective-dated lineage
--    NOTE: Static `is_bank` is reference metadata only. Analytical queries MUST
--    use `fact_member_monthly_perf.is_bank_at_period` for historical accuracy.
-- ----------------------------------------------------------------------------
CREATE TABLE dim_member (
    member_id                         CHAR(16) COLLATE utf8mb4_0900_bin NOT NULL,
    identity_seed                     VARCHAR(200) NOT NULL,
    canonical_name                    VARCHAR(200) NOT NULL,
    member_type                       VARCHAR(40) NOT NULL,
    is_bank                           TINYINT(1) NULL,
    identity_status                   VARCHAR(40) NOT NULL,
    effective_from                    DATE NULL,
    effective_to                      DATE NULL,
    amalgamation_effective_date       DATE NULL,
    second_schedule_notification_date DATE NULL,
    evidence_ref                      VARCHAR(255) NOT NULL,
    evidence_url                      VARCHAR(500) NULL,
    retrieved_date                    DATE NULL,
    notes                             VARCHAR(500) NULL,
    PRIMARY KEY (member_id),
    UNIQUE KEY uq_member_canonical_name (canonical_name),
    CONSTRAINT chk_mem_id_fmt CHECK (REGEXP_LIKE(member_id, '^MBR_[0-9A-F]{12}$')),
    CONSTRAINT chk_mem_type CHECK (member_type IN (
        'COMMERCIAL_BANK', 'PAYMENT_BANK', 'SMALL_FINANCE_BANK',
        'RRB', 'COOPERATIVE_BANK', 'PPI_NON_BANK', 'UNKNOWN_REVIEW'
    )),
    CONSTRAINT chk_mem_is_bank CHECK (is_bank IS NULL OR is_bank IN (0, 1)),
    CONSTRAINT chk_mem_id_status CHECK (identity_status IN (
        'APPROVED', 'UNRESOLVED_IDENTITY_AMBIGUITY', 'UNRESOLVED_REPORTING_LABEL'
    )),
    CONSTRAINT chk_mem_unresolved_null_bank CHECK (
        identity_status = 'APPROVED' OR is_bank IS NULL
    ),
    CONSTRAINT chk_mem_eff_order CHECK (
        effective_from IS NULL OR effective_to IS NULL OR effective_from <= effective_to
    )
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- ----------------------------------------------------------------------------
-- 4. map_member_alias — Case-sensitive exact raw aliases + effective validity
--    NOTE: UNIQUE (raw_name_exact, valid_from_key) prevents duplicate start dates
--    ONLY; it does NOT prevent overlapping date intervals. Interval overlap is
--    enforced statically in Python `identity.load_identity_config()` before load.
-- ----------------------------------------------------------------------------
CREATE TABLE map_member_alias (
    alias_id            INT AUTO_INCREMENT NOT NULL,
    raw_name_exact      VARCHAR(255) COLLATE utf8mb4_0900_bin NOT NULL,
    raw_name_norm_key   VARCHAR(255) NOT NULL,
    member_id           CHAR(16) COLLATE utf8mb4_0900_bin NOT NULL,
    match_method        VARCHAR(30) NOT NULL,
    verification_status VARCHAR(40) NOT NULL,
    valid_from          DATE NULL,
    valid_to            DATE NULL,
    valid_from_key      DATE GENERATED ALWAYS AS (COALESCE(valid_from, '0001-01-01')) STORED,
    reason              VARCHAR(255) NOT NULL,
    evidence_ref        VARCHAR(255) NOT NULL,
    PRIMARY KEY (alias_id),
    UNIQUE KEY uq_alias_raw_start (raw_name_exact, valid_from_key),
    KEY idx_alias_norm (raw_name_norm_key),
    KEY idx_alias_member (member_id),
    CONSTRAINT fk_alias_member
        FOREIGN KEY (member_id) REFERENCES dim_member (member_id),
    CONSTRAINT chk_alias_method CHECK (match_method IN (
        'EXACT', 'UNICODE_WHITESPACE_CLEAN', 'CASE_PUNCT_SUFFIX_ALIAS',
        'MANUAL_APPROVED', 'MANUAL_APPROVED_RENAME'
    )),
    CONSTRAINT chk_alias_vstatus CHECK (verification_status IN (
        'APPROVED', 'UNRESOLVED_IDENTITY_AMBIGUITY', 'UNRESOLVED_REPORTING_LABEL'
    )),
    CONSTRAINT chk_alias_valid_order CHECK (
        valid_from IS NULL OR valid_to IS NULL OR valid_from <= valid_to
    )
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- ----------------------------------------------------------------------------
-- 5. stg_remitter_raw — Complete lossless staging (ALL 1,650 source rows!)
--    Preserves accepted AND excluded observations with exact raw values.
-- ----------------------------------------------------------------------------
CREATE TABLE stg_remitter_raw (
    stg_id                      BIGINT AUTO_INCREMENT NOT NULL,
    load_batch_id               VARCHAR(40) NOT NULL,
    source_file_id              INT NOT NULL,
    calendar_month_id           INT NOT NULL,
    excel_row_num               INT NOT NULL,
    raw_sr_no                   VARCHAR(50) NULL,
    raw_member_name             VARCHAR(255) COLLATE utf8mb4_0900_bin NOT NULL,
    normalized_name_candidate   VARCHAR(255) NOT NULL,
    raw_total_volume_mn         VARCHAR(64) NULL,
    raw_approved_pct            VARCHAR(64) NULL,
    raw_bd_pct                  VARCHAR(64) NULL,
    raw_td_pct                  VARCHAR(64) NULL,
    raw_debit_rev_count_mn      VARCHAR(64) NULL,
    raw_debit_rev_success_pct   VARCHAR(64) NULL,
    raw_udir_auto_sr_pct        VARCHAR(64) NULL,
    raw_udir_refund_sr_pct      VARCHAR(64) NULL,
    raw_cell_types_json         JSON NULL,
    resolved_member_id          CHAR(16) COLLATE utf8mb4_0900_bin NULL,
    is_bank_at_period           TINYINT(1) NULL,
    classification_status       VARCHAR(48) NOT NULL,
    disposition                 VARCHAR(25) NOT NULL,
    exclusion_reason            VARCHAR(64) NULL,
    decision_ref                VARCHAR(30) NULL,
    loaded_at                   DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (stg_id),
    UNIQUE KEY uq_stg_batch_src_row (load_batch_id, source_file_id, excel_row_num),
    KEY idx_stg_cal_disp (calendar_month_id, disposition),
    KEY idx_stg_member (resolved_member_id),
    CONSTRAINT fk_stg_source
        FOREIGN KEY (source_file_id) REFERENCES meta_source_file (source_file_id),
    CONSTRAINT fk_stg_calendar
        FOREIGN KEY (calendar_month_id) REFERENCES dim_calendar (calendar_month_id),
    CONSTRAINT fk_stg_member
        FOREIGN KEY (resolved_member_id) REFERENCES dim_member (member_id),
    CONSTRAINT chk_stg_row_num CHECK (excel_row_num >= 1),
    CONSTRAINT chk_stg_is_bank CHECK (is_bank_at_period IS NULL OR is_bank_at_period IN (0, 1)),
    CONSTRAINT chk_stg_disp CHECK (disposition IN (
        'ACCEPTED', 'CONSOLIDATED', 'EXCLUDED', 'REJECTED', 'PENDING'
    ))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- ----------------------------------------------------------------------------
-- 6. fact_member_monthly_perf — Validated analytical facts ONLY (1,583 rows!)
--    Excluded observations (67 rows) reside ONLY in stg_remitter_raw + dq_exceptions.
--    `obs_eligible_*` are observation-level scope flags (NOT 6-mo watchlist eligibility).
-- ----------------------------------------------------------------------------
CREATE TABLE fact_member_monthly_perf (
    fact_id                  BIGINT AUTO_INCREMENT NOT NULL,
    calendar_month_id        INT NOT NULL,
    member_id                CHAR(16) COLLATE utf8mb4_0900_bin NOT NULL,
    payment_role             VARCHAR(15) NOT NULL,
    source_file_id           INT NOT NULL,
    is_bank_at_period        TINYINT(1) NOT NULL,
    classification_status    VARCHAR(48) NOT NULL,
    obs_eligible_banks_only  TINYINT(1) NOT NULL,
    obs_eligible_all_members TINYINT(1) NOT NULL,
    reported_rank            TINYINT NOT NULL,
    total_volume_mn          DECIMAL(14, 6) NOT NULL,
    approved_rate            DECIMAL(14, 12) NOT NULL,
    bd_rate                  DECIMAL(14, 12) NOT NULL,
    td_rate                  DECIMAL(14, 12) NOT NULL,
    debit_rev_count_mn       DECIMAL(14, 6) NULL,
    debit_rev_success_rate   DECIMAL(14, 12) NULL,
    udir_auto_update_sr      DECIMAL(14, 12) NULL,
    udir_refund_sr           DECIMAL(14, 12) NULL,
    pct_sum_check            DECIMAL(14, 12) NOT NULL,
    raw_member_name          VARCHAR(255) COLLATE utf8mb4_0900_bin NOT NULL,
    has_dq_warning           TINYINT(1) NOT NULL DEFAULT 0,
    missing_value_flags      VARCHAR(160) NULL,
    PRIMARY KEY (fact_id),
    UNIQUE KEY uq_fact_member_month_role (member_id, calendar_month_id, payment_role),
    UNIQUE KEY uq_fact_rank_month_role (calendar_month_id, payment_role, reported_rank),
    KEY idx_fact_month_role (calendar_month_id, payment_role),
    KEY idx_fact_member_role (member_id, payment_role),
    KEY idx_fact_source (source_file_id),
    CONSTRAINT fk_fact_calendar
        FOREIGN KEY (calendar_month_id) REFERENCES dim_calendar (calendar_month_id),
    CONSTRAINT fk_fact_member
        FOREIGN KEY (member_id) REFERENCES dim_member (member_id),
    CONSTRAINT fk_fact_source
        FOREIGN KEY (source_file_id) REFERENCES meta_source_file (source_file_id),
    CONSTRAINT chk_fact_role CHECK (payment_role IN ('REMITTER', 'BENEFICIARY')),
    CONSTRAINT chk_fact_is_bank CHECK (is_bank_at_period IN (0, 1)),
    CONSTRAINT chk_fact_elig_banks CHECK (obs_eligible_banks_only IN (0, 1)),
    CONSTRAINT chk_fact_elig_all CHECK (obs_eligible_all_members IN (0, 1)),
    CONSTRAINT chk_fact_nonbank_scope CHECK (is_bank_at_period = 1 OR obs_eligible_banks_only = 0),
    CONSTRAINT chk_fact_rank CHECK (reported_rank BETWEEN 1 AND 50),
    CONSTRAINT chk_fact_vol CHECK (total_volume_mn >= 0),
    CONSTRAINT chk_fact_app CHECK (approved_rate BETWEEN 0 AND 1),
    CONSTRAINT chk_fact_bd CHECK (bd_rate BETWEEN 0 AND 1),
    CONSTRAINT chk_fact_td CHECK (td_rate BETWEEN 0 AND 1),
    CONSTRAINT chk_fact_rev_cnt CHECK (debit_rev_count_mn IS NULL OR debit_rev_count_mn >= 0),
    CONSTRAINT chk_fact_rev_sr CHECK (debit_rev_success_rate IS NULL OR debit_rev_success_rate BETWEEN 0 AND 1),
    CONSTRAINT chk_fact_udir_auto CHECK (udir_auto_update_sr IS NULL OR udir_auto_update_sr BETWEEN 0 AND 1),
    CONSTRAINT chk_fact_udir_ref CHECK (udir_refund_sr IS NULL OR udir_refund_sr BETWEEN 0 AND 1),
    CONSTRAINT chk_fact_pct_sum CHECK (ABS(pct_sum_check - 1.000000000000) <= 0.000200000000),
    CONSTRAINT chk_fact_warn CHECK (has_dq_warning IN (0, 1))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- ----------------------------------------------------------------------------
-- 7. dq_exceptions — Cell-level issues, transformation exceptions & exclusions
-- ----------------------------------------------------------------------------
CREATE TABLE dq_exceptions (
    exception_id      BIGINT AUTO_INCREMENT NOT NULL,
    load_batch_id     VARCHAR(40) NOT NULL,
    source_file_id    INT NULL,
    calendar_month_id INT NULL,
    excel_row_num     INT NULL,
    column_name       VARCHAR(80) NULL,
    source_stage      VARCHAR(30) NOT NULL,
    severity          VARCHAR(15) NOT NULL,
    rule_code         VARCHAR(64) NOT NULL,
    decision_ref      VARCHAR(30) NULL,
    exclusion_reason  VARCHAR(64) NULL,
    action_taken      VARCHAR(64) NOT NULL,
    raw_value         VARCHAR(255) NULL,
    message           VARCHAR(500) NOT NULL,
    created_at        DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (exception_id),
    KEY idx_dq_batch_sev (load_batch_id, severity),
    KEY idx_dq_rule_code (rule_code),
    KEY idx_dq_cal (calendar_month_id),
    CONSTRAINT fk_dq_source
        FOREIGN KEY (source_file_id) REFERENCES meta_source_file (source_file_id),
    CONSTRAINT fk_dq_calendar
        FOREIGN KEY (calendar_month_id) REFERENCES dim_calendar (calendar_month_id),
    CONSTRAINT chk_dq_sev CHECK (severity IN ('INFO', 'WARNING', 'REJECT', 'QUARANTINE'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- ----------------------------------------------------------------------------
-- 8. bt_runs — Backtesting run configuration metadata (populated in Phase 5)
-- ----------------------------------------------------------------------------
CREATE TABLE bt_runs (
    run_id            INT AUTO_INCREMENT NOT NULL,
    run_ts            DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    run_label         VARCHAR(80) NOT NULL,
    population_scope  VARCHAR(30) NOT NULL,
    benchmark_method  VARCHAR(30) NOT NULL,
    pub_lag_months    TINYINT NOT NULL DEFAULT 1,
    rounding_mode     VARCHAR(30) NOT NULL DEFAULT 'NATIVE',
    eval_window_start INT NOT NULL,
    eval_window_end   INT NOT NULL,
    random_seed       INT NULL,
    config_hash       CHAR(64) COLLATE utf8mb4_0900_bin NOT NULL,
    notes             VARCHAR(500) NULL,
    PRIMARY KEY (run_id),
    UNIQUE KEY uq_bt_run_label (run_label),
    CONSTRAINT fk_bt_start_cal
        FOREIGN KEY (eval_window_start) REFERENCES dim_calendar (calendar_month_id),
    CONSTRAINT fk_bt_end_cal
        FOREIGN KEY (eval_window_end) REFERENCES dim_calendar (calendar_month_id),
    CONSTRAINT chk_bt_scope CHECK (population_scope IN ('BANKS_ONLY', 'ALL_MEMBERS')),
    CONSTRAINT chk_bt_bench CHECK (benchmark_method IN ('VOL_WEIGHTED_TD', 'MEDIAN_TD')),
    CONSTRAINT chk_bt_lag CHECK (pub_lag_months IN (1, 2)),
    CONSTRAINT chk_bt_window CHECK (eval_window_start <= eval_window_end)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- ----------------------------------------------------------------------------
-- 9. bt_selections — Strategy selections per target month (populated in Phase 5)
-- ----------------------------------------------------------------------------
CREATE TABLE bt_selections (
    selection_id           BIGINT AUTO_INCREMENT NOT NULL,
    run_id                 INT NOT NULL,
    strategy_code          VARCHAR(12) NOT NULL,
    k_capacity             TINYINT NOT NULL,
    decision_month_id      INT NOT NULL,
    target_month_id        INT NOT NULL,
    member_id              CHAR(16) COLLATE utf8mb4_0900_bin NOT NULL,
    strategy_rank          TINYINT NOT NULL,
    selection_score        DECIMAL(18, 8) NULL,
    tie_broken_flag        TINYINT(1) NOT NULL DEFAULT 0,
    outcome_observable     TINYINT(1) NOT NULL,
    target_td_count_mn     DECIMAL(14, 6) NULL,
    target_excess_fail_mn  DECIMAL(14, 6) NULL,
    target_above_benchmark TINYINT(1) NULL,
    PRIMARY KEY (selection_id),
    UNIQUE KEY uq_bt_sel_member (run_id, strategy_code, k_capacity, target_month_id, member_id),
    UNIQUE KEY uq_bt_sel_rank (run_id, strategy_code, k_capacity, target_month_id, strategy_rank),
    KEY idx_bt_sel_target (run_id, target_month_id),
    CONSTRAINT fk_btsel_run
        FOREIGN KEY (run_id) REFERENCES bt_runs (run_id),
    CONSTRAINT fk_btsel_dec_cal
        FOREIGN KEY (decision_month_id) REFERENCES dim_calendar (calendar_month_id),
    CONSTRAINT fk_btsel_tgt_cal
        FOREIGN KEY (target_month_id) REFERENCES dim_calendar (calendar_month_id),
    CONSTRAINT fk_btsel_member
        FOREIGN KEY (member_id) REFERENCES dim_member (member_id),
    CONSTRAINT chk_btsel_strat CHECK (strategy_code IN (
        'S1', 'S2', 'S3', 'S4', 'S5', 'S6', 'HINDSIGHT', 'RANDOM_REF'
    )),
    CONSTRAINT chk_btsel_k CHECK (k_capacity IN (3, 5, 10)),
    CONSTRAINT chk_btsel_rank CHECK (strategy_rank >= 1),
    CONSTRAINT chk_btsel_tie CHECK (tie_broken_flag IN (0, 1)),
    CONSTRAINT chk_btsel_obs CHECK (outcome_observable IN (0, 1)),
    CONSTRAINT chk_btsel_above CHECK (target_above_benchmark IS NULL OR target_above_benchmark IN (0, 1))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
