/*
    FactPayroll from stg.v_payroll (ADR-015). Same pattern as every fact load:
      1. parameters (cutoff, employer rate) and guards before the transaction (errors 501xx, with source_row),
      2. target rows in #src with point-in-time keys; a row that matches no employment period stops the load,
      3. one transaction: DELETE rows no longer in the source, UPDATE changed rows, INSERT new rows (by grain),
      4. result row: table_name, inserted, updated, deleted, skipped (rows dated after the cutoff, not loaded).
    Point in time: the latest DimEmployee version overlapping the pay month (= version on the last employed day),
    the same rule as FactEmployment, so cost and FTE of a month land in the same department.
*/
CREATE OR ALTER PROCEDURE dwh.usp_load_fact_payroll
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;
    DECLARE @cutoff DATE, @rate DECIMAL(18, 6), @cutoff_month_key INT, @n INT, @row INT, @key VARCHAR(20),
            @msg NVARCHAR(2048), @inserted INT, @updated INT, @deleted INT, @skipped INT;

    EXEC etl.usp_get_load_parameters @data_cutoff_date = @cutoff OUTPUT, @employer_contribution_rate = @rate OUTPUT;
    SET @cutoff_month_key = YEAR(@cutoff) * 10000 + MONTH(@cutoff) * 100 + 1;
    EXEC etl.usp_assert_no_type_errors @view_name = N'v_payroll';

    IF NOT EXISTS (SELECT 1 FROM stg.v_payroll) THROW 50105, N'stg.v_payroll: no rows to load.', 1;

    SELECT @n = COUNT(*), @row = MIN(source_row)
    FROM stg.v_payroll
    WHERE employee_id IS NULL OR pay_month IS NULL OR base_salary IS NULL OR bonus IS NULL OR allowances IS NULL
       OR overtime_pay IS NULL OR gross_total IS NULL;
    IF @n > 0
    BEGIN
        SET @msg = CONCAT(N'stg.v_payroll: ', @n, N' rows with missing required values (first source_row ', @row, N').');
        THROW 50101, @msg, 1;
    END;

    SELECT @n = COUNT(*), @row = MIN(source_row) FROM stg.v_payroll WHERE DAY(pay_month) <> 1;
    IF @n > 0
    BEGIN
        SET @msg = CONCAT(N'stg.v_payroll: ', @n, N' rows with pay_month not on the 1st (first source_row ', @row, N').');
        THROW 50108, @msg, 1;
    END;

    SELECT TOP (1) @key = employee_id, @n = COUNT(*) OVER ()
    FROM stg.v_payroll GROUP BY employee_id, pay_month HAVING COUNT(*) > 1;
    IF @key IS NOT NULL
    BEGIN
        SET @msg = CONCAT(N'stg.v_payroll: ', @n, N' duplicated (employee_id, pay_month), e.g. ', @key, N'.');
        THROW 50102, @msg, 1;
    END;

    -- Payroll model: no negative component (D06), gross = sum of components (D09), no row with gross 0.
    SELECT @n = COUNT(*), @row = MIN(source_row)
    FROM stg.v_payroll
    WHERE base_salary < 0 OR bonus < 0 OR allowances < 0 OR overtime_pay < 0 OR gross_total <= 0
       OR gross_total <> base_salary + bonus + allowances + overtime_pay;
    IF @n > 0
    BEGIN
        SET @msg = CONCAT(N'stg.v_payroll: ', @n, N' rows violate the payroll model (negative amount or gross ',
                          N'different from the sum of components; first source_row ', @row, N').');
        THROW 50106, @msg, 1;
    END;

    -- Loading an older extract over newer facts would silently cut history: refuse.
    IF EXISTS (SELECT 1 FROM dwh.FactPayroll WHERE month_key > @cutoff_month_key)
    BEGIN
        SET @msg = CONCAT(N'dwh.FactPayroll holds months after the cutoff ', @cutoff,
                          N'. Use a later cutoff or rebuild the warehouse.');
        THROW 50107, @msg, 1;
    END;

    SELECT @skipped = COUNT(*) FROM stg.v_payroll WHERE pay_month > @cutoff;

    SELECT
        p.source_row,
        month_key        = YEAR(p.pay_month) * 10000 + MONTH(p.pay_month) * 100 + 1,
        p.employee_id,
        v.employee_key, v.department_key, v.position_key, v.location_key, v.contract_type_key,
        p.base_salary, p.bonus, p.allowances, p.overtime_pay, p.gross_total,
        employer_cost    = CAST(ROUND(p.gross_total * @rate, 2) AS DECIMAL(12, 2))
    INTO #src
    FROM stg.v_payroll AS p
    OUTER APPLY (
        SELECT TOP (1) e.employee_key, e.department_key, e.position_key, e.location_key, e.contract_type_key
        FROM dwh.DimEmployee AS e
        WHERE e.employee_id = p.employee_id AND e.employee_key <> -1
          AND e.valid_from <= EOMONTH(p.pay_month) AND e.valid_to >= p.pay_month
        ORDER BY e.valid_from DESC
    ) AS v
    WHERE p.pay_month <= @cutoff;

    SELECT @n = COUNT(*), @row = MIN(source_row) FROM #src WHERE employee_key IS NULL;
    IF @n > 0
    BEGIN
        SET @msg = CONCAT(N'stg.v_payroll: ', @n, N' rows outside every employment period of the employee ',
                          N'(e.g. after termination, D13; first source_row ', @row, N').');
        THROW 50103, @msg, 1;
    END;

    CREATE UNIQUE CLUSTERED INDEX IX_src ON #src (month_key, employee_id);

    BEGIN TRY
        BEGIN TRANSACTION;

        DELETE t
        FROM dwh.FactPayroll AS t
        WHERE NOT EXISTS (SELECT 1 FROM #src AS s WHERE s.month_key = t.month_key AND s.employee_id = t.employee_id);
        SET @deleted = @@ROWCOUNT;

        UPDATE t
        SET employee_key = s.employee_key, department_key = s.department_key, position_key = s.position_key,
            location_key = s.location_key, contract_type_key = s.contract_type_key, base_salary = s.base_salary,
            bonus = s.bonus, allowances = s.allowances, overtime_pay = s.overtime_pay, gross_total = s.gross_total,
            employer_cost = s.employer_cost, dw_updated_at = SYSUTCDATETIME()
        FROM dwh.FactPayroll AS t
        JOIN #src AS s ON s.month_key = t.month_key AND s.employee_id = t.employee_id
        WHERE EXISTS (
            SELECT s.employee_key, s.department_key, s.position_key, s.location_key, s.contract_type_key,
                   s.base_salary, s.bonus, s.allowances, s.overtime_pay, s.gross_total, s.employer_cost
            EXCEPT
            SELECT t.employee_key, t.department_key, t.position_key, t.location_key, t.contract_type_key,
                   t.base_salary, t.bonus, t.allowances, t.overtime_pay, t.gross_total, t.employer_cost
        );
        SET @updated = @@ROWCOUNT;

        INSERT INTO dwh.FactPayroll
            (month_key, employee_id, employee_key, department_key, position_key, location_key, contract_type_key,
             base_salary, bonus, allowances, overtime_pay, gross_total, employer_cost)
        SELECT s.month_key, s.employee_id, s.employee_key, s.department_key, s.position_key, s.location_key,
               s.contract_type_key, s.base_salary, s.bonus, s.allowances, s.overtime_pay, s.gross_total,
               s.employer_cost
        FROM #src AS s
        WHERE NOT EXISTS (
            SELECT 1 FROM dwh.FactPayroll AS t WHERE t.month_key = s.month_key AND t.employee_id = s.employee_id
        );
        SET @inserted = @@ROWCOUNT;

        COMMIT TRANSACTION;
    END TRY
    BEGIN CATCH
        IF XACT_STATE() <> 0 ROLLBACK TRANSACTION;
        THROW;
    END CATCH;

    SELECT table_name = N'FactPayroll', inserted = @inserted, updated = @updated, deleted = @deleted,
           skipped = @skipped;
END;
GO
