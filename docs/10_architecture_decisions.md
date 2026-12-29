# Architecture Decisions

Format: context → decision → consequences. Status: **Accepted** unless noted.

## ADR-001: SQL Server as the database
- **Context:** the source spec listed PostgreSQL in the stack table by mistake; the architecture and setup sections specify SQL Server.
- **Decision (confirmed):** Microsoft SQL Server (Developer edition, free; Docker image available).
- **Why:** native Power BI integration, T-SQL `MERGE` and SQL Server Agent/Task Scheduler fit the Windows toolchain, strong demand in the target job market.
- **Consequences:** Power BI Desktop requires Windows anyway; T-SQL syntax throughout; PostgreSQL port is out of scope.

## ADR-002: Hybrid ETL — Python for validation, T-SQL for loading
- **Decision:** pandas validates and rejects; set-based T-SQL loads dimensions, facts and SCD2.
- **Why:** pandas is the right tool for row-level defect detection; the database is the right tool for set-based merges and keeps transactions in one place.
- **Consequences:** logic lives in two languages; boundary is explicit (Python never writes to `dwh`, only to `stg`, `etl`).

## ADR-003: Star schema
- **Decision:** Kimball-style star schema.
- **Why:** matches Power BI's model, simple DAX, good scan performance.
- **Consequences:** some denormalization (department key duplicated on facts).

## ADR-004: SCD2 only on DimEmployee tracked attributes
- **Decision:** SCD2 for department, position, location, contract type. Other dimensions are Type 1.
- **Why:** employee movement is the only change that must alter historical cost attribution. SCD2 everywhere adds complexity without analytical value.
- **Consequences:** a department rename or closure is not versioned (accepted limitation).
- **Amended by ADR-014:** FTE is versioned as well, because a version is one period of the source history.

## ADR-005: Monthly snapshot fact for employment
- **Decision:** `FactEmployment` at employee × month grain with `avg_fte`.
- **Why:** consistent grain with payroll; turnover and cost per FTE need period-based FTE; avoids point-in-time scans of employment history.
- **Consequences:** daily headcount is not available; month-end snapshot is the reporting standard.

## ADR-006: Absence events split by month at load
- **Decision:** an absence spanning two months becomes two fact rows.
- **Why:** otherwise monthly absence rate is wrong at month boundaries.
- **Consequences:** event count ≠ row count; distinct event id kept for event-level analysis.

## ADR-007: Windows Task Scheduler, no Airflow
- **Decision:** Task Scheduler for scheduling.
- **Why:** one job, one machine; an orchestrator adds infrastructure without benefit.
- **Consequences:** no DAG UI, no retries — compensated by idempotent loads and `etl.run_log`.

## ADR-008: SQL Server runs in Docker; Python runs locally
- **Decision:** SQL Server 2022 Developer in a Docker container (`docker-compose.yml`). Python runs in a local virtualenv. Not everything is containerized.
- **Why:** one command gives any reviewer an identical database; the same image runs as a service in GitHub Actions for integration tests; nothing is installed on the host.
- **Consequences:** requires Docker Desktop with WSL2 on Windows and ~2 GB RAM for the container. Power BI Desktop connects to `localhost,1433`. ETL uses a dedicated least-privilege login, not `sa`.

## ADR-009: Budget grain = department × location × month
- **Context:** the spec defined budget at department × month. A location slicer would then make the budget page unusable or misleading.
- **Decision:** add location to the budget grain. Position and contract type stay out.
- **Why:** removes a false-variance risk for a negligible cost (~2,000 rows).
- **Consequences:** generator must produce a budget per department-location pair; filters below the grain return BLANK (rule B2).

## ADR-010: Staging loaded by Python (pyodbc fast_executemany), all files in one transaction
- **Context:** the files are on the Windows host, SQL Server runs in a Linux container. `BULK INSERT` would need the files mounted into the container and the server-level permission `ADMINISTER BULK OPERATIONS` for the ETL login.
- **Decision:** the loader streams each CSV with the `csv` module and inserts 20,000-row chunks with `fast_executemany` and explicit parameter types. All 12 files are loaded in one transaction. Every business column is `NVARCHAR(255)`; empty string becomes NULL, nothing else is changed. Structural problems (missing file, header different from the staging DDL, wrong field count, BOM, invalid UTF-8, value over 255 characters) fail the whole load; field-level defects are loaded as delivered and rejected later by the ETL. The staging DDL is the single source of truth for the file layout. File metadata is stored once per file in `etl.stg_load_log`, not on every row.
- **Why:** no shared file system, no server-level permission, same code on Windows and in GitHub Actions. One transaction means staging always holds one complete batch, never a mix of two extracts. Reconciliation (rows in file = rows in table, SHA-256 of the file) is enforced by a CHECK constraint.
- **Consequences:** slower than `BULK INSERT`; throughput is measured and reported by the loader (stage 7 performance report). If it becomes a bottleneck, `BULK INSERT` from a mounted folder is the fallback. A ~1M-row transaction grows the log temporarily (acceptable with SIMPLE recovery).

## ADR-011: SIMPLE recovery model and READ_COMMITTED_SNAPSHOT
- **Decision:** the warehouse database uses SIMPLE recovery and row versioning for READ COMMITTED.
- **Why:** the warehouse can be rebuilt from the source files, so point-in-time restore has no value, while FULL recovery would need log backups. Row versioning lets Power BI read committed data while an ETL transaction is open, without blocking either side.
- **Consequences:** no log backups and no point-in-time restore; version store in tempdb during loads.

## ADR-012: Least-privilege ETL login
- **Decision:** `setup_db.py` (as `sa`) creates the login from `.env`; the password is passed as a parameter and quoted by `QUOTENAME`, never written into a script. The login's database user is a member of role `etl_writer`: SELECT/INSERT on `stg`, SELECT/INSERT/UPDATE/EXECUTE on `etl`, no DDL, no DELETE. `TRUNCATE` (which needs ALTER) goes through `etl.usp_truncate_staging_table`, `EXECUTE AS OWNER`, which accepts only names of existing `stg` tables. Write access to `dwh` will be given only through load procedures (stage 3.4).
- **Why:** an ETL bug or a leaked ETL password cannot drop or alter objects or touch data outside its layers.
- **Consequences:** every new permission is an explicit change in `030_security.sql`. Integration tests check the denied statements. They run on a separate database (`MSSQL_TEST_DATABASE`) that the test fixture recreates.

## ADR-013: Boundary between staging and warehouse: reject list + typed views
- **Context:** the warehouse must be loaded only from valid records, while staging keeps every row as delivered. Alternatives: (A) Python records only the identity of rejected rows and SQL types the rest; (B) Python writes a second, typed and cleaned copy (`cln` schema).
- **Decision (A, confirmed with the user):** `etl.rejected_records` holds `(load_run_id, table_name, source_row, rule_code, reason)`. Typed views `stg.v_<file>` convert text to the target types, exclude rejected rows and expose `has_type_error`. Every load procedure first calls `etl.usp_assert_no_type_errors`: a non-rejected value that cannot be converted stops the load (`TRY_CONVERT` alone would write NULL silently). Conversions are strict: dates only `yyyy-mm-dd`, codes only ASCII letters, digits and `_`, no more decimal places than the target scale, booleans only `0`/`1`.
- **Why:** no second copy of ~1.1M rows; one place that defines types; Python decides validity, SQL never decides it silently. Option B would define types twice (pandas and DDL) and they would drift.
- **Consequences:** the views are the only entry point to staging for `dwh`. Stage 4 must reject every defect before the load, including the consequences of a rejection (e.g. a rejected employment period leaves a gap in the history, which the SCD2 guard refuses: the validation must then reject the employee's whole history or the guard will stop the load).

## ADR-014: DimEmployee SCD2 derived from the source history
- **Context:** the HRIS export already contains effective-dated history (`employment.csv`, one row per period) and retroactive corrections (a contract type entered wrongly and corrected weeks later). The first plan merged consecutive periods that differ only in FTE into one version. During implementation this turned out to be wrong: a correction can make two periods equal, so a version would disappear and every fact pointing at it would need a new key.
- **Decision:** one dimension version = one employment period, business key `(employee_id, valid_from)`. Type 2: department, position, location, contract type, FTE. Type 1 (same value in every version): birth date, hire date, termination date. Each load computes the target versions from staging and reconciles: DELETE versions that no longer exist, UPDATE changed versions (closing the open version, corrections in place with the same surrogate key, Type 1 attributes), INSERT new versions, in this order so that the filtered unique index "one current version per employee" holds at every step. Explicit statements instead of `MERGE` (readability, known `MERGE` defects with filtered indexes). Before the transaction the procedure refuses: missing values, duplicate keys, unresolved references, employees missing in `employees.csv`, and periods that overlap, leave a gap or end before they start.
- **Why:** comparing a snapshot with the current version (classic SCD2) cannot represent changes that are reported late or corrected; the source's effective dates can. Stable surrogate keys keep facts correct after a correction.
- **Consequences:** slightly more versions (FTE changes, about 2 % of periods). A correction rewrites history in place, which is intended: the old value was an error, not a state of the world. A deleted version that facts still reference stops the load through the foreign key (stage 3.3) instead of leaving facts pointing at nothing. (Amended by ADR-019.) `is_current` marks the latest version also for terminated employees; employment status comes from `termination_date` and the facts.

## ADR-015: Fact tables: grain keys, point in time, cutoff, reconciliation
- **Grain and keys:** each fact's primary key is its grain, clustered with the date first (`month_key`/`date_key`, then `employee_id` or the event id); no surrogate fact id. `employee_id` stays in the employee facts as the durable key: the grain is "employee × month", not "version × month", and a correction that moves a row to another version is an UPDATE, not a delete and insert. Monthly facts use `month_key` = 1st of the month.
- **Point in time:** keys come from the DimEmployee version valid at the fact's date: attendance and termination on the day; payroll and the monthly snapshot on the last employed day of the month (latest version overlapping the month), so cost and FTE of one employee-month always land in the same department; absence days each get the version of the day (FTE of the day for the hours), the month segment takes the keys of its last day. Department, position, location and contract keys are copied into every employee fact, so every report filter works on every fact without going through DimEmployee.
- **FactEmployment** is derived from DimEmployee and the calendar, not from a file: active days, average FTE over the month (partial months), FTE and headcount at month end, hire/termination flags, age and tenure on the last employed day (age and tenure bands are built from these in the report).
- **Parameters:** cutoff date and employer contribution rate are written by the ETL from `config/parameters.yml` into `etl.load_parameter` before every load (`--cutoff` overrides the date for an extract) and read by the procedures. The cutoff must be a month end. Employer cost = `ROUND(gross × rate, 2)` per employee-month, applied once in `usp_load_fact_payroll`; a rate change updates every payroll row.
- **Cutoff:** nothing dated after the cutoff enters a fact (rows are counted as `skipped` in the result), except FactBudget, which keeps the full plan year for the forecast (rule B3). Loading with a cutoff earlier than facts already in the warehouse is refused (error 50107) instead of silently cutting history.
- **Load pattern:** as the dimensions: guards with row numbers before the transaction (missing values, duplicate grain, source model rules D06/D09/D10/D12, unknown references, rows outside every employment period such as D13), then DELETE / UPDATE / INSERT by grain in one transaction per fact. The source is always a complete snapshot up to the extract date, so the warehouse writes only new and changed rows (stage 4 adds watermarks and run logging).
- **Foreign keys** from every fact to every dimension: a DimEmployee version still used by facts cannot be deleted (ADR-014), the load stops instead (amended by ADR-019: such facts are removed with the version).
- **Indexes:** only the clustered grain keys in this step. Analytic indexes are added in step 3.3b after a baseline measurement of selected queries, so their effect is measured, not assumed.

## ADR-016: Analytic indexing: one nonclustered columnstore index on FactAttendance
- **Context:** baseline measurement (docs/08_performance_report.md) of 7 report queries on the full data: all facts except FactAttendance are below 1,000 pages; on FactAttendance (1M rows, 81 MB) a department filter scans the whole table (10,651 reads) and an employee filter performs one seek per calendar day (5,612 reads for 1,085 rows). Two variants were measured with the same procedure: two covering B-tree indexes and one nonclustered columnstore index.
- **Decision:** `NCCI_FactAttendance` (8 columns used by the reports), created by `sql/indexes/010_fact_attendance_columnstore.sql`; the rowstore clustered primary key stays for the ETL. No analytic index on the other facts. The ETL compresses columnstore delta rowgroups after every fact load (`dwh.usp_maintain_columnstore`, `EXECUTE AS OWNER`, because ALTER INDEX is outside the ETL login's rights).
- **Why:** 16× and 41× fewer reads and 14-20× less CPU on the aggregations (q02, q03); the compressed data of 1M rows take 1.8 MB versus 95.3 MB for the B-tree pair (the 60.9 MB measured right after the load were mostly delta and tombstone rowgroups awaiting cleanup), one index to maintain, similar ETL cost (+4.2 s on a 1M-row first load). The B-tree pair wins only the single-employee lookup (21 vs 298 reads), which takes 2 ms either way; its department index made q03 slower in elapsed time (serial row mode instead of parallel batch mode).
- **Rejected:** the optimizer's missing-index suggestion `(employee_id) INCLUDE (...)` under columnstore (87.5 % estimated impact on a 2 ms query, at the cost of 53 MB and slower inserts).
- **Consequences:** updates and deletes on FactAttendance mark rows in the columnstore's delete bitmap, and every load adds a new compressed rowgroup (monthly loads of ~20,000 rows would accumulate small rowgroups); a periodic `REORGANIZE` (merges small rowgroups) or `REBUILD`, e.g. quarterly, keeps compression and rowgroup elimination effective. Every new index is added only with a before/after measurement (`src/performance/experiment.py`).

## ADR-017: Reporting layer `rpt` and a read-only report login
- **Decision:** Power BI reads only views in schema `rpt`: one per dimension and fact (`Calendar`, `Employee`, `Department`, `Position`, `Location`, `ContractType`, `AbsenceType`, `Payroll`, `Employment`, `Attendance`, `Absence`, `Termination`, `Budget`), plus `LoadParameters` (cutoff and employer rate, one row) and `UnbudgetedCost` (rule B4, data-quality list). A dedicated login (`MSSQL_REPORT_USER`, role `report_reader`) has SELECT on `rpt` and nothing else; the views read `dwh`/`etl` through ownership chaining.
- **Content rules:** no measures or KPI logic (DAX owns them); technical columns (`dw_*`) hidden; birth dates not exposed (age and bands only: data minimization, even for synthetic data); shared categorizations computed once in SQL (age and tenure bands with sort order, closed-month and after-cutoff flags in `Calendar`); snake_case names, display names in Power Query.
- **Why:** a stable contract lets the warehouse change without breaking the report; the report login cannot read staging, run loads or see personal columns; Power BI and SQL use the same cutoff (`rpt.LoadParameters`) instead of a value typed into the report.
- **Consequences:** `rpt.Employee` carries no keys to other dimensions: department, position, location and contract are related directly to the facts (no snowflake, no ambiguous filter paths in the model). Every new column for the report is an explicit view change, checked by `sql/warehouse/check_rpt.sql`.


## ADR-018: Validation: one code per record, whole-employee exclusion, quality gate
- **Context:** ADR-013 leaves the decision about validity to Python. Rejecting a single employment period leaves a gap that the SCD2 guard refuses, and some rows break two rules at once (15 of the 144 attendance rows on an absence day also exceed 8 h x FTE).
- **Decision (confirmed with the user):**
  - A record gets one code, the first rule it breaks; records are compared only with valid records.
  - An error in `employees` or `employment` excludes the whole employee; the remaining valid rows get code C01 with the root cause.
  - Conflicting rows for one key (D02) are all rejected.
  - The run stops when more than 10 % of a file is rejected (`quality.max_rejected_share`).
  - Power BI and the analysis use the warehouse loaded from clean data; the defect data set goes to the test database.
- **Why:** one code makes the result comparable with the injected defects. Nothing in the source says which of two conflicting amounts is right, so keeping one would be a guess. Mapping a bad period to an "Unknown" department would repair only a missing or unknown department, not dates, overlaps or FTE.
- **Consequences:** exclusion is expensive: 51 employees (3.2 %) and, together with payroll errors, 5.9 % of gross pay in the defect data set. C01 rows are stored without a copy of their content. In an incremental load an employee who was valid before can be excluded later; the facts already loaded are then removed (ADR-019).

## ADR-019: Pipeline: two modes, removal of excluded employees, one run at a time
- **Context:** the steps staging, validation and warehouse load existed as separate commands. Loading defect data over an existing warehouse stopped at a foreign key (ADR-014, ADR-015): an employee valid in one extract can be rejected in the next (E00504: valid on 2026-09-30, overlapping periods in the full extract).
- **Decision:** `python -m src.etl.run --mode full|incremental` runs staging, validation, load and checks as one logged run.
  - **Incremental** reconciles the complete extract with the warehouse. A DimEmployee version that is no longer valid is deleted together with its facts in one transaction; the fact loads write back what is still valid. This replaces the foreign-key stop of ADR-014 and ADR-015.
  - **An employee missing from the source file altogether** stops the load (error 50112). Leavers stay in the export, so a disappearance means a truncated or older file. Rejected is not the same as missing.
  - **Full** empties facts and DimEmployee after the validation has passed, then rebuilds them.
  - **One run at a time:** a session lock (`sp_getapplock`). SQL Server releases it when the process dies, and the next run marks the abandoned run FAILED.
  - **Checks are procedures** (`dwh.usp_check_*`), because the ETL login cannot read `dwh`. The scripts in `sql/warehouse` call the same procedures.
- **Why:** the content after an incremental run depends only on the extract, not on the order of earlier runs. That makes it testable: it must equal a full rebuild.
- **Consequences:** steps commit separately. After a failure in the middle, dimensions and some facts can already be new; the run is FAILED and the same command repairs it. During a full run reports see incomplete data, so incremental is the normal mode. `etl.run_table_change` holds only completed steps. A run whose checks fail has already written its data.
- A truncated payroll, attendance or absence file is refused since ADR-020.

## ADR-020: Incremental load from complete snapshots, guarded by watermarks and a completeness check
- **Context:** the exports are complete snapshots, not deltas. Reconciling them handles corrections and deletions without extra logic, but an old or truncated file looks like a mass deletion.
- **Decision:** keep snapshots. Before an incremental run touches the warehouse it checks the extract:
  - `etl.watermark` holds the latest change date per file (`modified_at`, attendance: `work_date`) of the extract loaded last. A file with an older date is refused (50114). All readable rows count, also rejected ones; future dates are ignored.
  - Records already loaded must still be in the file. More than 1 % missing per file (`quality.max_missing_share`) stops the run (50113).
  - `--mode full` compares nothing: it is the deliberate way back to an older extract, and it resets the watermarks.
- **Why 1 %:** measured on the generated extracts, valid pairs have at most 0.5 % of payroll keys missing (258 of 54,472, rows whose employee id arrived damaged) and none in the other files loaded as facts. Going back two months loses 3-6 % of payroll, attendance and absences.
- **Rejected:** true delta extracts. They would need deletion markers from the source and would save only the staging and validation time (about 13 s of a 21 s run without changes on the user's laptop).
- **Consequences:** a file cut by less than 1 % passes, and its missing records are deleted; the count is written to `etl.run_step`. A full run does not detect a truncated file. The separate commands `load_staging` and `load_warehouse` have none of these guards.
- **Payroll of the cutoff month (confirmed with the user):** payroll of a month is exported on the 3rd working day of the next one. An extract made on the last day of the month has headcount but no cost for that month, which would look like a drop to zero. The pipeline refuses it in both modes. A month is therefore closed with an extract from the following month, e.g. `--extract-through 2026-10-05` with `--cutoff 2026-09-30`; rows after the cutoff are skipped and counted. The rule checks that payroll of the month exists, not that every employee has it.
- **Leavers of the extract day:** the source exports a termination on the last day of work and closes the employment period one day later. Found with the extract of 2026-10-05 (E00050): the check "last version ends on termination date" failed. It now accepts an open last period when the termination is after the cutoff; up to the cutoff it stays an error.

## ADR-021: Log file and exit codes of the ETL commands
- **Context:** `etl.run_log` cannot describe a run that never reached the database, and a scheduled task has no console.
- **Decision:** every ETL command appends to `logs/etl_YYYY-MM.log` (git-ignored): time, process, command, level, message, and the traceback of a failure. The console shows the same messages without tracebacks; errors go to stderr. Exit codes: 0 success, 1 failed, 2 wrong arguments, 3 another run is active, 130 interrupted.
- **Why:** a monthly file instead of a rotating handler, because renaming an open file fails on Windows when a second process writes to it. A separate code for "busy" lets the scheduler tell a harmless overlap from a failure.
- **Consequences:** old files are not deleted automatically. When the log file cannot be written, the command warns and continues. `setup_db` and the generator still print to the console only.

## ADR-022: Scheduled run: user task and a PowerShell wrapper
- **Context:** ADR-007 chose Windows Task Scheduler. The database runs in Docker Desktop, which starts only after the user logs on and does not start the container by itself.
- **Decision:** the task calls `scripts/run_etl.ps1`, which starts the existing container if needed, waits until it is healthy and runs `src.etl.run --mode incremental`. The task belongs to the current user, runs with normal rights and only while the user is logged on. It runs daily, makes up a missed start and ignores a second start.
- **Why:** a task that also runs without a logon would need a stored Windows password and would still find no Docker. The wrapper has its own exit code (4) and log, so "database not available" is distinguishable from "ETL failed".
- **Consequences:** no run on a computer without a logged-on user; for a server, use a SQL Server service and a service account. No notification about failures: `Get-ScheduledTaskInfo` and `logs/scheduler.log` have to be looked at. The scripts work with Windows PowerShell 5.1 and are tested with stand-ins for docker and the ETL.
