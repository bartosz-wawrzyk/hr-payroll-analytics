/*
    Integrity checks of the warehouse (ADR-019). Each procedure returns (check_name, failures); a consistent warehouse
    has failures = 0 everywhere. Read-only. Single definition, used by the pipeline (src/etl/run.py), by the scripts
    in sql/warehouse and by the integration tests. The ETL login reads dwh through ownership chaining.
*/
CREATE OR ALTER PROCEDURE dwh.usp_check_dimensions
AS
BEGIN
    SET NOCOUNT ON;
    DECLARE @cutoff DATE = (SELECT date_value FROM etl.load_parameter WHERE parameter_name = 'data_cutoff_date');

    SELECT check_name, failures
    FROM (
        -- SCD2: every employee has exactly one current version
        SELECT N'one current version per employee' AS check_name, COUNT(*) AS failures
        FROM (SELECT employee_id FROM dwh.DimEmployee WHERE employee_key <> -1
              GROUP BY employee_id HAVING SUM(CAST(is_current AS INT)) <> 1) x
        UNION ALL
        -- SCD2: the current version is the latest one
        SELECT N'current version is the latest', COUNT(*)
        FROM dwh.DimEmployee e
        WHERE e.is_current = 1 AND e.employee_key <> -1
          AND EXISTS (SELECT 1 FROM dwh.DimEmployee n WHERE n.employee_id = e.employee_id AND n.valid_from > e.valid_from)
        UNION ALL
        -- SCD2: no gaps and no overlaps between consecutive versions
        SELECT N'contiguous versions', COUNT(*)
        FROM (SELECT valid_from, LAG(valid_to) OVER (PARTITION BY employee_id ORDER BY valid_from) AS prev_to
              FROM dwh.DimEmployee WHERE employee_key <> -1) x
        WHERE prev_to IS NOT NULL AND DATEDIFF(DAY, prev_to, valid_from) <> 1
        UNION ALL
        -- SCD2: version numbers are 1..n without holes
        SELECT N'version numbers 1..n', COUNT(*)
        FROM (SELECT version_number, ROW_NUMBER() OVER (PARTITION BY employee_id ORDER BY valid_from) AS expected
              FROM dwh.DimEmployee WHERE employee_key <> -1) x
        WHERE version_number <> expected
        UNION ALL
        -- Only the last version may be open
        SELECT N'only the last version is open', COUNT(*)
        FROM dwh.DimEmployee WHERE valid_to = '9999-12-31' AND is_current = 0
        UNION ALL
        -- A terminated employee has no open version and the last version ends on the termination date.
        -- Exception: the source closes the employment period one day after the last day of work, so an extract made on
        -- that day holds the termination and a still open period. After the cutoff this affects no fact, and the next
        -- extract closes the period.
        SELECT N'last version ends on termination date', COUNT(*)
        FROM dwh.DimEmployee
        WHERE is_current = 1 AND termination_date IS NOT NULL AND valid_to <> termination_date
          AND NOT (valid_to = '9999-12-31' AND termination_date > ISNULL(@cutoff, '9999-12-31'))
        UNION ALL
        -- Dimension loads never map to the unknown member
        SELECT N'no employee version on unknown members', COUNT(*)
        FROM dwh.DimEmployee
        WHERE employee_key <> -1 AND -1 IN (department_key, position_key, location_key, contract_type_key)
        UNION ALL
        -- DimDate covers whole years without holes
        SELECT N'DimDate contiguous whole years',
               CASE WHEN COUNT(*) = DATEDIFF(DAY, MIN([date]), MAX([date])) + 1
                     AND DATEPART(DAYOFYEAR, MIN([date])) = 1 AND MONTH(MAX([date])) = 12 AND DAY(MAX([date])) = 31
                    THEN 0 ELSE 1 END
        FROM dwh.DimDate
    ) checks;
END;
GO

-- The reconciliation checks compare with the staging batch: run them right after a load.
CREATE OR ALTER PROCEDURE dwh.usp_check_facts
AS
BEGIN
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
END;
GO

-- EXECUTE AS OWNER: catalog views show the ETL login no rpt objects, so the column check would always pass.
CREATE OR ALTER PROCEDURE dwh.usp_check_reporting
WITH EXECUTE AS OWNER
AS
BEGIN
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
END;
GO
