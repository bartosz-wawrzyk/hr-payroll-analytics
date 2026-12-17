# KPI Definitions

Single source of truth. DAX measures, SQL views and Python tests must all match this document.

## 1. Global conventions

| Topic | Rule |
|-------|------|
| Active employee on date D | `hire_date <= D` AND (`termination_date IS NULL` OR `termination_date >= D`). Last working day counts as active. |
| Employees on leave | Annual, sick, parental and unpaid leave **remain active** (employment relationship continues). |
| Snapshot date for a month | Last calendar day of the month. |
| FTE | Contract FTE of an active employee (e.g. 1.0, 0.75, 0.5). |
| Average FTE (month) | Σ over active days (FTE × 1) / calendar days in month. Computed in ETL, stored in `FactEmployment.avg_fte`. Handles partial months. |
| Gross pay | base salary + bonuses + allowances + overtime pay. |
| Employer cost | gross × employer contribution rate (parameter, default 20.48%), rounded to 0.01 PLN per employee-month in `FactPayroll` (ADR-015). |
| Total payroll cost | gross + employer cost. |
| Scheduled hours | working days in month × 8 × avg FTE. |
| Zero denominator | Measure returns BLANK, never 0 and never an error. |
| Incomplete period | Comparisons (MoM, YoY) are made on equal periods only (YTD vs. prior-year YTD). Current partial month is excluded from the data model by the ETL cutoff date. |
| Percentages | Stored as ratios (0.05), formatted as % in the report. |
| Sign of variance | Positive = actual above plan (overspend). |

## 1a. Parameters (single source: `config/parameters.yml`)

| Parameter | Default | Basis |
|-----------|---------|-------|
| `employer_contribution_rate` | **0.2048** | Employer ZUS: pension 9.76% + disability 6.50% + accident 1.67% + Labour Fund 2.45% + FGŚP 0.10% |
| `standard_daily_hours` | 8 | Full-time working day |
| `data_start_date` | 2022-01-01 | First day of the analysis window |
| `data_cutoff_date` | 2026-11-30 | Last closed month. Nothing after this date enters the model. 59 months: 2022–2025 full years + 2026 YTD (11 months) |

Rules that keep the parameter consistent:
- The rate is applied **once, in the ETL**, and stored in `FactPayroll.employer_cost`. DAX never recomputes it.
- The generator uses the same parameter file to build the budget, so plan and actual use the same cost definition.
- Accident rate 1.67% is the default rate; in reality it depends on the employer's risk category. The fictional company is assumed to use the default.
- ZUS annual contribution cap is ignored. This is exact only if no employee reaches the cap: position bands are limited by a static worst-case check (`src/generator/checks.py`) and the generator asserts it for every employee-year (see `04_source_data_spec.md`, compensation).

## 2. KPI table

| KPI | Formula | Notes |
|-----|---------|-------|
| **Headcount** | COUNT DISTINCT active employees at snapshot date | Period selection → last day of selected period. |
| **FTE** | Σ FTE of active employees at snapshot date | |
| **Total Payroll Cost** | Σ (gross + employer cost) in period | |
| **Average Salary** | Σ gross / COUNT(employee-months with payment) | Mean per employee-month. Not FTE-adjusted. |
| **Median Salary** | Median of gross per employee-month in period | Not FTE-adjusted. Base-salary median reported separately in the notebook. |
| **Turnover Rate** | leavers in period / average headcount × 100% | Average headcount = (headcount at period start + headcount at period end) / 2. Primary KPI: **rolling 12 months**. Monthly value shown but never annualized by ×12. Voluntary / involuntary computed with the same denominator. |
| **Absence Rate (unplanned)** | unplanned absence hours / scheduled hours | Unplanned = sick leave, unexcused, other unplanned. |
| **Absence Rate (total)** | all absence hours / scheduled hours | Includes annual and parental leave. Shown only as secondary. |
| **Overtime Rate** | overtime hours / total worked hours | Worked hours = regular + overtime. Absence hours excluded. |
| **Overtime Hours** | Σ overtime hours | |
| **Payroll Cost per FTE** | total payroll cost / average FTE in period | Average FTE over a multi-month period = mean of monthly `avg_fte`. |
| **Budget Variance** | actual total cost − budget | Department × location × month grain. Subject to all rules in section 5. |
| **Budget Variance %** | variance / budget × 100% | BLANK when budget = 0 or variance is BLANK. |
| **MoM Growth** | (current − previous month) / previous month | |
| **YoY Growth** | (current − same period prior year) / same period prior year | |

## 3. Payroll cost bridge (answers business question 1)

Total cost = Avg FTE × Cost per FTE. Between period 0 (prior) and period 1 (current):

- **Volume effect** = (FTE₁ − FTE₀) × CostPerFTE₀
- **Rate effect** = (CostPerFTE₁ − CostPerFTE₀) × FTE₁
- Volume + Rate = ΔCost exactly (no residual).

The rate effect is further split by component (base, bonus, allowances, overtime, employer cost), each as Δ(component per FTE) × FTE₁.

**Limitation:** workforce mix (e.g. more senior staff) is inside the rate effect. It is not separated in v1.

## 4. Control example (hand-calculated; used by KPI tests)

Period: January 2024 (31 days, 22 working days → 176 scheduled hours per 1.0 FTE). Employer rate 20.48%.

| Employee | FTE | Status in January | Gross (PLN) |
|----------|-----|-------------------|-------------|
| A | 1.0 | active all month | 8,000 |
| B | 0.5 | active all month | 4,000 |
| C | 1.0 | voluntary leaver, last day 15 Jan (active 15 days) | 3,000 |
| D | 1.0 | hired 16 Jan (active 16 days) | 3,000 |

Additional inputs: unplanned absence 22 h, annual leave 40 h, overtime 20 h, budget 20,000 PLN. Prior month (Dec 2023): total cost 19,000 PLN, avg FTE 2.4. Headcount 31 Dec = 3 (A, B, C).

| KPI | Calculation | Expected |
|-----|-------------|----------|
| Headcount (31 Jan) | A, B, D | **3** |
| FTE (31 Jan) | 1.0 + 0.5 + 1.0 | **2.5** |
| Avg FTE (Jan) | 1.0 + 0.5 + 15/31 + 16/31 | **2.5** |
| Gross | 8,000 + 4,000 + 3,000 + 3,000 | **18,000** |
| Employer cost | 18,000 × 20.48% | **3,686.40** |
| Total Payroll Cost | 18,000 + 3,686.40 | **21,686.40** |
| Average Salary | 18,000 / 4 | **4,500** |
| Median Salary | median(3,000; 3,000; 4,000; 8,000) | **3,500** |
| Turnover (monthly) | 1 / ((3 + 3) / 2) | **33.33%** |
| Cost per FTE | 21,686.40 / 2.5 | **8,674.56** |
| Scheduled hours | 176 × 2.5 (simplified for the example) | **440** |
| Absence Rate (unplanned) | 22 / 440 | **5.00%** |
| Absence Rate (total) | (22 + 40) / 440 | **14.09%** |
| Worked hours | 440 − 62 + 20 | **398** |
| Overtime Rate | 20 / 398 | **5.03%** |
| Budget Variance | 21,686.40 − 20,000 | **+1,686.40** |
| Budget Variance % | 1,686.40 / 20,000 | **+8.43%** |
| MoM Growth | (21,686.40 − 19,000) / 19,000 | **+14.14%** |
| Bridge: volume | (2.5 − 2.4) × (19,000 / 2.4) | **+791.67** |
| Bridge: rate | (8,674.56 − 7,916.67) × 2.5 | **+1,894.73** |
| Bridge check | 791.67 + 1,894.73 | **2,686.40 = ΔCost** ✔ |

Edge-case tests to add: zero budget, zero headcount, employee hired and terminated in the same month, employee on unpaid leave all month, filter with no rows.

## 5. Budget integrity rules (no false variances)

Budget exists at **department × location × month** grain. A variance is shown only when plan and actual are comparable. Otherwise the measure returns BLANK.

| # | Rule | Why |
|---|------|-----|
| B1 | Budget and actual use the same cost definition: total payroll cost (gross + employer cost), same `employer_contribution_rate`. | Different bases create a permanent fake variance. |
| B2 | If any dimension outside {Date, Department, Location} is filtered (position, contract type, employee attributes), budget, variance and variance % return BLANK. | Budget cannot be split below its grain. Showing the full budget against a filtered actual is a false underspend. |
| B3 | Budget includes only months up to `data_cutoff_date`. Full-year budget is a separate measure used only by the forecast. | Full-year budget vs. YTD actual is a false underspend. |
| B4 | Actual cost in a department/location/month with no budget row is not given a variance. It is reported as **unbudgeted cost** and flagged in data quality. | Variance against zero is meaningless. |
| B5 | Budget for month M follows the organizational structure valid in month M. After a reorganization, budget rows for later months are keyed to the new departments. | Otherwise moved employees appear as overruns in the new department and underspend in the old one. |
| B6 | Variance sign: positive = overspend. Variance % uses budget as denominator. | One convention across all pages. |
| B7 | Budget variance is never summed from percentages. Aggregates recompute from summed actual and summed budget. | Averaging percentages gives wrong totals. |

Tests (stage 7): filter by position → BLANK; year selection with 11 closed months → budget covers 11 months; department with actual but no budget → BLANK variance and listed as unbudgeted; sum of department variances = company variance.

Planned overruns in the generator are written to the generator's ground-truth log, so the analysis can be verified against known injected overruns.

## 6. Bands (reporting layer)

Categorizations used by several report pages, defined once in SQL (`dwh.itvf_age_band`, `dwh.itvf_tenure_band`, exposed in `rpt.Employment` and `rpt.Termination`, each with a sort-order column). Age and tenure are taken on the last employed day of the month (snapshot) or on the termination date.

| Band | Values (lower bound inclusive) |
|------|--------------------------------|
| Age | < 25 · 25-34 · 35-44 · 45-54 · 55+ |
| Tenure (full months since hire) | < 1 year (< 12) · 1-3 years (12-35) · 3-5 years (36-59) · 5-10 years (60-119) · 10+ years (120+) |

