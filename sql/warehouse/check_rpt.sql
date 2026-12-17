/*
    Checks of the reporting layer (stage 3.4). Read-only. From the repository root:
        docker cp sql/warehouse/check_rpt.sql hr-payroll-sqlserver:/tmp/check_rpt.sql
        docker exec -it hr-payroll-sqlserver /opt/mssql-tools18/bin/sqlcmd -C -I -S localhost -U sa -d HRPayrollDW -i /tmp/check_rpt.sql -W -s " | "
    First result: every check with failures = 0. Second result: rows per view. Also run by tests/test_rpt_integration.py.
*/
SET NOCOUNT ON;

SELECT check_name, failures
FROM (
    -- Every view returns exactly the rows of its table (no join multiplies or drops rows)
    SELECT N'view rows = table rows' AS check_name,
           (CASE WHEN (SELECT COUNT_BIG(*) FROM rpt.Calendar) <> (SELECT COUNT_BIG(*) FROM dwh.DimDate) THEN 1 ELSE 0 END)
         + (CASE WHEN (SELECT COUNT_BIG(*) FROM rpt.Employee) <> (SELECT COUNT_BIG(*) FROM dwh.DimEmployee) THEN 1 ELSE 0 END)
         + (CASE WHEN (SELECT COUNT_BIG(*) FROM rpt.Department) <> (SELECT COUNT_BIG(*) FROM dwh.DimDepartment) THEN 1 ELSE 0 END)
         + (CASE WHEN (SELECT COUNT_BIG(*) FROM rpt.Position) <> (SELECT COUNT_BIG(*) FROM dwh.DimPosition) THEN 1 ELSE 0 END)
         + (CASE WHEN (SELECT COUNT_BIG(*) FROM rpt.Location) <> (SELECT COUNT_BIG(*) FROM dwh.DimLocation) THEN 1 ELSE 0 END)
         + (CASE WHEN (SELECT COUNT_BIG(*) FROM rpt.ContractType) <> (SELECT COUNT_BIG(*) FROM dwh.DimContractType) THEN 1 ELSE 0 END)
         + (CASE WHEN (SELECT COUNT_BIG(*) FROM rpt.AbsenceType) <> (SELECT COUNT_BIG(*) FROM dwh.DimAbsenceType) THEN 1 ELSE 0 END)
         + (CASE WHEN (SELECT COUNT_BIG(*) FROM rpt.Payroll) <> (SELECT COUNT_BIG(*) FROM dwh.FactPayroll) THEN 1 ELSE 0 END)
         + (CASE WHEN (SELECT COUNT_BIG(*) FROM rpt.Employment) <> (SELECT COUNT_BIG(*) FROM dwh.FactEmployment) THEN 1 ELSE 0 END)
         + (CASE WHEN (SELECT COUNT_BIG(*) FROM rpt.Attendance) <> (SELECT COUNT_BIG(*) FROM dwh.FactAttendance) THEN 1 ELSE 0 END)
         + (CASE WHEN (SELECT COUNT_BIG(*) FROM rpt.Absence) <> (SELECT COUNT_BIG(*) FROM dwh.FactAbsence) THEN 1 ELSE 0 END)
         + (CASE WHEN (SELECT COUNT_BIG(*) FROM rpt.Termination) <> (SELECT COUNT_BIG(*) FROM dwh.FactTermination) THEN 1 ELSE 0 END)
         + (CASE WHEN (SELECT COUNT_BIG(*) FROM rpt.Budget) <> (SELECT COUNT_BIG(*) FROM dwh.FactBudget) THEN 1 ELSE 0 END)
           AS failures
    UNION ALL
    -- Load parameters: one row, both values present
    SELECT N'one row of load parameters',
           CASE WHEN (SELECT COUNT(*) FROM rpt.LoadParameters WHERE data_cutoff_date IS NOT NULL
                      AND employer_contribution_rate IS NOT NULL) = 1 THEN 0 ELSE 1 END
    UNION ALL
    -- No technical or personal columns in the reporting layer
    SELECT N'no dw_* or birth_date columns in rpt', COUNT(*)
    FROM sys.columns AS c JOIN sys.views AS v ON v.object_id = c.object_id
    WHERE v.schema_id = SCHEMA_ID(N'rpt') AND (c.name LIKE N'dw[_]%' OR c.name = N'birth_date')
    UNION ALL
    -- Every snapshot and termination row has its bands
    SELECT N'bands present in Employment', COUNT(*)
    FROM rpt.Employment WHERE age_band IS NULL OR tenure_band IS NULL
    UNION ALL
    SELECT N'bands present in Termination', COUNT(*)
    FROM rpt.Termination WHERE age_band IS NULL OR tenure_band IS NULL
    UNION ALL
    -- Closed-month flag matches the cutoff; facts (budget excepted) only in closed months
    SELECT N'closed months match the cutoff', COUNT(*)
    FROM rpt.Calendar AS c CROSS JOIN rpt.LoadParameters AS p
    WHERE c.is_closed_month <> CASE WHEN c.month_end_date <= p.data_cutoff_date THEN 1 ELSE 0 END
    UNION ALL
    SELECT N'no actuals in open months', COUNT(*)
    FROM rpt.Payroll AS f JOIN rpt.Calendar AS c ON c.date_key = f.month_key
    WHERE c.is_closed_month = 0
    UNION ALL
    -- Unbudgeted cost (B4) is exactly the actual cost without a budget row
    SELECT N'unbudgeted cost = actual without budget',
           CASE WHEN ISNULL((SELECT SUM(actual_cost) FROM rpt.UnbudgetedCost), 0)
                     = ISNULL((SELECT SUM(p.total_cost) FROM rpt.Payroll AS p
                               WHERE NOT EXISTS (SELECT 1 FROM rpt.Budget AS b WHERE b.month_key = p.month_key
                                                 AND b.department_key = p.department_key
                                                 AND b.location_key = p.location_key)), 0)
                THEN 0 ELSE 1 END
) checks;

SELECT view_name = N'Calendar', row_count = COUNT_BIG(*) FROM rpt.Calendar
UNION ALL SELECT N'Employee', COUNT_BIG(*) FROM rpt.Employee
UNION ALL SELECT N'Department', COUNT_BIG(*) FROM rpt.Department
UNION ALL SELECT N'Position', COUNT_BIG(*) FROM rpt.Position
UNION ALL SELECT N'Location', COUNT_BIG(*) FROM rpt.Location
UNION ALL SELECT N'ContractType', COUNT_BIG(*) FROM rpt.ContractType
UNION ALL SELECT N'AbsenceType', COUNT_BIG(*) FROM rpt.AbsenceType
UNION ALL SELECT N'Payroll', COUNT_BIG(*) FROM rpt.Payroll
UNION ALL SELECT N'Employment', COUNT_BIG(*) FROM rpt.Employment
UNION ALL SELECT N'Attendance', COUNT_BIG(*) FROM rpt.Attendance
UNION ALL SELECT N'Absence', COUNT_BIG(*) FROM rpt.Absence
UNION ALL SELECT N'Termination', COUNT_BIG(*) FROM rpt.Termination
UNION ALL SELECT N'Budget', COUNT_BIG(*) FROM rpt.Budget
UNION ALL SELECT N'UnbudgetedCost', COUNT_BIG(*) FROM rpt.UnbudgetedCost
UNION ALL SELECT N'LoadParameters', COUNT_BIG(*) FROM rpt.LoadParameters;
