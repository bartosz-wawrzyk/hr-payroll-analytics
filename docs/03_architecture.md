# Architecture

## 1. Data flow

```
 Python generator (seeded)
        │  CSV exports (HR, payroll, time tracking, budget)
        ▼
 ┌──────────────┐   ┌─────────────────────────────┐   ┌──────────────────┐
 │ stg schema   │──▶│ ETL: Python/pandas + T-SQL  │──▶│ dwh schema       │
 │ raw, as-is   │   │ validate → reject → transform│   │ star schema      │
 └──────────────┘   │ → load (transactional)      │   │ dims, facts, SCD2│
                    └──────────┬──────────────────┘   └────────┬─────────┘
                               ▼                               ▼
                       etl schema: run_log,            rpt schema: views
                       rejected_records                         │
                                                                ▼
                                              Power BI (Power Query, DAX)
                                                                │
                                                                ▼
                                              Notebook + Business Insights
```

## 2. Layers and responsibilities

| Layer | Schema | Responsibility | Must NOT |
|-------|--------|----------------|----------|
| Source | files | Generated CSVs | n/a |
| Staging | `stg` | Raw copy, one table per file, business columns `NVARCHAR(255)` as delivered + `source_row`, `load_run_id`; file metadata (name, SHA-256, size, rows, time) in `etl.stg_load_log` | Apply business logic, trim, type or correct |
| Control | `etl` | `run_log`, `stg_load_log`, `rejected_records`, `watermark` | Store business data |
| Warehouse | `dwh` | Dimensions, facts, constraints, indexes | Hold dirty data |
| Reporting | `rpt` | Views exposing the model to Power BI | Duplicate logic that belongs in DAX |

Division of work: **Python/pandas** does file validation, typing, defect detection, rejection. **T-SQL** does set-based dimension/fact loading (MERGE/INSERT…SELECT) and SCD2. No row-by-row loops in SQL.

## 3. Dimensional model

### Dimensions
| Table | Type | Business key | Notes |
|-------|------|--------------|-------|
| DimEmployee | **SCD2** | employee_id + valid_from | One version per employment period of the source history (ADR-014). Type 2: department, position, location, contract type, FTE. Type 1: birth date, hire date, termination date. `valid_from`, `valid_to` (inclusive, open = 9999-12-31), `is_current`, `version_number`. Age and tenure bands are not stored here (they change with time) but in the monthly snapshot fact. |
| DimDepartment | Type 1 | department_id | `is_active` flag for closed departments. |
| DimPosition | Type 1 | position_id | Includes grade level. |
| DimLocation | Type 1 | location_id | |
| DimContractType | Type 1 | code | |
| DimAbsenceType | Type 1 | code | Flag `is_planned` (drives unplanned absence KPI). |
| DimDate | static | date | Key `yyyymmdd`. Calendar, quarter, year, working-day flag (PL holidays), month-end flag, working days in month. No unknown member (Power BI date table must be contiguous). |

### Facts
| Table | Grain (primary key) | Measures | Keys |
|-------|---------------------|----------|------|
| FactPayroll | month × employee | base, bonus, allowances, overtime pay, gross, employer cost (rate applied once), total cost | employee_id, employee/department/position/location/contract keys, month_key |
| FactEmployment | month × employee (derived from DimEmployee) | active_days, avg_fte, fte_eom, is_active_eom, is_hire, is_termination, age_years, tenure_months | same |
| FactAttendance | working day × employee | regular hours, overtime hours | same, date_key |
| FactAbsence | month × absence event (events spanning months are **split at load**, working days only) | absence days, absence hours (8 h × FTE of each day) | same + absence_type_key, start/end date keys |
| FactTermination | termination (one per employee) | tenure days, age, type, reason, is_voluntary | same, date_key |
| FactBudget | month × department × location | planned cost (same definition as actual: gross + employer cost) | department_key, location_key, month_key |

### Key rules
- Facts store the **point-in-time** employee_key and department/position/location/contract keys, copied from the DimEmployee version valid at the fact's date (monthly facts: the version on the last employed day of the month). This is what makes January costs stay with the January department after a July transfer. `employee_id` is kept as the durable key that defines the grain (ADR-015).
- Monthly facts use `month_key` = date key of the 1st of the month.
- Surrogate keys: `INT IDENTITY` (static reference dimensions: fixed keys). Unknown member row (`-1`) in every dimension except DimDate. Dimension loads never map to `-1`: an unresolved reference stops the load.
- Every fact has its grain as the clustered primary key, date first (idempotency, appends in time order).
- Row counts (estimate, see `04_source_data_spec.md`): FactAttendance ≈ 1.0M, FactPayroll ≈ 55k, FactEmployment ≈ 55k.

### Budget grain
FactBudget has no position or contract-type key. Budget measures return BLANK when any dimension outside Date, Department, Location is filtered. Full rules: `02_kpi_definitions.md`, section 5.

## 4. ETL control design

| Mechanism | Design |
|-----------|--------|
| Full load | `src.etl.run --mode full`: staging reload (one transaction, ADR-010), validation, then `dwh.usp_reset_warehouse` empties facts and DimEmployee and they are rebuilt (ADR-019) |
| Incremental | `--mode incremental`: the complete extract is reconciled with the warehouse; only new, changed and no longer valid rows are written. `etl.watermark` per source refuses older extracts, `dwh.usp_assert_source_complete` refuses truncated files (ADR-020) |
| Idempotency | DELETE / UPDATE / INSERT by business key + unique grain constraints |
| Transactions | One transaction per target table; any failure → rollback, run marked FAILED |
| Recovery | Run the same command again: loads are idempotent. Runs of a killed process are marked FAILED by the next run |
| Concurrency | One ETL command at a time per database (`sp_getapplock`), a second one stops with a message |
| Checks | 32 integrity checks at the end of every run (`dwh.usp_check_*`); any failure marks the run FAILED |
| Rejects | `etl.rejected_records`: run_id, source, row payload, rule_code, reason; written by `src/validation` (ADR-018), replaced per batch through `etl.usp_clear_rejected_records` |
| Logging | `etl.run_log`: run_id, start, end, duration, status, rows_read/loaded/rejected, error_message; `etl.run_step`: time and result per step; `etl.run_table_change`: inserted/updated/deleted/skipped per table; `logs/etl_YYYY-MM.log`: all messages and tracebacks, also of runs that never reached the database (ADR-021) |
| Scheduling | Windows Task Scheduler → `scripts/run_etl.ps1` (starts and awaits the database) → `python -m src.etl.run` (ADR-022) |

Dimension load order: Date, Location, Department, Position → Employee (SCD2) → facts. ContractType and AbsenceType are static reference data in the DDL.

Boundary staging → warehouse (ADR-013): the warehouse reads only typed views `stg.v_<file>`. They convert text to types, exclude rows listed in `etl.rejected_records` and flag `has_type_error`; every load first asserts that no non-rejected row has a type error, then checks required values, duplicates, references and history consistency, and only then opens its transaction.

## 5. Repository layers mapping

`src/generator` → source · `sql/schema` → stg/etl/dwh tables and views · `sql/procedures` → load procedures (incl. SCD2) · `sql/warehouse` → read-only integrity checks · `src/etl`, `src/validation` → ETL · `sql/queries` → analytics (`sql/queries/benchmark` = queries measured in the performance report) · `src/performance` → benchmark runner and index experiments · `sql/indexes/experiments` → candidate index variants · `sql/indexes` → optimization · `powerbi/` → BI.

## 6. Database objects (stage 3.1)

| Object | Purpose |
|--------|---------|
| `sql/schema/010_database_options.sql` | SIMPLE recovery, READ_COMMITTED_SNAPSHOT (ADR-011) |
| `sql/schema/020_schemas.sql` | `stg`, `etl`, `dwh`, `rpt` |
| `sql/schema/030_security.sql` | role `etl_writer`, ETL database user (ADR-012) |
| `sql/schema/040_etl_control.sql` | `etl.run_log`, `etl.stg_load_log`, `etl.usp_truncate_staging_table` |
| `sql/schema/050_staging.sql` | 12 staging tables, the expected layout of the source files |
| `src/etl/setup_db.py` | creates the database and the ETL login (as `sa`), runs `sql/schema/*.sql` in order |
| `src/etl/load_staging.py` | loads a directory of CSV files into `stg` as the ETL login, logs the run |

Scripts follow sqlcmd conventions (`GO` batches, `$(ETL_USER)` variable), so they can also run with `sqlcmd -i`. With sqlcmd always add `-I` (QUOTED_IDENTIFIER ON): procedures that modify `dwh.DimEmployee` need it because of its filtered unique index. pyodbc sets it by default.

## 7. Database objects (stage 3.2)

| Object | Purpose |
|--------|---------|
| `sql/schema/060_etl_rejects.sql` | `etl.rejected_records` (filled by `src/validation`, rules in `05_data_quality_rules.md`) |
| `sql/schema/070_staging_views.sql` | 12 typed views `stg.v_*` |
| `sql/schema/100_dwh_dimensions.sql` | 7 dimensions, unknown members, static contract and absence types |
| `sql/procedures/010_etl_assertions.sql` | `etl.usp_assert_no_type_errors` |
| `sql/procedures/100_load_dim_type1.sql` | `dwh.usp_load_dim_date`, `_location`, `_department`, `_position` |
| `sql/procedures/110_load_dim_employee.sql` | `dwh.usp_load_dim_employee` (SCD2) |
| `sql/procedures/190_load_dimensions.sql` | `dwh.usp_load_dimensions` (all, in order) |
| `sql/warehouse/check_dimensions.sql` | integrity checks, every check must report 0 failures |
| `src/etl/load_warehouse.py` | runs the load procedures as the ETL login |

## 8. Database objects (stage 3.3)

| Object | Purpose |
|--------|---------|
| `sql/schema/080_etl_parameters.sql` | `etl.load_parameter`: cutoff date and employer contribution rate used by the load |
| `sql/schema/110_dwh_facts.sql` | 6 fact tables |
| `sql/procedures/020_etl_parameters.sql` | `etl.usp_set_load_parameters`, `etl.usp_get_load_parameters` |
| `sql/procedures/200-250_load_fact_*.sql` | one load procedure per fact |
| `sql/procedures/290_load_facts.sql` | `dwh.usp_load_facts`, `dwh.usp_load_warehouse` (dimensions + facts) |
| `sql/warehouse/check_facts.sql` | 16 integrity and reconciliation checks, volumes and totals |
| `src/etl/load_warehouse.py` | writes the parameters from `config/parameters.yml` (`--cutoff` overrides), runs the procedures |

## 9. Database objects (stage 3.3b)

| Object | Purpose |
|--------|---------|
| `sql/indexes/010_fact_attendance_columnstore.sql` | `NCCI_FactAttendance` (ADR-016), created by `setup_db` after the procedures |
| `sql/procedures/280_maintain_columnstore.sql` | `dwh.usp_maintain_columnstore`, called at the end of `dwh.usp_load_facts` |
| `sql/indexes/experiments/` | measured variants (`btree.sql`, `columnstore.sql`, `drop.sql`), not part of the setup |
| `sql/queries/benchmark/` | 7 measured report queries |
| `src/performance/benchmark.py`, `experiment.py` | benchmark runner and the end-to-end experiment per variant |
| `docs/08_performance_report.md` | results and decision |

## 10. Database objects (stage 3.4)

| Object | Purpose |
|--------|---------|
| `sql/schema/120_rpt_views.sql` | 15 views in `rpt`, band functions `dwh.itvf_age_band`, `dwh.itvf_tenure_band` (ADR-017) |
| `sql/schema/030_security.sql` | role `report_reader` (SELECT on `rpt`) and the report user |
| `sql/warehouse/check_rpt.sql` | 8 checks of the reporting layer, rows per view |

Power BI model (stage 5): facts `Payroll`, `Employment`, `Attendance`, `Absence`, `Termination`, `Budget` related to `Calendar` (`month_key`/`date_key` → `date_key`), `Department`, `Position`, `Location`, `ContractType`; employee facts also to `Employee` (`employee_key`) and `Absence` to `AbsenceType`. `Budget` relates only to `Calendar`, `Department`, `Location` (rule B2). `Absence.start_date_key`/`end_date_key` are inactive relationships. `LoadParameters` and `UnbudgetedCost` have no relationships.

