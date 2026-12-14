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
| Automated tests | `pytest -v` | all tests pass (32 at this stage) |
| Code style | `ruff check .` | `All checks passed!` |
| Generator report | `python -m src.generator.cli --profile ci` | every line `[OK]`, `Result: PASSED` |
| Files on disk | open `data/raw/ci/*.csv` (VS Code or Excel) | locations 5 rows, departments 12 (ci) / 13 (full), positions 40, calendar one row per day |
| Determinism | run the generator twice, compare the `sha256` column | identical |
| A deliberate failure | change one department `share` to `0.5` in `config/organization.yml`, run the generator | `[FAIL] departments share sum = 1`, `Result: 1 FAILED`. Revert with `git checkout config` |

Calendar sanity (the report prints it): working days 2022: 251, 2023: 250, 2024: 251, 2025: 249, 2026: 251.

Later stages append their own sections here.
