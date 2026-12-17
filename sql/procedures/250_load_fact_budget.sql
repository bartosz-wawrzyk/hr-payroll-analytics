/*
    FactBudget from stg.v_budget. Pattern: see 210_load_fact_payroll.sql.
    Every plan month is loaded, also after the cutoff: the full-year budget feeds the forecast (rule B3);
    report measures limit the budget to the cutoff. Budget keys are department and location only (rule B2).
*/
CREATE OR ALTER PROCEDURE dwh.usp_load_fact_budget
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;
    DECLARE @n INT, @row INT, @key VARCHAR(20), @msg NVARCHAR(2048), @inserted INT, @updated INT, @deleted INT;

    EXEC etl.usp_assert_no_type_errors @view_name = N'v_budget';

    IF NOT EXISTS (SELECT 1 FROM stg.v_budget) THROW 50105, N'stg.v_budget: no rows to load.', 1;

    SELECT @n = COUNT(*), @row = MIN(source_row)
    FROM stg.v_budget
    WHERE department_id IS NULL OR location_id IS NULL OR budget_month IS NULL OR planned_cost IS NULL;
    IF @n > 0
    BEGIN
        SET @msg = CONCAT(N'stg.v_budget: ', @n, N' rows with missing required values (first source_row ', @row, N').');
        THROW 50101, @msg, 1;
    END;

    SELECT @n = COUNT(*), @row = MIN(source_row) FROM stg.v_budget WHERE DAY(budget_month) <> 1;
    IF @n > 0
    BEGIN
        SET @msg = CONCAT(N'stg.v_budget: ', @n, N' rows with budget_month not on the 1st (first source_row ',
                          @row, N').');
        THROW 50108, @msg, 1;
    END;

    SELECT TOP (1) @key = department_id, @n = COUNT(*) OVER ()
    FROM stg.v_budget GROUP BY department_id, location_id, budget_month HAVING COUNT(*) > 1;
    IF @key IS NOT NULL
    BEGIN
        SET @msg = CONCAT(N'stg.v_budget: ', @n, N' duplicated (department_id, location_id, budget_month), e.g. ',
                          @key, N'.');
        THROW 50102, @msg, 1;
    END;

    SELECT @n = COUNT(*), @row = MIN(source_row) FROM stg.v_budget WHERE planned_cost < 0;
    IF @n > 0
    BEGIN
        SET @msg = CONCAT(N'stg.v_budget: ', @n, N' rows with a negative planned_cost (first source_row ', @row, N').');
        THROW 50106, @msg, 1;
    END;

    SELECT
        b.source_row,
        month_key = YEAR(b.budget_month) * 10000 + MONTH(b.budget_month) * 100 + 1,
        d.department_key, l.location_key, b.department_id, b.location_id, b.planned_cost
    INTO #src
    FROM stg.v_budget AS b
    LEFT JOIN dwh.DimDepartment AS d ON d.department_id = b.department_id AND d.department_key <> -1
    LEFT JOIN dwh.DimLocation AS l ON l.location_id = b.location_id AND l.location_key <> -1;

    SELECT @n = COUNT(*), @row = MIN(source_row) FROM #src WHERE department_key IS NULL OR location_key IS NULL;
    IF @n > 0
    BEGIN
        SET @msg = CONCAT(N'stg.v_budget: ', @n, N' rows reference an unknown department or location ',
                          N'(first source_row ', @row, N').');
        THROW 50103, @msg, 1;
    END;

    SELECT @n = COUNT(*), @row = MIN(s.source_row)
    FROM #src AS s
    WHERE NOT EXISTS (SELECT 1 FROM dwh.DimDate AS d WHERE d.date_key = s.month_key);
    IF @n > 0
    BEGIN
        SET @msg = CONCAT(N'stg.v_budget: ', @n, N' rows for months outside the calendar (first source_row ',
                          @row, N').');
        THROW 50103, @msg, 1;
    END;

    CREATE UNIQUE CLUSTERED INDEX IX_src ON #src (month_key, department_key, location_key);

    BEGIN TRY
        BEGIN TRANSACTION;

        DELETE t
        FROM dwh.FactBudget AS t
        WHERE NOT EXISTS (
            SELECT 1 FROM #src AS s
            WHERE s.month_key = t.month_key AND s.department_key = t.department_key AND s.location_key = t.location_key
        );
        SET @deleted = @@ROWCOUNT;

        UPDATE t
        SET planned_cost = s.planned_cost, dw_updated_at = SYSUTCDATETIME()
        FROM dwh.FactBudget AS t
        JOIN #src AS s
            ON s.month_key = t.month_key AND s.department_key = t.department_key AND s.location_key = t.location_key
        WHERE s.planned_cost <> t.planned_cost;
        SET @updated = @@ROWCOUNT;

        INSERT INTO dwh.FactBudget (month_key, department_key, location_key, planned_cost)
        SELECT s.month_key, s.department_key, s.location_key, s.planned_cost
        FROM #src AS s
        WHERE NOT EXISTS (
            SELECT 1 FROM dwh.FactBudget AS t
            WHERE t.month_key = s.month_key AND t.department_key = s.department_key AND t.location_key = s.location_key
        );
        SET @inserted = @@ROWCOUNT;

        COMMIT TRANSACTION;
    END TRY
    BEGIN CATCH
        IF XACT_STATE() <> 0 ROLLBACK TRANSACTION;
        THROW;
    END CATCH;

    SELECT table_name = N'FactBudget', inserted = @inserted, updated = @updated, deleted = @deleted, skipped = 0;
END;
GO
