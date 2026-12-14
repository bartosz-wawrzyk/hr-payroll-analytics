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
| Staging | `stg` | Raw copy, all columns as text + `load_id`, `loaded_at`, `source_file` | Apply business logic |
| Control | `etl` | `run_log`, `rejected_records`, `watermark` | Store business data |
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
| Full load | Truncate stg + reload; dimensions/facts rebuilt in dependency order |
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
