# ARCHITECTURE.md — End-to-End Technical Architecture

> **Historical Design Note:** Written during Phase 1 (before upgrading the target specification to **MySQL Community Server 8.4 LTS** + **Oracle MySQL Connector/NET** in Phase 1.1 and expanding to 7 Power BI read-only views in Phase 7A). See [../README.md](../README.md), [DATABASE_DESIGN.md](DATABASE_DESIGN.md), and [POWER_BI_DATA_MODEL.md](POWER_BI_DATA_MODEL.md) for the final implemented stack.

**Project:** UPI Sentinel — Evidence-Based Bank Reliability & Watchlist Intelligence  
**Phase:** Phase 1 — Design Only (**DRAFT — awaiting Architect & Auditor review**)  
**Stack Status:** `[APPROVED]` **MySQL Community Server 8.0+** replaces PostgreSQL. No Docker, Airflow, or cloud services.

---

## 1. High-Level Pipeline Flow

```mermaid
flowchart LR
    RAW["Raw NPCI Excel Reports<br/>(data/raw/remitter + feasibility_samples)"]
    MAN["Acquisition Manifest<br/>(docs/ACQUISITION_MANIFEST.json)"]
    EXT["Python Extraction<br/>(openpyxl + stdlib OOXML)"]
    STG["MySQL Staging Layer<br/>(stg_remitter_raw)"]
    CLN["Python Cleaning & DQ Validation<br/>(Pandas + NumPy + rules)"]
    DB["MySQL 8.0+ Core Schema<br/>(dims, facts, lineage, DQ logs)"]
    SQL["SQL Analytics & Views<br/>(MySQL Workbench / SQLAlchemy)"]
    BT["Python Walk-Forward Backtest<br/>(S1-S6, K=3/5/10, optional SciPy)"]
    PBI["Power BI Desktop<br/>(3-Page Interactive Dashboard)"]
    RPT["Business Report & GitHub Portfolio<br/>(Zero Raw NPCI Files)"]

    RAW --> EXT
    MAN --> EXT
    EXT --> STG
    STG --> CLN
    CLN --> DB
    DB --> SQL
    DB --> BT
    BT --> DB
    SQL --> PBI
    DB --> PBI
    SQL --> RPT
    PBI --> RPT
```

---

## 2. Plain-English Architecture Overview

Think of the architecture like a clean kitchen with **four strict zones**:
1. **Pantry (Raw Files — Untouched):** Original NPCI Excel files sit read-only on disk, guarded by SHA-256 hashes.
2. **Prep Counter (Python Extract → MySQL Staging → Clean & Validate):** Python reads every cell safely (catching `'99.99%'` strings vs. `0.9999` floats vs. `#N/A` errors), preserves the exact raw text, and logs every problem into a data-quality notebook (`dq_exceptions`).
3. **Storage & Recipe Book (MySQL 8.0+ Core Tables + SQL Views):** Structured, indexed tables store clean facts, member names/mergers, and a complete calendar (including missing months). SQL queries and the Python backtesting engine read from these trustworthy tables — and write backtest results back to MySQL so Power BI reads **one single source of truth**.
4. **Dining Room (Power BI Desktop + Business Report):** Clear visuals, KPIs, and written recommendations — zero raw NPCI Excel files published on GitHub.

---

## 3. Component-by-Component Specification

| # | Component | Purpose | Inputs | Outputs | Selected Tools | Responsibilities | Dependencies | Failure Handling |
|---:|---|---|---|---|---|---|---|---|
| 1 | **Raw Data Store** | Preserve immutable unmodified NPCI Excel reports & quarantine bad files. | Manual browser downloads | Read-only `.xlsx` + `quarantine/` | Local NTFS filesystem + `.gitignore` | Never edit/overwrite raw files; isolate invalid/duplicate files. | Phase 0 manual collection | Halt if file missing or hash altered vs. manifest. |
| 2 | **Manifest & Hash Verifier** | Prove provenance & block quarantined/corrupt files. | `ACQUISITION_MANIFEST.json`, raw files | Verified file list | Python `json`, `hashlib` | Check SHA-256, `is_valid_xlsx`, reject quarantine paths. | Component 1 | Raise hard error & abort load on SHA-256 mismatch; log error. |
| 3 | **Excel Extractor** | Read OOXML cells faithfully (types + number formats) & trim empty bloat. | Eligible `.xlsx` files | Raw row dicts + cell metadata | `openpyxl` (`read_only=True`, `data_only=True`) + stdlib `zipfile`/XML where exact `numFmt`/error tokens needed | Detect target sheet by schema (ignore `Vol val` / Beneficiary sheets); extract Row 1 banner, raw values, cell types, formulas, errors (`#N/A`). | Component 2 | Quarantine unparseable file; record sheet-level warning; never crash on `#N/A`. |
| 4 | **MySQL Staging Loader** | Land exact unaltered raw strings into DB for auditability & replay. | Extracted row dicts | `stg_remitter_raw` rows | `SQLAlchemy`, `mysql-connector-python`, MySQL 8.0+ | Store `raw_*` text, `source_file_id`, `excel_row_num`, `batch_id`. | Component 3, MySQL running | Transaction rollback per batch; truncate-and-reload per `(source_file_id, batch_id)` safe. |
| 5 | **Cleaner & DQ Validator** | Standardize headers, units, percentages, whitespace, aliases; run DQ rules. | `stg_remitter_raw` + alias/identity CSV config | Validated DataFrame + `dq_exceptions` rows | `Pandas`, `NumPy`, Python `re`/`unicodedata` | Type-aware `%` parsing (`[0, 1]` decimal), `\xa0` stripping, `'-'`/`#N/A` -> `NULL` + flags, entity mapping (preserving raw name & merger lineage), reconciliation checks. | Component 4 | `REJECT` invalid PK/period rows; `WARNING` soft anomalies (e.g., `±0.02 pp`); never silently coerce ambiguous values to `0`. |
| 6 | **MySQL Core Warehouse** | Authoritative relational/star store enforcing integrity & uniqueness. | Validated DataFrames + DQ logs | Populated dims, facts, lineage, DQ tables | **MySQL Community Server 8.0+**, MySQL Workbench | Enforce PK/FK/UNIQUE/`CHECK` constraints; maintain 35-month `dim_calendar`; prevent duplicate `(member_id, calendar_month_id, role)`. | Component 5 | Transaction-safe load; rollback file batch on constraint violation. |
| 7 | **SQL Analytics Layer** | Reusable views & advanced business queries. | Core MySQL tables | Analytical views & query outputs | MySQL 8.0+ SQL (CTEs, window functions), Workbench | Peer benchmarks, estimated/excess failure counts, calendar-safe MoM/rolling SQL, DQ summary views. | Component 6 | Validate view counts vs. Python unit tests (`pytest`). |
| 8 | **Python Backtest Engine** | Leakage-controlled walk-forward evaluation (`S1`–`S6`, `K=3,5,10`). | Core MySQL facts + `dim_calendar` | `bt_runs`, `bt_selections`, `bt_metrics_summary` tables | `Pandas`, `NumPy`, `SQLAlchemy`, `SciPy` (optional) | Strict temporal cutoff `< t`; calendar-gap blocking; deterministic tie-breaking; observability & common-period scoring. | Component 6 | Abort run if future date leakage guard triggers; persist `run_id` metadata & config hash. |
| 9 | **Power BI Desktop** | Interactive 3-page decision dashboard. | MySQL analytical views & `bt_*` tables | Local `.pbix` + portfolio screenshots | Power BI Desktop + MySQL ODBC/Connector | Render Executive Overview, Member Deep Dive, Strategy Backtest; DAX display measures aligned to SQL. | Components 7, 8 | Document connector driver setup; verify KPI parity vs. SQL. |
| 10 | **Business Report & Portfolio** | Stakeholder narrative, methodology & reproducible docs. | SQL/BT/BI findings + DQ logs | Markdown reports + GitHub repo | Git, GitHub, VS Code / Antigravity | Present findings, caveats, limitations, and reproducible setup (zero raw NPCI files!). | Components 7–9 | Pre-commit `.gitignore` check prevents accidental raw data leaks. |

---

## 4. Proposed Repository Structure `[PROPOSED]`

*(Design only — folders below are NOT created yet in Phase 1!)*

```text
UPI-Sentinel/
├── AGENTS.md                        # Working agreement & permanent constraints
├── README.md                        # Portfolio overview & reproduction guide
├── PROJECT_STATE.md                 # Live phase tracker
├── DECISION_LOG.md                  # Traceable technical & governance decisions
├── LEARNING_LOG.md                  # Beginner-friendly concept explanations
├── .gitignore                       # Blocks data/raw/, *.xlsx, *.csv, .env, *.pbix
├── .env.example                     # Safe template for MySQL host/port/db/user (no password!)
├── requirements.txt                 # Free pinned Python dependencies (Phase 2)
├── config/
│   ├── entity_aliases.yaml          # Spelling/whitespace -> normalized name (no raw data)
│   └── entity_lineage.yaml          # Documented mergers/renames & entity_type flags
├── data/                            # GIT-IGNORED raw & quarantine files
│   ├── feasibility_samples/
│   │   └── quarantine/
│   └── raw/
│       └── remitter/
│           └── quarantine/
├── docs/                            # Project specs, architecture, registers, manifest
│   ├── ACQUISITION_MANIFEST.json
│   ├── ANALYTICAL_METHODOLOGY.md
│   ├── ARCHITECTURE.md
│   ├── DASHBOARD_SPECIFICATION.md
│   ├── DATA_SOURCE_REGISTER.md
│   ├── DATABASE_DESIGN.md
│   ├── ETL_DESIGN.md
│   ├── PHASE_0_CLOSURE_AND_MVP_SCOPE.md
│   ├── PHASE_0_FEASIBILITY.md
│   ├── PHASE_1_REVIEW_PACKAGE.md
│   ├── PROJECT_SPECIFICATION.md
│   ├── STAGE_1_REMITTER_VALIDATION.md
│   └── TEST_PLAN.md
├── sql/                             # MySQL 8.0+ DDL, views & analysis queries (Phase 2+)
│   ├── 01_schema_ddl.sql
│   ├── 02_analytical_views.sql
│   └── 03_business_queries.sql
├── src/upi_sentinel/                # Production Python package (Phase 2+)
│   ├── config.py
│   ├── db.py                        # SQLAlchemy + mysql-connector-python
│   ├── manifest.py
│   ├── extract.py
│   ├── transform.py
│   ├── validate.py
│   ├── load.py
│   ├── backtest.py
│   └── run_pipeline.py
├── tests/                           # pytest suite w/ fictional fixtures (Phase 2+)
│   ├── fixtures/
│   ├── test_parsing.py
│   ├── test_etl_mysql.py
│   └── test_backtest_leakage.py
└── powerbi/                         # Dashboard notes & exported PNG screenshots (.pbix ignored)
```

---

## 5. Architecture Decisions & Trade-Offs

- **Why Python + MySQL (not Excel-only or Pandas-only)?** MySQL enforces strict schemas, PK/FK/UNIQUE/`CHECK` rules, supports complex window-function SQL, and mirrors real-world analytics engineering stacks — while Power BI connects cleanly to MySQL views.
- **Why no Docker / Airflow / Cloud?** Overkill for `33` monthly files (`~1,650` rows) on a student laptop; adds complexity without analytical value. Keep MVP local, simple, and 100% free.
- **Why store `raw_*` text in Staging *and* clean `DECIMAL` in Facts?** Lets auditors trace any cleaned number straight back to the exact cell string in the original Excel sheet.
