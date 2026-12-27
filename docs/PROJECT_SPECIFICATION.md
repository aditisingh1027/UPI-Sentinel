# PROJECT_SPECIFICATION.md — UPI Sentinel Project Specification

> **Historical Design Note:** Drafted in Phase 1 prior to Phase 1.1's upgrade from generic `MySQL 8.0+` to **MySQL Community Server 8.4 LTS** + **Oracle MySQL Connector/NET**. Retained intact for requirement traceability.

**Project:** UPI Sentinel — Evidence-Based Bank Reliability & Watchlist Intelligence  
**Phase:** Phase 1 — Project Specification & Architecture Design (**DRAFT — awaiting Architect & Auditor review**)  
**Document Date:** `2026-12-25`  
**Status Legend:** `[APPROVED]` = mandated by project owner / architect; `[PROPOSED]` = draft implementation design pending review.

> **Independence Disclaimer:** This is an independent, educational data analytics portfolio project using publicly viewable NPCI ecosystem reports. It is **not** commissioned, endorsed, reviewed, or deployed by the National Payments Corporation of India (NPCI) or any regulated bank.

---

## 1. Business Problem Statement `[APPROVED]`

India's Unified Payments Interface (UPI) processes tens of billions of monthly transactions across dozens of remitter institutions. A hypothetical **UPI Payment Operations & Reliability Monitoring Team** has **limited monthly investigation capacity** — it can thoroughly investigate only a small fixed number of member institutions per month (e.g., `K = 3`, `5`, or `10`).

Picking which members to inspect next month is harder than it sounds:
- Watching the **largest** banks catches volume, even when they run smoothly.
- Watching the **highest failure-rate** banks often catches tiny institutions with very few total failed transactions.

**Core USP:** A **leakage-controlled, walk-forward historical comparison** of alternative monitoring prioritisation strategies under **identical monthly review capacity** (`K = 3, 5, 10`). The project evaluates **monitoring prioritisation quality** — it does **not** claim that watching or intervening at a bank would prevent failures.

---

## 2. Intended Hypothetical Stakeholder `[APPROVED]`

- **Primary persona:** Payment Operations / Ecosystem Reliability Lead (hypothetical team managing monthly bank-level reliability reviews).
- **Secondary personas:** Engineering / Data Quality reviewers (checking source anomalies & gaps) and technical portfolio evaluators (assessing SQL, Python, MySQL, statistics, and BI rigor).

---

## 3. Project Objectives `[APPROVED]`

1. Build a **reproducible, auditable, MySQL-backed analytics pipeline** ingesting verified NPCI Top-50 Remitter monthly reports (`Jan 2024 – Nov 2026`, `33` verified months / `1,650` raw member-month rows before production cleaning; `2` explicit gaps).
2. Quantify historical technical reliability using clearly separated metrics: **rates**, **estimated failure counts**, and **peer-relative excess failure counts**.
3. Evaluate **6 deterministic watchlist strategies (`S1`–`S6`)** at `K = 3, 5, 10` using a **strictly chronological, leakage-controlled walk-forward backtest**.
4. Deliver an **interactive 3-page Power BI Desktop dashboard**, SQL business queries, automated `pytest` checks, and transparent business recommendations grounded in genuine data limitations.

---

## 4. Business Questions `[PROPOSED]`

1. **Historical Burden:** Which remitter members account for the largest shares of estimated technical failure counts and peer-relative excess failures across `Jan 2024 – Nov 2026`?
2. **Rate vs. Burden:** How strongly do high *technical decline rates* differ from high *absolute technical failure burdens* (and how does member scale shape both)?
3. **Persistence:** Which members repeatedly exceed the monthly peer benchmark across consecutive calendar months?
4. **Watchlist Efficiency:** Under identical capacity `K ∈ {3, 5, 10}`, which historical ranking strategy (`S1`–`S6`) captures the largest share of *next-month* technical failure burden and excess failure burden?
5. **Stability vs. Responsiveness:** How much monthly watchlist turnover does each strategy incur, and how often are selected members observable in the following month's Top-50 report?
6. **Data Quality Impact:** How do missing months (`2026-05`, `2026-09`), entity renames/mergers, non-bank PPI wallets, and Top-50 truncation affect reliability conclusions?

---

## 5. Functional Requirements `[PROPOSED]`

| ID | Requirement | Priority |
|---|---|---|
| `FR-01` | Read `docs/ACQUISITION_MANIFEST.json`, verify SHA-256 hashes, and discover eligible unmodified `.xlsx` reports (skipping quarantine folders). | Mandatory |
| `FR-02` | Extract, normalize headers, parse mixed cell types/formats (text `'99.99%'`, decimal `0.9999`, `'-'`, `ERROR:#N/A`, `\xa0`), and preserve raw source values. | Mandatory |
| `FR-03` | Enforce automated validation checks (schema, period, duplicates, ranges, `App + BD + TD` reconciliation, outliers) logging `PASS` / `WARNING` / `REJECT` / `QUARANTINE` exceptions. | Mandatory |
| `FR-04` | Load validated data idempotently into **MySQL Community Server 8.0+** with complete source-file lineage and calendar-month continuity (incl. missing `2026-05` & `2026-09`). | Mandatory |
| `FR-05` | Expose reusable SQL views and advanced analytical queries (window functions, CTEs, peer benchmarks, calendar-safe lags, persistence counts). | Mandatory |
| `FR-06` | Execute leakage-controlled walk-forward backtesting for strategies `S1`–`S6` at `K = 3, 5, 10` on common eligible evaluation periods and persist outputs in MySQL. | Mandatory |
| `FR-07` | Connect Power BI Desktop to MySQL views to render the 3-page dashboard (`Executive Reliability Overview`, `Member Deep Dive`, `Strategy Performance & Backtesting`). | Mandatory |
| `FR-08` | Maintain reproducible documentation, `pytest` suite, and zero raw NPCI data in Git. | Mandatory |

---

## 6. Non-Functional Requirements `[PROPOSED]`

- **Zero Paid Dependencies:** Free, locally executable stack only (`Python`, `Pandas`, `NumPy`, `openpyxl`, `SciPy` optional, `pytest`, `MySQL 8.0+`, `MySQL Workbench`, `SQLAlchemy`, `mysql-connector-python`, `Power BI Desktop`, `Git/GitHub`, `VS Code / Antigravity`).
- **Reproducibility & Idempotency:** Re-running ETL/backtest on unchanged raw inputs produces identical database rows and metrics (no duplicate rows, deterministic tie-breaking).
- **Auditability & Immutability:** Raw files never modified; raw source values retained beside standardized columns; all anomalies flagged explicitly.
- **Privacy & Legal Hygiene:** Raw NPCI Excel/CSV files excluded via `.gitignore`; no credentials committed (`.env` ignored).
- **Simplicity:** Local execution only — **no** Docker, Airflow, or cloud services in MVP.
- **Performance:** Full dataset (`~1,650` core rows) should run end-to-end ETL + backtest in `< 30` seconds on a student laptop.

---

## 7. Scope Matrix `[APPROVED]`

| Tier | Included Items |
|---|---|
| **Mandatory (In MVP)** | Historical Remitter technical reliability analytics; reproducible Python ETL; automated DQ validation; **MySQL 8.0+** database; advanced SQL queries; watchlist strategy evaluation (`S1`–`S6`, `K ∈ {3, 5, 10}`); interactive Power BI dashboard; business recommendations; reproducible docs & GitHub portfolio. |
| **Conditional** | Descriptive debit reversal analytics — **only if** official NPCI circular confirms the exact definition/formula of `Debit Reversal Success %`. |
| **Deferred (Out of MVP)** | Full Beneficiary historical collection (`Jan 2024 – Oct 2026`); PSP analytics; downtime analytics; composite risk scoring; machine learning; live payment rerouting; causal intervention claims. |

---

## 8. Assumptions & Limitations `[APPROVED + PROPOSED]`

- **Aggregate monthly data only:** Not transaction-level. Cannot measure unique affected customers, retry loops, peak-hour outages, or rupee financial losses.
- **33 of 35 verified months:** `2026-05` and `2026-09` are explicitly `MISSING` (`28`-mo, `3`-mo, and `2`-mo streaks).
- **Top-50 truncation:** Unbalanced panel — members exiting rank #50 are unobserved (`NULL`), not zero failures.
- **Technical Decline bundling:** Per NPCI's glossary, `TD` covers both bank-side *and* NPCI-side technical causes.
- **Mixed payment-role members:** Non-bank PPI wallets (e.g., `non-bank PPI wallet operators`, `non-bank PPI wallet operators Limited`) appear alongside regulated banks.
- **Publication/revision uncertainty:** Exact original publication dates and whether NPCI silently revised older monthly files cannot be independently verified.
- **Small sample size:** Only `22` common eligible evaluation months (`2024-07`–`2026-04`) exist across `S1`–`S6` — limiting statistical power.
- **Historical redistribution rights:** NPCI's Terms & Conditions grant no open-data GitHub redistribution license.

---

## 9. Measurable Acceptance Criteria `[PROPOSED]`

1. **Manifest & Hash Integrity:** 100% of ingested files match SHA-256 hashes in `docs/ACQUISITION_MANIFEST.json`; `0` quarantined files enter MySQL facts.
2. **Row Reconciliation:** `33` Remitter months × `50` rows = **`1,650`** standardized member-month rows loaded; `0` duplicate `(member_id, calendar_month_id, role)` keys.
3. **Calendar Continuity:** `dim_calendar` holds all `35` months (`2024-01`–`2026-11`), with `2026-05` and `2026-09` flagged `is_missing_report = 1`.
4. **Data Quality Capture:** Known Phase 0 issues (`ERROR:#N/A` in `2025-08`/`2025-09`, `'-'` sentinels, `\xa0` trailing spaces, stale banners in `2025-09`/`2026-08`) are logged in `dq_exceptions` — **0** silent coercions to `0`.
5. **Test Suite:** 100% pass rate on `pytest` covering hand-calculated fixtures, mixed percentage parsing, MySQL constraints, idempotency, calendar-safe lags, and zero look-ahead leakage.
6. **Dashboard Consistency:** Every headline KPI in Power BI matches its underlying MySQL query to within display rounding (`±0.01 pp` / `±0.01 Mn`).
7. **Git Hygiene:** Zero raw `.xlsx`/`.xls`/`.csv`/`.pdf` reports or `.env` secrets tracked by Git.

---

## 10. Expected Final Deliverables (Across Future Phases)

1. Complete Phase 1 design suite (`docs/*.md`, draft only at this stage).
2. Reproducible Python ETL, validation, and walk-forward backtest package (Phase 2–4).
3. MySQL DDL schema, views, and analytical SQL query library (Phase 2–3).
4. Automated `pytest` test suite with fictional hand-calculated fixtures (Phase 2–4).
5. Interactive 3-page Power BI Desktop report (`.pbix` kept local per `.gitignore` or screenshots/spec published safely).
6. Final portfolio business report, data quality summary, and GitHub-ready `README` (no raw NPCI files redistributed).
