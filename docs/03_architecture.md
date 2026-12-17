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
| DimEmployee | **SCD2** | employee_id | Tracked: department, position, location, contract type. `valid_from`, `valid_to`, `is_current`. Non-tracked (age band, hire date) overwritten (Type 1). |
| DimDepartment | Type 1 | department_id | `is_active` flag for closed departments. |
| DimPosition | Type 1 | position_id | Includes grade level. |
| DimLocation | Type 1 | location_id | |
| DimContractType | Type 1 | code | |
| DimAbsenceType | Type 1 | code | Flag `is_planned` (drives unplanned absence KPI). |
| DimDate | static | date | Calendar, quarter, year, working-day flag (PL holidays), month-end flag. |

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
- Surrogate keys: `INT IDENTITY`. Unknown member row (`-1`) in every dimension.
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

Dimension load order: Department, Position, Location, ContractType, AbsenceType, Date → Employee (SCD2) → facts.

## 5. Repository layers mapping

`src/generator` → source · `sql/schema` → stg/etl/dwh DDL · `sql/warehouse` → load logic and SCD2 · `sql/procedures` → load procedures · `src/etl`, `src/validation` → ETL · `sql/queries` → analytics · `sql/indexes` → optimization · `powerbi/` → BI.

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

Scripts follow sqlcmd conventions (`GO` batches, `$(ETL_USER)` variable), so they can also run with `sqlcmd -i`.
