# Data Dictionary & Source-to-Table Load Mapping (`Task 016`)

**Target Engine:** MySQL Community Server **8.4 LTS** (`InnoDB`, strict SQL mode, `utf8mb4` + `utf8mb4_0900_bin` on binary-matched IDs & exact raw names).  
**DDL Files:** [sql/01_schema_ddl.sql](../sql/01_schema_ddl.sql) | [sql/02_views.sql](../sql/02_views.sql) | [sql/03_security_setup_template.sql](../sql/03_security_setup_template.sql) *(static only — NOT executed yet)*.

---

## 1. Entity-Relationship Overview

```text
meta_source_file (1) ──< stg_remitter_raw (N)
        │  └─ (self-FK supersedes_source_file_id)
        ├──< fact_member_monthly_perf (N) >── dim_calendar (1)
        └──< dq_exceptions (N)            >── dim_member (1) ──< map_member_alias (N)

bt_runs (1) ──< bt_selections (N) >── dim_calendar (decision/target) & dim_member (1)
```

---

## 2. Exact Load Order & Expected Record Counts

| Step | Table | Source Artifact (Git-Ignored) | Expected Rows | Key Constraints |
| :---: | :--- | :--- | ---: | :--- |
| 1 | `meta_source_file` | `docs/ACQUISITION_MANIFEST.json` (`33` approved Remitter files) | **33** | `PK(source_file_id)`, `UNIQUE(sha256_hash)`, `UNIQUE(active_period_key)` |
| 2 | `dim_calendar` | `data/intermediate/validated/dim_calendar.jsonl` | **35** | `PK(calendar_month_id)`, `UNIQUE(month_label)`, `UNIQUE(month_seq)`; preserves missing `2026-05`, `2026-09` |
| 3 | `dim_member` | `data/intermediate/validated/dim_member_candidates.jsonl` | **65** | `PK(member_id CHAR(16) bin)`, `UNIQUE(canonical_name)`, `CHECK(MBR_[0-9A-F]{12})` |
| 4 | `map_member_alias` | `data/intermediate/validated/map_member_alias_candidates.jsonl` | **160** | `PK(alias_id)`, `FK(member_id)`, `UNIQUE(raw_name_exact, valid_from_key)` *(overlap checked in Python!)* |
| 5 | `stg_remitter_raw` | `data/intermediate/validated/stg_source_all.jsonl` | **1,650** | `PK(stg_id)`, `FK(source_file_id, calendar_month_id, resolved_member_id)`, `UNIQUE(batch, source, row)` |
| 6 | `fact_member_monthly_perf` | `data/intermediate/validated/fact_candidates_all_members.jsonl` | **1,583** | `PK(fact_id)`, `FK(calendar, member, source)`, `UNIQUE(member, month, role)`, `UNIQUE(month, role, rank)` |
| 7 | `dq_exceptions` | `data/intermediate/validated/dq_exceptions_combined.jsonl` | **706** | `PK(exception_id)`, `FK(source, calendar)`, `rule_code VARCHAR(64)` |
| 8 | `bt_runs` | *(Phase 5 backtest runner — empty in Phase 4)* | **0** | `PK(run_id)`, `UNIQUE(run_label)` |
| 9 | `bt_selections` | *(Phase 5 backtest runner — empty in Phase 4)* | **0** | `PK(selection_id)`, `UNIQUE(run, strat, K, target, member)`, `UNIQUE(run, strat, K, target, rank)` |

**Partition invariant:** `1,650` staging (`stg_remitter_raw`) = **`1,583`** valid facts (`1,543` verified banks + `40` verified non-bank PPIs) + **`67`** approved analytical exclusions (`disposition='EXCLUDED'`, also logged in `dq_exceptions`).

---

## 3. Verified Column Width & Precision Audit (Zero Silent Truncation)

| Target Column | DDL Type | Max Verified Local Width | Notes |
| :--- | :--- | ---: | :--- |
| `*.member_id` | `CHAR(16) utf8mb4_0900_bin` | **16** | Exact match (`MBR_<12 HEX>`) |
| `dim_member.canonical_name` | `VARCHAR(200)` | **50** | Ample headroom |
| `dim_member.evidence_ref` | `VARCHAR(255)` | **162** | Safe headroom |
| `dim_member.evidence_url` | `VARCHAR(500)` | **69** | Safe headroom |
| `map_member_alias.raw_name_exact` | `VARCHAR(255) utf8mb4_0900_bin` | **72** | Case/space/NBSP exact binary match |
| `fact_member_monthly_perf.raw_member_name` | `VARCHAR(255) utf8mb4_0900_bin` | **72** | Exact raw preservation |
| `fact_member_monthly_perf.classification_status` | `VARCHAR(48)` | **17** (`38` stg) | Covers `CLASSIFICATION_OUTSIDE_EFFECTIVE_DATES` |
| `fact_member_monthly_perf.missing_value_flags` | `VARCHAR(160)` | **88** | Widened from `120` for safety |
| `fact_member_monthly_perf.total_volume_mn` / `debit_rev_count_mn` | `DECIMAL(14,6)` | **11 / 9** | Fixed-point strings bound via Python `Decimal` |
| `fact_member_monthly_perf.*_rate` / `udir_*` | `DECIMAL(14,12)` | **14** | `[0, 1]` fractions bound via Python `Decimal` |
| `dq_exceptions.rule_code` / `exclusion_reason` | `VARCHAR(64)` | **41** | Fixes Task 014 `VARCHAR(40)` overflow |
| `dq_exceptions.decision_ref` | `VARCHAR(30)` | **7** | Covers `DEC-034`, `DEC-035`, `DEC-037`, etc. |
| `dq_exceptions.action_taken` | `VARCHAR(64)` | **49** | Covers `EXCLUDE_FROM_ANALYTICAL_FACTS_PRESERVE_IN_STAGING` |

**Transformation requirements during Task 017 load:**
- Convert `YYYY-MM` period strings to `calendar_month_id` integers (`YYYYMM`).
- Convert `JSONL` `Decimal` strings directly via `decimal.Decimal` (never Python `float`).
- Serialize `missing_value_flags` dict as sorted-key compact JSON string (or `NULL` when empty).
- Convert `DATE` columns (`effective_from/to`, `valid_from/to`): for `YYYY-MM` alias bounds, store month start (`YYYY-MM-01`) for `valid_from` and month end for `valid_to`, matching month-boundary semantics (`DATE_FORMAT(..., '%Y-%m')`).
- Run `identity.load_identity_config()` overlap check **before** loading `map_member_alias` (`UNIQUE` alone does not prevent overlapping date intervals!).
