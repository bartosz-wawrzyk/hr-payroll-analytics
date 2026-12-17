# Benchmark: columnstore

Warm cache, 1 warm-up + 5 measured runs per query, medians. Logical reads = 8 KB pages read (incl. LOB/columnstore), the deterministic metric.

| Query | Rows | Logical reads | CPU ms | Elapsed ms | Client ms |
|-------|-----:|--------------:|-------:|-----------:|----------:|
| q01_payroll_cost_by_department_month | 144 | 956 | 14 | 15 | 17 |
| q02_overtime_by_location_month | 60 | 262 | 9 | 10 | 11 |
| q03_overtime_one_department_all_years | 59 | 258 | 10 | 11 | 13 |
| q04_employee_attendance_history | 1,085 | 298 | 1 | 2 | 5 |
| q05_headcount_fte_by_department_month | 690 | 600 | 20 | 21 | 23 |
| q06_absence_by_type_location | 28 | 447 | 8 | 10 | 11 |
| q07_budget_vs_actual | 384 | 997 | 10 | 13 | 14 |

## Plans (operators reading tables, actual rows)

- **q01_payroll_cost_by_department_month**: Clustered Index Scan dwh.DimDepartment.PK_DimDepartment 14 rows; Clustered Index Scan dwh.DimDate.PK_DimDate 365 rows; Clustered Index Scan dwh.FactPayroll.PK_FactPayroll 54,472 rows
- **q02_overtime_by_location_month**: Clustered Index Scan dwh.DimDate.PK_DimDate 365 rows (batch); Clustered Index Scan dwh.DimLocation.PK_DimLocation 6 rows (batch); Index Scan dwh.FactAttendance.NCCI_FactAttendance 211,644 rows (batch)
- **q03_overtime_one_department_all_years**: Clustered Index Scan dwh.DimDate.PK_DimDate 1,826 rows (batch); Clustered Index Scan dwh.DimDepartment.PK_DimDepartment 1 rows (batch); Index Scan dwh.FactAttendance.NCCI_FactAttendance 188,359 rows (batch)
- **q04_employee_attendance_history**: Clustered Index Scan dwh.DimDepartment.PK_DimDepartment 14 rows (batch); Index Scan dwh.FactAttendance.NCCI_FactAttendance 1,085 rows (batch); Index Scan dwh.DimDate.UQ_DimDate_date 1,085 rows (batch); Clustered Index Seek dwh.DimDate.PK_DimDate 0 rows
  - missing index: impact 87.5%: dwh.FactAttendance (employee_id) INCLUDE (department_key, regular_hours, overtime_hours)
- **q05_headcount_fte_by_department_month**: Clustered Index Scan dwh.DimDepartment.PK_DimDepartment 14 rows; Clustered Index Scan dwh.FactEmployment.PK_FactEmployment 54,530 rows
- **q06_absence_by_type_location**: Clustered Index Scan dwh.DimLocation.PK_DimLocation 6 rows; Clustered Index Scan dwh.DimAbsenceType.PK_DimAbsenceType 7 rows; Clustered Index Scan dwh.DimDate.PK_DimDate 365 rows; Clustered Index Scan dwh.FactAbsence.PK_FactAbsence 32,822 rows
- **q07_budget_vs_actual**: Clustered Index Scan dwh.DimDepartment.PK_DimDepartment 14 rows; Clustered Index Scan dwh.DimLocation.PK_DimLocation 6 rows; Clustered Index Scan dwh.DimDate.PK_DimDate 365 rows; Clustered Index Scan dwh.FactBudget.PK_FactBudget 1,854 rows; Clustered Index Scan dwh.DimDate.PK_DimDate 365 rows; Clustered Index Scan dwh.FactPayroll.PK_FactPayroll 54,472 rows

## Tables

| Table | Rows | Used MB |
|-------|-----:|--------:|
| DimAbsenceType | 7 | 0.0 |
| DimContractType | 4 | 0.0 |
| DimDate | 1,826 | 0.3 |
| DimDepartment | 14 | 0.0 |
| DimEmployee | 2,845 | 0.6 |
| DimLocation | 6 | 0.0 |
| DimPosition | 41 | 0.0 |
| FactAbsence | 32,822 | 3.3 |
| FactAttendance | 1,006,247 | 141.6 |
| FactBudget | 1,854 | 0.1 |
| FactEmployment | 54,530 | 4.7 |
| FactPayroll | 54,472 | 7.3 |
| FactTermination | 559 | 0.1 |

## Fact indexes

| Table | Index | Type | Key | Included | Used MB |
|---|---|---|---|---|--:|
| FactAbsence | PK_FactAbsence | CLUSTERED | month_key, absence_id |  | 3.3 |
| FactAttendance | NCCI_FactAttendance | NONCLUSTERED COLUMNSTORE |  | date_key, employee_id, department_key, position_key, location_key, contract_type_key, regular_hours, overtime_hours | 60.9 |
| FactAttendance | PK_FactAttendance | CLUSTERED | date_key, employee_id |  | 80.7 |
| FactBudget | PK_FactBudget | CLUSTERED | month_key, department_key, location_key |  | 0.1 |
| FactEmployment | PK_FactEmployment | CLUSTERED | month_key, employee_id |  | 4.7 |
| FactPayroll | PK_FactPayroll | CLUSTERED | month_key, employee_id |  | 7.3 |
| FactTermination | PK_FactTermination | CLUSTERED | date_key, employee_id |  | 0.1 |
| FactTermination | UQ_FactTermination_employee | NONCLUSTERED | employee_id |  | 0.0 |

## ETL timings (client clock, one run)

| Step | Seconds |
|------|--------:|
| rebuild database | 0.7 |
| create variant indexes (empty tables) | 0.0 |
| staging load: extract 2026-09-30 | 9.1 |
| warehouse load: extract (inserts) | 10.6 |
| staging load: whole window | 9.4 |
| warehouse load: whole window (incr.) | 7.9 |
| warehouse load: idempotent re-run | 5.6 |
| post-load index maintenance | 1.7 |
