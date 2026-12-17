/*
    FactAbsence from stg.v_absences. Pattern: see 210_load_fact_payroll.sql.
    An event is expanded to its working days up to the cutoff, every day gets the DimEmployee version valid
    on it (FTE of that day for the hours), and the days are summed per event x month. Keys of a month segment
    come from the version on its last absence day. Days after the cutoff are not loaded; events that start
    after the cutoff are counted as skipped.
*/
CREATE OR ALTER PROCEDURE dwh.usp_load_fact_absence
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;
    DECLARE @cutoff DATE, @rate DECIMAL(18, 6), @cutoff_month_key INT, @n INT, @row INT, @key VARCHAR(20),
            @msg NVARCHAR(2048), @inserted INT, @updated INT, @deleted INT, @skipped INT;

    EXEC etl.usp_get_load_parameters @data_cutoff_date = @cutoff OUTPUT, @employer_contribution_rate = @rate OUTPUT;
    SET @cutoff_month_key = YEAR(@cutoff) * 10000 + MONTH(@cutoff) * 100 + 1;
    EXEC etl.usp_assert_no_type_errors @view_name = N'v_absences';

    IF NOT EXISTS (SELECT 1 FROM stg.v_absences) THROW 50105, N'stg.v_absences: no rows to load.', 1;

    SELECT @n = COUNT(*), @row = MIN(source_row)
    FROM stg.v_absences
    WHERE absence_id IS NULL OR employee_id IS NULL OR absence_type IS NULL OR start_date IS NULL OR end_date IS NULL;
    IF @n > 0
    BEGIN
        SET @msg = CONCAT(N'stg.v_absences: ', @n, N' rows with missing required values (first source_row ',
                          @row, N').');
        THROW 50101, @msg, 1;
    END;

    SELECT TOP (1) @key = absence_id, @n = COUNT(*) OVER ()
    FROM stg.v_absences GROUP BY absence_id HAVING COUNT(*) > 1;
    IF @key IS NOT NULL
    BEGIN
        SET @msg = CONCAT(N'stg.v_absences: ', @n, N' duplicated absence_id values, e.g. ', @key, N'.');
        THROW 50102, @msg, 1;
    END;

    SELECT @n = COUNT(*), @row = MIN(source_row) FROM stg.v_absences WHERE end_date < start_date;
    IF @n > 0
    BEGIN
        SET @msg = CONCAT(N'stg.v_absences: ', @n, N' events end before they start (D12; first source_row ',
                          @row, N').');
        THROW 50104, @msg, 1;
    END;

    SELECT @n = COUNT(*), @row = MIN(a.source_row)
    FROM stg.v_absences AS a
    LEFT JOIN dwh.DimAbsenceType AS t ON t.absence_type_code = a.absence_type AND t.absence_type_key <> -1
    WHERE t.absence_type_key IS NULL;
    IF @n > 0
    BEGIN
        SET @msg = CONCAT(N'stg.v_absences: ', @n, N' rows with an unknown absence_type (first source_row ',
                          @row, N').');
        THROW 50103, @msg, 1;
    END;

    IF EXISTS (SELECT 1 FROM dwh.FactAbsence WHERE month_key > @cutoff_month_key)
    BEGIN
        SET @msg = CONCAT(N'dwh.FactAbsence holds months after the cutoff ', @cutoff,
                          N'. Use a later cutoff or rebuild the warehouse.');
        THROW 50107, @msg, 1;
    END;

    SELECT @skipped = COUNT(*) FROM stg.v_absences WHERE start_date > @cutoff;

    -- One row per working day of every event, with the employee version valid on that day.
    SELECT
        a.source_row, a.absence_id, a.employee_id, t.absence_type_key,
        start_date_key = YEAR(a.start_date) * 10000 + MONTH(a.start_date) * 100 + DAY(a.start_date),
        end_date_key   = YEAR(a.end_date) * 10000 + MONTH(a.end_date) * 100 + DAY(a.end_date),
        d.[date],
        month_key      = YEAR(d.[date]) * 10000 + MONTH(d.[date]) * 100 + 1,
        e.employee_key, e.department_key, e.position_key, e.location_key, e.contract_type_key, e.fte
    INTO #days
    FROM stg.v_absences AS a
    JOIN dwh.DimAbsenceType AS t ON t.absence_type_code = a.absence_type
    JOIN dwh.DimDate AS d
        ON d.[date] BETWEEN a.start_date AND LEAST(a.end_date, @cutoff) AND d.is_working_day = 1
    LEFT JOIN dwh.DimEmployee AS e
        ON e.employee_id = a.employee_id AND e.employee_key <> -1 AND d.[date] BETWEEN e.valid_from AND e.valid_to
    WHERE a.start_date <= @cutoff;

    SELECT @n = COUNT(DISTINCT absence_id), @row = MIN(source_row) FROM #days WHERE employee_key IS NULL;
    IF @n > 0
    BEGIN
        SET @msg = CONCAT(N'stg.v_absences: ', @n, N' events with days outside every employment period of the ',
                          N'employee (first source_row ', @row, N').');
        THROW 50103, @msg, 1;
    END;

    -- Absences are whole working days: an event (up to the cutoff) without a single working day is invalid.
    SELECT @n = COUNT(*), @row = MIN(a.source_row)
    FROM stg.v_absences AS a
    WHERE a.start_date <= @cutoff AND NOT EXISTS (SELECT 1 FROM #days AS d WHERE d.absence_id = a.absence_id);
    IF @n > 0
    BEGIN
        SET @msg = CONCAT(N'stg.v_absences: ', @n, N' events without any working day up to the cutoff ',
                          N'(first source_row ', @row, N').');
        THROW 50106, @msg, 1;
    END;

    WITH ranked AS (
        SELECT *, rn = ROW_NUMBER() OVER (PARTITION BY absence_id, month_key ORDER BY [date] DESC)
        FROM #days
    )
    SELECT
        month_key, absence_id,
        employee_id       = MAX(employee_id),
        employee_key      = MAX(CASE WHEN rn = 1 THEN employee_key END),
        department_key    = MAX(CASE WHEN rn = 1 THEN department_key END),
        position_key      = MAX(CASE WHEN rn = 1 THEN position_key END),
        location_key      = MAX(CASE WHEN rn = 1 THEN location_key END),
        contract_type_key = MAX(CASE WHEN rn = 1 THEN contract_type_key END),
        absence_type_key  = MAX(absence_type_key),
        start_date_key    = MAX(start_date_key),
        end_date_key      = MAX(end_date_key),
        absence_days      = CAST(COUNT(*) AS TINYINT),
        absence_hours     = CAST(SUM(8 * fte) AS DECIMAL(6, 2))
    INTO #src
    FROM ranked
    GROUP BY month_key, absence_id;

    CREATE UNIQUE CLUSTERED INDEX IX_src ON #src (month_key, absence_id);

    BEGIN TRY
        BEGIN TRANSACTION;

        DELETE t
        FROM dwh.FactAbsence AS t
        WHERE NOT EXISTS (SELECT 1 FROM #src AS s WHERE s.month_key = t.month_key AND s.absence_id = t.absence_id);
        SET @deleted = @@ROWCOUNT;

        UPDATE t
        SET employee_id = s.employee_id, employee_key = s.employee_key, department_key = s.department_key,
            position_key = s.position_key, location_key = s.location_key, contract_type_key = s.contract_type_key,
            absence_type_key = s.absence_type_key, start_date_key = s.start_date_key, end_date_key = s.end_date_key,
            absence_days = s.absence_days, absence_hours = s.absence_hours, dw_updated_at = SYSUTCDATETIME()
        FROM dwh.FactAbsence AS t
        JOIN #src AS s ON s.month_key = t.month_key AND s.absence_id = t.absence_id
        WHERE EXISTS (
            SELECT s.employee_id, s.employee_key, s.department_key, s.position_key, s.location_key,
                   s.contract_type_key, s.absence_type_key, s.start_date_key, s.end_date_key, s.absence_days,
                   s.absence_hours
            EXCEPT
            SELECT t.employee_id, t.employee_key, t.department_key, t.position_key, t.location_key,
                   t.contract_type_key, t.absence_type_key, t.start_date_key, t.end_date_key, t.absence_days,
                   t.absence_hours
        );
        SET @updated = @@ROWCOUNT;

        INSERT INTO dwh.FactAbsence
            (month_key, absence_id, employee_id, employee_key, department_key, position_key, location_key,
             contract_type_key, absence_type_key, start_date_key, end_date_key, absence_days, absence_hours)
        SELECT s.month_key, s.absence_id, s.employee_id, s.employee_key, s.department_key, s.position_key,
               s.location_key, s.contract_type_key, s.absence_type_key, s.start_date_key, s.end_date_key,
               s.absence_days, s.absence_hours
        FROM #src AS s
        WHERE NOT EXISTS (
            SELECT 1 FROM dwh.FactAbsence AS t WHERE t.month_key = s.month_key AND t.absence_id = s.absence_id
        );
        SET @inserted = @@ROWCOUNT;

        COMMIT TRANSACTION;
    END TRY
    BEGIN CATCH
        IF XACT_STATE() <> 0 ROLLBACK TRANSACTION;
        THROW;
    END CATCH;

    SELECT table_name = N'FactAbsence', inserted = @inserted, updated = @updated, deleted = @deleted,
           skipped = @skipped;
END;
GO
