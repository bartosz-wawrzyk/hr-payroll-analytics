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
| Table | Grain | Measures | Keys |
|-------|-------|----------|------|
| FactPayroll | employee × month | base, bonus, allowances, overtime pay, gross, employer cost | employee_key, dept/position/location/contract keys, date_key |
| FactEmployment | employee × month | fte, avg_fte, is_active_eom, is_hire, is_termination | same |
| FactAttendance | employee × working day | worked hours, overtime hours | employee_key, dept key, date_key |
| FactAbsence | absence event × month (events spanning months are **split at load**) | absence days, absence hours | employee_key, absence_type_key, date_key |
| FactTermination | termination event | tenure days, type (voluntary/involuntary), reason | employee_key, dept key, date_key |
| FactBudget | department × location × month | planned cost (same definition as actual: gross + employer cost) | department_key, location_key, date_key |

### Key rules
- Facts store the **point-in-time** employee_key and department/position/location keys, resolved at load by effective date. This is what makes January costs stay with the January department after a July transfer.
- Surrogate keys: `INT IDENTITY` (static reference dimensions: fixed keys). Unknown member row (`-1`) in every dimension except DimDate. Dimension loads never map to `-1`: an unresolved reference stops the load.
- Every fact has a UNIQUE constraint on its grain (this enforces idempotency).
- Row counts (estimate, see `04_source_data_spec.md`): FactAttendance ≈ 1.0M, FactPayroll ≈ 55k, FactEmployment ≈ 55k.

### Budget grain
FactBudget has no position or contract-type key. Budget measures return BLANK when any dimension outside Date, Department, Location is filtered. Full rules: `02_kpi_definitions.md`, section 5.

## 4. ETL control design

| Mechanism | Design |
|-----------|--------|
| Full load | Truncate stg + reload (all files in one transaction, ADR-010); dimensions/facts rebuilt in dependency order |
| Incremental | Watermark per source (`etl.watermark`); load only rows newer than the watermark or with a changed hash |
| Idempotency | MERGE on business key + unique grain constraints |
| Transactions | One transaction per target table; any failure → rollback, run marked FAILED |
| Recovery | Re-run after failure resumes safely because loads are idempotent |
| Rejects | `etl.rejected_records`: run_id, source, row payload, rule_code, reason |
| Logging | `etl.run_log`: run_id, start, end, duration, status, rows_read/loaded/rejected, error_message |
| Scheduling | Windows Task Scheduler → `python -m src.etl.run` |

Dimension load order: Date, Location, Department, Position → Employee (SCD2) → facts. ContractType and AbsenceType are static reference data in the DDL.

Boundary staging → warehouse (ADR-013): the warehouse reads only typed views `stg.v_<file>`. They convert text to types, exclude rows listed in `etl.rejected_records` and flag `has_type_error`; every load first asserts that no non-rejected row has a type error, then checks required values, duplicates, references and history consistency, and only then opens its transaction.

## 5. Repository layers mapping

`src/generator` → source · `sql/schema` → stg/etl/dwh tables and views · `sql/procedures` → load procedures (incl. SCD2) · `sql/warehouse` → read-only integrity checks · `src/etl`, `src/validation` → ETL · `sql/queries` → analytics · `sql/indexes` → optimization · `powerbi/` → BI.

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
| `sql/schema/060_etl_rejects.sql` | `etl.rejected_records` (filled in stage 4) |
| `sql/schema/070_staging_views.sql` | 12 typed views `stg.v_*` |
| `sql/schema/100_dwh_dimensions.sql` | 7 dimensions, unknown members, static contract and absence types |
| `sql/procedures/010_etl_assertions.sql` | `etl.usp_assert_no_type_errors` |
| `sql/procedures/100_load_dim_type1.sql` | `dwh.usp_load_dim_date`, `_location`, `_department`, `_position` |
| `sql/procedures/110_load_dim_employee.sql` | `dwh.usp_load_dim_employee` (SCD2) |
| `sql/procedures/190_load_dimensions.sql` | `dwh.usp_load_dimensions` (all, in order) |
| `sql/warehouse/check_dimensions.sql` | integrity checks, every check must report 0 failures |
| `src/etl/load_warehouse.py` | runs the load procedures as the ETL login |
