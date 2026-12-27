# ANALYTICAL_METHODOLOGY.md — Frozen Primary & Secondary Methodology

**Project:** UPI Sentinel — Evidence-Based Bank Reliability & Watchlist Intelligence  
**Phase:** Phase 1.1 Final Design Freeze (`Task 008`) — **Pre-Specified Before Any Outcome Calculations**

---

## 1. Frozen Primary Methodology (`[FROZEN]` — `DEC-028`)

| Dimension | Frozen Primary Rule |
|---|---|
| **Primary Population** | **Verified banks (`is_bank = 1`), including Payments Banks** (excludes non-bank PPI wallets). |
| **Primary Evaluation Period** | **`July 2024 – April 2026` (`22` consecutive target months)**, subject to final post-cleaning eligibility verification. |
| **Primary Monitoring Capacity** | **`K = 5`** members reviewed per month. |
| **Primary Peer Benchmark ($B_t$)** | **Monthly volume-weighted TD rate** across the primary observed population: $B_t = \frac{\sum_{m \in \mathcal{U}_t^{bank}} V_{m,t} \cdot TD_{m,t}}{\sum_{m \in \mathcal{U}_t^{bank}} V_{m,t}}$. |
| **Primary Evaluation Metric** | **Observed Excess Technical Failure Burden Coverage (`@ K = 5`)** across all observed target-month primary banks. |
| **Principal Baseline Strategy** | **`S4`** (preceding-month excess failure count). |
| **Simple Control Strategy** | **`S1`** (preceding-month volume). |
| **Validation Procedure** | **Pre-specified full common window (`22` months)** — **NO 11/11 selection-holdout tuning procedure!** Chronological halves (`2024-07..2025-05` & `2025-06..2026-04`) reported **strictly as a stability check**. |

> **Critical Disclaimers:** Estimated failure counts ($F = V \times TD$) are **attempt-level estimates** — NOT unique affected customers, retry-deduplicated incidents, or financial losses. Identifying future burden does **not** prove interventions would prevent failures. `TD` bundles bank-side and NPCI-side technical causes.

---

## 2. Six Watchlist Strategies & Common Eligibility Rules

**Common Candidate Eligibility (ALL 6 Strategies, Primary Comparison):**
- Defined **strictly at decision cutoff ($\le t - 1$)** for target month $t$: member must have `is_bank = 1` AND **6 consecutive calendar months (`t-6` through `t-1`) of valid observed Remitter history**.
- **No future-membership filter:** Never exclude a candidate because it disappears from month $t$'s Top-50 list!
- **No backfilling:** Never substitute rank `K+1` when a selected member is unobservable in month $t$!

| Code | Strategy | Score (Using Strictly $\le t - 1$) |
|---|---|---|
| **S1** | Simple Control — Volume | $V_{m,t-1}$ |
| **S2** | TD Rate | $TD_{m,t-1}$ |
| **S3** | Estimated Technical Failure Count | $F_{m,t-1} = V_{m,t-1} \cdot TD_{m,t-1}$ |
| **S4** | **Principal Baseline — Excess Failure Count** | $E_{m,t-1} = V_{m,t-1} \cdot \max(0,\, TD_{m,t-1} - B_{t-1})$ |
| **S5** | 3-Month Rolling Excess Failure Count | $\sum_{j=1}^{3} E_{m,t-j}$ |
| **S6** | 6-Month Persistent Underperformance | $P^{(6)}_{m,t} = \sum_{j=1}^{6} \mathbb{I}(TD_{m,t-j} > B_{t-j})$ |

**Tie-Breaking Rules (Deterministic):**
- **For `S1`–`S5`:** `Primary Score ↓`, `E_{t-1} ↓`, `F_{t-1} ↓`, `V_{t-1} ↓`, `member_id ↑` (or documented alphabetical `canonical_name ↑`).
- **For `S6` (Updated per Claude Audit!):** `Persistence Count P(6) ↓`, **`6-Month Mean TD Rate Gap` $\frac{1}{6}\sum_{j=1}^{6}(TD_{m,t-j} - B_{t-j})$ ↓**, `member_id ↑` / `canonical_name ↑`. *(Removes the `E_{t-1}` tie-breaker that risked collapsing `S6` into `S4`!)*
- **Mandatory transparency:** Report the **proportion of `S6` selections affected by tie-breaking** (`s6_tie_break_share`).

**Pre-Outcome Structural Diagnostic:**
- Calculate **pairwise watchlist overlap** ($\frac{|W_t^{(A,K)} \cap W_t^{(B,K)}|}{K}$ averaged across evaluation months) **BEFORE** evaluating target-month outcomes!

---

## 3. Reference Baselines & Complete Metric Definitions

**Every ratio returns SQL `NULL` when its denominator is `0`!** Missing selected-member outcomes remain `outcome_observable = 0` (`NULL`), **never** zero failures. Let $\mathcal{U}_t$ = all observed target-month primary banks; $\mathcal{E}_t \subseteq \mathcal{U}_t$ = eligible subset; $W_t$ = selected `K` members; $\mathcal{O}_t = W_t \cap \mathcal{U}_t$.

1. **Observed Excess Failure Coverage *(Primary)*:** $\frac{\sum_{m \in \mathcal{O}_t} E_{m,t}}{\sum_{m \in \mathcal{U}_t} E_{m,t}}$. *(Captures only **published observed Top-50 burden**, NOT unknown total ecosystem burden!)*
2. **Eligible-Only Excess Failure Coverage:** $\frac{\sum_{m \in \mathcal{O}_t} E_{m,t}}{\sum_{m \in \mathcal{E}_t} E_{m,t}}$. *(Isolates ranking quality from unselectable new entrants.)*
3. **Observed Technical Failure Coverage:** $\frac{\sum_{m \in \mathcal{O}_t} F_{m,t}}{\sum_{m \in \mathcal{U}_t} F_{m,t}}$.
4. **Precision @ K (Observed + Conservative Missing-Selection Bounds):**
   - Observed: $\frac{\text{Hits in } \mathcal{O}_t}{|\mathcal{O}_t|}$ where Hit = $TD_{m,t} > B_t$ *(or `NULL` if $|\mathcal{O}_t|=0$)*.
   - **Conservative Lower Bound (all unobservable picks assumed misses):** $\frac{\text{Hits in } \mathcal{O}_t}{K}$.
   - **Conservative Upper Bound (all unobservable picks assumed hits):** $\frac{\text{Hits in } \mathcal{O}_t + (K - |\mathcal{O}_t|)}{K}$.
   - *(Measures **target-month above-benchmark status** (`TD_{m,t} > B_t`) among observed selections, NOT Top-K excess-burden rank overlap; never implies the true status of unobserved members is known!)*
5. **Selection Outcome Observability:** $\frac{|\mathcal{O}_t|}{K}$.
6. **Consecutive-Month Watchlist Turnover:** $\frac{|W_t \setminus W_{t-1}|}{K}$ (computed only between consecutive target months!).
7. **Entrant & Ineligible Burden Share:** $\frac{\sum_{m \in \mathcal{U}_t \setminus \mathcal{E}_t} E_{m,t}}{\sum_{m \in \mathcal{U}_t} E_{m,t}}$ (and matching `F` share).
8. **Observed Hindsight Top-K Ceiling (`HINDSIGHT`):** Oracle upper bound picking the `K` observed members in $\mathcal{U}_t$ with highest actual $E_{m,t}$ (shows maximum achievable coverage!).
9. **Random-Selection Reference (`RANDOM_REF`):** Exact analytical expectation over the **same eligible pool** $\mathcal{E}_{t-1}$: expected coverage = $\frac{K}{|\mathcal{E}_{t-1}|} \times \frac{\sum_{m \in \mathcal{E}_t} E_{m,t}}{\sum_{m \in \mathcal{U}_t} E_{m,t}}$ *(plus optional reproducible Monte Carlo check using fixed `random_seed` in `bt_runs`)*.

---

## 4. Pre-Specified Sensitivity Analyses (`[SECONDARY]` — Never Alters Primary Rules!)

| ID | Sensitivity Check | Specification & Independent Calendar Window |
|---|---|---|
| `SA-1` | **Alternative Capacities** | `K = 3` and `K = 10` on same primary window (`2024-07..2026-04`, `22` mo). |
| `SA-2` | **All Payment Members** | Include non-bank PPI wallets (`is_bank IN (0,1)`). Recompute $B_t$ across all observed members. |
| `SA-3` | **2-Month Publication Lag** | Decision uses data strictly `<= t - 2` (models real-world NPCI publishing delay!). **6-mo window (`t-7..t-2`):** valid inside Streak A (`2024-01..2026-04`) = **`21` consecutive months (`2024-08..2026-04`)**, **PLUS `June 2026` (`2026-06`)** is potentially eligible using `2025-11..2026-04` (`t-7..t-2`)! *(Reconciled per Task 009 Part G: report any expanded 22-month lag-2 result **separately** from the paired common-period comparison!)* |
| `SA-4` | **Alternative Peer Benchmark** | Monthly **median TD rate** among observed primary banks instead of volume-weighted mean. |
| `SA-5` | **Common Rounding Precision** | Round all `2025`–`2026` float rates to **2 decimal `%` places** (`0.0001`) to test sensitivity to `2024`'s text rounding. |
| `SA-6` | **Eligible-Only Burden Denominator** | Compare strategies using `eligible_only_excess_coverage` to separate ranking skill from Top-50 churn. |

**Disposition of Shorter-History `S1`–`S4` Months:**
- **`Feb–Jun 2024` (5 mo):** **Excluded** from the primary `S1`–`S6` comparison (cannot satisfy the 6-month consecutive eligibility rule!). May be reported in a **clearly separated descriptive `S1`–`S4` supplemental appendix** only.
- **`Jul 2026`, `Aug 2026`, `Nov 2026` (3 mo):** **Excluded** from primary comparison (`2026-05` & `2026-09` missing gaps break 6-mo windows); kept strictly separated in `EXTRA_S1_S4` supplemental view only.
- **No retrospective tuning:** Secondary/sensitivity outcomes may **never** be used to change the frozen primary rules.

**Phase 2 Clarifications Recorded (Deferred to Analytical Implementation — Task 009 Part G):**
1. **`SA-3` Two-Month Lag & `June 2026`:** At `lag = 2`, target month `2026-06` uses information strictly through `2026-04` (`t-7..t-2 = 2025-11..2026-04`, all consecutively observed!). Reconcile this extra eligible month against the 21-month (`2024-08..2026-04`) Streak A window before running `SA-3`, and report any expanded 22-month set **separately** from paired common-period comparisons.
2. **`July 2024` simultaneous post-amalgamation legacy/successor labels:** Do **not** automatically treat these two rows as two distinct eligible banks **or** aggregate them without justification. Preserve both source rows; resolve their analytical identities via documented evidence (e.g., official RBI/NPCI merger filings) or explicitly exclude the uncertain observations from the relevant primary analysis.
- **Small sample caution:** `22` monthly observations (`11` per chronological stability half) are autocorrelated — lead with descriptive summaries (mean, median, IQR, wins vs. `S4`); optional SciPy tests remain exploratory only.
