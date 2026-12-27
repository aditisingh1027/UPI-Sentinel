# DATABASE_DESIGN.md — Simplified MySQL 8.4 LTS Schema (9 Core Tables)

**Project:** UPI Sentinel — Evidence-Based Bank Reliability & Watchlist Intelligence  
**Target Engine:** **MySQL Community Server 8.4 LTS** (`InnoDB`, `utf8mb4_unicode_ci`, strict SQL mode: `STRICT_TRANS_TABLES,NO_ZERO_IN_DATE,NO_ZERO_DATE,ERROR_FOR_DIVISION_BY_ZERO,NO_ENGINE_SUBSTITUTION`)  
**Connectivity:** **MySQL Workbench**, Python **SQLAlchemy** + **`mysql-connector-python`**, Power BI Desktop via **Oracle MySQL Connector/NET** `[APPROVED]`  
**Design Status:** **Phase 3E Design Amendments Incorporated (`DEC-039`)** *(awaiting Architect approval before Phase 4 MySQL DDL — NO database created yet)*

> **Change from Task 007:** Simplified from 12 tables to **9 core tables** (`DEC-026`):
> - Replaced `bt_eval_summary` table → **SQL view `vw_bt_eval_summary`** (prevents stale pre-aggregated numbers).
> - Moved `map_member_lineage` out of DB → **[MEMBER_LINEAGE_REFERENCE.md](MEMBER_LINEAGE_REFERENCE.md)** (no automatic stitching in primary analysis!).
> - Merged `etl_batch` metadata into `load_batch_id VARCHAR(40)` + `loaded_at DATETIME` columns on `meta_source_file`, `stg_remitter_raw`, and `dq_exceptions`.

---

## 1. Plain-English Overview (9 Core Tables + Key Views)

- **Provenance & Raw Landing:** `meta_source_file` (file hash, active version), `stg_remitter_raw` (exact unaltered strings), `dq_exceptions` (every flag/warning/rejection/disposition).
- **Dimensions:** `dim_calendar` (all `35` months `2024-01`..`2026-11`, incl. missing `2026-05` & `2026-09`), `dim_member` (canonical identity + verified `is_bank` flag), `map_member_alias` (spelling/Unicode aliases only — NOT mergers).
- **Facts & Backtesting:** `fact_member_monthly_perf` (1 row per member × month × role), `bt_runs` (backtest config metadata), `bt_selections` (every chosen member & rank per strategy/K/month).
- **SQL Views (Computed On Read):** `vw_remitter_monthly_enriched`, `vw_peer_benchmark_monthly`, `vw_bt_eval_summary`, `vw_dq_summary`.

---

## 2. Entity-Relationship Diagram

```mermaid
erDiagram
    meta_source_file ||--o{ stg_remitter_raw : "sources"
    meta_source_file ||--o{ fact_member_monthly_perf : "lineage"
    meta_source_file ||--o{ dq_exceptions : "flags"
    meta_source_file ||--o| meta_source_file : "supersedes"
    dim_calendar ||--o{ fact_member_monthly_perf : "month"
    dim_member ||--o{ fact_member_monthly_perf : "member"
    dim_member ||--o{ map_member_alias : "aliases"
    dim_calendar ||--o{ bt_runs : "eval_window"
    bt_runs ||--o{ bt_selections : "contains"
    dim_calendar ||--o{ bt_selections : "target_month"
    dim_member ||--o{ bt_selections : "selected_member"
```

---

## 3. Precision, Strict Mode & Atomic Source Versioning

- **`DECIMAL` over `FLOAT`/`DOUBLE`:** Exact base-10 arithmetic avoids IEEE-754 rounding drift. Rates stored as **`DECIMAL(14,12)`** decimal fractions in `[0, 1]` (Power BI formats as `%`); volumes in **`DECIMAL(14,6)`** (`In Mn`). Python computes intermediate values using `decimal.Decimal` with explicit `quantize(..., rounding=ROUND_HALF_UP)` before DB insert.
- **Strict SQL mode:** Rejects silent truncation, out-of-range inserts, zero dates, and invalid division.
- **Atomic Source Versioning (Revised Monthly Files):**
  - `meta_source_file` tracks `source_role`, `verified_period`, `version_num` (`INT`), `is_active` (`TINYINT(1)`), and `supersedes_source_file_id` (self-FK).
  - When NPCI republishes a revised month:
    1. Insert the new file version (`version_num + 1`, `is_active = 0`) preserving old file hash & row lineage!
    2. Validate completely in staging; if it passes, **inside one MySQL transaction**, flip old version `is_active = 0`, move old fact rows aside (or delete-and-reload fact rows strictly scoped to `(calendar_month_id, payment_role)` referencing `source_file_id`), and set new version `is_active = 1`!
    3. Use a generated column or unique index pattern: `active_period_key VARCHAR(40) AS (IF(is_active = 1 AND verified_period IS NOT NULL, CONCAT(source_role, ':', verified_period), NULL)) STORED`, with **`UNIQUE (active_period_key)`** — guaranteeing **at most one active source file per `(role, period)`** in MySQL 8.4 LTS while keeping unlimited historical inactive hashes!

---

## 4. Nine Core Table Specifications

### 4.1 `meta_source_file`
- **Grain:** 1 row per physical source file version.
- **Columns:** `source_file_id INT AUTO_INCREMENT PK`, `filename VARCHAR(255) NOT NULL`, `relative_path VARCHAR(500) NOT NULL`, `sha256_hash CHAR(64) NOT NULL`, `size_bytes BIGINT NOT NULL CHECK (size_bytes >= 0)`, `source_role VARCHAR(30) NOT NULL CHECK (source_role IN ('remitter','beneficiary','chargeback_out_of_scope'))`, `claimed_period CHAR(7) NULL`, `verified_period CHAR(7) NULL`, `pct_format_convention VARCHAR(40) NULL`, `sheet_name_used VARCHAR(100) NULL`, `row1_banner_text VARCHAR(255) NULL`, `version_num SMALLINT NOT NULL DEFAULT 1 CHECK (version_num >= 1)`, `is_active TINYINT(1) NOT NULL DEFAULT 0 CHECK (is_active IN (0,1))`, `supersedes_source_file_id INT NULL FK -> meta_source_file`, `active_period_key VARCHAR(40) GENERATED ALWAYS AS (IF(is_active = 1 AND verified_period IS NOT NULL, CONCAT(source_role, ':', verified_period), NULL)) STORED`, `file_status VARCHAR(40) NOT NULL CHECK (file_status IN ('VERIFIED','VERIFIED_STALE_BANNER','QUARANTINED','OUT_OF_SCOPE','SUPERSEDED'))`, `has_udir_cols TINYINT(1) NOT NULL DEFAULT 0`, `load_batch_id VARCHAR(40) NOT NULL`, `loaded_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP`, `notes VARCHAR(500) NULL`.
- **Constraints/Indexes:** `UNIQUE uq_src_sha256 (sha256_hash)`, `UNIQUE uq_active_role_period (active_period_key)`, `INDEX idx_src_role_period (source_role, verified_period)`.

### 4.2 `stg_remitter_raw`
- **Grain:** 1 row per extracted Excel row per load batch (every source row preserved!).
- **Columns:** `stg_id BIGINT AUTO_INCREMENT PK`, `load_batch_id VARCHAR(40) NOT NULL`, `source_file_id INT NOT NULL FK -> meta_source_file`, `excel_row_num INT NOT NULL`, `raw_sr_no VARCHAR(50) NULL`, `raw_member_name VARCHAR(255) NULL`, `raw_total_volume_mn VARCHAR(64) NULL`, `raw_approved_pct VARCHAR(64) NULL`, `raw_bd_pct VARCHAR(64) NULL`, `raw_td_pct VARCHAR(64) NULL`, `raw_debit_rev_count_mn VARCHAR(64) NULL`, `raw_debit_rev_success_pct VARCHAR(64) NULL`, `raw_udir_auto_sr_pct VARCHAR(64) NULL`, `raw_udir_refund_sr_pct VARCHAR(64) NULL`, `raw_cell_types_json JSON NULL`, `disposition VARCHAR(25) NOT NULL CHECK (disposition IN ('ACCEPTED','CONSOLIDATED','EXCLUDED','REJECTED','PENDING'))`, `disposition_note VARCHAR(300) NULL`, `loaded_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP`.
- **Index:** `UNIQUE uq_stg_batch_src_row (load_batch_id, source_file_id, excel_row_num)`.

### 4.3 `dim_calendar`
- **Grain:** 1 row per calendar month (`2024-01`..`2026-11` = **`35` rows**, incl. missing `2026-05` & `2026-09`).
- **Columns:** `calendar_month_id INT PK` *(YYYYMM)*, `month_label CHAR(7) NOT NULL UNIQUE`, `month_start_date DATE NOT NULL UNIQUE`, `year_num SMALLINT NOT NULL`, `month_num TINYINT NOT NULL CHECK (month_num BETWEEN 1 AND 12)`, `quarter_num TINYINT NOT NULL CHECK (quarter_num BETWEEN 1 AND 4)`, `days_in_month TINYINT NOT NULL CHECK (days_in_month BETWEEN 28 AND 31)`, `month_seq SMALLINT NOT NULL UNIQUE` *(`1..35`)*, `remitter_data_status VARCHAR(25) NOT NULL CHECK (remitter_data_status IN ('AVAILABLE','MISSING_REPORT','NOT_PUBLISHED'))`, `streak_group_id TINYINT NULL` *(`1`=`2024-01..2026-04`, `2`=`2026-06..2026-08`, `3`=`2026-10..2026-11`)*.

### 4.4 `dim_member` *(Amended per Task 015B Section D)*
- **Grain:** 1 row per canonical member identity (no predecessor merger stitching!).
- **Columns:** **`member_id CHAR(16) COLLATE utf8mb4_0900_bin PK`** *(immutable persisted ID, `CHECK (REGEXP_LIKE(member_id, '^MBR_[0-9A-F]{12}$'))` — case-sensitive binary collation across PK & all FKs!)*, `identity_seed VARCHAR(200) NOT NULL`, `canonical_name VARCHAR(200) NOT NULL UNIQUE`, `member_type VARCHAR(40) NOT NULL CHECK (member_type IN ('COMMERCIAL_BANK','PAYMENT_BANK','SMALL_FINANCE_BANK','RRB','COOPERATIVE_BANK','PPI_NON_BANK','UNKNOWN_REVIEW'))`, **`is_bank TINYINT(1) NULL CHECK (is_bank IN (0,1))`**, `identity_status VARCHAR(40) NOT NULL`, `effective_from DATE NULL`, `effective_to DATE NULL`, `amalgamation_effective_date DATE NULL`, `second_schedule_notification_date DATE NULL`, `evidence_ref VARCHAR(255) NOT NULL`, `evidence_url VARCHAR(500) NULL`, `retrieved_date DATE NULL`, `notes VARCHAR(500) NULL`.
- *(Note: Static `is_bank` on `dim_member` is reference metadata only — historical classification at observation time is persisted on `fact_member_monthly_perf.is_bank_at_period`!)*

### 4.5 `map_member_alias` *(Amended per Task 015B Section D)*
- **Grain:** 1 row per `(raw_name_exact, valid_from_key)` effective-dated spelling/rename alias (NO predecessor-to-successor merger stitching!).
- **Columns:** `alias_id INT AUTO_INCREMENT PK`, `raw_name_exact VARCHAR(255) NOT NULL`, `raw_name_norm_key VARCHAR(255) NOT NULL`, **`member_id CHAR(16) COLLATE utf8mb4_0900_bin NOT NULL FK -> dim_member`**, `match_method VARCHAR(30) NOT NULL CHECK (match_method IN ('EXACT','UNICODE_WHITESPACE_CLEAN','CASE_PUNCT_SUFFIX_ALIAS','MANUAL_APPROVED','MANUAL_APPROVED_RENAME'))`, `verification_status VARCHAR(40) NOT NULL CHECK (verification_status IN ('APPROVED','UNRESOLVED_IDENTITY_AMBIGUITY','UNRESOLVED_REPORTING_LABEL'))`, `valid_from DATE NULL`, `valid_to DATE NULL`, `valid_from_key DATE AS (COALESCE(valid_from, '0001-01-01')) STORED`, `reason VARCHAR(255) NOT NULL`, `evidence_ref VARCHAR(255) NOT NULL`.
- **Month-boundary matching semantics & overlap guard:** Monthly `YYYY-MM` period `p` matches iff `(valid_from IS NULL OR p >= DATE_FORMAT(valid_from, '%Y-%m')) AND (valid_to IS NULL OR p <= DATE_FORMAT(valid_to, '%Y-%m'))`. **Index:** `UNIQUE uq_alias_raw_start (raw_name_exact, valid_from_key)`, `INDEX idx_alias_norm (raw_name_norm_key)`. *(Important: `UNIQUE` alone does **NOT** prevent overlapping date intervals — overlap prevention is enforced statically in Python `load_identity_config()` and verified before load!)*

### 4.6 `fact_member_monthly_perf` *(Amended per Task 015B Section D)*
- **Grain:** 1 row per `(member_id, calendar_month_id, payment_role)` — **loads ONLY validated analytical facts (`1,583` `all_members` eligible observations)!** All `1,650` original observations remain in `stg_remitter_raw`; the `67` excluded rows are preserved in `stg_remitter_raw` (`disposition='EXCLUDED'`) + `dq_exceptions`!
- **Columns:** `fact_id BIGINT AUTO_INCREMENT PK`, `calendar_month_id INT NOT NULL FK -> dim_calendar`, **`member_id CHAR(16) COLLATE utf8mb4_0900_bin NOT NULL FK -> dim_member`**, `payment_role VARCHAR(15) NOT NULL CHECK (payment_role IN ('REMITTER','BENEFICIARY'))`, `source_file_id INT NOT NULL FK -> meta_source_file`, **`is_bank_at_period TINYINT(1) NOT NULL CHECK (is_bank_at_period IN (0,1))`**, **`classification_status VARCHAR(40) NOT NULL`** *(historical snapshot at observation month — never rely on a static current bank flag!)*, **`obs_eligible_banks_only TINYINT(1) NOT NULL CHECK (obs_eligible_banks_only IN (0,1))`**, **`obs_eligible_all_members TINYINT(1) NOT NULL CHECK (obs_eligible_all_members IN (0,1))`** *(observation-level inclusion flags — distinct from calculated 6-mo future watchlist eligibility!)*, `reported_rank TINYINT NOT NULL CHECK (reported_rank BETWEEN 1 AND 50)`, `total_volume_mn DECIMAL(14,6) NOT NULL CHECK (total_volume_mn >= 0)`, `approved_rate DECIMAL(14,12) NOT NULL CHECK (approved_rate BETWEEN 0 AND 1)`, `bd_rate DECIMAL(14,12) NOT NULL CHECK (bd_rate BETWEEN 0 AND 1)`, `td_rate DECIMAL(14,12) NOT NULL CHECK (td_rate BETWEEN 0 AND 1)`, `debit_rev_count_mn DECIMAL(14,6) NULL CHECK (debit_rev_count_mn >= 0)`, `debit_rev_success_rate DECIMAL(14,12) NULL CHECK (debit_rev_success_rate BETWEEN 0 AND 1)`, `udir_auto_update_sr DECIMAL(14,12) NULL CHECK (udir_auto_update_sr BETWEEN 0 AND 1)`, `udir_refund_sr DECIMAL(14,12) NULL CHECK (udir_refund_sr BETWEEN 0 AND 1)`, `pct_sum_check DECIMAL(14,12) NOT NULL`, `raw_member_name VARCHAR(255) NOT NULL`, `has_dq_warning TINYINT(1) NOT NULL DEFAULT 0`, `missing_value_flags VARCHAR(120) NULL`.
- **Constraints/Indexes:** `UNIQUE uq_fact_member_month_role (member_id, calendar_month_id, payment_role)`, `UNIQUE uq_fact_rank_month_role (calendar_month_id, payment_role, reported_rank)`, `INDEX idx_fact_month_role (calendar_month_id, payment_role)`, `INDEX idx_fact_member_role (member_id, payment_role)`.

### 4.7 `dq_exceptions` *(Amended per Task 015B Section D)*
- **Grain:** 1 row per data-quality event, transformation exception, or analytical exclusion disposition.
- **Columns:** `exception_id BIGINT AUTO_INCREMENT PK`, `load_batch_id VARCHAR(40) NOT NULL`, `source_file_id INT NULL FK -> meta_source_file`, `calendar_month_id INT NULL FK -> dim_calendar`, `excel_row_num INT NULL`, `column_name VARCHAR(80) NULL`, `severity VARCHAR(15) NOT NULL CHECK (severity IN ('INFO','WARNING','REJECT','QUARANTINE'))`, **`rule_code VARCHAR(64) NOT NULL`**, **`decision_ref VARCHAR(30) NULL`**, **`exclusion_reason VARCHAR(64) NULL`**, `raw_value VARCHAR(255) NULL`, `message VARCHAR(500) NOT NULL`, `created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP`.

### 4.8 `bt_runs`
- **Grain:** 1 row per backtesting specification execution.
- **Columns:** `run_id INT AUTO_INCREMENT PK`, `run_ts DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP`, `run_label VARCHAR(80) NOT NULL UNIQUE`, `population_scope VARCHAR(30) NOT NULL CHECK (population_scope IN ('BANKS_ONLY','ALL_MEMBERS'))`, `benchmark_method VARCHAR(30) NOT NULL CHECK (benchmark_method IN ('VOL_WEIGHTED_TD','MEDIAN_TD'))`, `pub_lag_months TINYINT NOT NULL DEFAULT 1 CHECK (pub_lag_months IN (1,2))`, `rounding_mode VARCHAR(30) NOT NULL DEFAULT 'NATIVE'`, `eval_window_start INT NOT NULL FK -> dim_calendar`, `eval_window_end INT NOT NULL FK -> dim_calendar`, `random_seed INT NULL`, `config_hash CHAR(64) NOT NULL`, `notes VARCHAR(500) NULL`.

### 4.9 `bt_selections`
- **Grain:** 1 row per `(run_id, strategy_code, k_capacity, target_month_id, member_id)`.
- **Columns:** `selection_id BIGINT AUTO_INCREMENT PK`, `run_id INT NOT NULL FK -> bt_runs`, `strategy_code VARCHAR(12) NOT NULL CHECK (strategy_code IN ('S1','S2','S3','S4','S5','S6','HINDSIGHT','RANDOM_REF'))`, `k_capacity TINYINT NOT NULL CHECK (k_capacity IN (3,5,10))`, `decision_month_id INT NOT NULL FK -> dim_calendar`, `target_month_id INT NOT NULL FK -> dim_calendar`, `member_id CHAR(16) COLLATE utf8mb4_0900_bin NOT NULL FK -> dim_member`, `strategy_rank TINYINT NOT NULL CHECK (strategy_rank >= 1)`, `selection_score DECIMAL(18,8) NULL`, `tie_broken_flag TINYINT(1) NOT NULL DEFAULT 0`, `outcome_observable TINYINT(1) NOT NULL CHECK (outcome_observable IN (0,1))`, `target_td_count_mn DECIMAL(14,6) NULL`, `target_excess_fail_mn DECIMAL(14,6) NULL`, `target_above_benchmark TINYINT(1) NULL CHECK (target_above_benchmark IN (0,1))`.
- **Uniqueness Constraints (BOTH Member AND Rank!):**
  - `UNIQUE uq_bt_sel_member (run_id, strategy_code, k_capacity, target_month_id, member_id)`
  - `UNIQUE uq_bt_sel_rank (run_id, strategy_code, k_capacity, target_month_id, strategy_rank)`

---

## 5. Required SQL Views (Replacing `bt_eval_summary` Table)
- **`vw_peer_benchmark_monthly`:** Monthly volume-weighted & median TD rates per population scope (`BANKS_ONLY` / `ALL_MEMBERS`).
- **`vw_remitter_monthly_enriched`:** Joins `fact_member_monthly_perf` + `dim_calendar` + `dim_member` + `vw_peer_benchmark_monthly`; computes `est_td_count_mn`, `excess_fail_mn`, and calendar-safe `mom_td_pp` (`prev.month_seq = curr.month_seq - 1`).
- **`vw_bt_eval_summary`:** Dynamically computes `observed_excess_coverage`, `eligible_only_excess_coverage`, `observed_td_coverage`, `precision_at_k_obs`, `precision_lower_bound`, `precision_upper_bound`, `outcome_observability`, `avg_turnover`, `s6_tie_break_share`, and `entrant_burden_share` (returning **`NULL`** when any denominator is `0`!).
- **`vw_dq_summary`:** Reconciliation of all staged source rows (`ACCEPTED`, `CONSOLIDATED`, `EXCLUDED`, `REJECTED`), missing calendar months, and open exceptions.
