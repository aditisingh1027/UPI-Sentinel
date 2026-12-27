# TEST_PLAN.md — Phase 1.1 Updated Acceptance Test Plan

**Project:** UPI Sentinel — Evidence-Based Bank Reliability & Watchlist Intelligence  
**Phase:** Phase 1.1 Final Design Freeze (**tests NOT implemented yet**)  
**Framework:** `pytest` + disposable `upi_sentinel_test` **MySQL 8.4 LTS** DB (strict SQL mode).

> **Fixture Notice:** ALL numerical examples below are **100% synthetic and independently constructed**. No real NPCI data fixtures are committed to Git (blocked by `.gitignore`).

---

## 1. Acceptance Test Matrix (13 Core Areas)

| ID | Test Area | Verification Method | Expected Result |
|---|---|---|---|
| `T-01` | **Percentage reconciliation & ambiguous formats** | Mixed declared file (`text '%'` vs. `0.00%` float) + undeclared raw numeric `0.0172` (`General`) | Declared columns parse via `Decimal` (`ROUND_HALF_UP`); undeclared ambiguous cell **blocks/quarantines entire file**; `|A+BD+TD-1| > 0.0002` logged. |
| `T-02` | **Duplicate members & alias collisions** | (a) Two spellings (`'Bank Alpha\xa0'`, `'BANK ALPHA'`) in same month; (b) `Successor_Bank` vs. `Successor_Bank (Erstwhile Predecessor_Bank)` fictional pair | (a) Caught post-alias as `REJECT`; (b) flagged for review — **never silently summed**. |
| `T-03` | **Missing calendar months** | Fictional `2099-04`, `2099-05 [MISSING]`, `2099-06` | `MoM` for `2099-06` = **`NULL`**; `S5`/`S6` ineligible if gap inside lookback. |
| `T-04` | **Member entry & exit** | Eligible member exits Top-50 in `t`; new entrant enters Top-50 in `t` | Exit = `outcome_observable=0`, `NULL` failures (NOT `0`), no backfilling; entrant counted in `entrant_burden_share` only. |
| `T-05` | **Deterministic tie-breaking** | `S6` tie on `P(6) = 4` between two fictional banks | Winner determined by **`6-mo mean TD gap vs. peer ↓`**, then `member_id ↑`; `tie_broken_flag = 1`. |
| `T-06` | **Revised monthly file replacement** | Load v1 (`SHA_A`), then valid revised v2 (`SHA_B`) for same `(role, period)` | Old version flips `is_active=0, SUPERSEDED` (hash retained!); v2 flips `is_active=1`; failed v3 rolls back cleanly leaving v2 active! |
| `T-07` | **ETL rerun idempotency** | Run ETL twice on identical fixture folder | Identical row counts, sums, and `vw_dq_summary` reconciliation (`ACCEPTED+CONSOLIDATED+EXCLUDED+REJECTED == source_rows`). |
| `T-08` | **Data leakage prevention** | Perturb target month `t` TD% from `0.01` to `0.50` | `bt_selections` chosen for month `t` are **100% identical** (also verify `pub_lag_months = 2` ignores `t-1`!). |
| `T-09` | **Zero denominators & missing outcomes** | (a) All banks `TD <= B` (total excess = `0`); (b) `0` of `K` picks observable in `t` | Coverage & Precision return SQL **`NULL`** (never `0` or `#DIV/0!`). |
| `T-10` | **Hand-calculated analytical fixtures** | Fictional Fixtures A–C below (§2) | Match `Decimal` hand math to `1e-9` (`HINDSIGHT`, `RANDOM_REF`, Precision bounds, `Turnover`, `Overlap`). |
| `T-11` | **Reproducibility from empty DB** | Fresh empty MySQL 8.4 LTS DB -> DDL -> seed `dim_calendar`/`dim_member` -> ETL -> views -> backtest -> `pytest` | Clean zero-error pass; all constraints (`CHECK`, `UNIQUE uq_bt_sel_member`, `uq_bt_sel_rank`, `uq_active_role_period`) enforced. |
| `T-12` | **Git exclusion & publication safety** | Inspect `git status` / `git ls-files` after setup | Zero files from `data/`, `*.xlsx`, `*.csv`, `*.pbix`, `dumps/`, `.env`, `tests/fixtures/npci_*` tracked. |
| `T-13` | **SQL & Power BI metric parity** | Compare Power BI DAX measures against `vw_bt_eval_summary` & `vw_remitter_monthly_enriched` | Match within display rounding (`±0.01 pp` / `±0.01 Mn`). |

---

## 2. Hand-Calculated Synthetic Fixtures (100% Fictional — NOT NPCI Data!)

### Fixture A — Core Metrics, Excess Burden & Hindsight Ceiling (`2099-01`)
- **Alpha:** `V=100`, `TD=0.005` → `F=0.50`; **Beta:** `V=50`, `TD=0.010` → `F=0.50`; **Gamma:** `V=50`, `TD=0.012` → `F=0.60`.
- `ΣV=200`, `ΣF=1.60` → **$B = 1.60/200 = 0.0080$ (`0.80%`)**.
- Excess $E$: Alpha `0.00`, Beta `0.10`, Gamma `0.20` (`ΣE = 0.30`).
- `HINDSIGHT` (`K=1`): **Gamma** (`0.20/0.30 = 0.6667`).

### Fixture B — Precision Bounds & Random Reference (`2099-02`, `K=2`, Eligible Pool `|E_{t-1}| = 4`)
- Observed `2099-02`: Total `E = 4.00`, Eligible subset `E = 3.00`, Entrant `E = 1.00`.
- Strategy picks `{Beta, Delta}`: `Beta` observable (`E = 1.50`, Hit); `Delta` **exited Top-50** (`outcome_observable = 0`).
- **Expected:**
  - `Obs Excess Coverage` = `1.50 / 4.00 = 0.375` | `Elig-Only` = `1.50 / 3.00 = 0.500` | `Entrant Share` = `1.00 / 4.00 = 0.250`.
  - `Observability` = `1 / 2 = 0.500`.
  - `Precision @ 2`: **Obs** = `1 / 1 = 1.000`; **Lower Bound** = `1 / 2 = 0.500`; **Upper Bound** = `(1 + 1) / 2 = 1.000`.
  - `RANDOM_REF` expected coverage = `(2 / 4) × (3.00 / 4.00) = 0.375`.

### Fixture C — `S6` Tie-Breaking (`6`-Month Window)
- **Bank X:** `P(6) = 4`, mean TD gap = `+0.0040` (`+0.40 pp`).
- **Bank Y:** `P(6) = 4`, mean TD gap = `+0.0015` (`+0.15 pp`).
- **Expected:** **Bank X wins** (`tie_broken_flag = 1`), regardless of `E_{t-1}`!
