# ETL Documentation

One command loads an extract into the warehouse:

```
python -m src.etl.run --mode incremental --source data/tmp_full_clean
python -m src.etl.run --mode incremental --source data/tmp_full_1005 --cutoff 2026-09-30
python -m src.etl.run --mode full --source data/tmp_full_clean
```

`--database` overrides `MSSQL_DATABASE`; without `--cutoff` the date comes from `config/parameters.yml`.

## 1. Steps

| # | Step | What it does | Where |
|---|------|--------------|-------|
| 1 | staging | Loads 12 CSV files as text, all in one transaction; checks structure, row counts, SHA-256 | `src/etl/staging.py` |
| 2 | validation | Rejects invalid rows with a rule code; stops above 10 % per file | `src/validation/`, [rules](05_data_quality_rules.md) |
| 3 | extract check | Refuses an older or truncated extract (incremental only) and a cutoff month without payroll | `etl.usp_assert_extract_not_older`, `dwh.usp_assert_source_complete` |
| 4 | reset | Only `--mode full`: empties facts and DimEmployee | `dwh.usp_reset_warehouse` |
| 5 | dimensions | Type 1 dimensions, then DimEmployee (SCD Type 2) | `dwh.usp_load_dimensions` |
| 6 | facts | Six facts, columnstore maintenance, then the watermarks | `dwh.usp_load_facts`, `etl.usp_set_watermarks` |
| 7 | checks | 32 integrity and reconciliation checks | `dwh.usp_check_*` |

Nothing in the warehouse changes before step 4 or 5. The ETL login can change the warehouse only through these procedures (ADR-012).

## 2. Modes

| | incremental | full |
|---|---|---|
| Use | normal operation | first load, deliberate return to an older extract, rebuild |
| Writes | only new, changed and no longer valid rows | everything |
| Compared with the last load | yes | no |
| Reports during the run | complete, tables change one after another | incomplete |

Both modes read a complete snapshot and end with the same content. Integration tests prove it after an earlier extract, after defects and after a failure half way.

## 3. Closing a month

Payroll of a month is exported on the 3rd working day of the next month. September is therefore closed with an extract from October: `--extract-through 2026-10-05` in the generator and `--cutoff 2026-09-30` in the ETL. Rows after the cutoff are skipped and counted. For the scheduled run, change `period.cutoff_date` in `config/parameters.yml` or register the task with `-Cutoff`.

## 4. Where to look

| Question | Place |
|----------|-------|
| Did the run succeed, how long did it take, how many rows? | `etl.run_log` |
| Which step failed or was slow? | `etl.run_step` |
| What changed in each table? | `etl.run_table_change` |
| Why was a record rejected? | `etl.rejected_records` |
| Which extract is loaded? | `etl.watermark`, `etl.stg_load_log` (file hashes) |
| Messages and tracebacks, also without a database | `logs/etl_YYYY-MM.log` |
| Did the scheduler start it, was the database up? | `logs/scheduler.log` |

```sql
SELECT TOP (10) run_id, run_type, status, started_at, duration_ms, rows_read, rows_loaded, rows_rejected, error_message
FROM etl.run_log ORDER BY run_id DESC;
```

## 5. Failures

| Message | Cause | What to do |
|---------|-------|------------|
| header does not match, missing file | wrong export | fix the file, run again |
| rejected share above 10 % | poor quality of a file | see `etl.rejected_records`, correct the source |
| older than the last load (50114) | wrong folder or an old extract | load the current one; `--mode full` if going back is intended |
| extract is incomplete (50113), employees missing (50112) | truncated file | export again |
| no payroll for YYYY-MM | extract made before the payroll run | newer extract or earlier `--cutoff` |
| holds months after the cutoff (50107) | cutoff earlier than the loaded data | use the right cutoff or `--mode full` |
| failed checks | the data were loaded but are inconsistent | do not use the reports; investigate the named check |
| another ETL command is running | two runs at once | wait; nothing was done |

After any failure: remove the cause and run the same command again. Loads are idempotent. A run whose process was killed stays `RUNNING` until the next run marks it `FAILED`.

Exit codes: 0 success, 1 failed, 2 wrong arguments, 3 another run is active, 4 database not available (only `run_etl.ps1`), 130 interrupted.

## 6. Schedule (Windows)

```powershell
powershell -File scripts\register_etl_task.ps1 -At 06:30
Start-ScheduledTask -TaskName 'HR Payroll ETL'                       # run it now
Get-ScheduledTaskInfo -TaskName 'HR Payroll ETL'                     # LastTaskResult = exit code
powershell -File scripts\register_etl_task.ps1 -Unregister
```

`scripts/run_etl.ps1` starts the existing container if it is stopped and waits up to 10 minutes until it is healthy. The task runs with normal rights and only while the user is logged on (ADR-022).

The project has no live source system: the task loads the folder it was registered with. Without new files a run writes nothing.

**Warehouse refresh is not report refresh.** The task updates SQL Server only. A Power BI file in Import mode keeps its own copy of the data until *Refresh* is pressed in Power BI Desktop. A scheduled refresh of a published report needs the Power BI service, an account with the right licence and an on-premises data gateway that reaches this database; that is outside the scope of this project.

## 7. Measured times

User's laptop, SQL Server 2022 in Docker, 1.1M source rows, one run each (2026-12-29):

| Run | Total |
|-----|-------|
| Incremental, no changes | 21.2 s (staging 9.0, validation 4.3, dimensions 0.6, facts 6.6, checks 0.6), before the extract check was added |
| Incremental, two new months (45,073 rows written) | 22.3 s |
