/*
    Loads of DimDate and the Type 1 dimensions from the typed staging views.

    Pattern (same in every procedure):
      1. guards outside the transaction: type errors, empty source, missing required values, duplicate keys;
         each failure raises an error with the view, the count and the first offending row (error 501xx),
      2. one transaction: UPDATE changed members, INSERT new members. Members are never deleted.
      3. one result row: table_name, inserted, updated, deleted, skipped (always 0 for dimensions).
    Change detection uses EXISTS (SELECT source EXCEPT SELECT target), which treats NULL = NULL as equal.
    Explicit UPDATE / INSERT instead of MERGE: easier to read and test, and avoids MERGE's known defects.
*/

CREATE OR ALTER PROCEDURE dwh.usp_load_dim_date
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;
    DECLARE @n INT, @row INT, @msg NVARCHAR(2048), @first DATE, @last DATE, @inserted INT, @updated INT;

    EXEC etl.usp_assert_no_type_errors @view_name = N'v_calendar';

    SELECT @n = COUNT(*), @first = MIN([date]), @last = MAX([date]) FROM stg.v_calendar;
    IF @n = 0 THROW 50105, N'stg.v_calendar: no rows to load.', 1;

    SELECT @n = COUNT(*), @row = MIN(source_row)
    FROM stg.v_calendar
    WHERE [date] IS NULL OR [year] IS NULL OR [quarter] IS NULL OR [month] IS NULL OR month_name IS NULL
       OR iso_week IS NULL OR day_of_week IS NULL OR is_weekend IS NULL OR is_holiday IS NULL
       OR is_working_day IS NULL;
    IF @n > 0
    BEGIN
        SET @msg = CONCAT(N'stg.v_calendar: ', @n, N' rows with missing required values (first source_row ', @row, N').');
        THROW 50101, @msg, 1;
    END;

    -- Power BI date table rule: whole years, every day exactly once.
    SELECT @n = COUNT(DISTINCT [date]) FROM stg.v_calendar;
    IF @n <> (SELECT COUNT(*) FROM stg.v_calendar)
       OR @n <> DATEDIFF(DAY, @first, @last) + 1
       OR DATEPART(DAYOFYEAR, @first) <> 1
       OR @last <> DATEFROMPARTS(YEAR(@last), 12, 31)
    BEGIN
        SET @msg = CONCAT(N'stg.v_calendar: must cover whole years with every day exactly once; found ',
                          @first, N' to ', @last, N'.');
        THROW 50104, @msg, 1;
    END;

    SELECT
        date_key              = YEAR(c.[date]) * 10000 + MONTH(c.[date]) * 100 + DAY(c.[date]),
        c.[date],
        [year]                = CAST(c.[year] AS SMALLINT),
        [quarter]             = CAST(c.[quarter] AS TINYINT),
        [month]               = CAST(c.[month] AS TINYINT),
        c.month_name,
        year_month            = CONVERT(CHAR(7), c.[date], 126),          -- yyyy-mm
        year_quarter          = CAST(CONCAT(c.[year], '-Q', c.[quarter]) AS CHAR(7)),
        month_start_date      = DATEFROMPARTS(YEAR(c.[date]), MONTH(c.[date]), 1),
        month_end_date        = EOMONTH(c.[date]),
        iso_week              = CAST(c.iso_week AS TINYINT),
        day_of_week           = CAST(c.day_of_week AS TINYINT),
        c.is_weekend,
        c.is_holiday,
        c.holiday_name,
        c.is_working_day,
        is_month_end          = CAST(CASE WHEN c.[date] = EOMONTH(c.[date]) THEN 1 ELSE 0 END AS BIT),
        working_days_in_month = CAST(SUM(CAST(c.is_working_day AS INT))
                                     OVER (PARTITION BY YEAR(c.[date]), MONTH(c.[date])) AS TINYINT)
    INTO #src
    FROM stg.v_calendar AS c;

    BEGIN TRY
        BEGIN TRANSACTION;

        UPDATE t
        SET [date] = s.[date], [year] = s.[year], [quarter] = s.[quarter], [month] = s.[month],
            month_name = s.month_name, year_month = s.year_month, year_quarter = s.year_quarter,
            month_start_date = s.month_start_date, month_end_date = s.month_end_date, iso_week = s.iso_week,
            day_of_week = s.day_of_week, is_weekend = s.is_weekend, is_holiday = s.is_holiday,
            holiday_name = s.holiday_name, is_working_day = s.is_working_day, is_month_end = s.is_month_end,
            working_days_in_month = s.working_days_in_month, dw_updated_at = SYSUTCDATETIME()
        FROM dwh.DimDate AS t
        JOIN #src AS s ON s.date_key = t.date_key
        WHERE EXISTS (
            SELECT s.month_name, s.iso_week, s.day_of_week, s.is_weekend, s.is_holiday, s.holiday_name,
                   s.is_working_day, s.working_days_in_month
            EXCEPT
            SELECT t.month_name, t.iso_week, t.day_of_week, t.is_weekend, t.is_holiday, t.holiday_name,
                   t.is_working_day, t.working_days_in_month
        );
        SET @updated = @@ROWCOUNT;

        INSERT INTO dwh.DimDate
            (date_key, [date], [year], [quarter], [month], month_name, year_month, year_quarter, month_start_date,
             month_end_date, iso_week, day_of_week, is_weekend, is_holiday, holiday_name, is_working_day,
             is_month_end, working_days_in_month)
        SELECT s.date_key, s.[date], s.[year], s.[quarter], s.[month], s.month_name, s.year_month, s.year_quarter,
               s.month_start_date, s.month_end_date, s.iso_week, s.day_of_week, s.is_weekend, s.is_holiday,
               s.holiday_name, s.is_working_day, s.is_month_end, s.working_days_in_month
        FROM #src AS s
        WHERE NOT EXISTS (SELECT 1 FROM dwh.DimDate AS t WHERE t.date_key = s.date_key);
        SET @inserted = @@ROWCOUNT;

        COMMIT TRANSACTION;
    END TRY
    BEGIN CATCH
        IF XACT_STATE() <> 0 ROLLBACK TRANSACTION;
        THROW;
    END CATCH;

    SELECT table_name = N'DimDate', inserted = @inserted, updated = @updated, deleted = 0, skipped = 0;
END;
GO

CREATE OR ALTER PROCEDURE dwh.usp_load_dim_location
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;
    DECLARE @n INT, @row INT, @key VARCHAR(20), @msg NVARCHAR(2048), @inserted INT, @updated INT;

    EXEC etl.usp_assert_no_type_errors @view_name = N'v_locations';

    IF NOT EXISTS (SELECT 1 FROM stg.v_locations) THROW 50105, N'stg.v_locations: no rows to load.', 1;

    SELECT @n = COUNT(*), @row = MIN(source_row)
    FROM stg.v_locations
    WHERE location_id IS NULL OR city IS NULL OR is_headquarters IS NULL;
    IF @n > 0
    BEGIN
        SET @msg = CONCAT(N'stg.v_locations: ', @n, N' rows with missing required values (first source_row ', @row, N').');
        THROW 50101, @msg, 1;
    END;

    SELECT TOP (1) @key = location_id, @n = COUNT(*) OVER ()
    FROM stg.v_locations GROUP BY location_id HAVING COUNT(*) > 1;
    IF @key IS NOT NULL
    BEGIN
        SET @msg = CONCAT(N'stg.v_locations: ', @n, N' duplicated location_id values, e.g. ', @key, N'.');
        THROW 50102, @msg, 1;
    END;

    BEGIN TRY
        BEGIN TRANSACTION;

        UPDATE t
        SET city = s.city, is_headquarters = s.is_headquarters, dw_updated_at = SYSUTCDATETIME()
        FROM dwh.DimLocation AS t
        JOIN stg.v_locations AS s ON s.location_id = t.location_id
        WHERE EXISTS (SELECT s.city, s.is_headquarters EXCEPT SELECT t.city, t.is_headquarters);
        SET @updated = @@ROWCOUNT;

        INSERT INTO dwh.DimLocation (location_id, city, is_headquarters)
        SELECT s.location_id, s.city, s.is_headquarters
        FROM stg.v_locations AS s
        WHERE NOT EXISTS (SELECT 1 FROM dwh.DimLocation AS t WHERE t.location_id = s.location_id);
        SET @inserted = @@ROWCOUNT;

        COMMIT TRANSACTION;
    END TRY
    BEGIN CATCH
        IF XACT_STATE() <> 0 ROLLBACK TRANSACTION;
        THROW;
    END CATCH;

    SELECT table_name = N'DimLocation', inserted = @inserted, updated = @updated, deleted = 0, skipped = 0;
END;
GO

CREATE OR ALTER PROCEDURE dwh.usp_load_dim_department
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;
    DECLARE @n INT, @row INT, @key VARCHAR(20), @msg NVARCHAR(2048), @inserted INT, @updated INT;

    EXEC etl.usp_assert_no_type_errors @view_name = N'v_departments';

    IF NOT EXISTS (SELECT 1 FROM stg.v_departments) THROW 50105, N'stg.v_departments: no rows to load.', 1;

    SELECT @n = COUNT(*), @row = MIN(source_row)
    FROM stg.v_departments
    WHERE department_id IS NULL OR department_code IS NULL OR department_name IS NULL OR valid_from IS NULL;
    IF @n > 0
    BEGIN
        SET @msg = CONCAT(N'stg.v_departments: ', @n, N' rows with missing required values (first source_row ',
                          @row, N').');
        THROW 50101, @msg, 1;
    END;

    SELECT TOP (1) @key = department_id, @n = COUNT(*) OVER ()
    FROM stg.v_departments GROUP BY department_id HAVING COUNT(*) > 1;
    IF @key IS NOT NULL
    BEGIN
        SET @msg = CONCAT(N'stg.v_departments: ', @n, N' duplicated department_id values, e.g. ', @key, N'.');
        THROW 50102, @msg, 1;
    END;

    BEGIN TRY
        BEGIN TRANSACTION;

        UPDATE t
        SET department_code = s.department_code, department_name = s.department_name, valid_from = s.valid_from,
            valid_to = s.valid_to, dw_updated_at = SYSUTCDATETIME()
        FROM dwh.DimDepartment AS t
        JOIN stg.v_departments AS s ON s.department_id = t.department_id
        WHERE EXISTS (
            SELECT s.department_code, s.department_name, s.valid_from, s.valid_to
            EXCEPT
            SELECT t.department_code, t.department_name, t.valid_from, t.valid_to
        );
        SET @updated = @@ROWCOUNT;

        INSERT INTO dwh.DimDepartment (department_id, department_code, department_name, valid_from, valid_to)
        SELECT s.department_id, s.department_code, s.department_name, s.valid_from, s.valid_to
        FROM stg.v_departments AS s
        WHERE NOT EXISTS (SELECT 1 FROM dwh.DimDepartment AS t WHERE t.department_id = s.department_id);
        SET @inserted = @@ROWCOUNT;

        COMMIT TRANSACTION;
    END TRY
    BEGIN CATCH
        IF XACT_STATE() <> 0 ROLLBACK TRANSACTION;
        THROW;
    END CATCH;

    SELECT table_name = N'DimDepartment', inserted = @inserted, updated = @updated, deleted = 0, skipped = 0;
END;
GO

CREATE OR ALTER PROCEDURE dwh.usp_load_dim_position
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;
    DECLARE @n INT, @row INT, @key VARCHAR(20), @msg NVARCHAR(2048), @inserted INT, @updated INT;

    EXEC etl.usp_assert_no_type_errors @view_name = N'v_positions';

    IF NOT EXISTS (SELECT 1 FROM stg.v_positions) THROW 50105, N'stg.v_positions: no rows to load.', 1;

    SELECT @n = COUNT(*), @row = MIN(source_row)
    FROM stg.v_positions
    WHERE position_id IS NULL OR position_name IS NULL OR grade IS NULL OR band_min IS NULL OR band_max IS NULL;
    IF @n > 0
    BEGIN
        SET @msg = CONCAT(N'stg.v_positions: ', @n, N' rows with missing required values (first source_row ',
                          @row, N').');
        THROW 50101, @msg, 1;
    END;

    -- Grade 0 is reserved for the unknown member; a real position must be 1-8.
    SELECT @n = COUNT(*), @row = MIN(source_row) FROM stg.v_positions WHERE grade NOT BETWEEN 1 AND 8;
    IF @n > 0
    BEGIN
        SET @msg = CONCAT(N'stg.v_positions: ', @n, N' rows with grade outside 1-8 (first source_row ', @row, N').');
        THROW 50106, @msg, 1;
    END;

    SELECT TOP (1) @key = position_id, @n = COUNT(*) OVER ()
    FROM stg.v_positions GROUP BY position_id HAVING COUNT(*) > 1;
    IF @key IS NOT NULL
    BEGIN
        SET @msg = CONCAT(N'stg.v_positions: ', @n, N' duplicated position_id values, e.g. ', @key, N'.');
        THROW 50102, @msg, 1;
    END;

    BEGIN TRY
        BEGIN TRANSACTION;

        UPDATE t
        SET position_name = s.position_name, grade = s.grade, band_min = s.band_min, band_max = s.band_max,
            dw_updated_at = SYSUTCDATETIME()
        FROM dwh.DimPosition AS t
        JOIN stg.v_positions AS s ON s.position_id = t.position_id
        WHERE EXISTS (
            SELECT s.position_name, s.grade, s.band_min, s.band_max
            EXCEPT
            SELECT t.position_name, t.grade, t.band_min, t.band_max
        );
        SET @updated = @@ROWCOUNT;

        INSERT INTO dwh.DimPosition (position_id, position_name, grade, band_min, band_max)
        SELECT s.position_id, s.position_name, s.grade, s.band_min, s.band_max
        FROM stg.v_positions AS s
        WHERE NOT EXISTS (SELECT 1 FROM dwh.DimPosition AS t WHERE t.position_id = s.position_id);
        SET @inserted = @@ROWCOUNT;

        COMMIT TRANSACTION;
    END TRY
    BEGIN CATCH
        IF XACT_STATE() <> 0 ROLLBACK TRANSACTION;
        THROW;
    END CATCH;

    SELECT table_name = N'DimPosition', inserted = @inserted, updated = @updated, deleted = 0, skipped = 0;
END;
GO
