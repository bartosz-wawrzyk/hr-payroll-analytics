/*
    Checks of the reporting layer (stage 3.4). Read-only. From the repository root:
        docker cp sql/warehouse/check_rpt.sql hr-payroll-sqlserver:/tmp/check_rpt.sql
        docker exec -it hr-payroll-sqlserver /opt/mssql-tools18/bin/sqlcmd -C -I -S localhost -U sa -d HRPayrollDW -i /tmp/check_rpt.sql -W -s " | "
    First result: every check with failures = 0. Second result: rows per view. Also run by tests/test_rpt_integration.py.
*/
SET NOCOUNT ON;

EXEC dwh.usp_check_reporting;   -- sql/procedures/300_checks.sql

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
