# HR & Payroll Analytics Platform

End-to-end data analytics project on **synthetic** HR and payroll data: a reproducible Python data generator, a SQL Server data warehouse (star schema, SCD Type 2), an ETL pipeline with data-quality controls, statistical analysis and Power BI dashboards.

> **Status: stages 1-4 of 8 complete: design, source data generator, SQL Server warehouse, ETL pipeline.** Reports and analysis are planned and marked as such below. Nothing in this README describes a feature that does not exist yet.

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
| SQL Server database, layer schemas, least-privilege ETL login, staging load with run log and reconciliation | **done** (stage 3.1) |
| Typed staging views with reject list, 7 dimensions, DimEmployee SCD Type 2 with stable keys and in-place corrections | **done** (stage 3.2) |
| 6 fact tables with point-in-time keys, cutoff handling, employer cost applied once, integrity and reconciliation checks | **done** (stage 3.3) |
| Analytic indexing chosen by measurement: baseline vs B-tree vs columnstore, ETL cost included ([Performance Report](docs/08_performance_report.md)) | **done** (stage 3.3b) |
| Reporting layer `rpt` (15 views, bands, load parameters, unbudgeted cost) with a read-only Power BI login | **done** (stage 3.4) |
| Data validation: 17 rule codes, rejected records with reasons, whole-employee exclusion, quality gate ([rules](docs/05_data_quality_rules.md)) | **done** (stage 4.1) |
| ETL pipeline in one command: full and incremental runs, run / step / table logging, recovery after a failure, one run at a time, 32 integrity checks | **done** (stage 4.2) |
| Incremental load guards: watermarks refuse older extracts, a completeness check refuses truncated files | **done** (stage 4.3) |
| Log files and exit codes for every ETL command, errors never swallowed | **done** (stage 4.4) |
| Daily run with Windows Task Scheduler, starts the database container if needed | **done** (stage 4.5) |
| Power BI report, 7 pages, DAX measures | planned (stage 5) |
| Statistical analysis notebook | planned (stage 6) |
| Performance measurements, CI | planned (stages 7-8) |

## Technology Stack

Python (pandas, numpy, PyYAML), pytest, ruff, SQL Server 2022 in Docker, T-SQL, Power BI / DAX (planned), Git.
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
- Staging (implemented): 12 `stg` tables mirroring the files, loaded in one transaction, every load logged in `etl.run_log` and reconciled per file (row count, SHA-256) in `etl.stg_load_log`.
- Dimensions (implemented): DimDate, DimLocation, DimDepartment, DimPosition, DimContractType, DimAbsenceType and DimEmployee (SCD Type 2 derived from the HR system's effective-dated history, ADR-014). Loads are T-SQL procedures that refuse type errors, missing values, duplicates, unresolved references and broken histories before touching the warehouse.
- Facts (implemented): FactPayroll, FactEmployment (monthly snapshot with average FTE for partial months), FactAttendance (~1M rows), FactAbsence (events split by month), FactTermination, FactBudget. Every employee fact carries the department, position, location and contract of the employee version valid at its date (ADR-015).
- Validation (implemented): every injected defect is rejected with its own code and matches the generator's defect log record by record; clean data give no rejections. Rules and results: [`docs/05_data_quality_rules.md`](docs/05_data_quality_rules.md).
- Pipeline (implemented): `python -m src.etl.run` loads staging, validates, loads the warehouse and checks it. An incremental run gives the same warehouse content as a full rebuild, also after defects or a failure half way (integration tests). How it works and how to operate it: [`docs/06_etl.md`](docs/06_etl.md).

## Power BI Reports, Statistical Analysis

Planned (stages 5 and 6). No screenshots or results are shown before they exist.

## Testing

```
pytest -v                 # 228 unit tests: generator, pipeline, scheduler script, validation rules, scripts, staging layout, typed views, CSV rules, load parameters, benchmark parsing, reporting layer
pytest -m integration     # 110 tests against SQL Server in Docker (separate test database)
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

## Installation (database and staging)

Requirements: Docker Desktop, Microsoft ODBC Driver 18 for SQL Server. Copy `.env.example` to `.env` and set `MSSQL_SA_PASSWORD`, `MSSQL_ETL_PASSWORD`, `MSSQL_REPORT_PASSWORD` and `MSSQL_TRUST_SERVER_CERTIFICATE=yes`.

```bash
docker compose up -d                                   # SQL Server 2022, wait for status 'healthy'
python -m src.etl.setup_db                             # database, schemas, logins, tables, procedures, indexes, views
python -m src.generator.cli --profile full --clean --out data/tmp_full_clean
python -m src.etl.run --mode full --source data/tmp_full_clean          # first load or rebuild
python -m src.etl.run --mode incremental --source data/tmp_full_clean   # next extracts: writes only differences
powershell -File scripts\register_etl_task.ps1 -At 06:30                # optional: daily run (Windows)
```

Power BI Desktop: *Get data → SQL Server*, server `localhost,1433`, database `HRPayrollDW`, mode *Import*, *Database* authentication with `MSSQL_REPORT_USER` / `MSSQL_REPORT_PASSWORD`, then select the views of schema `rpt`. The container uses a self-signed certificate: when Power BI reports an encryption error, accept the unencrypted connection (local machine only) or install a trusted certificate.

`data/sample/` holds the `ci` profile (about 1 MB) so the repository can be explored without running anything.
Same seed, same configuration and same dependency versions give byte-identical files (checked by the report and by tests).

## Design Decisions

See [`docs/10_architecture_decisions.md`](docs/10_architecture_decisions.md) (ADR-001 to ADR-022), e.g. SQL Server in Docker, hybrid ETL, one seed with an independent random stream per module, defects selected by stable hash so incremental extracts stay consistent.

## Limitations

- All data is synthetic. Statistical findings demonstrate methodology, not real company behaviour.
- The cost model ignores the ZUS annual cap by design; the generator stops with an error if any employee-year would reach it.
- The final headcount (about 1,040) exceeds the 1,000 target because the planted overruns S13 and S14 keep their extra hires.

## My Contribution

To be written after the project is finished. It will describe what I designed, implemented and decided myself.

## Future Improvements

Defined after stages 3-8.
