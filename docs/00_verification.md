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
| Automated tests | `pytest -v` | all tests pass (68 after stage 2.5) |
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

## Stage 2.4 – payroll, attendance, absences, budget

| Check | Command | Expected |
|-------|---------|----------|
| Tests | `pytest -v` | 57 passed at this stage |
| Report | `python -m src.generator.cli --profile full` | section 5: all `[OK]`, `Result: PASSED`, then a yearly table (gross 75 -> 110 mPLN, budget variance within +-4 %) |
| Planted effects | report lines S01, S02, S04, S07, S12, S13, S14 | seasonality, overtime surge 2.5x, PRD 2024 overrun about +10 %, IT overrun after Sep 2025 |
| Files | open `data/raw/full/payroll.csv`, filter `employee_id = E00001` | one row per month, bonus in Jan/Apr/Jul/Oct, `gross_total` = sum of the four components |
| Row counts | report section 2 | payroll about 54k, attendance about 1.0M, absences about 28k, budget about 1.9k |
| Ground truth | `data/raw/full/ground_truth/latent_performance.csv` | one row per employee |

## Stage 2.5 – controlled defects and incremental extracts

| Check | Command | Expected |
|-------|---------|----------|
| Tests | `pytest -v` | 68 passed, no warnings |
| Report | `python -m src.generator.cli --profile full` | section 6: all 14 codes injected, `found == logged` for D01, D02, D04, D07, D09, D12, D14 |
| Defect log | `data/raw/full/ground_truth/defect_log.csv` | columns: defect_code, file, record_key, field, original_value, injected_value |
| Incremental extract | `python -m src.generator.cli --profile full --extract-through 2026-09-30` and later `--extract-through 2026-11-30` | the later extract has more rows; corrected rows differ between the two |
| Clean data | `python -m src.generator.cli --profile ci --clean --out data/tmp` | no `defect_log.csv`, `Result: PASSED` |
| Sample for the repository | `data/sample/` (ci profile, about 1 MB) | regenerate with `python -m src.generator.cli --profile ci --out data/sample` |

Stage 2 is complete after this section. Later stages append their own sections here.

## Stage 3.1 – database, schemas, staging

Prerequisites: container running (`docker compose up -d`, status `healthy`), ODBC driver installed, `.env` has `MSSQL_ETL_PASSWORD` (complex, 8+ characters), `MSSQL_TRUST_SERVER_CERTIFICATE=yes` and `MSSQL_TEST_DATABASE=HRPayrollDW_test` (see `.env.example`).
SQL checks: open a SQL prompt with `docker exec -it hr-payroll-sqlserver /opt/mssql-tools18/bin/sqlcmd -C -S localhost -U sa -d HRPayrollDW` (asks for the SA password, nothing lands in the shell history), type the query, then `GO`.

| Check | Command | Expected |
|-------|---------|----------|
| ODBC driver | `python -c "import pyodbc; print(pyodbc.drivers())"` | list contains `ODBC Driver 18 for SQL Server` |
| Unit tests | `pytest` | `116 passed, 12 deselected` |
| Code style | `ruff check .` | `All checks passed!` |
| Database setup | `python -m src.etl.setup_db` | one `OK` line per script (010-050), `Result: PASSED` |
| Setup is idempotent | run the same command again | identical output, no error |
| Integration tests | `pytest -m integration` | `12 passed` (they create and drop `HRPayrollDW_test`) |
| Sample load | `python -m src.etl.load_staging --source data/sample` | 12 `stg.*` lines, `Result: PASSED - run_id 1, 12 files, 34,437 rows` |
| Full load | `python -m src.etl.load_staging --source data/raw/full` | `stg.attendance 1,006,247 rows`, `Result: PASSED - ... 12 files, 1,103,977 rows` (for the current seed); note the rows/s of attendance |
| Reload | run the full load again | new run_id, same row counts (staging is replaced, never appended) |
| Run log | `SELECT run_id, run_type, status, rows_loaded, duration_ms, error_message FROM etl.run_log ORDER BY run_id;` | one row per load, `SUCCEEDED`, `error_message` NULL |
| Reconciliation | `SELECT l.table_name, l.rows_in_file, p.row_count FROM etl.stg_load_log l JOIN (SELECT OBJECT_NAME(object_id) t, SUM(rows) AS row_count FROM sys.partitions WHERE index_id = 1 AND OBJECT_SCHEMA_NAME(object_id) = 'stg' GROUP BY object_id) p ON p.t = l.table_name WHERE l.run_id = (SELECT MAX(run_id) FROM etl.stg_load_log);` | 12 rows, `rows_in_file = row_count` |
| Raw values kept | `SELECT TOP 5 employee_id, birth_date FROM stg.employees WHERE TRY_CONVERT(date, birth_date, 23) IS NULL;` | defect D05 values such as `not a date`, `2024-02-30` |
| A deliberate failure | copy `data/sample` to `data/tmp_broken`, rename `gross_total` in the header of its `payroll.csv`, run `python -m src.etl.load_staging --source data/tmp_broken` | `Result: FAILED - payroll.csv: header does not match ...`; `etl.run_log` has a `FAILED` row with that message; `SELECT DISTINCT load_run_id FROM stg.absences;` still shows the previous successful run. Delete `data/tmp_broken` afterwards |
| Least privilege | `pytest -m integration -k least_privilege` | `6 passed`: the ETL login cannot create, drop or truncate tables or delete the run log |

## Stage 3.2 – typed staging views, dimensions, SCD2

Test data (git-ignored `data/tmp_*` folders, generated from the same seed, so the numbers below are exact):

```
python -m src.generator.cli --profile full --clean --extract-through 2026-09-30 --out data/tmp_full_0930
python -m src.generator.cli --profile full --clean --out data/tmp_full_clean
python -m src.generator.cli --profile full --out data/tmp_full_defects
```

| Check | Command | Expected |
|-------|---------|----------|
| Update the database | `python -m src.etl.setup_db` (no `--recreate` needed: only new objects) | `OK` lines for `sql/schema/010-100` and `sql/procedures/010-190`, `Result: PASSED` |
| Unit tests | `pytest` | `129 passed, 28 deselected` |
| Code style | `ruff check .` | `All checks passed!` |
| Integration tests | `pytest -m integration` | `28 passed` (12 staging + 16 dimensions: three incremental extracts, correction in place, stable keys, reorganization S06, guards, permissions) |
| First load (extract 2026-09-30) | `python -m src.etl.load_staging --source data/tmp_full_0930` then `python -m src.etl.load_warehouse` | inserted: DimDate 1,826, DimLocation 5, DimDepartment 13, DimPosition 40, DimEmployee 2,783; updated and deleted 0 |
| Incremental load (whole window) | `python -m src.etl.load_staging --source data/tmp_full_clean` then `python -m src.etl.load_warehouse` | DimEmployee inserted 61, updated 73, deleted 0; other dimensions 0 / 0 / 0 |
| Idempotency | `python -m src.etl.load_warehouse` again | every dimension 0 / 0 / 0 |
| Integrity checks | `docker cp sql/warehouse/check_dimensions.sql hr-payroll-sqlserver:/tmp/check_dimensions.sql` then `docker exec -it hr-payroll-sqlserver /opt/mssql-tools18/bin/sqlcmd -C -I -S localhost -U sa -d HRPayrollDW -i /tmp/check_dimensions.sql` | 8 checks, all `failures = 0`; volumes: DimDate 1826, DimLocation 5, DimDepartment 13, DimPosition 40, DimContractType 3, DimAbsenceType 6, versions 2844, employees 1602 |
| SCD2 by example | `SELECT employee_key, valid_from, valid_to, is_current, version_number, department_key, contract_type_key, fte, change_reason FROM dwh.DimEmployee WHERE employee_id = 'E00001' ORDER BY valid_from;` | one row per row of `employment.csv` for E00001, periods touching day to day, only the last one `is_current = 1` |
| Guard: defects without rejections | `python -m src.etl.load_staging --source data/tmp_full_defects` then `python -m src.etl.load_warehouse` | `Result: FAILED - ... stg.v_employees: 11 non-rejected rows with values that cannot be converted (first source_row 13)` (defect D05; rejecting it is stage 4) |
| Nothing changed by the failure | `python -m src.etl.load_staging --source data/tmp_full_clean` then `python -m src.etl.load_warehouse` | every dimension 0 / 0 / 0 |

## Stage 3.3 – facts

Uses the `data/tmp_full_*` folders from stage 3.2. The database is rebuilt so that the numbers start from zero.

| Check | Command | Expected |
|-------|---------|----------|
| Rebuild the database | `python -m src.etl.setup_db --recreate` | `OK` lines for `sql/schema/010-110` and `sql/procedures/010-290`, `Result: PASSED` |
| Unit tests | `pytest` | `134 passed, 50 deselected` |
| Code style | `ruff check .` | `All checks passed!` |
| Integration tests | `pytest -m integration` | `50 passed` (12 staging, 16 dimensions, 22 facts) |
| First run: extract 2026-09-30 | `python -m src.etl.load_staging --source data/tmp_full_0930` then `python -m src.etl.load_warehouse --cutoff 2026-09-30` | parameters `cutoff 2026-09-30, employer rate 0.2048`; inserted: dimensions as in 3.2 (DimEmployee 2,783); FactBudget 1,854, FactEmployment 52,428, FactPayroll 51,330, FactAttendance 966,747, FactAbsence 31,523, FactTermination 540; updated, deleted, skipped 0 |
| Second run: whole window | `python -m src.etl.load_staging --source data/tmp_full_clean` then `python -m src.etl.load_warehouse` | cutoff 2026-11-30; DimEmployee inserted 61, updated 73; deleted 0 everywhere; FactBudget inserted 0 |
| Idempotency | `python -m src.etl.load_warehouse` again | every table 0 / 0 / 0 / 0; note the total time |
| Fact checks | `docker cp sql/warehouse/check_facts.sql hr-payroll-sqlserver:/tmp/check_facts.sql` then `docker exec -it hr-payroll-sqlserver /opt/mssql-tools18/bin/sqlcmd -C -I -S localhost -U sa -d HRPayrollDW -i /tmp/check_facts.sql` | 16 checks, all `failures = 0` |
| Volumes and totals (same output) | | FactEmployment 54,530 rows, sum of avg_fte ≈ 51,769.77; FactPayroll 54,472 rows, gross 470,712,196.91, employer cost 96,401,857.41; FactAttendance 1,006,247 rows, regular 7,732,382.00 h, overtime 123,371.00 h; FactAbsence 32,822 rows, 119,602 days, 918,784.00 h; FactTermination 559 (351 voluntary); FactBudget 1,854 rows, 575,301,957.84; headcount at cutoff 1,044, FTE 1,001.50 |
| Dimension checks still hold | run `sql/warehouse/check_dimensions.sql` as in 3.2 | 8 checks, all 0 |
| Older cutoff refused | `python -m src.etl.load_warehouse --cutoff 2026-09-30` | `Result: FAILED - ... dwh.FactEmployment holds months after the cutoff 2026-09-30 ...` |
| Restore parameters | `python -m src.etl.load_warehouse` | every table 0 / 0 / 0 / 0 |

Expected values were computed from the generator output in Python (same seed), independently of the SQL procedures.

## Stage 3.3b – baseline measurement (before analytic indexes)

The working database must hold the full clean load from stage 3.3 (cutoff 2026-11-30).

| Check | Command | Expected |
|-------|---------|----------|
| Unit tests | `pytest` | `139 passed, 51 deselected` |
| Integration tests | `pytest -m integration` | `51 passed` (adds: all 7 benchmark queries run, statistics and plans captured) |
| Baseline | `python -m src.performance.benchmark --label baseline` | 7 lines (rows, reads, cpu, elapsed), `Result: PASSED - 7 queries`; files `docs/performance/baseline/summary.md`, `results.csv`, `plans/*.sqlplan` |

Method: warm cache, 1 warm-up and 5 measured runs per query, medians. Logical reads are the comparable metric (independent of the machine and its load); times are indicative only.

## Stage 3.3b – index experiments

Each command DROPS and rebuilds the working database from `data/tmp_full_0930` and `data/tmp_full_clean`, creates the variant's indexes, runs the same loads with timings, then the benchmark. Run them in this order, one after another.

| Check | Command | Expected |
|-------|---------|----------|
| Unit tests | `pytest` | `141 passed, 53 deselected` |
| Integration tests | `pytest -m integration` | `53 passed` (adds: both variants apply, ETL idempotent with them, every query returns the same rows) |
| Variant baseline | `python -m src.performance.experiment --variant baseline --recreate-database` | timed steps, 7 benchmark lines, `Result: PASSED`; `docs/performance/baseline/summary.md` ends with "ETL timings" |
| Variant btree | `python -m src.performance.experiment --variant btree --recreate-database` | same; Fact indexes list `IX_FactAttendance_employee`, `IX_FactAttendance_department` |
| Variant columnstore | `python -m src.performance.experiment --variant columnstore --recreate-database` | same; Fact indexes list `NCCI_FactAttendance` (measured before adoption with a separate post-load step; since ADR-016 the warehouse load compresses itself) |

## Stage 3.3b – adopted columnstore index

| Check | Command | Expected |
|-------|---------|----------|
| Unit tests | `pytest` | `141 passed, 54 deselected` |
| Integration tests | `pytest -m integration` | `54 passed` (adds: after a load the columnstore holds no OPEN/CLOSED delta rowgroups) |
| Rebuild with the index | `python -m src.etl.setup_db --recreate` | `OK` lines also for `sql/procedures/280_maintain_columnstore.sql` and `sql/indexes/010_fact_attendance_columnstore.sql` |
| Loads | `python -m src.etl.load_staging --source data/tmp_full_0930`, `python -m src.etl.load_warehouse --cutoff 2026-09-30`, `python -m src.etl.load_staging --source data/tmp_full_clean`, `python -m src.etl.load_warehouse` | same counts as stage 3.3 |
| Final benchmark | `python -m src.performance.benchmark --label final` | logical reads q02 ≈ 253, q03 ≈ 276, q04 ≈ 342 (user's run 2026-12-17), others as baseline (956, 600, 447, 997); Fact indexes list `NCCI_FactAttendance` |
| Rowgroup states | `SELECT rg.state_desc, COUNT(*) AS rowgroups, SUM(rg.total_rows) AS total_rows, CAST(SUM(rg.size_in_bytes) / 1048576.0 AS DECIMAL(8,1)) AS mb FROM sys.dm_db_column_store_row_group_physical_stats rg WHERE rg.object_id = OBJECT_ID('dwh.FactAttendance') GROUP BY rg.state_desc;` | no `OPEN` or `CLOSED`; `COMPRESSED` 2 rowgroups, 1,006,247 rows, ≈ 1.8 MB; possibly `TOMBSTONE` (here 1 group, 39,500 rows), removed later by the tuple mover. Run with `docker exec -it hr-payroll-sqlserver /opt/mssql-tools18/bin/sqlcmd -C -I -S localhost -U sa -d HRPayrollDW -W -s " \| " -Q "<query>"` |
| Fact checks | `sql/warehouse/check_facts.sql` as in 3.3 | 16 checks, all 0 |

## Stage 3.4 – reporting layer

Prerequisite: `.env` contains `MSSQL_REPORT_USER=hr_report` and `MSSQL_REPORT_PASSWORD=` (complex, 8+ characters, different from the ETL password).

| Check | Command | Expected |
|-------|---------|----------|
| Unit tests | `pytest` | `143 passed, 82 deselected` |
| Code style | `ruff check .` | `All checks passed!` |
| Integration tests | `pytest -m integration` | `82 passed` (adds 28: report login reads all 15 views and nothing else, ETL login cannot read rpt, band boundaries, parameters, unbudgeted cost = 25 cells in ci) |
| Database | `python -m src.etl.setup_db --recreate`, then the four load commands of stage 3.3b | `login hr_report: created or password reset`, `OK` for `120_rpt_views.sql`; same counts as 3.3 |
| Reporting checks | `docker cp sql/warehouse/check_rpt.sql hr-payroll-sqlserver:/tmp/check_rpt.sql` then `docker exec -it hr-payroll-sqlserver /opt/mssql-tools18/bin/sqlcmd -C -I -S localhost -U sa -d HRPayrollDW -i /tmp/check_rpt.sql -W -s " \| "` | 8 checks, all 0; rows: Calendar 1826, Employee 2845, Department 14, Position 41, Location 6, ContractType 4, AbsenceType 7, Payroll 54472, Employment 54530, Attendance 1006247, Absence 32822, Termination 559, Budget 1854, UnbudgetedCost 0, LoadParameters 1 |
| Report login works | `docker exec -it hr-payroll-sqlserver /opt/mssql-tools18/bin/sqlcmd -C -S localhost -U hr_report -d HRPayrollDW -W -Q "SELECT * FROM rpt.LoadParameters;"` (password = MSSQL_REPORT_PASSWORD) | one row: 2026-11-30, 20261130, 20261101, .204800, config/parameters.yml |
| Report login is read-only | same command with `-Q "SELECT TOP 1 * FROM dwh.FactPayroll;"` | `The SELECT permission was denied on the object 'FactPayroll'` |
| Power BI (optional now, required in stage 5) | Power BI Desktop → Get data → SQL Server → `localhost,1433`, `HRPayrollDW`, Import, Database login `hr_report` | navigator shows the 15 views of schema `rpt`, no other schema has readable objects |


## Stage 4.1 – data validation

The defect data set is loaded into the test database, so the working database keeps the clean load.

| Check | Command | Expected |
|-------|---------|----------|
| Unit tests | `pytest` | `182 passed, 90 deselected` |
| Code style | `ruff check .` | `All checks passed!` |
| Integration tests | `pytest -m integration` | `90 passed` (adds 8: stored rejections, warehouse content, check scripts, repeated validation, quality gate, history of rejections) |
| Working database: new procedure | `python -m src.etl.setup_db` | `OK` also for `sql/procedures/030_etl_rejects.sql`, `Result: PASSED` |
| Test database | `python -m src.etl.setup_db --database HRPayrollDW_test --recreate` | `Result: PASSED` |
| Load the defects | `python -m src.etl.load_staging --source data/tmp_full_defects --database HRPayrollDW_test` | `Result: PASSED - ... 12 files` |
| Validate | `python -m src.validation.validate_staging --database HRPayrollDW_test` | rejected: employees 58, employment 111, salary_history 217, terminations 18, payroll 3,889, attendance 47,213, absences 1,578, others 0; `Result: PASSED - ... 53,084 of ... rows rejected` |
| Load the warehouse | `python -m src.etl.load_warehouse --database HRPayrollDW_test` | inserted: DimEmployee 2,733; FactBudget 1,854, FactEmployment 52,495, FactPayroll 51,130, FactAttendance 959,178, FactAbsence 31,130, FactTermination 541 |
| Checks and totals | `check_facts.sql` as in 3.3 with `-d HRPayrollDW_test` | 16 checks, all 0; sum of avg_fte ≈ 49,902.21; gross 442,915,511.09; employer cost 90,709,096.38; regular 7,380,316.00 h, overtime 117,969.00 h; absence 113,438 days, 872,824.00 h; 343 voluntary; headcount 1,010, FTE 969.50 |

Warehouse numbers were computed in Python from the clean files and `defect_log.csv`, without using the validation code.

## Stage 4.2 – pipeline

| Check | Command | Expected |
|-------|---------|----------|
| Unit tests | `pytest` | `204 passed, 100 deselected` |
| Code style | `ruff check .` | `All checks passed!` |
| Integration tests | `pytest -m integration` | `100 passed` (adds 9 for the pipeline and 1 for the facts) |
| Working database: new objects | `python -m src.etl.setup_db` (no `--recreate`) | `OK` also for `090_etl_run_steps.sql`, `050_reset_warehouse.sql`, `300_checks.sql`; `Result: PASSED` |
| Working database: nothing to do | `python -m src.etl.run --mode incremental --source data/tmp_full_clean` | every table 0 / 0 / 0; `32 checks, 0 failures`; `Result: PASSED - ... 1,103,977 rows read, 0 rejected, 0 written` (when it holds the clean load of stage 3) |
| Defect extract of September (since stage 4.4 the pipeline refuses this extract: it has no September payroll; the integration tests cover the scenario) | `python -m src.generator.cli --profile full --extract-through 2026-09-30 --out data/tmp_full_defects_0930` | `Result: PASSED` |
| Test database | `python -m src.etl.setup_db --database HRPayrollDW_test --recreate` | `Result: PASSED` |
| First incremental run | `python -m src.etl.run --mode incremental --source data/tmp_full_defects_0930 --cutoff 2026-09-30 --database HRPayrollDW_test` | 50,017 rejected; DimEmployee 2,675, FactPayroll 48,222, FactAttendance 922,377, FactTermination 522 inserted; checks 0 failures |
| Second run, employee E00504 newly excluded | `python -m src.etl.run --mode incremental --source data/tmp_full_defects --database HRPayrollDW_test` | 53,084 rejected; DimEmployee inserted 59, deleted 1; dimensions step deletes 52 FactPayroll and 982 FactAttendance rows; facts step inserts 2,960 and 37,783; checks 0 failures |
| Same result as one load | `check_facts.sql` with `-d HRPayrollDW_test` | the totals of stage 4.1: gross 442,915,511.09, FactAttendance 959,178, headcount 1,010 |
| Run log | `SELECT s.run_id, l.run_type, s.step_name, s.status, s.duration_ms, s.detail FROM etl.run_step s JOIN etl.run_log l ON l.run_id = s.run_id ORDER BY s.run_id, s.step_number;` | 5 steps per run, all `SUCCEEDED` |

## Stage 4.3 – incremental load guards

| Check | Command | Expected |
|-------|---------|----------|
| Unit tests | `pytest` | `209 passed, 108 deselected` |
| Code style | `ruff check .` | `All checks passed!` |
| Integration tests | `pytest -m integration` | `108 passed` (adds 8: only new and changed rows written, four truncated files, missing share, older extract, future date) |
| New objects | `python -m src.etl.setup_db` | `OK` also for `095_etl_watermark.sql`, `040_etl_watermark.sql`, `060_assert_source_complete.sql` |
| First guarded run sets the watermarks | `python -m src.etl.run --mode incremental --source data/tmp_full_clean` | step `extract check`: `loaded records missing in the source: none`; 0 written; `Result: PASSED` |
| Older extract | `python -m src.etl.run --mode incremental --source data/tmp_full_0930 --cutoff 2026-09-30` | `Result: FAILED - ... The extract is older than the last load: absences 2026-09-30 < 2026-11-30, ...` (7 files) |
| Truncated file | copy `data/tmp_full_clean` to `data/tmp_cut`, keep the first 900,000 data rows of its `attendance.csv`, run it with `--mode incremental` | `Result: FAILED - ... attendance 106247 of 1006247 ...` |
| Nothing was lost | `python -m src.etl.run --mode incremental --source data/tmp_full_clean` | 0 inserted, 0 updated, 0 deleted; `Result: PASSED` |

## Stage 4.4 – payroll of the cutoff month, log files, exit codes

| Check | Command | Expected |
|-------|---------|----------|
| Unit tests | `pytest` | `219 passed, 110 deselected` |
| Code style | `ruff check .` | `All checks passed!` |
| Integration tests | `pytest -m integration` | `110 passed` |
| October extract | `python -m src.generator.cli --profile full --clean --extract-through 2026-10-05 --out data/tmp_full_1005` | `Result: PASSED` |
| Test database | `python -m src.etl.setup_db --database HRPayrollDW_test --recreate` | `Result: PASSED` |
| Extract without September payroll | `python -m src.etl.run --mode incremental --source data/tmp_full_0930 --cutoff 2026-09-30 --database HRPayrollDW_test` | `Result: FAILED - no payroll for 2026-09, the month of the cutoff 2026-09-30 (the last one is 2026-08) ...`; `$LASTEXITCODE` = 1 |
| September closed | `python -m src.etl.run --mode incremental --source data/tmp_full_1005 --cutoff 2026-09-30 --database HRPayrollDW_test` | 1,064,042 rows read; inserted: DimEmployee 2,802, FactPayroll 52,372, FactAttendance 966,747 (skipped 2,863), FactTermination 540 (skipped 4); `Result: PASSED` |
| November closed | `python -m src.etl.run --mode incremental --source data/tmp_full_clean --database HRPayrollDW_test` | inserted: DimEmployee 42, FactPayroll 2,100, FactAttendance 39,500, FactTermination 19; deleted 0; `Result: PASSED` |
| Same result as one load | `check_facts.sql` with `-d HRPayrollDW_test` | totals of stage 3.3: gross 470,712,196.91, headcount 1,044, FTE 1,001.50 |
| Log file | `Get-Content logs/etl_*.log -Tail 40` | the messages of the runs above with time and level; the refused run also has its traceback |

## Stage 4.5 – schedule

| Check | Command | Expected |
|-------|---------|----------|
| Unit tests | `pytest` | `228 passed, 110 deselected` (the 7 tests that start PowerShell are skipped where it is not installed) |
| Code style | `ruff check .` | `All checks passed!` |
| Wrapper by hand | `powershell -File scripts\run_etl.ps1` | the output of `src.etl.run`, `Result: PASSED - ... 0 written`, `finished: exit code 0` |
| Stopped database | `docker stop hr-payroll-sqlserver`, then the command above | `container hr-payroll-sqlserver is exited/..., starting it`, then the same result |
| Register | `powershell -File scripts\register_etl_task.ps1 -At 06:30` | `Registered: HR Payroll ETL, daily at 06:30, ...` |
| Run by the scheduler | `Start-ScheduledTask -TaskName 'HR Payroll ETL'`, after a minute `Get-ScheduledTaskInfo -TaskName 'HR Payroll ETL'` | `LastTaskResult : 0`; new lines `started` and `finished: exit code 0` in `logs/scheduler.log` |
| Remove (optional) | `powershell -File scripts\register_etl_task.ps1 -Unregister` | `Removed: HR Payroll ETL` |
