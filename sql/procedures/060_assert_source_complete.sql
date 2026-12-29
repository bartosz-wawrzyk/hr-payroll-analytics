/*
    Protects the facts against a truncated file (ADR-020). The exports are complete snapshots, so records already
    loaded must still be in the file. A few may be missing (a cancelled absence, a row whose key arrived damaged);
    when more than @max_missing_share of a fact is missing, the load stops. Error 50113.
    Compares with the raw staging tables: a rejected row was delivered, so it is not missing.
    Returns table_name, loaded, missing. Employees and employment have their own stricter guard (50112).
*/
CREATE OR ALTER PROCEDURE dwh.usp_assert_source_complete
    @max_missing_share DECIMAL(6, 5)
AS
BEGIN
    SET NOCOUNT ON;
    DECLARE @result TABLE (table_name SYSNAME NOT NULL, loaded INT NOT NULL, missing INT NOT NULL);

    INSERT INTO @result
    SELECT N'payroll',
           (SELECT COUNT(*) FROM dwh.FactPayroll),
           (SELECT COUNT(*) FROM (
                SELECT CONVERT(NVARCHAR(255), f.employee_id) AS employee_id,
                       CONVERT(NVARCHAR(255), d.[date], 23) AS pay_month
                FROM dwh.FactPayroll AS f JOIN dwh.DimDate AS d ON d.date_key = f.month_key
                EXCEPT
                SELECT employee_id, pay_month FROM stg.payroll) AS m);

    INSERT INTO @result
    SELECT N'attendance',
           (SELECT COUNT(*) FROM dwh.FactAttendance),
           (SELECT COUNT(*) FROM (
                SELECT CONVERT(NVARCHAR(255), f.employee_id) AS employee_id,
                       CONVERT(NVARCHAR(255), d.[date], 23) AS work_date
                FROM dwh.FactAttendance AS f JOIN dwh.DimDate AS d ON d.date_key = f.date_key
                EXCEPT
                SELECT employee_id, work_date FROM stg.attendance) AS m);

    INSERT INTO @result
    SELECT N'absences',
           (SELECT COUNT(DISTINCT absence_id) FROM dwh.FactAbsence),
           (SELECT COUNT(*) FROM (
                SELECT CONVERT(NVARCHAR(255), absence_id) AS absence_id FROM dwh.FactAbsence
                EXCEPT
                SELECT absence_id FROM stg.absences) AS m);

    INSERT INTO @result
    SELECT N'terminations',
           (SELECT COUNT(*) FROM dwh.FactTermination),
           (SELECT COUNT(*) FROM (
                SELECT CONVERT(NVARCHAR(255), employee_id) AS employee_id FROM dwh.FactTermination
                EXCEPT
                SELECT employee_id FROM stg.terminations) AS m);

    INSERT INTO @result
    SELECT N'budget',
           (SELECT COUNT(*) FROM dwh.FactBudget),
           (SELECT COUNT(*) FROM (
                SELECT CONVERT(NVARCHAR(255), dd.department_id) AS department_id,
                       CONVERT(NVARCHAR(255), l.location_id) AS location_id,
                       CONVERT(NVARCHAR(255), d.[date], 23) AS budget_month
                FROM dwh.FactBudget AS f
                JOIN dwh.DimDepartment AS dd ON dd.department_key = f.department_key
                JOIN dwh.DimLocation AS l ON l.location_key = f.location_key
                JOIN dwh.DimDate AS d ON d.date_key = f.month_key
                EXCEPT
                SELECT department_id, location_id, budget_month FROM stg.budget) AS m);

    DECLARE @incomplete NVARCHAR(1000);
    SELECT @incomplete = STRING_AGG(CONCAT(table_name, N' ', missing, N' of ', loaded), N', ')
                         WITHIN GROUP (ORDER BY table_name)
    FROM @result
    WHERE missing > loaded * @max_missing_share;

    IF @incomplete IS NOT NULL
    BEGIN
        DECLARE @msg NVARCHAR(2048) = CONCAT(N'The extract is incomplete, loaded records are missing in the source: ',
            @incomplete, N'. Fix the extract; if the records were really removed, rebuild with --mode full.');
        THROW 50113, @msg, 1;
    END;

    SELECT table_name, loaded, missing FROM @result;
END;
GO
