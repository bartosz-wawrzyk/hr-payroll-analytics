/*
    FactTermination from stg.v_terminations. Pattern: see 210_load_fact_payroll.sql.
    Point in time: the DimEmployee version valid on termination_date (the employee's last day).
*/
CREATE OR ALTER PROCEDURE dwh.usp_load_fact_termination
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;
    DECLARE @cutoff DATE, @rate DECIMAL(18, 6), @cutoff_key INT, @n INT, @row INT, @key VARCHAR(20),
            @msg NVARCHAR(2048), @inserted INT, @updated INT, @deleted INT, @skipped INT;

    EXEC etl.usp_get_load_parameters @data_cutoff_date = @cutoff OUTPUT, @employer_contribution_rate = @rate OUTPUT;
    SET @cutoff_key = YEAR(@cutoff) * 10000 + MONTH(@cutoff) * 100 + DAY(@cutoff);
    EXEC etl.usp_assert_no_type_errors @view_name = N'v_terminations';

    -- No terminations at all is possible in a short extract, so an empty source is not an error here.

    SELECT @n = COUNT(*), @row = MIN(source_row)
    FROM stg.v_terminations
    WHERE employee_id IS NULL OR termination_date IS NULL OR termination_type IS NULL OR reason_code IS NULL;
    IF @n > 0
    BEGIN
        SET @msg = CONCAT(N'stg.v_terminations: ', @n, N' rows with missing required values (first source_row ',
                          @row, N').');
        THROW 50101, @msg, 1;
    END;

    SELECT TOP (1) @key = employee_id, @n = COUNT(*) OVER ()
    FROM stg.v_terminations GROUP BY employee_id HAVING COUNT(*) > 1;
    IF @key IS NOT NULL
    BEGIN
        SET @msg = CONCAT(N'stg.v_terminations: ', @n, N' duplicated employee_id values, e.g. ', @key, N'.');
        THROW 50102, @msg, 1;
    END;

    SELECT @n = COUNT(*), @row = MIN(source_row)
    FROM stg.v_terminations
    WHERE NOT (
        (termination_type = 'VOLUNTARY' AND reason_code IN ('RESIGNATION', 'RETIREMENT', 'MUTUAL_AGREEMENT'))
        OR (termination_type = 'INVOLUNTARY'
            AND reason_code IN ('CONTRACT_EXPIRY', 'REDUNDANCY', 'PERFORMANCE', 'DISCIPLINARY'))
    );
    IF @n > 0
    BEGIN
        SET @msg = CONCAT(N'stg.v_terminations: ', @n, N' rows with an invalid termination_type / reason_code ',
                          N'(first source_row ', @row, N').');
        THROW 50106, @msg, 1;
    END;

    IF EXISTS (SELECT 1 FROM dwh.FactTermination WHERE date_key > @cutoff_key)
    BEGIN
        SET @msg = CONCAT(N'dwh.FactTermination holds terminations after the cutoff ', @cutoff,
                          N'. Use a later cutoff or rebuild the warehouse.');
        THROW 50107, @msg, 1;
    END;

    SELECT @skipped = COUNT(*) FROM stg.v_terminations WHERE termination_date > @cutoff;

    SELECT
        t.source_row,
        date_key = YEAR(t.termination_date) * 10000 + MONTH(t.termination_date) * 100 + DAY(t.termination_date),
        t.employee_id,
        e.employee_key, e.department_key, e.position_key, e.location_key, e.contract_type_key,
        t.termination_type, t.reason_code,
        tenure_days = DATEDIFF(DAY, e.hire_date, t.termination_date) + 1,
        -- Exact age in years: compare yyyymmdd numbers (birthday not yet reached -> one year less).
        age_years   = (CONVERT(INT, CONVERT(CHAR(8), t.termination_date, 112))
                       - CONVERT(INT, CONVERT(CHAR(8), e.birth_date, 112))) / 10000
    INTO #src
    FROM stg.v_terminations AS t
    LEFT JOIN dwh.DimEmployee AS e
        ON e.employee_id = t.employee_id AND e.employee_key <> -1
       AND t.termination_date BETWEEN e.valid_from AND e.valid_to
    WHERE t.termination_date <= @cutoff;

    SELECT @n = COUNT(*), @row = MIN(source_row) FROM #src WHERE employee_key IS NULL;
    IF @n > 0
    BEGIN
        SET @msg = CONCAT(N'stg.v_terminations: ', @n, N' terminations outside every employment period of the ',
                          N'employee (first source_row ', @row, N').');
        THROW 50103, @msg, 1;
    END;

    -- D04: the last day cannot precede the hire date.
    SELECT @n = COUNT(*), @row = MIN(source_row) FROM #src WHERE tenure_days < 1;
    IF @n > 0
    BEGIN
        SET @msg = CONCAT(N'stg.v_terminations: ', @n, N' terminations before the hire date (D04; first source_row ',
                          @row, N').');
        THROW 50104, @msg, 1;
    END;

    CREATE UNIQUE CLUSTERED INDEX IX_src ON #src (date_key, employee_id);

    BEGIN TRY
        BEGIN TRANSACTION;

        DELETE t
        FROM dwh.FactTermination AS t
        WHERE NOT EXISTS (SELECT 1 FROM #src AS s WHERE s.date_key = t.date_key AND s.employee_id = t.employee_id);
        SET @deleted = @@ROWCOUNT;

        UPDATE t
        SET employee_key = s.employee_key, department_key = s.department_key, position_key = s.position_key,
            location_key = s.location_key, contract_type_key = s.contract_type_key,
            termination_type = s.termination_type, reason_code = s.reason_code, tenure_days = s.tenure_days,
            age_years = s.age_years, dw_updated_at = SYSUTCDATETIME()
        FROM dwh.FactTermination AS t
        JOIN #src AS s ON s.date_key = t.date_key AND s.employee_id = t.employee_id
        WHERE EXISTS (
            SELECT s.employee_key, s.department_key, s.position_key, s.location_key, s.contract_type_key,
                   s.termination_type, s.reason_code, s.tenure_days, s.age_years
            EXCEPT
            SELECT t.employee_key, t.department_key, t.position_key, t.location_key, t.contract_type_key,
                   t.termination_type, t.reason_code, t.tenure_days, t.age_years
        );
        SET @updated = @@ROWCOUNT;

        INSERT INTO dwh.FactTermination
            (date_key, employee_id, employee_key, department_key, position_key, location_key, contract_type_key,
             termination_type, reason_code, tenure_days, age_years)
        SELECT s.date_key, s.employee_id, s.employee_key, s.department_key, s.position_key, s.location_key,
               s.contract_type_key, s.termination_type, s.reason_code, s.tenure_days, s.age_years
        FROM #src AS s
        WHERE NOT EXISTS (
            SELECT 1 FROM dwh.FactTermination AS t WHERE t.date_key = s.date_key AND t.employee_id = s.employee_id
        );
        SET @inserted = @@ROWCOUNT;

        COMMIT TRANSACTION;
    END TRY
    BEGIN CATCH
        IF XACT_STATE() <> 0 ROLLBACK TRANSACTION;
        THROW;
    END CATCH;

    SELECT table_name = N'FactTermination', inserted = @inserted, updated = @updated, deleted = @deleted,
           skipped = @skipped;
END;
GO
