# Power BI Dashboard Specification — 5-Page Portfolio Report (`Phase 7A — Task 024`)

**Report Title:** *UPI Sentinel — Evidence-Based Bank Reliability & Watchlist Intelligence*  
**Theme:** Clean corporate slate/navy palette (`#0F172A` navy text, `#1E3A5F` primary, `#0D9488` `S5` teal, `#2563EB` `S3` blue, `#D97706` `S4` baseline amber, `#94A3B8` muted controls/missing gaps). Neutral white/light-gray canvas (`#F8FAFC`).  
**Persistent Footer Scope Notice (every page):** *"Filtered, verified NPCI Top-50 Remitter subset (33/35 months; missing 2026-05 & 2026-09) — NOT the complete UPI ecosystem. Attempt-level estimates; monitoring priorities do not claim causal failure prevention."*

---

## Page 1 — Executive Overview
- **Goal:** 30-second briefing for payment ops leadership.
- **Slicers:** Date range (`Dim_Calendar`), Bank scope badge (fixed `BANKS_ONLY` on primary KPIs).
- **KPI Cards (4):** Subset Volume (`634.6B` / `634,650 Mn` attempts) | Weighted TD% (latest vs `2024-01`) | Est. TD Burden (`2,571.8 Mn`) | Primary Coverage: `S5` `52.3%` vs `S4` `42.6%` (`S3` `51.9%`, `Random` `10.7%`).
- **Visuals:**
  - Dual-line trend: Monthly Volume (`Mn`) vs Weighted TD% (explicit blank gaps at **`2026-05` & `2026-09`**, dashed connector OFF!).
  - Horizontal bar chart: Primary `S1–S6` Equal-Month Mean Obs. Excess Coverage (`@K=5`) with constant vertical reference lines for `Random (10.7%)`, `S4 (42.6%)`, and `Hindsight Eligible (74.3%)`.
  - Callout box: 3 concise headline takeaways (`0/10` rate-vs-burden overlap; `S5/S3` near-tie; `SA-5` vacuous).

## Page 2 — Bank Reliability Intelligence
- **Goal:** Rate vs. burden insight & peer dispersion.
- **Slicers:** Calendar month (`Dim_Calendar`), Member Type (`COMMERCIAL_BANK`, `PAYMENT_BANK`, `SFB`, `RRB`, `COOP`).
- **Visuals:**
  - Scatter plot: `Weighted TD%` (x-axis) vs `Total Volume (Mn)` (y-axis, log scale toggle), bubble size = `Est. Excess TD Burden (Mn)` — visually proves high-rate ≠ high-burden!
  - Dual-rank table: `canonical_name`, `months_observed`, `Volume (Mn)`, `Weighted TD%`, `TD Burden (Mn)`, `Excess Burden (Mn)`, `TD Rate Rank`, `Burden Rank`.
  - Stacked bar / Pareto: Top-3 / Top-5 / Top-10 historical concentration curve (`43.9% / 53.5% / 71.7%` TD burden).
  - Persistence distribution bar chart (`16` persistent, `26` intermittent, `8` isolated spike, `6` `<6` mo, `2` always ≤ bench).

## Page 3 — Watchlist Strategy Lab *(DEFAULT: `PRIMARY_22M_LAG1`, `K=5`, `lag=1`, `BANKS_ONLY`)*
- **Goal:** Interactive comparison of `S1`–`S6` under identical review capacity.
- **Slicers:** `Dim_Run[run_label]` (**Single-Select, Required, Default `PRIMARY_22M_LAG1`**), `Dim_Strategy` (multi-select for time-series drilldown).
- **Visuals:**
  - Headline KPI Matrix (`S1–S6`): `Obs. Excess Cov. Mean` | `Elig.-Only Cov.` | `TD Cov.` | **`Observability`** *(always shown beside coverage!)* | `Precision Obs (TD > B_t)` | `[Lower, Upper]` Bounds | `Turnover` | `Delta vs S4 (pp)`.
  - Monthly time-series line chart: `Obs. Excess Coverage` by target month vs `Hindsight Eligible` & `Random Ref` (show `2025-05` RRB exit annotation!).
  - Scatter trade-off: `Turnover Mean` (x) vs `Obs. Excess Cov. Mean` (y) — highlights `S5` (`23.8%` churn, `52.3%` cov) vs `S3` (`45.7%`, `51.9%`) vs `S4` (`61.9%`, `42.6%`).
  - Selection Drilldown Table (`Fact_BT_Selections`): shows actual `target_month`, `decision_month`, `rank`, `canonical_name`, `selection_score`, `tie_broken_flag`, `outcome_observable`, and nullable outcomes (blanks stay blank, never `0`!).

## Page 4 — Sensitivity & Stability
- **Goal:** Prove findings aren't fragile or cherry-picked — without hiding where `S3` beats `S5`!
- **Slicers:** `Dim_Run[run_label]` (multi-select permitted **only** on matrix rows grouped by `run_label`!).
- **Visuals:**
  - Grouped matrix (`8` official runs × `S1–S6`): `Obs. Excess Cov. Mean` — clearly highlights `SA3_LAG2_JUN2026_STANDALONE` (`is_standalone_jun2026 = 1`, `n=1` single descriptive observation!) and labels **`SA5_ROUND_2DP_PCT` = `VACUOUS_NO_PRECISION_DIFFERENCE` (`0` rows modified)**.
  - Stability-halves clustered bar (`H1: 2024-07..2025-05` vs `H2: 2025-06..2026-04`) for `PRIMARY_22M_LAG1`.
  - Paired `S5 − S3` monthly difference waterfall/column chart (`+0.39 pp` mean, `14W-1T-7L`, `[-40.3, +42.4] pp`).

## Page 5 — Data Quality & Methodology
- **Goal:** Audit trail, transparency, and limitations for recruiters / technical reviewers.
- **Visuals:**
  - 35-month coverage heatmap (`Fact_Monthly_Coverage`): clearly flags **`2026-05` & `2026-09` (`MISSING_REPORT`)** and observed bank counts (`44–49`/mo).
  - DQ & Exclusion Summary table (`Fact_DQ_Summary`, `706` total events: `639` transformation + `67` identity exclusions — `60` `APPROVED` post-amalgamation `NULL`s vs `5` `UNRESOLVED_IDENTITY` vs `2` simultaneous legal banks!).
  - Concise methodology & disclaimers card: `1.1-frozen`, `RETROSPECTIVE_RELEASE_INTEGRITY_LOCK`, `SA-6` = eligible-only metric view, verified source outlier retained un-winsorized (empirical magnitude withheld from public docs).

**Interaction Restrictions:**
- Disable cross-filtering from `Dim_Run` on Pages 1 & 2 (EDA views stay pure historical bank data).
- On Page 3, `Dim_Run` is **Single-Select** so KPIs can never silently average different `K` / `lag` / `scope` runs together!
- Show explicit tooltip warning on `target_month_label = 2026-06` (`SA3_LAG2_JUN2026_STANDALONE`: 1-month descriptive only).
