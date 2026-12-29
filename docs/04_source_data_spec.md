# Source Data Specification

Defines what the generator exports (the "source systems"), the rules it simulates, and the defects it injects. Statutory values (minimum wage, ZUS cap, public holidays) live in `config/statutory.yml`, verified against ZUS, Monitor Polski and labour-law sources in December 2026.

## 1. Source systems and export conventions

| System | Files | Incremental key |
|--------|-------|-----------------|
| HRIS | locations, departments, positions, employees, employment, salary_history, terminations | `modified_at` |
| Payroll | payroll | `pay_month`, `modified_at` (late corrections) |
| Time & attendance | attendance, absences | attendance: `work_date`; absences: `modified_at` |
| Finance | budget | `budget_month`, `modified_at` |
| Master calendar | calendar | full reload |

Format: UTF-8 without BOM, comma separated, header row, LF line endings, dates `YYYY-MM-DD`, decimal point, booleans as `1`/`0`, empty string = NULL, all IDs are strings.
Employer contributions are **not** in the payroll export. The ETL derives them from `employer_contribution_rate` (see `02_kpi_definitions.md`).
No names or other direct personal identifiers are generated.

## 2. File schemas

Bold = business key.

| File | Grain | Columns |
|------|-------|---------|
| locations.csv | location | **location_id**, city, is_headquarters |
| departments.csv | department | **department_id**, department_code, department_name, valid_from, valid_to, modified_at |
| positions.csv | position | **position_id**, position_name, grade (1–8), band_min, band_max (2022 price level), modified_at |
| employees.csv | employee | **employee_id**, birth_date, hire_date, modified_at |
| employment.csv | employee × change | **employee_id, valid_from**, valid_to (inclusive, NULL = current), department_id, position_id, location_id, contract_type, fte, change_reason, modified_at |
| salary_history.csv | employee × change | **employee_id, effective_date**, monthly_rate_fte1, change_reason, modified_at |
| terminations.csv | employee | **employee_id**, termination_date (last day of employment), termination_type, reason_code, modified_at |
| payroll.csv | employee × month | **employee_id, pay_month** (1st of month), base_salary, bonus, allowances, overtime_pay, gross_total, modified_at |
| attendance.csv | employee × worked day | **employee_id, work_date**, regular_hours, overtime_hours |
| absences.csv | absence event | **absence_id**, employee_id, absence_type, start_date, end_date, modified_at |
| budget.csv | department × location × month | **department_id, location_id, budget_month**, planned_cost, modified_at |
| calendar.csv | date | **date**, year, quarter, month, month_name, iso_week, day_of_week, is_weekend, is_holiday, holiday_name, is_working_day |

### Enumerations

| Field | Values |
|-------|--------|
| contract_type | PERMANENT, FIXED_TERM, PROBATION |
| fte | 1.0, 0.75, 0.5 |
| employment.change_reason | OPENING (state on the first day of the window), HIRE, TRANSFER, PROMOTION, CONTRACT_CHANGE, FTE_CHANGE, REORGANIZATION |
| salary.change_reason | OPENING, HIRE, ANNUAL_RAISE, PROMOTION, ADJUSTMENT (lift to the new statutory minimum wage) |
| termination_type | VOLUNTARY, INVOLUNTARY |
| reason_code (voluntary) | RESIGNATION, RETIREMENT, MUTUAL_AGREEMENT |
| reason_code (involuntary) | CONTRACT_EXPIRY, REDUNDANCY, PERFORMANCE, DISCIPLINARY |
| absence_type | planned: ANNUAL_LEAVE, PARENTAL_LEAVE, UNPAID_LEAVE · unplanned: SICK_LEAVE, UNEXCUSED, SPECIAL_LEAVE |

## 3. Simulation rules

### Time model
- Working day = Mon–Fri, excluding public holidays. Day length = 8 h × FTE. Christmas Eve is a holiday from 2025.
- A holiday on Saturday gives one day off in lieu, placed in the same month (nearest earlier free weekday, else nearest later). This reproduces the official monthly working-time norms; the calendar yields 251 / 250 / 251 / 249 / 251 working days for 2022–2026 (tested).
- Calendar covers whole years (2022-01-01 to 2026-12-31); facts stop at the cutoff date.
- Absences are whole working days. No attendance row on an absence day.
- Employment changes (transfer, promotion, FTE, contract, raise) take effect on the **1st of a month**. Hire and termination can fall on any working day.
- One employment spell per employee. No rehires (simplification).

### Workforce lifecycle (monthly step)
- Opening headcount 800, target ≈ 1,000 at cutoff, following a monthly target path in config.
- Hires = replacements + growth needed to follow the target path.
- Termination hazard = base × tenure factor (high in year 1) × department factor × grade factor × scenario multiplier.
- New hires start on PROBATION (3 months), then PERMANENT or FIXED_TERM. FIXED_TERM ends in CONTRACT_EXPIRY or converts to PERMANENT.
- A latent `performance` score per employee (not exported) drives raises, bonuses and involuntary terminations.

### Compensation
- Position bands are expressed at 2022 prices (`compensation.band_price_year`). Hire salary = band × market index of the hire year (compounded market raises), with noise clipped to the band. Never below the statutory minimum wage × FTE; where the band minimum falls below it (Intern, P03, from 2026) the salary is lifted to the minimum.
- Annual raise on 1 April: market raise of the year × performance factor. Promotions: new position and salary step on the same date in both `employment` and `salary_history`.
- Ignoring the ZUS annual cap is exact only if no employee reaches it. Two guards: (1) a static worst-case check of every position and year (band maximum × maximum raises × maximum allowance and bonus) must stay below the cap — bands of 8 positions were lowered to satisfy it, the tightest margin is 0.1 % (Head of Department, 2022); (2) the generator asserts it for every real employee-year (stage 2.4).

### Payroll formulas (per employee, per month; no row if gross_total = 0)

| Component | Rule |
|-----------|------|
| base_salary | `rate_fte1 × FTE × (employed_working_days − unpaid_days − 0.2 × sick_days) / working_days_in_month`. Unpaid = UNPAID_LEAVE, PARENTAL_LEAVE (paid by ZUS, not the employer), UNEXCUSED. Sick leave paid at 80 %. ZUS sick pay after day 33 is ignored. |
| bonus | Paid in Jan, Apr, Jul, Oct to employees employed on the payout date: `target% (by grade) × Σ base_salary of previous quarter × quarter factor × performance factor` |
| allowances | Seniority allowance: 1 % of base_salary per full year of tenure, max 10 % |
| overtime_pay | `overtime_hours × rate_fte1 / (working_days × 8) × 1.5` |
| gross_total | base_salary + bonus + allowances + overtime_pay |

### Workforce model (implemented in `src/generator/workforce.py`)

- **Opening state.** 800 employees on 2022-01-01 (`full`), tenure exponential with mean 4.5 years (max 25), hire age ~ N(31, 7). One Head of Department per active department. Their `hire_date` lies before the window; their first employment and salary rows start on the window start with reason OPENING.
- **Monthly order.** (1) changes effective on the 1st: reorganizations, contract transitions, minimum wage, April raise, promotion / transfer, FTE change; (2) terminations; (3) hires. Several changes on one date become one employment row and one salary row (reason priority: REORGANIZATION > TRANSFER > PROMOTION > FTE_CHANGE > CONTRACT_CHANGE; salary: PROMOTION > ANNUAL_RAISE > ADJUSTMENT). The first month keeps the opening snapshot unchanged.
- **Contracts.** New hire = PROBATION for 3 months, then 75 % PERMANENT / 25 % FIXED_TERM (12 months, 60 % converted to PERMANENT, the rest expires: involuntary CONTRACT_EXPIRY on the last working day of the term).
- **Attrition (annual, before factors).** Voluntary 5.5 %, involuntary 3 % x exp(-0.6 x performance). Voluntary is multiplied by tenure (2.0 / 1.4 / 0.9 / 0.6 for <1 / <2 / <5 / 5+ years), grade (1.3 ... 0.5), department factor and the scenario multipliers S08 and S09. Retirement from age 60 (1.5 % per month), mandatory at 65. Nobody is terminated in the month of hire.
- **Hiring.** Target path is linear from the opening to the final headcount; hires fill department gaps (department share of target), at most 4 % of headcount per month. A vacant Head position is always filled first. S12 freezes the headcount (replacements only); S13/S14 raise a department's target by unplanned extra hires. A new head can be hired earlier in the month than the predecessor leaves (handover overlap).
- **Career.** Promotion 4 % per year (more likely with high performance, at least 1 year of tenure) to the next higher grade of the department, raise 8-15 %, capped by the position band ceiling used in the ZUS check. Transfer 2 % per year to another department (nearest grade). FTE change 1.5 % per year (grade < 5).
- **Reorganizations.** S05: all Logistics staff move to Operations on 2023-01-01 (positions mapped to the nearest grade, former head becomes Operations Manager). S06: on 2024-07-01, 25 Sales and 35 Customer Support employees (scaled by opening headcount / 800 in the `ci` profile) move to Customer Success; its head is hired externally in July.
- **Latent performance** (normal, clipped to +/-2) drives raises, promotions, hire salary position and involuntary attrition. It is not exported.
- **Ground truth.** `ground_truth/scenario_log.csv` lists every scenario active in the profile period with its parameters.

### Time and attendance
- Overtime only for FTE = 1.0, 1–4 h per day (max 4 h/day). Probability per day depends on department factor, month load and scenarios.
- Annual leave: 20 days per year (26 after 10 years of tenure), peaks in Jul–Aug and late December.
- Sick leave: monthly event probability with seasonal and department factors; duration 1–14 days with a heavy tail to 30.
- Absences can span month boundaries. Events never overlap in clean data.

### Budget (implemented in `src/generator/budget.py`)
- Grain department × location × month; every month of every plan year, including the months after the cutoff (the full-year budget used by the forecast, rule B3).
- Planned FTE of a cell = FTE of the cell on 15 Dec of the previous year (first plan year: on the start date) × the approved company hiring path (linear from the opening to the target headcount; it does not know about S12-S14).
- Planned cost per FTE = prior-year cost per FTE of the same department and calendar month × (1 + market raise: the new year's raise from April, the previous year's before). Cost = gross + employer contribution (rule B1); the S15 one-off is unplanned and excluded from the base. First plan year (no history): average opening monthly rate of the department × (1 + `budget.first_year_addon_share`) × (1 + employer rate). The add-on (15 %) stands for the April raise, bonuses and allowances and was calibrated so that the 2022 plan is neutral.
- Current-year actuals never enter the budget of that year.
- Restatement (rule B5): from 2023-01 the plan of the closed LOG goes to OPS (same location); in the 2024 plan from 2024-07 the planned cost of the employees moved by S06 follows them from SAL/CSP to CSU.
- `modified_at` = 1 January of the plan year (first plan year: the start date).
- Known, explainable variances (not defects): 2025 below plan (S12 hiring freeze), PRD 2024 about +10 % (S13), ITD after Sep 2025 (S14), 2026 above plan (S13/S14 extra hires stay in headcount, S12 catch-up).
- Cells that first appear after the plan was made (an employee moves into a department/location combination that had no staff on 15 Dec) have no budget row: rule B4, "unbudgeted cost".

### Payroll model notes
- Employer contribution is not exported; the ETL applies `employer_contribution_rate` once.
- Base salary = rate × FTE × (employed working days − unpaid days − 0.2 × sick days) / working days of the month; unpaid = parental, unpaid leave, unexcused absence.
- Seniority allowance = 1 % per full year of tenure, max 10 %, of the base. Overtime pay = hours × rate / (working days × 8) × 1.5.
- Bonus (Jan/Apr/Jul/Oct) = grade target × base of the previous three months × payout factor (S04) × clip(1 + 0.1 × latent performance, 0.8, 1.2); employees employed on the 10th only. Months before the period are estimated from the opening rate.
- The generator stops with an error if any employee-year exceeds the ZUS annual cap, because the cost model ignores the cap.
- Latent performance (generator internal) is written to `ground_truth/latent_performance.csv`.

## 4. Planted scenarios

Parameters live in `config/scenarios.yml`. Every active scenario is written to `data/ground_truth/scenario_log.csv`, so analysis results can be checked against what was injected.

| ID | Scenario | Period | Effect |
|----|----------|--------|--------|
| S01 | Seasonal sick leave | yearly | ×1.5 Nov–Feb, ×0.8 Jun–Aug |
| S02 | Leave peaks | yearly | Jul–Aug, 22 Dec–2 Jan |
| S03 | Annual raise | 1 Apr yearly | market raise 2022: 6 %, 2023: 9 %, 2024: 7 %, 2025: 5.5 %, 2026: 4.5 % (scenario parameters, not statistics) |
| S04 | Quarterly bonus | Jan/Apr/Jul/Oct | Q4 payout factor higher |
| S05 | Reorganization 1 | 2023-01-01 | Logistics closed, employees move to Operations |
| S06 | Reorganization 2 | 2024-07-01 | Customer Success created from Sales and Customer Support (≈ 60 employees) |
| S07 | Overtime surge, Customer Support | 2023-03 → 2023-05 | overtime ×2.5 |
| S08 | Turnover spike, Customer Support | 2023-06 → 2023-11 | attrition ×2.5, lagged after S07 |
| S09 | Turnover spike, Sales | 2025-01 → 2025-03 | attrition ×2.0 |
| S10 | Peak season, Logistics/Operations | Nov–Dec yearly | overtime ×2 |
| S11 | Product launch, IT | 2024-09 → 2024-12 | overtime ×2 |
| S12 | Hiring slowdown | 2025 | replacements only, flat headcount |
| S13 | Budget overrun, Production | 2024 | unplanned hires + overtime → 8–12 % over budget |
| S14 | Budget overrun, IT | 2025-07 → 2025-09 | hiring above plan |
| S15 | One-off retention bonus, IT | 2024-12 | cost anomaly for detection |

Planted dependencies (so the analysis has something real to find): turnover higher in the first 2 years of tenure; salary rises with grade and tenure; sick leave weakly correlated with prior-month overtime; sustained overtime precedes turnover with a 2–3 month lag (S07 → S08).

## 5. Controlled defects

Injected after clean generation, default 0.5 % of rows per code (configurable). Each injection is logged in `data/ground_truth/defect_log.csv` (file, record key, code, field, original value, injected value). Tests require the ETL to reject exactly these records.

| Code | Defect | Files |
|------|--------|-------|
| D01 | Exact duplicate row | employees, payroll, absences |
| D02 | Duplicate key with conflicting values | payroll |
| D03 | Missing required value | employees, employment, payroll |
| D04 | termination_date before hire_date | terminations |
| D05 | Impossible or unparseable date | employees, absences |
| D06 | Negative amount or hours | payroll, attendance |
| D07 | Orphan foreign key | employment, payroll, absences |
| D08 | Overlapping employment periods | employment |
| D09 | gross_total ≠ sum of components | payroll |
| D10 | Hours outside the time model (overtime > 4 h, regular > 8 h × FTE) | attendance |
| D11 | Attendance on an absence day | attendance |
| D12 | absence end_date before start_date | absences |
| D13 | Payroll row after termination month | payroll |
| D14 | Invalid FTE (0 or > 1) | employment |

Implementation (`src/generator/defects.py`):
- Rows are chosen by a stable hash of (seed, code, file, record key), so a record gets the same defect in every extract. Each code hits at least one row even in the small `ci` profile.
- A row receives at most one in-place defect. D01, D02, D11 and D13 append new rows (duplicates, an attendance row on an absence day, a payroll row after termination); D07 uses unique unknown ids (`E9xxxxx`, `DEP99`).
- D06 on payroll sets `overtime_pay` to -100 and keeps `gross_total` consistent, so only D06 fires, not D09.
- `ground_truth/defect_log.csv` is written only when defects are on. `--clean` exports the model output without defects (for KPI control tests).
- `check_defects` finds D01, D02, D04, D07, D09, D12, D14 on the exported tables with independent rules and requires the count to equal the log.

ETL policy: records are never silently corrected. Exact duplicates keep the first row and reject the rest; conflicting rows for one key (D02) are all rejected; every other defect is rejected with its rule code.

## 6. Reproducibility and incremental extracts

- One master seed in `config/parameters.yml`. `numpy.random.SeedSequence(seed).spawn()` gives each module its own stream, so a change in one module does not shift the others.
- No Faker and no external name lists, so output does not depend on a third-party library's data.
- Guarantee: same seed + same config + same pinned dependencies → identical files. A test generates the `ci` profile twice and compares file hashes.
- `modified_at` for payroll = 3rd working day of the following month. ~0.3 % of payroll rows and ~0.5 % of employment rows receive a retroactive correction with a later `modified_at`.
- Implementation (`src/generator/versions.py`): the generator produces the current state plus older row versions. Rows closed later (`employment`, `departments` with `valid_to`) were first exported open (`modified_at = valid_from`). Retroactive corrections: 0.3 % of payroll rows (first export understated `base_salary`, corrected 25-35 days later) and 0.5 % of employment rows (a permanent contract first entered as fixed-term). The log is `ground_truth/corrections_log.csv`. Defects are injected on top of the extract.
- `--extract-through YYYY-MM-DD` exports the latest version of each row with `modified_at` ≤ that date. Two extracts (e.g. through 2026-09-30 and 2026-11-30) are used to test incremental load, including changed records.

## 7. Volume estimates (full profile)

| File | Rows |
|------|------|
| employees | ≈ 1,600 |
| employment | ≈ 3,000 |
| payroll | ≈ 55,000 |
| attendance | ≈ 1,000,000 |
| absences | ≈ 25,000 |
| budget | ≈ 2,000 |

`ci` profile: ~100 employees, 2024-01-01 → 2025-06-30. Covers reorganization S06, one raise cycle per year and bonuses; fast enough for GitHub Actions.
