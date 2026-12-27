# ETL_DESIGN.md — Explicit Parsing, Versioning & Reconciliation ETL Design

**Project:** UPI Sentinel — Evidence-Based Bank Reliability & Watchlist Intelligence  
**Phase:** Phase 1.1 Final Design Freeze (**design only — no production code yet**)  
**Stack:** Python 3.13, `openpyxl`, stdlib OOXML XML, Pandas, NumPy, `decimal.Decimal` (`ROUND_HALF_UP`), SQLAlchemy, `mysql-connector-python`, **MySQL 8.4 LTS** (strict SQL mode).

---

## 1. Explicit File-Level Percentage Normalisation Rules (NO Magnitude Guessing!)

> **Critical Rule:** **NEVER** infer whether a numeric cell is `0–1` or `0–100` based solely on numeric magnitude (e.g., `0.5` could mean `0.5%` OR `50%`!). Every cell is parsed strictly by **source schema + declared manifest convention + OOXML cell type + Excel `number_format`**.

Verified conventions recorded in [ACQUISITION_MANIFEST.json](ACQUISITION_MANIFEST.json) (v1.2) across all `33` Remitter files:
- **`TEXT_PCT_STRING_0_100` (`24` files):** All `%` columns stored as text strings with `'%'` suffix (`fmt='@'` or `'General'`). Strip `'%'` → `Decimal` → `÷ 100` → quantize to `DECIMAL(14,12)`.
- **`EXCEL_DECIMAL_FLOAT_0_1` (`7` files: `2025-01..07`):** All `%` columns stored as numeric floats (`type='n'`) with Excel `%` format (`fmt='0.00%'`). Parse `Decimal(str(val))` directly as `[0,1]` fraction → quantize.
- **`MIXED_COLUMN_LEVEL` (`2` files: `2024-06`, `2024-10` — `Sheet110`):** `Approved %`, `BD %`, `TD%` are `TEXT_PCT_STRING_0_100`; `Debit Reversal Success %` is `EXCEL_DECIMAL_FLOAT_0_1` (`fmt='0.00%'`). Rule applied **per column** strictly per manifest!
- **Special case:** Core `%` and UDIR columns may mix text `%` strings with numeric `0` cells; handle via explicit cell-type inspection, never blanket string casting.

**Hard Blocking & Reconciliation Gates:**
1. **Valid range:** Every non-NULL percentage must satisfy `0 <= val <= 1`.
2. **Approved + BD + TD reconciliation:** `|approved_rate + bd_rate + td_rate - 1| <= 0.0002` (**provisionally `±0.02` percentage points** — all 33 verified Remitter files currently satisfy `±0.01 pp`!). Exceeding tolerance logs `WARNING`/`REJECT` per rule.
3. **Malformed / ambiguous cells:** If a cell's type or format contradicts the file's declared convention (e.g., raw numeric `1.72E-2` with `fmt='General'` inside a text `'%'` column like quarantined `2026-Nov-Beneficiary.xlsx`), **BLOCK the entire file from analytical load** (`QUARANTINE`) until resolved or formally excluded!
4. **Missing & error values:** `'-'`, blank, and `ERROR:#N/A` -> `NULL` + explicit `dq_exceptions` flag (never `0`).

---

## 2. Explicit Alias Normalisation & Full `1,650`-Row Reconciliation

- **Preserve raw names faithfully:** Store exact untrimmed/original string (including `\xa0`, `\n  `, trailing spaces) in `stg_remitter_raw.raw_member_name` and `fact_member_monthly_perf.raw_member_name`.
- **Explicit alias normalisation in Python:** Normalize Unicode (`\xa0`, `\n`, `\r`, multi-space, trim) + lookup in `config/entity_aliases.yaml` -> `map_member_alias` -> `member_id`. Any unknown name stops/flags `UNKNOWN_REVIEW` (`is_bank = NULL`) — **never auto-merged**.
- **Separate mergers from aliases:** Historical legal-entity transitions live in the private lineage registry (withheld from this public release — see [DATA_AVAILABILITY_AND_REPRODUCIBILITY.md](DATA_AVAILABILITY_AND_REPRODUCIBILITY.md)). Do not auto-merge institutions across legal amalgamations.
- **Disposition reconciliation (replaces rigid "1,650 clean rows" rule):**
  - Every single one of the **`1,650`** extracted source rows in `stg_remitter_raw` must receive one explicit disposition:
    - `ACCEPTED` (loaded to `fact_member_monthly_perf`)
    - `CONSOLIDATED` (only if explicitly approved with documented justification — **`0` currently expected**)
    - `EXCLUDED` (documented scope exclusion)
    - `REJECTED` (failed hard validation)
  - Acceptance invariant: `ACCEPTED + CONSOLIDATED + EXCLUDED + REJECTED == 1,650`. Report final `fact_member_monthly_perf` row count independently!

---

## 3. Atomic Revised-File Replacement & Idempotent Loading

1. **Idempotency:** SHA-256 uniqueness (`uq_src_sha256`) ensures re-running on identical unchanged files skips duplicate reloads and leaves exact row counts & sums unchanged.
2. **Atomic Revision Replacement:** If NPCI republishes a revised report for an already-loaded `(role, period)`:
   - Stage & validate the new file completely with `is_active = 0`, `version_num = prev + 1`, `supersedes_source_file_id = prev_id`.
   - Only after all validation gates pass, execute **one MySQL transaction** that: marks old `meta_source_file` `is_active = 0, file_status = 'SUPERSEDED'`, removes old active rows for `(calendar_month_id, payment_role)` from `fact_member_monthly_perf`, inserts the validated new rows, and flips new `meta_source_file` `is_active = 1, file_status = 'VERIFIED'`.
   - Roll back cleanly on any failure — old version remains untouched and active!
   - Old file hashes remain permanently retained in `meta_source_file` for auditability.
3. **Missing calendar months (`2026-05`, `2026-09`):** Remain explicitly in `dim_calendar` (`remitter_data_status = 'MISSING_REPORT'`, `0` fact rows); SQL lag checks enforce `prev.month_seq = curr.month_seq - 1`.
4. **Python `Decimal` quantisation:** Compute `total_volume_mn` (`DECIMAL(14,6)`), rates (`DECIMAL(14,12)`), and `pct_sum_check` with `Decimal` (`ROUND_HALF_UP`) before binding to SQLAlchemy — zero intermediate binary `float` arithmetic!
