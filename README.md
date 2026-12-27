# UPI Sentinel — Evidence-Based Bank Reliability & Watchlist Intelligence

An end-to-end **data engineering, relational warehousing, walk-forward analytics, and BI architecture** portfolio project evaluating which bank prioritisation strategies best identify future UPI **technical failure burdens** under limited monthly monitoring capacity.

> **Portfolio Release Notice:** This public repository contains **production Python code, MySQL 8.4 LTS DDL/views/queries, synthetic-only automated tests, methodology documentation, and sanitized configuration schemas**. Raw NPCI reports, derived bank-level observations, private entity mappings, NPCI-derived empirical results, and the data-containing Power BI project (`.pbix`/`.pbip`/`.abf`) are **intentionally withheld** pending confirmed third-party data redistribution terms.

---

## 1. Business Problem

India's Unified Payments Interface (UPI) processes tens of billions of payment attempts each month across dozens of remitter institutions. A hypothetical **Payment Operations & Reliability Monitoring Team** has **limited monthly review capacity** — it can investigate only a small fixed number of member institutions per month (e.g., `K = 3`, `5`, or `10`).

**Core Operational Question:** *If you can only watch `K` institutions next month, which historical ranking strategy best captures the largest share of future technical failure burden — without peeking at future data?*

---

## 2. Unique Analytical Contribution

Most monitoring dashboards rank banks on a single trailing failure percentage. **UPI Sentinel** implements a **leakage-controlled, walk-forward evaluation harness** that:

- Compares **six pre-specified prioritisation strategies (`S1–S6`)** on **identical common eligible pools** and identical review capacity (`K`).
- Enforces **physical temporal slicing** (`month_seq <= cutoff_seq`) so selection functions cannot access future observations or future Top-50 membership.
- Benchmarks strategies against both an **analytical random reference** and **global / eligible hindsight ceilings**.
- Reports **precision lower/upper bounds** whenever a watched bank drops out of next month's Top-50 report (never treating missing observations as zero failures).
- Explicitly evaluates monitoring **priorities** — making **zero causal claims** about interventions or fault attribution.

---

## 3. End-to-End Architecture

```mermaid
flowchart LR
    RAW["Immutable Source Workbooks\n(Withheld, Git-ignored)"] --> EXT["Stage 3A: Extract\n(openpyxl + OOXML XML)"]
    EXT --> TRN["Stage 3B: Transform\n(exact Decimal + policy JSON)"]
    TRN --> IDN["Stage 3C: Identity\n(effective-dated lineage)"]
    IDN --> VAL["Stage 3D: Validate\n(19-rule registry)"]
    VAL --> MYSQL[("MySQL 8.4 LTS\n9 InnoDB tables\nstrict sql_mode")]
    MYSQL --> EDA["Descriptive SQL EDA\n(sql/analysis/00-05)"]
    MYSQL --> BT["Walk-Forward Backtest\n(S1-S6 + 7 sensitivities)"]
    BT --> MYSQL
    MYSQL --> VIEWS["7 Read-Only SQL Views\n(upi_sentinel_ro)"]
    VIEWS --> PBI["Power BI Desktop (.pbip)\n5 pages / 55 DAX measures\n(withheld locally)"]
```

### Safe Implementation Highlights

- **18** modular Python files under `src/upi_sentinel/` + **1** sanitized PBIP structural validator (`scripts/validate_pbip.py`)
- **9** `InnoDB` MySQL 8.4 LTS tables (**9 PK · 16 FK · 13 UNIQUE · 51 CHECK**, `utf8mb4_0900_bin` binary keys)
- **7** least-privilege read-only SQL views (unrounded fact parity; base-table `SELECT` and writes/DDL denied to BI account)
- **19**-rule centralized ETL validation registry (`CRITICAL` / `WARNING` / `INFO`)
- **61** automated **synthetic-only** `pytest` tests (unit, 4-stage E2E pipeline, transactional loader, leakage control, persistence)
- **3** independent design/code/analytics audit gates resolved prior to final release

---

## 4. Technology Stack

| Layer | Technologies |
| :--- | :--- |
| **Language & ETL** | Python `3.13`, `pandas`, `numpy`, `openpyxl`, stdlib `zipfile`/`xml` OOXML inspection, exact `decimal.Decimal` |
| **Database & SQL** | **MySQL Community Server `8.4` LTS**, MySQL Workbench, `SQLAlchemy`, `mysql-connector-python`, strict `sql_mode` |
| **Analytics & Testing** | Walk-forward backtesting engine (`backtest.py`), `pytest` (synthetic fixtures only) |
| **BI Design** | **Oracle MySQL Connector/NET**, Power BI Desktop (`.pbip`, TMDL semantic model, PBIR `2.16.0`, single-direction star schema) |
| **Governance** | SHA-256 source/config manifests, retrospective release integrity lock, explicit-allowlist Git hygiene |

---

## 5. Database Entity-Relationship Diagram (`sql/01_schema_ddl.sql`)

```mermaid
erDiagram
    meta_source_file ||--o{ stg_remitter_raw : "source_file_id"
    dim_calendar ||--o{ stg_remitter_raw : "calendar_month_id"
    dim_calendar ||--o{ fact_member_monthly_perf : "calendar_month_id"
    dim_member ||--o{ map_member_alias : "member_id"
    dim_member ||--o{ fact_member_monthly_perf : "member_id"
    meta_source_file ||--o{ fact_member_monthly_perf : "source_file_id"
    stg_remitter_raw ||--o{ dq_exceptions : "stg_row_id"
    bt_runs ||--o{ bt_selections : "run_id"
    dim_calendar ||--o{ bt_selections : "target_month_id"
    dim_member ||--o{ bt_selections : "member_id"
```

- **Strict key collation:** All `CHAR(16)` `member_id` primary/foreign keys and exact raw alias strings use `utf8mb4_0900_bin`.
- **Exact base-10 storage:** Volumes stored as `DECIMAL(14,6)` (millions of attempts); rates stored as `DECIMAL(14,12)` fractions `[0, 1]` — never binary `FLOAT`/`DOUBLE`.
- **Atomic source versioning:** Stored generated column `active_period_key` with `UNIQUE` constraint enforces at most one active file per reporting period while preserving historical versions.
- **Least-privilege separation:** Dedicated `upi_sentinel_etl` loader account and `upi_sentinel_ro` BI account restricted exclusively to `SELECT` on 7 approved views (templates in `sql/03_security_setup_template.sql` and `sql/06_powerbi_grants_template.sql`).

---

## 6. ETL & Data Quality Approach

1. **Stage 3A — Lossless Extraction (`extract.py`):** Manifest-driven SHA-256 check before reading; dual `openpyxl` + direct OOXML XML parsing preserves exact lexical numeric tokens, cell types, Excel errors (`#N/A`), number formats, and Unicode whitespace (`\xa0`). Output written to deterministic sorted-key JSONL.
2. **Stage 3B — Policy-Driven Transformation (`transform.py`):** Handles historical schema drift (8-column core vs. 10-column UDIR schemas). Explicit per-period/per-column percentage conventions in `config/transform_policy.json` prevent magnitude-guessing bugs. Optional cell-level exceptions require a 7-key lock (schema template in `config/transform_exceptions.example.json`). Exact `Decimal` `ROUND_HALF_UP` quantization checks `Approved + BD + TD ≈ 1.0`.
3. **Stage 3C — Effective-Dated Identity Resolution (`identity.py`):** Separates conservative spelling/alias cleanup from legal corporate events (renames vs. amalgamations — never stitching predecessor histories onto successors). Fuzzy matching generates **review candidates only** (`auto_merged=False`).
4. **Stage 3D — Centralized Validation (`validate.py`):** 19-rule registry enforcing schema completeness, key uniqueness, date-interval non-overlap, expected partitions, and atomic staging (start-of-run invalidation prevents stale outputs after failed reruns).
5. **Transactional Warehouse Load (`load_mysql.py`):** Single `autocommit=False` transaction, parameterized SQL, FK-ordered inserts, `collections.Counter` content-level idempotency verification, zero `INSERT IGNORE` / `REPLACE` / constraint disabling.

---

## 7. Six-Strategy Walk-Forward Evaluation Methodology

```mermaid
flowchart LR
    H["Historical Window\n6 consecutive months\n(t - lag - 5 ... t - lag)"] --> C["Cutoff Date\nmonth_seq <= cutoff_seq\n(physical slice enforced)"]
    C --> P["Common Eligible Pool\n(identical across S1-S6)"]
    P --> S["Select Top-K Members\n(deterministic tie-breaks)"]
    S --> T["Evaluate in Target Month t\n(unobservable = NULL, never 0)"]
```

- **Evaluation Design:** `22`-month primary window (`K = 5`, `lag = 1`, banks-only scope), plus `7` pre-specified sensitivity runs covering capacity (`K = 3, 10`), population scope (`ALL_MEMBERS`), publication lag (`lag = 2`), median peer benchmark, and rounding sensitivity (`config/backtest_config.json`).
- **Six Strategies:**

| Code | Strategy | Scoring Rule (as of cutoff) |
| :--- | :--- | :--- |
| **S1** | Volume Control | Previous-month transaction volume |
| **S2** | TD Rate | Previous-month technical decline rate |
| **S3** | TD Burden | Previous-month `volume × TD rate` |
| **S4** | Excess TD Burden *(baseline)* | Previous-month `volume × max(0, TD rate − peer benchmark)` |
| **S5** | 3-Mo Rolling Excess | 3-month rolling excess TD burden |
| **S6** | 6-Mo Persistence | Count of months above peer benchmark (tie-break: 6-mo mean TD gap) |

- **Primary Metric:** Equal-month mean **observed excess technical decline burden coverage** (supplemented by eligible-only coverage, precision `[lower, upper]` bounds, observability, consecutive-month turnover, `RANDOM_REF`, and hindsight ceilings).

---

## 8. Illustrative Synthetic Example *(Fictional Data Only)*

> **Disclaimer:** The table below uses **100% invented fictional banks and fictional numbers** solely to demonstrate why **rate rankings** and **excess-burden rankings** differ. It is **NOT** real NPCI data, **NOT** a sample of project findings, and **NOT** drawn from any real institution.

| Fictional Member | Volume (Mn) | TD Rate | Peer Benchmark | Est. TD Burden (Mn) | Excess TD Burden (Mn) | Rank by TD Rate (`S2`) | Rank by Excess Burden (`S4`) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| *Aurora Bank (fictional)* | `1,000.00` | `0.80%` | `0.50%` | `8.00` | **`3.00`** | `#3` | **`#1`** |
| *Cedar Bank (fictional)* | `200.00` | `1.50%` | `0.50%` | `3.00` | **`2.00`** | `#2` | **`#2`** |
| *Meridian PB (fictional)* | `10.00` | `5.00%` | `0.50%` | `0.50` | **`0.45`** | `#1` | **`#3`** |

In this invented illustration, **Meridian PB** has the highest failure *percentage* (`5.00%`), yet **Aurora Bank** accounts for **6.7× more** excess decline attempts (`3.00 Mn` vs. `0.45 Mn`).

---

## 9. Power BI Dashboard Design (5 Pages — Withheld Locally)

Designed as a single-direction star schema over **7 read-only MySQL views** (**11 tables · 14 relationships · 55 DAX measures**; `Fact_BT_References` deliberately decoupled from `Dim_Strategy` to prevent `6×` reference fan-out; `HASONEVALUE(Dim_Run[run_id])` guards prevent meaningless cross-run averaging):

1. **Executive Overview** — Exact-count KPI strip, monthly volume trend, Approval/BD% chart, dedicated linear TD% scale chart, TD burden column chart.
2. **Bank Reliability Intelligence** — Volume vs. TD% scatter, descending burden rankings (bank-only filter), monthly peer-benchmark note.
3. **Watchlist Strategy Lab** — Single-select Run slicer (defaulted to primary run, no hidden page filter), S1–S6 coverage vs. Random/Hindsight references, monthly chart, precision/turnover scorecard, selection details.
4. **Sensitivity & Stability** — Matrix comparing all 8 official run configurations × `S1–S6` with cross-strategy/cross-run totals disabled.
5. **Data Quality & Methodology** — Staging-to-fact reconciliation strip, measure-backed monthly source-row chart, exclusion breakdown, caveats.

> **Known Visual Limitation:** Some categorical trend charts in Power BI Desktop may omit unavailable calendar months from their X-axes rather than displaying empty slots; they should not be described as visibly preserving gaps unless verified on screen.

---

## 10. Testing & Reproducibility

### Runs Completely Standalone (Zero Private Data or MySQL Needed)

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pytest -q
```

All **61 tests** in `tests/` use **independently constructed synthetic fixtures** (invented IDs like `MBR_00000000000A`, invented bank labels, temporary directories, and mocked/SQL-free loader checks).

### Requires Withheld Private Inputs (Not Included in This Release)

Full end-to-end ETL execution, MySQL data loading, persisted backtest runs, Power BI view verification, and PBIP validation require locally acquired NPCI source files, `docs/ACQUISITION_MANIFEST.json`, `config/baseline_registry.json`, `config/transform_exceptions.json`, `data/intermediate/identity/entity_mapping_private.json`, a local MySQL 8.4 LTS server configured from `.env.example`, and local `.pbip` files. See [docs/DATA_AVAILABILITY_AND_REPRODUCIBILITY.md](docs/DATA_AVAILABILITY_AND_REPRODUCIBILITY.md).

---

## 11. Limitations & Data Availability Statement

- **Data availability:** All NPCI-sourced files, bank-level observations, empirical backtest outcomes, private entity mappings, and data-containing Power BI artifacts are **withheld** because NPCI's Terms & Conditions (`© 2025 NPCI. All rights reserved`) do not grant an open redistribution license.
- **Analytical scope:** Designed for monthly aggregated Top-50 **Remitter** data only (not ecosystem-wide, not transaction-level; Beneficiary, PSP, downtime, composite risk scores, and ML are out of scope).
- **Missing months:** Calendar gaps remain explicitly `MISSING_REPORT` — never interpolated, treated as zero, or bridged in MoM/rolling calculations.
- **Release lock honesty:** `config/backtest_release_lock.json` is explicitly labelled a **`RETROSPECTIVE_RELEASE_INTEGRITY_LOCK`** (sealing post-audit code/config hashes — not claimed as prospective pre-registration).
- **Plain-text source attribution:** Designed for publicly viewable monthly aggregated Top-50 Remitter statistics published by the National Payments Corporation of India (NPCI), Ecosystem Statistics *(plain-text reference only; no direct hyperlink or official logo included)*.
- **No endorsement:** UPI Sentinel is an **independent educational portfolio project**, not affiliated with, commissioned by, or endorsed by **NPCI**, the **Reserve Bank of India (RBI)**, or **any bank or financial institution**.
