/*
    FactAttendance from stg.v_attendance (about 1M rows). Pattern: see 210_load_fact_payroll.sql.
    Point in time: the DimEmployee version valid on work_date (versions are contiguous, so at most one).
*/
CREATE OR ALTER PROCEDURE dwh.usp_load_fact_attendance
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;
    DECLARE @cutoff DATE, @rate DECIMAL(18, 6), @cutoff_key INT, @n INT, @row INT, @key VARCHAR(20),
            @msg NVARCHAR(2048), @inserted INT, @updated INT, @deleted INT, @skipped INT;

    EXEC etl.usp_get_load_parameters @data_cutoff_date = @cutoff OUTPUT, @employer_contribution_rate = @rate OUTPUT;
    SET @cutoff_key = YEAR(@cutoff) * 10000 + MONTH(@cutoff) * 100 + DAY(@cutoff);
    EXEC etl.usp_assert_no_type_errors @view_name = N'v_attendance';

    IF NOT EXISTS (SELECT 1 FROM stg.v_attendance) THROW 50105, N'stg.v_attendance: no rows to load.', 1;

    SELECT @n = COUNT(*), @row = MIN(source_row)
    FROM stg.v_attendance
    WHERE employee_id IS NULL OR work_date IS NULL OR regular_hours IS NULL OR overtime_hours IS NULL;
    IF @n > 0
    BEGIN
        SET @msg = CONCAT(N'stg.v_attendance: ', @n, N' rows with missing required values (first source_row ',
                          @row, N').');
        THROW 50101, @msg, 1;
    END;

    SELECT TOP (1) @key = employee_id, @n = COUNT(*) OVER ()
    FROM stg.v_attendance GROUP BY employee_id, work_date HAVING COUNT(*) > 1;
    IF @key IS NOT NULL
    BEGIN
        SET @msg = CONCAT(N'stg.v_attendance: ', @n, N' duplicated (employee_id, work_date), e.g. ', @key, N'.');
        THROW 50102, @msg, 1;
    END;

    -- Time model: hours not negative (D06), regular <= 8, overtime <= 4 (D10); attendance only on working days.
    SELECT @n = COUNT(*), @row = MIN(a.source_row)
    FROM stg.v_attendance AS a
    LEFT JOIN dwh.DimDate AS d ON d.[date] = a.work_date
    WHERE a.regular_hours < 0 OR a.overtime_hours < 0 OR a.regular_hours > 8 OR a.overtime_hours > 4
       OR d.is_working_day IS NULL OR d.is_working_day = 0;
    IF @n > 0
    BEGIN
        SET @msg = CONCAT(N'stg.v_attendance: ', @n, N' rows violate the time model (hours out of range or not a ',
                          N'working day; first source_row ', @row, N').');
        THROW 50106, @msg, 1;
    END;

    IF EXISTS (SELECT 1 FROM dwh.FactAttendance WHERE date_key > @cutoff_key)
    BEGIN
        SET @msg = CONCAT(N'dwh.FactAttendance holds days after the cutoff ', @cutoff,
                          N'. Use a later cutoff or rebuild the warehouse.');
        THROW 50107, @msg, 1;
    END;

    SELECT @skipped = COUNT(*) FROM stg.v_attendance WHERE work_date > @cutoff;

    SELECT
        a.source_row,
        date_key = YEAR(a.work_date) * 10000 + MONTH(a.work_date) * 100 + DAY(a.work_date),
        a.employee_id,
        e.employee_key, e.department_key, e.position_key, e.location_key, e.contract_type_key, e.fte,
        a.regular_hours, a.overtime_hours
    INTO #src
    FROM stg.v_attendance AS a
    LEFT JOIN dwh.DimEmployee AS e
        ON e.employee_id = a.employee_id AND e.employee_key <> -1
       AND a.work_date BETWEEN e.valid_from AND e.valid_to
    WHERE a.work_date <= @cutoff;

    SELECT @n = COUNT(*), @row = MIN(source_row) FROM #src WHERE employee_key IS NULL;
    IF @n > 0
    BEGIN
        SET @msg = CONCAT(N'stg.v_attendance: ', @n, N' rows outside every employment period of the employee ',
                          N'(first source_row ', @row, N').');
        THROW 50103, @msg, 1;
    END;

    -- Regular hours depend on the FTE of the day (D10): 8 h x FTE.
    SELECT @n = COUNT(*), @row = MIN(source_row) FROM #src WHERE regular_hours > 8 * fte;
    IF @n > 0
    BEGIN
        SET @msg = CONCAT(N'stg.v_attendance: ', @n, N' rows with regular hours above 8 h x FTE (first source_row ',
                          @row, N').');
        THROW 50106, @msg, 1;
    END;

    CREATE UNIQUE CLUSTERED INDEX IX_src ON #src (date_key, employee_id);

    BEGIN TRY
        BEGIN TRANSACTION;

        DELETE t
        FROM dwh.FactAttendance AS t
        WHERE NOT EXISTS (SELECT 1 FROM #src AS s WHERE s.date_key = t.date_key AND s.employee_id = t.employee_id);
        SET @deleted = @@ROWCOUNT;

        UPDATE t
        SET employee_key = s.employee_key, department_key = s.department_key, position_key = s.position_key,
            location_key = s.location_key, contract_type_key = s.contract_type_key,
            regular_hours = s.regular_hours, overtime_hours = s.overtime_hours, dw_updated_at = SYSUTCDATETIME()
        FROM dwh.FactAttendance AS t
        JOIN #src AS s ON s.date_key = t.date_key AND s.employee_id = t.employee_id
        WHERE EXISTS (
            SELECT s.employee_key, s.department_key, s.position_key, s.location_key, s.contract_type_key,
                   s.regular_hours, s.overtime_hours
            EXCEPT
            SELECT t.employee_key, t.department_key, t.position_key, t.location_key, t.contract_type_key,
                   t.regular_hours, t.overtime_hours
        );
        SET @updated = @@ROWCOUNT;

        INSERT INTO dwh.FactAttendance
            (date_key, employee_id, employee_key, department_key, position_key, location_key, contract_type_key,
             regular_hours, overtime_hours)
        SELECT s.date_key, s.employee_id, s.employee_key, s.department_key, s.position_key, s.location_key,
               s.contract_type_key, s.regular_hours, s.overtime_hours
        FROM #src AS s
        WHERE NOT EXISTS (
            SELECT 1 FROM dwh.FactAttendance AS t WHERE t.date_key = s.date_key AND t.employee_id = s.employee_id
        );
        SET @inserted = @@ROWCOUNT;

        COMMIT TRANSACTION;
    END TRY
    BEGIN CATCH
        IF XACT_STATE() <> 0 ROLLBACK TRANSACTION;
        THROW;
    END CATCH;

    SELECT table_name = N'FactAttendance', inserted = @inserted, updated = @updated, deleted = @deleted,
           skipped = @skipped;
END;
GO
