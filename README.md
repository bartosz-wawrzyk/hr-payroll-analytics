# HR & Payroll Analytics Platform

End-to-end data analytics project on **synthetic** HR and payroll data: a reproducible Python data generator, a SQL Server data warehouse (star schema, SCD Type 2), an ETL pipeline with data-quality controls, statistical analysis and Power BI dashboards.

> **Status: stage 2 of 8 complete (source data generator).** The warehouse, ETL, reports and analysis are planned and marked as such below. Nothing in this README describes a feature that does not exist yet.

## Project Overview

A fictional company (about 1,000 employees, 5 locations, 12-13 departments, 40 positions, PLN, monthly payroll) wants one trusted source for employment costs, turnover, absence and overtime. The project covers the whole path from raw system exports to business recommendations, not only a dashboard.

## Business Problem

No central source of employment cost data, no turnover or absence monitoring, manual reporting, inconsistent data, hard budget planning. Details: [`docs/01_business_requirements.md`](docs/01_business_requirements.md).

## Key Features

| Area | Status |
|------|--------|
| Synthetic data generator, seeded and reproducible, 12 source files | **done** |
| Realistic Polish payroll rules (minimum wage, ZUS cap, holidays, employer contribution) | **done** |
| 15 planted scenarios (seasonality, reorganizations, overruns, turnover spikes) with ground truth | **done** |
| 14 controlled data defects with a defect log | **done** |
| Incremental extracts (`--extract-through`) with row versions and late corrections | **done** |
| SQL Server staging + star schema + SCD2 | planned (stage 3) |
| ETL: full/incremental load, idempotency, logging, rejected records | planned (stage 4) |
| Power BI report, 7 pages, DAX measures | planned (stage 5) |
| Statistical analysis notebook | planned (stage 6) |
| Performance measurements, CI | planned (stages 7-8) |

## Technology Stack

Python (pandas, numpy, PyYAML), pytest, ruff, SQL Server 2022 in Docker, T-SQL (planned), Power BI / DAX (planned), Git.
SQL Server was chosen over PostgreSQL deliberately; see [`docs/10_architecture_decisions.md`](docs/10_architecture_decisions.md).

## System Architecture

`Generator (CSV exports) -> staging -> ETL + data quality -> star schema warehouse -> Power BI -> insights`. See [`docs/03_architecture.md`](docs/03_architecture.md).

## Data Sources (implemented)

Twelve files in the format of source-system exports (HRIS, payroll, time and attendance, finance, calendar): `employees, employment, salary_history, terminations, payroll, attendance, absences, budget, locations, departments, positions, calendar`. Full schema: [`docs/04_source_data_spec.md`](docs/04_source_data_spec.md).

Full profile (800 -> about 1,000 employees, 2022-01 to 2026-11), measured:

| File | Rows |
|------|------|
| employees | 1,602 |
| employment | about 2,800 |
| salary_history | about 6,000 |
| payroll | about 55,000 |
| attendance | about 1,000,000 |
| absences | about 28,500 |
| budget | about 1,850 |

Planted effects (ground truth in `ground_truth/scenario_log.csv`) are verified by the generator itself, for example: sick leave 1.7x higher in Nov-Feb than Jun-Aug, Customer Support overtime 2.6x in the surge window, Production over budget by about 10 % in 2024.

Controlled defects D01-D14 (duplicates, missing values, impossible dates, negative amounts, orphan keys, overlapping periods, wrong sums, hours outside the model, ...) are injected at 0.5 % per code and listed in `ground_truth/defect_log.csv`.

## Data Warehouse, ETL Pipeline, Data Quality, Business KPIs

- KPI definitions, including zero denominators, partial periods and budget rules B1-B7: [`docs/02_kpi_definitions.md`](docs/02_kpi_definitions.md).
- Warehouse, ETL and data quality rules: planned, designed in [`docs/03_architecture.md`](docs/03_architecture.md).

## Power BI Reports, Statistical Analysis

Planned (stages 5 and 6). No screenshots or results are shown before they exist.

## Testing

```
pytest -v        # 68 tests: configuration, calendar, workforce, payroll, defects, extracts, determinism
ruff check .
```

Every stage has its own verification steps: [`docs/00_verification.md`](docs/00_verification.md).

## Installation (generator)

Requirements: Python 3.11+, Docker Desktop (only for SQL Server, from stage 3).

```bash
python -m venv .venv
.venv\Scripts\Activate.ps1          # Windows PowerShell; Linux/macOS: source .venv/bin/activate
pip install -r requirements-dev.txt
copy .env.example .env              # set your own SA password; .env is git-ignored
python -m src.generator.cli --profile ci      # small, fast
python -m src.generator.cli --profile full    # full 5-year dataset -> data/raw/full
python -m src.generator.cli --profile full --extract-through 2026-09-30   # incremental extract
python -m src.generator.cli --profile ci --clean                          # without defects
```

`data/sample/` holds the `ci` profile (about 1 MB) so the repository can be explored without running anything.
Same seed, same configuration and same dependency versions give byte-identical files (checked by the report and by tests).

## Design Decisions

See [`docs/10_architecture_decisions.md`](docs/10_architecture_decisions.md) (ADR-001 to ADR-009), e.g. SQL Server in Docker, hybrid ETL, one seed with an independent random stream per module, defects selected by stable hash so incremental extracts stay consistent.

## Limitations

- All data is synthetic. Statistical findings demonstrate methodology, not real company behaviour.
- The cost model ignores the ZUS annual cap by design; the generator stops with an error if any employee-year would reach it.
- The final headcount (about 1,040) exceeds the 1,000 target because the planted overruns S13 and S14 keep their extra hires.

## My Contribution

To be written after the project is finished. It will describe what I designed, implemented and decided myself.

## Future Improvements

Defined after stages 3-8.
