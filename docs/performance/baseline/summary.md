# Benchmark: baseline

Warm cache, 1 warm-up + 5 measured runs per query, medians. Logical reads = 8 KB pages read (incl. LOB/columnstore), the deterministic metric.

| Query | Rows | Logical reads | CPU ms | Elapsed ms | Client ms |
|-------|-----:|--------------:|-------:|-----------:|----------:|
| q01_payroll_cost_by_department_month | 144 | 956 | 14 | 15 | 16 |
| q02_overtime_by_location_month | 60 | 4,129 | 129 | 22 | 24 |
| q03_overtime_one_department_all_years | 59 | 10,651 | 199 | 27 | 28 |
| q04_employee_attendance_history | 1,085 | 5,612 | 2 | 3 | 6 |
| q05_headcount_fte_by_department_month | 690 | 600 | 19 | 21 | 22 |
| q06_absence_by_type_location | 28 | 447 | 9 | 10 | 11 |
| q07_budget_vs_actual | 384 | 997 | 10 | 12 | 13 |

## Plans (operators reading tables, actual rows)

- **q01_payroll_cost_by_department_month**: Clustered Index Scan dwh.DimDepartment.PK_DimDepartment 14 rows; Clustered Index Scan dwh.DimDate.PK_DimDate 365 rows; Clustered Index Scan dwh.FactPayroll.PK_FactPayroll 54,472 rows
- **q02_overtime_by_location_month**: Clustered Index Scan dwh.DimLocation.PK_DimLocation 6 rows (batch); Clustered Index Scan dwh.DimDate.PK_DimDate 365 rows; Clustered Index Seek dwh.FactAttendance.PK_FactAttendance 211,644 rows
- **q03_overtime_one_department_all_years**: Clustered Index Scan dwh.DimDepartment.PK_DimDepartment 1 rows (batch); Clustered Index Scan dwh.DimDate.PK_DimDate 1,826 rows (batch); Clustered Index Scan dwh.FactAttendance.PK_FactAttendance 188,359 rows (batch); Clustered Index Seek dwh.FactAttendance.PK_FactAttendance 0 rows
- **q04_employee_attendance_history**: Clustered Index Scan dwh.DimDepartment.PK_DimDepartment 14 rows; Index Scan dwh.DimDate.UQ_DimDate_date 1,826 rows; Clustered Index Seek dwh.FactAttendance.PK_FactAttendance 1,085 rows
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
| FactAttendance | 1,006,247 | 80.7 |
| FactBudget | 1,854 | 0.1 |
| FactEmployment | 54,530 | 4.7 |
| FactPayroll | 54,472 | 7.3 |
| FactTermination | 559 | 0.1 |

## Fact indexes

| Table | Index | Type | Key | Included | Used MB |
|---|---|---|---|---|--:|
| FactAbsence | PK_FactAbsence | CLUSTERED | month_key, absence_id |  | 3.3 |
| FactAttendance | PK_FactAttendance | CLUSTERED | date_key, employee_id |  | 80.7 |
| FactBudget | PK_FactBudget | CLUSTERED | month_key, department_key, location_key |  | 0.1 |
| FactEmployment | PK_FactEmployment | CLUSTERED | month_key, employee_id |  | 4.7 |
| FactPayroll | PK_FactPayroll | CLUSTERED | month_key, employee_id |  | 7.3 |
| FactTermination | PK_FactTermination | CLUSTERED | date_key, employee_id |  | 0.1 |
| FactTermination | UQ_FactTermination_employee | NONCLUSTERED | employee_id |  | 0.0 |

## ETL timings (client clock, one run)

| Step | Seconds |
|------|--------:|
| rebuild database | 0.6 |
| staging load: extract 2026-09-30 | 8.7 |
| warehouse load: extract (inserts) | 8.1 |
| staging load: whole window | 8.9 |
| warehouse load: whole window (incr.) | 7.2 |
| warehouse load: idempotent re-run | 5.2 |
