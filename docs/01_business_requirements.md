# Business Requirements

## 1. Context

Fictional company, ~1,000 active employees, 5 locations, 12 departments, 40 positions, PLN, monthly payroll, analysis window 2022-01-01 to 2026-11-30 (59 months: four full years plus 2026 YTD).
All data is synthetic. No real employer or customer data is used.

## 2. Business problems → capabilities

| # | Problem | Capability delivered |
|---|---------|----------------------|
| P1 | No central source of employment cost data | Data warehouse (star schema), single KPI layer |
| P2 | Cannot explain payroll cost growth | Cost driver bridge: volume vs. rate vs. components (Payroll page) |
| P3 | No turnover monitoring | Turnover KPI, voluntary / involuntary split, by department and period |
| P4 | No absence and overtime analysis | Absence and overtime KPIs, seasonality, correlation analysis |
| P5 | Manual report preparation | Automated ETL + Power BI model refreshed from the warehouse |
| P6 | Poor data quality and consistency | Validation layer, rejected-records table, DQ rules, tests |
| P7 | Hard to plan the payroll budget | Budget vs. Actual, variance, simple end-of-year forecast |

## 3. Business questions (the system must answer)

1. What drives growth of employment cost: headcount, raises, or additional pay components?
2. Which departments and periods show elevated turnover?
3. Is absence seasonal? Which periods are atypical?
4. Where are overtime hours and costs concentrated?
5. Are overtime, absence and turnover related? (correlation only, no causal claims)
6. Which departments exceed budget, by how much, and what is the trend?

## 4. Functional requirements

Priority: **M** = must (v1), **S** = should, **C** = could.

### Data generation
| ID | Requirement | Pri |
|----|-------------|-----|
| FR-G1 | Generator produces all 12 datasets listed in the project spec | M |
| FR-G2 | Fixed random seed → byte-identical output | M |
| FR-G3 | Simulates hires, terminations, raises, promotions, department changes | M |
| FR-G4 | Embedded scenarios: seasonal absence, annual raises, quarterly bonuses, reorganization, turnover spikes, overtime surges, budget overruns | M |
| FR-G5 | Controlled defects (duplicates, nulls, invalid dates, inconsistent records) with a defect log used as ground truth for tests | M |

### ETL
| ID | Requirement | Pri |
|----|-------------|-----|
| FR-E1 | Full load and incremental load | M |
| FR-E2 | Idempotent: re-run produces no duplicates | M |
| FR-E3 | Rejected records stored with reason code | M |
| FR-E4 | Every run logged (start, end, duration, status, rows in/out/rejected, error) | M |
| FR-E5 | Transactional loads; failure leaves warehouse unchanged; resumable | M |
| FR-E6 | Scheduled run (Windows Task Scheduler) | S |

### Data warehouse
| ID | Requirement | Pri |
|----|-------------|-----|
| FR-W1 | Star schema with surrogate keys, PK/FK, constraints | M |
| FR-W2 | SCD Type 2 on employee attributes (department, position, location, contract type) | M |
| FR-W3 | Reporting views for Power BI (no direct table access) | M |
| FR-W4 | Indexes justified by measured query performance | S |

### Power BI
| ID | Requirement | Pri |
|----|-------------|-----|
| FR-B1 | 7 pages: Executive, Payroll, Workforce, Turnover, Absence, Overtime, Budget | M |
| FR-B2 | Slicers: year, month, department, location, position, contract type; reset-filters button | M |
| FR-B3 | Period comparison: MoM, QoQ, YoY | M |
| FR-B4 | Drill-down (year→quarter→month), drill-through, dynamic titles, tooltips, conditional formatting | M |
| FR-B5 | Empty-selection handling (no broken visuals) | M |
| FR-B6 | Payroll cost bridge answering business question 1 | M |

### Analytics
| ID | Requirement | Pri |
|----|-------------|-----|
| FR-S1 | Notebook: descriptive stats, salary distribution, percentiles, correlation, hypothesis tests, seasonality, anomaly detection | M |
| FR-S2 | Every result interpreted, with the synthetic-data caveat | M |

### Quality
| ID | Requirement | Pri |
|----|-------------|-----|
| FR-T1 | Pytest suite covering the 13 test areas from the project spec | M |
| FR-T2 | KPI results reconciled against hand-calculated control examples (`02_kpi_definitions.md`) | M |

## 5. Non-functional requirements

| ID | Requirement |
|----|-------------|
| NFR-1 | Reproducible on another machine from README only |
| NFR-2 | No credentials in the repository (`.env`, `.env.example`) |
| NFR-3 | Full load of the 5-year dataset completes in a measured, documented time |
| NFR-4 | Python code: typed, linted, unit-tested; SQL scripts versioned and re-runnable |
| NFR-5 | Documentation in English |

## 6. Scope

**In scope (v1):** everything above.

**Out of scope:** real-time processing, Airflow/Spark/Kafka/cloud, Power BI Service publishing and gateway, row-level security, predictive ML, individual employee scoring (turnover analysis targets organizational areas, not people).

## 7. Known simplifications

- Employer cost = configurable rate applied to gross (default 20.48% = ZUS employer contributions at default accident rate: 9.76 + 6.50 + 1.67 + 2.45 + 0.10). PPK is ignored. ZUS annual cap is made irrelevant by limiting generated salaries.
- Absence cost model (if built) = absence hours × average hourly gross of the department. Documented as an approximation.
- Budget exists at department × location × month grain only. Variances are shown only where plan and actual are comparable (`02_kpi_definitions.md`, section 5).
