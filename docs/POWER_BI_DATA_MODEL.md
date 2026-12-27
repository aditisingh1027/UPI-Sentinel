# Power BI Data Model Design (`Phase 7A — Task 024`)

**Connectivity:** MySQL Community Server **`8.4.13` LTS** via **Oracle MySQL Connector/NET `26.10.0`** using dedicated read-only account **`upi_sentinel_ro`** (**Import Mode**, zero direct base-table access, zero credentials embedded in report).  
**Pre-Refresh Guard:** Always run `python -m upi_sentinel.verify_powerbi_views` before refreshing Power BI to confirm live `input_snapshot_sha256` matches persisted `bt_runs`/`bt_selections`.

---

## 1. Imported Views & Model Tables

| Power BI Table | Source | Grain | Rows | Role |
| :--- | :--- | :--- | ---: | :--- |
| `Fact_Bank_Monthly` | `vw_verified_bank_observations` | `(calendar_month_id, member_id)` | 1,543 | Primary bank reliability fact |
| `Fact_All_Member_Monthly` | `vw_verified_all_member_observations` | `(calendar_month_id, member_id)` | 1,583 | Secondary scope fact (Page 4/5 only) |
| `Fact_BT_Eval_Monthly` | `vw_bt_monthly_eval_summary` | `(run_id, strategy_code, k_capacity, target_month_id)` | 924 | Monthly strategy evaluation fact |
| `Fact_BT_References` | `vw_bt_monthly_references` | `(run_id, target_month_id)` | 154 | Monthly denominators, `HINDSIGHT_*` & `RANDOM_REF` |
| `Fact_BT_Selections` | `vw_bt_selections_detail` | `(run_id, strategy_code, k_capacity, target_month_id, member_id)` | 5,016 | Watchlist picks & nullable outcomes |
| `Fact_Monthly_Coverage` | `vw_monthly_source_coverage` | `(calendar_month_id)` | 35 | Complete 35-mo spine incl. missing `2026-05`, `2026-09` |
| `Fact_DQ_Summary` | `vw_dq_and_exclusion_summary` | `(stage, severity, rule_code, ...)` | 13 | Data-quality & exclusion roll-up (`706` events) |
| `Dim_Calendar` *(DAX / `DISTINCT`)* | `Fact_Monthly_Coverage` | `(calendar_month_id)` | 35 | Shared calendar spine (mark as Date Table on `month_start_date`) |
| `Dim_Run` *(Power Query `DISTINCT`)* | `Fact_BT_References` | `(run_id)` | 8 | Run slicer (`run_label`, `scope`, `lag`, `K`, `bench`, `sa5_status`, `is_standalone_jun2026`) |
| `Dim_Strategy` *(static entered table)* | Manual 6-row table | `(strategy_code)` | 6 | `S1`–`S6` labels, sort order, color hex, horizon group |
| `Dim_Member` *(Power Query `DISTINCT`)* | `Fact_All_Member_Monthly` | `(member_id)` | 60 | `canonical_name`, `member_type` |

*(No raw `stg_remitter_raw`, `map_member_alias`, `dq_exceptions` internals, or private CSVs are exposed to Power BI.)*

---

## 2. Star-Schema Relationships (ALL Single-Direction `1 : *`)

```text
Dim_Calendar[calendar_month_id] 1 ──► * Fact_Bank_Monthly[calendar_month_id]
Dim_Calendar[calendar_month_id] 1 ──► * Fact_All_Member_Monthly[calendar_month_id]
Dim_Calendar[calendar_month_id] 1 ──► * Fact_Monthly_Coverage[calendar_month_id]
Dim_Calendar[calendar_month_id] 1 ──► * Fact_BT_References[target_month_id]
Dim_Calendar[calendar_month_id] 1 ──► * Fact_BT_Eval_Monthly[target_month_id]
Dim_Calendar[calendar_month_id] 1 ──► * Fact_BT_Selections[target_month_id]

Dim_Run[run_id]                 1 ──► * Fact_BT_References[run_id]
Dim_Run[run_id]                 1 ──► * Fact_BT_Eval_Monthly[run_id]
Dim_Run[run_id]                 1 ──► * Fact_BT_Selections[run_id]

Dim_Strategy[strategy_code]     1 ──► * Fact_BT_Eval_Monthly[strategy_code]
Dim_Strategy[strategy_code]     1 ──► * Fact_BT_Selections[strategy_code]

Dim_Member[member_id]           1 ──► * Fact_Bank_Monthly[member_id]
Dim_Member[member_id]           1 ──► * Fact_All_Member_Monthly[member_id]
Dim_Member[member_id]           1 ──► * Fact_BT_Selections[member_id]
```

**Anti-Fan-Out Rule (`vw_bt_monthly_references`):**
- `Fact_BT_References` has **NO relationship to `Dim_Strategy`** and **NO direct relationship to `Fact_BT_Eval_Monthly`**! That makes it **structurally impossible** for reference denominators (`total_excess_td_mn`, `HINDSIGHT_*`, `RANDOM_REF`) to be multiplied `6×` across strategies!
- All strategy-vs-reference visuals place `[Obs Excess Cov Mean]`, `[Hindsight Global Mean]`, `[Hindsight Eligible Mean]`, and `[Random Ref Mean]` as separate measures respecting their native grains.

---

## 3. Core DAX Measures & Aggregation Guards

**Single-Run Guard Helper (prevents misleading multi-run blends!):**
```dax
Is Single Run Selected = HASONEVALUE(Dim_Run[run_id])

Selected Run Label =
IF([Is Single Run Selected], SELECTEDVALUE(Dim_Run[run_label]), "SELECT ONE RUN")
```
*(All backtest KPI cards and strategy comparison charts MUST wrap outputs in `IF([Is Single Run Selected], ..., BLANK())` — forcing clean single-run selection via single-select slicer!)*

**Equal-Month Mean vs. Pooled Coverage (CRITICAL!):**
```dax
-- PRIMARY: Equal-month mean of monthly ratios (matches frozen methodology!)
Obs Excess Cov Mean =
IF(
    [Is Single Run Selected],
    AVERAGEX(
        VALUES(Fact_BT_Eval_Monthly[target_month_id]),
        CALCULATE(AVERAGE(Fact_BT_Eval_Monthly[obs_excess_coverage]))
    )
)

-- SEPARATE LABELLED DIAGNOSTIC ONLY: Pooled burden ratio (bigger months weigh more!)
Obs Excess Cov Pooled (Diag) =
IF(
    [Is Single Run Selected],
    DIVIDE(
        SUM(Fact_BT_Eval_Monthly[selected_excess_mn]),
        SUM(Fact_BT_Eval_Monthly[total_excess_td_mn])
    )
)

-- Reference baselines (safe from 6x strategy fan-out!)
Hindsight Global Mean =
IF([Is Single Run Selected], AVERAGE(Fact_BT_References[hindsight_global_obs_excess_cov]))

Hindsight Eligible Mean =
IF([Is Single Run Selected], AVERAGE(Fact_BT_References[hindsight_eligible_obs_excess_cov]))

Random Ref Mean =
IF([Is Single Run Selected], AVERAGE(Fact_BT_References[random_ref_obs_excess_cov]))

-- Paired delta vs S4 baseline
Delta vs S4 (pp) =
VAR cur_cov = [Obs Excess Cov Mean]
VAR s4_cov = CALCULATE([Obs Excess Cov Mean], REMOVEFILTERS(Dim_Strategy), Dim_Strategy[strategy_code] = "S4")
RETURN IF(NOT ISBLANK(cur_cov) && NOT ISBLANK(s4_cov), (cur_cov - s4_cov) * 100)

-- Precision (target-month TD > B_t among observed picks!) + conservative bounds
Precision Obs Mean = IF([Is Single Run Selected], AVERAGE(Fact_BT_Eval_Monthly[precision_obs]))
Precision Lower Mean = IF([Is Single Run Selected], AVERAGE(Fact_BT_Eval_Monthly[precision_lower]))
Precision Upper Mean = IF([Is Single Run Selected], AVERAGE(Fact_BT_Eval_Monthly[precision_upper]))
Observability Mean = IF([Is Single Run Selected], AVERAGE(Fact_BT_Eval_Monthly[observability]))
Turnover Mean = IF([Is Single Run Selected], AVERAGE(Fact_BT_Eval_Monthly[turnover]))

-- Bank reliability (Page 1 & 2, respects Dim_Calendar gap!)
Subset Volume (Mn) = SUM(Fact_Bank_Monthly[total_volume_mn])
Weighted TD % =
DIVIDE(
    SUMX(Fact_Bank_Monthly, Fact_Bank_Monthly[total_volume_mn] * Fact_Bank_Monthly[td_rate]),
    SUM(Fact_Bank_Monthly[total_volume_mn])
) * 100
Est TD Burden (Mn) =
SUMX(Fact_Bank_Monthly, Fact_Bank_Monthly[total_volume_mn] * Fact_Bank_Monthly[td_rate])
```

**Units Quick Reference:** Volumes & burdens = millions of payment attempts (`Mn`) | Rates & coverages = `%` (`0–100`) | Gaps & deltas = percentage points (`pp`).  
**Default Slicer:** `Dim_Run[run_label] = "PRIMARY_22M_LAG1"` (Single-select, required).
