/*
    Integrity checks of the facts (stage 3.3). Read-only. From the repository root:
        docker cp sql/warehouse/check_facts.sql hr-payroll-sqlserver:/tmp/check_facts.sql
        docker exec -it hr-payroll-sqlserver /opt/mssql-tools18/bin/sqlcmd -C -I -S localhost -U sa -d HRPayrollDW -i /tmp/check_facts.sql
    First result: every check with failures = 0 when the warehouse is consistent. The reconciliation checks
    compare with the current staging batch, so run them right after a load. Second result: volumes and totals.
    Also executed by tests/test_facts_integration.py.
*/
SET NOCOUNT ON;
DECLARE @cutoff DATE = (SELECT date_value FROM etl.load_parameter WHERE parameter_name = 'data_cutoff_date');

EXEC dwh.usp_check_facts;   -- sql/procedures/300_checks.sql

-- Volumes and totals (compare with docs/00_verification.md, stage 3.3)
SELECT fact = N'FactEmployment', row_count = COUNT_BIG(*), total = SUM(avg_fte), measure = N'sum of avg_fte'
FROM dwh.FactEmployment
UNION ALL SELECT N'FactPayroll', COUNT_BIG(*), SUM(gross_total), N'gross' FROM dwh.FactPayroll
UNION ALL SELECT N'FactPayroll', COUNT_BIG(*), SUM(employer_cost), N'employer cost' FROM dwh.FactPayroll
UNION ALL SELECT N'FactAttendance', COUNT_BIG(*), SUM(regular_hours), N'regular hours' FROM dwh.FactAttendance
UNION ALL SELECT N'FactAttendance', COUNT_BIG(*), SUM(overtime_hours), N'overtime hours' FROM dwh.FactAttendance
UNION ALL SELECT N'FactAbsence', COUNT_BIG(*), SUM(absence_days), N'absence days' FROM dwh.FactAbsence
UNION ALL SELECT N'FactAbsence', COUNT_BIG(*), SUM(absence_hours), N'absence hours' FROM dwh.FactAbsence
UNION ALL SELECT N'FactTermination', COUNT_BIG(*), SUM(CAST(is_voluntary AS INT)), N'voluntary' FROM dwh.FactTermination
UNION ALL SELECT N'FactBudget', COUNT_BIG(*), SUM(planned_cost), N'planned cost' FROM dwh.FactBudget
UNION ALL SELECT N'Headcount at cutoff', SUM(CAST(is_active_eom AS INT)), SUM(fte_eom), N'FTE at cutoff'
FROM dwh.FactEmployment WHERE month_key = YEAR(@cutoff) * 10000 + MONTH(@cutoff) * 100 + 1;
