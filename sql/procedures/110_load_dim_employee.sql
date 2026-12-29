/*
    DimEmployee, SCD Type 2 driven by the source history (ADR-014).

    The HRIS export already holds effective-dated history (employment.csv: one row per period, valid_to inclusive,
    NULL = current). One dimension version = one employment period, identified by (employee_id, valid_from).
    Comparing a daily snapshot with the current version would lose retroactive changes; deriving versions from
    the effective dates keeps them.

    On every run the procedure computes the target set of versions from staging and reconciles the dimension:
      - DELETE  versions that are no longer valid (corrected, or employee excluded by the validation), together with
                the facts that point at them, in one transaction (ADR-019). The fact loads that follow write back
                every fact that is still valid. An employee missing from the source file is an error, not a deletion,
      - UPDATE  versions whose attributes changed: closing the open version (valid_to, is_current),
                a retroactive correction (overwritten in place, same surrogate key), Type 1 attributes,
      - INSERT  new versions.
    Surrogate keys of unchanged versions never change, so facts keep pointing at the right version.
    Order DELETE -> UPDATE -> INSERT keeps the "one current version per employee" index valid at every step.

    Guards (errors 501xx) run before the transaction; an inconsistent history is never loaded partially.
*/
CREATE OR ALTER PROCEDURE dwh.usp_load_dim_employee
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;
    DECLARE @n INT, @row INT, @key VARCHAR(20), @msg NVARCHAR(2048),
            @deleted INT, @updated INT, @inserted INT;
    DECLARE @fact_deletes TABLE (table_name SYSNAME NOT NULL, deleted INT NOT NULL);

    EXEC etl.usp_assert_no_type_errors @view_name = N'v_employment';
    EXEC etl.usp_assert_no_type_errors @view_name = N'v_employees';
    EXEC etl.usp_assert_no_type_errors @view_name = N'v_terminations';

    -- An empty source would delete every version below.
    IF NOT EXISTS (SELECT 1 FROM stg.v_employment) THROW 50105, N'stg.v_employment: no rows to load.', 1;

    ---------------------------------------------------------------------------------------------------------------
    -- Guards on the source views
    ---------------------------------------------------------------------------------------------------------------
    SELECT @n = COUNT(*), @row = MIN(source_row)
    FROM stg.v_employment
    WHERE employee_id IS NULL OR valid_from IS NULL OR department_id IS NULL OR position_id IS NULL
       OR location_id IS NULL OR contract_type IS NULL OR fte IS NULL OR change_reason IS NULL;
    IF @n > 0
    BEGIN
        SET @msg = CONCAT(N'stg.v_employment: ', @n, N' rows with missing required values (first source_row ',
                          @row, N').');
        THROW 50101, @msg, 1;
    END;

    SELECT @n = COUNT(*), @row = MIN(source_row)
    FROM stg.v_employees
    WHERE employee_id IS NULL OR birth_date IS NULL OR hire_date IS NULL;
    IF @n > 0
    BEGIN
        SET @msg = CONCAT(N'stg.v_employees: ', @n, N' rows with missing required values (first source_row ',
                          @row, N').');
        THROW 50101, @msg, 1;
    END;

    SELECT @n = COUNT(*), @row = MIN(source_row)
    FROM stg.v_terminations
    WHERE employee_id IS NULL OR termination_date IS NULL;
    IF @n > 0
    BEGIN
        SET @msg = CONCAT(N'stg.v_terminations: ', @n, N' rows with missing required values (first source_row ',
                          @row, N').');
        THROW 50101, @msg, 1;
    END;

    SELECT TOP (1) @key = employee_id, @n = COUNT(*) OVER ()
    FROM stg.v_employment GROUP BY employee_id, valid_from HAVING COUNT(*) > 1;
    IF @key IS NOT NULL
    BEGIN
        SET @msg = CONCAT(N'stg.v_employment: ', @n, N' duplicated (employee_id, valid_from), e.g. ', @key, N'.');
        THROW 50102, @msg, 1;
    END;

    SELECT TOP (1) @key = employee_id, @n = COUNT(*) OVER ()
    FROM stg.v_employees GROUP BY employee_id HAVING COUNT(*) > 1;
    IF @key IS NOT NULL
    BEGIN
        SET @msg = CONCAT(N'stg.v_employees: ', @n, N' duplicated employee_id values, e.g. ', @key, N'.');
        THROW 50102, @msg, 1;
    END;

    SELECT TOP (1) @key = employee_id, @n = COUNT(*) OVER ()
    FROM stg.v_terminations GROUP BY employee_id HAVING COUNT(*) > 1;
    IF @key IS NOT NULL
    BEGIN
        SET @msg = CONCAT(N'stg.v_terminations: ', @n, N' duplicated employee_id values, e.g. ', @key, N'.');
        THROW 50102, @msg, 1;
    END;

    ---------------------------------------------------------------------------------------------------------------
    -- Target versions. LEFT JOINs: an unresolved reference must be reported, never dropped by an inner join.
    ---------------------------------------------------------------------------------------------------------------
    SELECT
        e.source_row,
        e.employee_id,
        e.valid_from,
        valid_to          = ISNULL(e.valid_to, CAST('9999-12-31' AS DATE)),
        is_current        = CAST(CASE WHEN ROW_NUMBER() OVER (PARTITION BY e.employee_id ORDER BY e.valid_from DESC) = 1
                                      THEN 1 ELSE 0 END AS BIT),
        version_number    = CAST(ROW_NUMBER() OVER (PARTITION BY e.employee_id ORDER BY e.valid_from) AS SMALLINT),
        prev_valid_to     = LAG(ISNULL(e.valid_to, CAST('9999-12-31' AS DATE)))
                                OVER (PARTITION BY e.employee_id ORDER BY e.valid_from),
        e.department_id,
        d.department_key,
        e.position_id,
        p.position_key,
        e.location_id,
        l.location_key,
        e.contract_type,
        c.contract_type_key,
        e.fte,
        e.change_reason,
        has_employee_row  = CAST(CASE WHEN emp.employee_id IS NULL THEN 0 ELSE 1 END AS BIT),
        emp.birth_date,
        emp.hire_date,
        trm.termination_date
    INTO #src
    FROM stg.v_employment AS e
    LEFT JOIN dwh.DimDepartment   AS d   ON d.department_id = e.department_id AND d.department_key <> -1
    LEFT JOIN dwh.DimPosition     AS p   ON p.position_id = e.position_id AND p.position_key <> -1
    LEFT JOIN dwh.DimLocation     AS l   ON l.location_id = e.location_id AND l.location_key <> -1
    LEFT JOIN dwh.DimContractType AS c   ON c.contract_type_code = e.contract_type AND c.contract_type_key <> -1
    LEFT JOIN stg.v_employees     AS emp ON emp.employee_id = e.employee_id
    LEFT JOIN stg.v_terminations  AS trm ON trm.employee_id = e.employee_id;

    ---------------------------------------------------------------------------------------------------------------
    -- Guards on the target versions
    ---------------------------------------------------------------------------------------------------------------
    SELECT @n = COUNT(*), @row = MIN(source_row)
    FROM #src
    WHERE department_key IS NULL OR position_key IS NULL OR location_key IS NULL OR contract_type_key IS NULL;
    IF @n > 0
    BEGIN
        SELECT TOP (1) @msg = CONCAT(
            N'stg.v_employment: ', @n, N' rows reference unknown members (first source_row ', source_row, N': ',
            CASE WHEN department_key IS NULL THEN CONCAT(N'department ', department_id, N' ') END,
            CASE WHEN position_key IS NULL THEN CONCAT(N'position ', position_id, N' ') END,
            CASE WHEN location_key IS NULL THEN CONCAT(N'location ', location_id, N' ') END,
            CASE WHEN contract_type_key IS NULL THEN CONCAT(N'contract type ', contract_type) END,
            N'). Load the Type 1 dimensions first or reject the rows.')
        FROM #src
        WHERE department_key IS NULL OR position_key IS NULL OR location_key IS NULL OR contract_type_key IS NULL
        ORDER BY source_row;
        THROW 50103, @msg, 1;
    END;

    SELECT @n = COUNT(*), @row = MIN(source_row) FROM #src WHERE has_employee_row = 0;
    IF @n > 0
    BEGIN
        SET @msg = CONCAT(N'stg.v_employment: ', @n, N' rows of employees missing in employees.csv ',
                          N'(first source_row ', @row, N').');
        THROW 50103, @msg, 1;
    END;

    -- History must be a gap-free, non-overlapping sequence of periods: next valid_from = previous valid_to + 1.
    -- DATEDIFF instead of DATEADD: valid_to 9999-12-31 + 1 day would overflow.
    SELECT @n = COUNT(*), @row = MIN(source_row)
    FROM #src
    WHERE valid_from > valid_to
       OR (prev_valid_to IS NOT NULL AND DATEDIFF(DAY, prev_valid_to, valid_from) <> 1);
    IF @n > 0
    BEGIN
        SET @msg = CONCAT(N'stg.v_employment: ', @n, N' periods overlap, leave a gap or end before they start ',
                          N'(first source_row ', @row, N').');
        THROW 50104, @msg, 1;
    END;

    -- The export is a complete snapshot and leavers stay in it, so an employee never disappears. Raw staging table on
    -- purpose: rejected rows still count as delivered. Without this guard a truncated file would delete history.
    SELECT @n = COUNT(DISTINCT t.employee_id), @key = MIN(t.employee_id)
    FROM dwh.DimEmployee AS t
    WHERE t.employee_key <> -1
      AND NOT EXISTS (SELECT 1 FROM stg.employment AS s WHERE s.employee_id = t.employee_id);
    IF @n > 0
    BEGIN
        SET @msg = CONCAT(N'stg.employment: ', @n, N' employees of the warehouse are missing in the source, e.g. ', @key,
                          N'. The extract is incomplete or older than the last load.');
        THROW 50112, @msg, 1;
    END;

    SELECT t.employee_key
    INTO #vanished
    FROM dwh.DimEmployee AS t
    WHERE t.employee_key <> -1
      AND NOT EXISTS (SELECT 1 FROM #src AS s WHERE s.employee_id = t.employee_id AND s.valid_from = t.valid_from);

    ---------------------------------------------------------------------------------------------------------------
    -- Reconcile the dimension with the target versions
    ---------------------------------------------------------------------------------------------------------------
    BEGIN TRY
        BEGIN TRANSACTION;

        IF EXISTS (SELECT 1 FROM #vanished)
        BEGIN
            DELETE f FROM dwh.FactEmployment AS f JOIN #vanished AS v ON v.employee_key = f.employee_key;
            INSERT INTO @fact_deletes VALUES (N'FactEmployment', @@ROWCOUNT);
            DELETE f FROM dwh.FactPayroll AS f JOIN #vanished AS v ON v.employee_key = f.employee_key;
            INSERT INTO @fact_deletes VALUES (N'FactPayroll', @@ROWCOUNT);
            DELETE f FROM dwh.FactAttendance AS f JOIN #vanished AS v ON v.employee_key = f.employee_key;
            INSERT INTO @fact_deletes VALUES (N'FactAttendance', @@ROWCOUNT);
            DELETE f FROM dwh.FactAbsence AS f JOIN #vanished AS v ON v.employee_key = f.employee_key;
            INSERT INTO @fact_deletes VALUES (N'FactAbsence', @@ROWCOUNT);
            DELETE f FROM dwh.FactTermination AS f JOIN #vanished AS v ON v.employee_key = f.employee_key;
            INSERT INTO @fact_deletes VALUES (N'FactTermination', @@ROWCOUNT);
        END;

        DELETE t FROM dwh.DimEmployee AS t JOIN #vanished AS v ON v.employee_key = t.employee_key;
        SET @deleted = @@ROWCOUNT;

        UPDATE t
        SET valid_to = s.valid_to, is_current = s.is_current, version_number = s.version_number,
            department_key = s.department_key, position_key = s.position_key, location_key = s.location_key,
            contract_type_key = s.contract_type_key, fte = s.fte, change_reason = s.change_reason,
            birth_date = s.birth_date, hire_date = s.hire_date, termination_date = s.termination_date,
            dw_updated_at = SYSUTCDATETIME()
        FROM dwh.DimEmployee AS t
        JOIN #src AS s ON s.employee_id = t.employee_id AND s.valid_from = t.valid_from
        WHERE EXISTS (
            SELECT s.valid_to, s.is_current, s.version_number, s.department_key, s.position_key, s.location_key,
                   s.contract_type_key, s.fte, s.change_reason, s.birth_date, s.hire_date, s.termination_date
            EXCEPT
            SELECT t.valid_to, t.is_current, t.version_number, t.department_key, t.position_key, t.location_key,
                   t.contract_type_key, t.fte, t.change_reason, t.birth_date, t.hire_date, t.termination_date
        );
        SET @updated = @@ROWCOUNT;

        INSERT INTO dwh.DimEmployee
            (employee_id, valid_from, valid_to, is_current, version_number, department_key, position_key,
             location_key, contract_type_key, fte, change_reason, birth_date, hire_date, termination_date)
        SELECT s.employee_id, s.valid_from, s.valid_to, s.is_current, s.version_number, s.department_key,
               s.position_key, s.location_key, s.contract_type_key, s.fte, s.change_reason, s.birth_date,
               s.hire_date, s.termination_date
        FROM #src AS s
        WHERE NOT EXISTS (
            SELECT 1 FROM dwh.DimEmployee AS t WHERE t.employee_id = s.employee_id AND t.valid_from = s.valid_from
        );
        SET @inserted = @@ROWCOUNT;

        COMMIT TRANSACTION;
    END TRY
    BEGIN CATCH
        IF XACT_STATE() <> 0 ROLLBACK TRANSACTION;
        THROW;
    END CATCH;

    -- Facts removed here are reported too; the fact load reports its own changes in a second row.
    SELECT table_name = N'DimEmployee', inserted = @inserted, updated = @updated, deleted = @deleted, skipped = 0
    UNION ALL
    SELECT table_name, 0, 0, deleted, 0 FROM @fact_deletes WHERE deleted > 0;
END;
GO
