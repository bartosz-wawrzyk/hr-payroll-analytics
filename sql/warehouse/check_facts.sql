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
DECLARE @rate DECIMAL(18, 6) =
    (SELECT decimal_value FROM etl.load_parameter WHERE parameter_name = 'employer_contribution_rate');

SELECT check_name, failures
FROM (
    -- Point in time: the version of every fact row belongs to the same employee and covers the fact's date
    SELECT N'payroll: version covers the month' AS check_name, COUNT(*) AS failures
    FROM dwh.FactPayroll f JOIN dwh.DimEmployee e ON e.employee_key = f.employee_key
    JOIN dwh.DimDate d ON d.date_key = f.month_key
    WHERE e.employee_id <> f.employee_id OR e.valid_from > d.month_end_date OR e.valid_to < d.[date]
    UNION ALL
    SELECT N'attendance: version covers the day', COUNT(*)
    FROM dwh.FactAttendance f JOIN dwh.DimEmployee e ON e.employee_key = f.employee_key
    JOIN dwh.DimDate d ON d.date_key = f.date_key
    WHERE e.employee_id <> f.employee_id OR d.[date] NOT BETWEEN e.valid_from AND e.valid_to
    UNION ALL
    SELECT N'termination: version covers the last day', COUNT(*)
    FROM dwh.FactTermination f JOIN dwh.DimEmployee e ON e.employee_key = f.employee_key
    JOIN dwh.DimDate d ON d.date_key = f.date_key
    WHERE e.employee_id <> f.employee_id OR d.[date] NOT BETWEEN e.valid_from AND e.valid_to
    UNION ALL
    -- Keys copied from the version (department, position, location, contract) are the version's keys
    SELECT N'payroll: keys equal the version', COUNT(*)
    FROM dwh.FactPayroll f JOIN dwh.DimEmployee e ON e.employee_key = f.employee_key
    WHERE f.department_key <> e.department_key OR f.position_key <> e.position_key
       OR f.location_key <> e.location_key OR f.contract_type_key <> e.contract_type_key
    UNION ALL
    SELECT N'attendance: keys equal the version', COUNT(*)
    FROM dwh.FactAttendance f JOIN dwh.DimEmployee e ON e.employee_key = f.employee_key
    WHERE f.department_key <> e.department_key OR f.position_key <> e.position_key
       OR f.location_key <> e.location_key OR f.contract_type_key <> e.contract_type_key
    UNION ALL
    SELECT N'employment: keys equal the version', COUNT(*)
    FROM dwh.FactEmployment f JOIN dwh.DimEmployee e ON e.employee_key = f.employee_key
    WHERE e.employee_id <> f.employee_id OR f.department_key <> e.department_key
       OR f.position_key <> e.position_key OR f.location_key <> e.location_key
       OR f.contract_type_key <> e.contract_type_key
    UNION ALL
    SELECT N'absence: keys equal the version', COUNT(*)
    FROM dwh.FactAbsence f JOIN dwh.DimEmployee e ON e.employee_key = f.employee_key
    WHERE e.employee_id <> f.employee_id OR f.department_key <> e.department_key
       OR f.position_key <> e.position_key OR f.location_key <> e.location_key
       OR f.contract_type_key <> e.contract_type_key
    UNION ALL
    -- Same month, same department: cost and FTE of an employee-month use the same version
    SELECT N'payroll and employment use the same version', COUNT(*)
    FROM dwh.FactPayroll p
    LEFT JOIN dwh.FactEmployment m ON m.month_key = p.month_key AND m.employee_id = p.employee_id
    WHERE m.employee_key IS NULL OR m.employee_key <> p.employee_key
    UNION ALL
    -- Headcount at month end equals the versions open on the last day of the month
    SELECT N'headcount equals open versions at month end', COUNT(*)
    FROM (
        SELECT d.date_key,
               fact_hc = (SELECT COUNT(*) FROM dwh.FactEmployment f WHERE f.month_key = d.date_key AND f.is_active_eom = 1),
               dim_hc  = (SELECT COUNT(*) FROM dwh.DimEmployee e WHERE e.employee_key <> -1
                          AND d.month_end_date BETWEEN e.valid_from AND e.valid_to)
        FROM dwh.DimDate d
        WHERE DAY(d.[date]) = 1 AND d.[date] <= @cutoff
          AND d.[date] >= (SELECT MIN(valid_from) FROM dwh.DimEmployee WHERE employee_key <> -1)
    ) x
    WHERE fact_hc <> dim_hc
    UNION ALL
    -- Employer cost applied once, with the stored rate
    SELECT N'employer cost = ROUND(gross x rate, 2)', COUNT(*)
    FROM dwh.FactPayroll WHERE employer_cost <> ROUND(gross_total * @rate, 2)
    UNION ALL
    -- Nothing after the cutoff (budget excepted, rule B3)
    SELECT N'no facts after the cutoff', COUNT(*)
    FROM (
        SELECT month_key AS k FROM dwh.FactPayroll UNION ALL SELECT month_key FROM dwh.FactEmployment
        UNION ALL SELECT date_key FROM dwh.FactAttendance UNION ALL SELECT month_key FROM dwh.FactAbsence
        UNION ALL SELECT date_key FROM dwh.FactTermination
    ) f
    WHERE f.k > YEAR(@cutoff) * 10000 + MONTH(@cutoff) * 100 + DAY(@cutoff)
    UNION ALL
    -- Reconciliation with the current staging batch (rows up to the cutoff)
    SELECT N'payroll rows and gross reconcile with staging',
           CASE WHEN (SELECT COUNT(*) FROM dwh.FactPayroll) = (SELECT COUNT(*) FROM stg.v_payroll WHERE pay_month <= @cutoff)
                 AND (SELECT SUM(gross_total) FROM dwh.FactPayroll)
                     = (SELECT SUM(gross_total) FROM stg.v_payroll WHERE pay_month <= @cutoff)
                THEN 0 ELSE 1 END
    UNION ALL
    SELECT N'attendance rows and hours reconcile with staging',
           CASE WHEN (SELECT COUNT(*) FROM dwh.FactAttendance)
                     = (SELECT COUNT(*) FROM stg.v_attendance WHERE work_date <= @cutoff)
                 AND (SELECT SUM(regular_hours + overtime_hours) FROM dwh.FactAttendance)
                     = (SELECT SUM(regular_hours + overtime_hours) FROM stg.v_attendance WHERE work_date <= @cutoff)
                THEN 0 ELSE 1 END
    UNION ALL
    SELECT N'absence events reconcile with staging',
           ABS((SELECT COUNT(DISTINCT absence_id) FROM dwh.FactAbsence)
               - (SELECT COUNT(*) FROM stg.v_absences WHERE start_date <= @cutoff))
    UNION ALL
    SELECT N'terminations reconcile with staging',
           ABS((SELECT COUNT(*) FROM dwh.FactTermination)
               - (SELECT COUNT(*) FROM stg.v_terminations WHERE termination_date <= @cutoff))
    UNION ALL
    SELECT N'budget rows and cost reconcile with staging',
           CASE WHEN (SELECT COUNT(*) FROM dwh.FactBudget) = (SELECT COUNT(*) FROM stg.v_budget)
                 AND (SELECT SUM(planned_cost) FROM dwh.FactBudget) = (SELECT SUM(planned_cost) FROM stg.v_budget)
                THEN 0 ELSE 1 END
) checks;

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
