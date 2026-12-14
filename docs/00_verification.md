# Verification Guide

How to see that each stage works. Run from the repository root with the virtualenv active (`.venv\Scripts\Activate.ps1`).

## Stage 2.1 – environment

| Check | Command | Expected |
|-------|---------|----------|
| Container healthy | `docker compose ps` | `hr-payroll-sqlserver` ... `healthy` |
| SQL Server answers | `docker exec hr-payroll-sqlserver /opt/mssql-tools18/bin/sqlcmd -C -S localhost -U sa -P "<MSSQL_SA_PASSWORD>" -Q "SELECT @@VERSION"` | a line starting with `Microsoft SQL Server 2022` |

## Stage 2.2 – configuration, statutory data, calendar, reference data

| Check | Command | Expected |
|-------|---------|----------|
| Automated tests | `pytest -v` | all tests pass (51 after stage 2.3) |
| Code style | `ruff check .` | `All checks passed!` |
| Generator report | `python -m src.generator.cli --profile ci` | every line `[OK]`, `Result: PASSED` |
| Files on disk | open `data/raw/ci/*.csv` (VS Code or Excel) | locations 5 rows, departments 12 (ci) / 13 (full), positions 40, calendar one row per day |
| Determinism | run the generator twice, compare the `sha256` column | identical |
| A deliberate failure | change one department `share` to `0.5` in `config/organization.yml`, run the generator | `[FAIL] departments share sum = 1`, `Result: 1 FAILED`. Revert with `git checkout config` |

Calendar sanity (the report prints it): working days 2022: 251, 2023: 250, 2024: 251, 2025: 249, 2026: 251.

## Stage 2.3 – workforce simulation

| Check | Command | Expected |
|-------|---------|----------|
| Tests | `pytest -v` | 51 passed at this stage |
| Report | `python -m src.generator.cli --profile full` | section 4 "Workforce": all `[OK]`, then a yearly table (headcount 800 -> about 1,020, turnover 9-14 %) |
| Files | open `data/raw/full/employment.csv` and filter `employee_id = E00001` | one row per change, contiguous `valid_from` / `valid_to` |
| Reorganization S05 | filter `employment.csv`: `change_reason = REORGANIZATION`, `valid_from = 2023-01-01` | all rows in department `DEP07` (Operations) |
| Reorganization S06 | same, `valid_from = 2024-07-01` | 60 rows, previous department `DEP01` (25) or `DEP03` (35) |
| Spikes | report lines `S08` and `S09` | leaving rate in the window at least 1.5x the rest |
| Ground truth | `data/raw/full/ground_truth/scenario_log.csv` | 15 scenarios with windows and parameters |

Later stages append their own sections here.
