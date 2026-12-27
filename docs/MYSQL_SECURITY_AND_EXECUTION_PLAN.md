# MySQL 8.4 LTS Security & Planned Execution Guide (`Task 016`)

> **CRITICAL:** Do **NOT** paste or store the MySQL `root` password in chat, Python files, `.env.example`, logs, or Git! All account setup below is performed locally by the Project Owner inside MySQL Workbench **only after Task 017 approval**.

---

## 1. Local Credential Configuration (`.env`)

Copy `.env.example` to `.env` (already permanently excluded by `.gitignore`) and fill placeholders locally:

```ini
MYSQL_HOST=127.0.0.1
MYSQL_PORT=3306
MYSQL_DATABASE=upi_sentinel
MYSQL_USER=upi_sentinel_etl
MYSQL_PASSWORD=<YOUR_LOCAL_ETL_PASSWORD>
```

For Power BI Desktop (Phase 5), connect via **Oracle MySQL Connector/NET** using **`upi_sentinel_ro`** (read-only `SELECT` on views only — never `root`, never `upi_sentinel_etl`).

---

## 2. Role Separation (Least Privilege)

| Account | Intended Use | Permissions |
| :--- | :--- | :--- |
| `root@localhost` | One-time DB/user/DDL setup by owner in Workbench ONLY | Administrative — **never used by Python or Power BI** |
| `upi_sentinel_etl@localhost` | Python Phase 4 loader & `pytest` DB tests | `SELECT, INSERT, UPDATE, DELETE, CREATE TEMPORARY TABLES` on `upi_sentinel.*` |
| `upi_sentinel_ro@localhost` | Power BI Desktop & ad-hoc read-only analytics | `SELECT` on `vw_verified_bank_observations`, `vw_verified_all_member_observations`, `vw_monthly_source_coverage`, `vw_dq_and_exclusion_summary` |

---

## 3. Exact Planned Execution Sequence (Task 017 — NOT Run Yet!)

1. **Owner (MySQL Workbench as `root`):** Review and run [sql/03_security_setup_template.sql](../sql/03_security_setup_template.sql) with locally chosen strong passwords.
2. **Owner (MySQL Workbench as `root` or DDL user):** Verify strict mode via `SELECT @@sql_mode;`, select `USE upi_sentinel;`, and execute [sql/01_schema_ddl.sql](../sql/01_schema_ddl.sql).
3. **Owner (MySQL Workbench):** Execute [sql/02_views.sql](../sql/02_views.sql) to create the 4 schema-level views.
4. **Python (`upi_sentinel_etl`, Phase 4B):** Run connectivity check (`SELECT VERSION();`, `SELECT @@sql_mode;`), then run idempotent loader in strict order (`meta_source_file` → `dim_calendar` → `dim_member` → `map_member_alias` → `stg_remitter_raw` → `fact_member_monthly_perf` → `dq_exceptions`).
5. **Verification (`upi_sentinel_etl` & `upi_sentinel_ro`):** Confirm row counts (`33 / 35 / 65 / 160 / 1,650 / 1,583 / 706`), verify `vw_monthly_source_coverage` (`1,543` bank + `40` non-bank + `67` excluded = `1,650`), verify `upi_sentinel_ro` **cannot** `INSERT`/`DELETE` or read raw credentials!
