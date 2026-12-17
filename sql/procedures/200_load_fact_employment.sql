/*
    FactEmployment: employee x month snapshot derived from DimEmployee (no source file). Pattern of the
    transaction and the result row: see 210_load_fact_payroll.sql.

    For every month up to the cutoff and every version overlapping it, the segment [max(valid_from, month start),
    min(valid_to, month end)] is one stretch of employment. Per employee and month:
      active_days   = days of all segments,
      avg_fte       = sum(FTE x days) / calendar days of the month (KPI definitions: partial months),
      keys          = version of the last segment (snapshot on the last employed day),
      is_active_eom = the last segment reaches the month end (headcount at the snapshot date),
      fte_eom       = FTE of that version if active at month end, else 0.
    Must run after DimEmployee; months are 1st-of-month rows of DimDate.
*/
CREATE OR ALTER PROCEDURE dwh.usp_load_fact_employment
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;
    DECLARE @cutoff DATE, @rate DECIMAL(18, 6), @cutoff_month_key INT, @msg NVARCHAR(2048),
            @inserted INT, @updated INT, @deleted INT;

    EXEC etl.usp_get_load_parameters @data_cutoff_date = @cutoff OUTPUT, @employer_contribution_rate = @rate OUTPUT;
    SET @cutoff_month_key = YEAR(@cutoff) * 10000 + MONTH(@cutoff) * 100 + 1;

    IF NOT EXISTS (SELECT 1 FROM dwh.DimEmployee WHERE employee_key <> -1)
        THROW 50105, N'dwh.DimEmployee is empty: load the dimensions first.', 1;

    IF EXISTS (SELECT 1 FROM dwh.FactEmployment WHERE month_key > @cutoff_month_key)
    BEGIN
        SET @msg = CONCAT(N'dwh.FactEmployment holds months after the cutoff ', @cutoff,
                          N'. Use a later cutoff or rebuild the warehouse.');
        THROW 50107, @msg, 1;
    END;

    WITH months AS (
        SELECT month_key = date_key, month_start = [date], month_end_date
        FROM dwh.DimDate
        WHERE DAY([date]) = 1 AND [date] <= @cutoff
    ),
    segments AS (
        SELECT
            m.month_key, m.month_start, m.month_end_date,
            e.employee_id, e.employee_key, e.department_key, e.position_key, e.location_key, e.contract_type_key,
            e.fte, e.birth_date, e.hire_date, e.termination_date,
            seg_start = GREATEST(e.valid_from, m.month_start),
            seg_end   = LEAST(e.valid_to, m.month_end_date)
        FROM dwh.DimEmployee AS e
        JOIN months AS m ON e.valid_from <= m.month_end_date AND e.valid_to >= m.month_start
        WHERE e.employee_key <> -1
    ),
    ranked AS (
        SELECT *,
               days = DATEDIFF(DAY, seg_start, seg_end) + 1,
               rn   = ROW_NUMBER() OVER (PARTITION BY employee_id, month_key ORDER BY seg_end DESC)
        FROM segments
    )
    SELECT
        month_key, employee_id,
        month_start       = MAX(month_start),
        month_end_date    = MAX(month_end_date),
        last_day          = MAX(seg_end),
        employee_key      = MAX(CASE WHEN rn = 1 THEN employee_key END),
        department_key    = MAX(CASE WHEN rn = 1 THEN department_key END),
        position_key      = MAX(CASE WHEN rn = 1 THEN position_key END),
        location_key      = MAX(CASE WHEN rn = 1 THEN location_key END),
        contract_type_key = MAX(CASE WHEN rn = 1 THEN contract_type_key END),
        last_fte          = MAX(CASE WHEN rn = 1 THEN fte END),
        active_days       = SUM(days),
        fte_days          = SUM(fte * days),
        birth_date        = MAX(birth_date),
        hire_date         = MAX(hire_date),
        termination_date  = MAX(termination_date)
    INTO #agg
    FROM ranked
    GROUP BY month_key, employee_id;

    SELECT
        month_key, employee_id, employee_key, department_key, position_key, location_key, contract_type_key,
        active_days    = CAST(active_days AS TINYINT),
        avg_fte        = CAST(fte_days / DAY(month_end_date) AS DECIMAL(9, 6)),
        fte_eom        = CAST(CASE WHEN last_day = month_end_date THEN last_fte ELSE 0 END AS DECIMAL(3, 2)),
        is_active_eom  = CAST(CASE WHEN last_day = month_end_date THEN 1 ELSE 0 END AS BIT),
        is_hire        = CAST(CASE WHEN hire_date BETWEEN month_start AND month_end_date THEN 1 ELSE 0 END AS BIT),
        is_termination = CAST(CASE WHEN termination_date BETWEEN month_start AND month_end_date THEN 1 ELSE 0 END
                              AS BIT),
        -- Exact age and full months of tenure on the last employed day of the month.
        age_years      = CAST((CONVERT(INT, CONVERT(CHAR(8), last_day, 112))
                               - CONVERT(INT, CONVERT(CHAR(8), birth_date, 112))) / 10000 AS TINYINT),
        tenure_months  = CAST(DATEDIFF(MONTH, hire_date, last_day)
                              - CASE WHEN DAY(last_day) < DAY(hire_date) THEN 1 ELSE 0 END AS SMALLINT)
    INTO #src
    FROM #agg;

    CREATE UNIQUE CLUSTERED INDEX IX_src ON #src (month_key, employee_id);

    BEGIN TRY
        BEGIN TRANSACTION;

        DELETE t
        FROM dwh.FactEmployment AS t
        WHERE NOT EXISTS (SELECT 1 FROM #src AS s WHERE s.month_key = t.month_key AND s.employee_id = t.employee_id);
        SET @deleted = @@ROWCOUNT;

        UPDATE t
        SET employee_key = s.employee_key, department_key = s.department_key, position_key = s.position_key,
            location_key = s.location_key, contract_type_key = s.contract_type_key, active_days = s.active_days,
            avg_fte = s.avg_fte, fte_eom = s.fte_eom, is_active_eom = s.is_active_eom, is_hire = s.is_hire,
            is_termination = s.is_termination, age_years = s.age_years, tenure_months = s.tenure_months,
            dw_updated_at = SYSUTCDATETIME()
        FROM dwh.FactEmployment AS t
        JOIN #src AS s ON s.month_key = t.month_key AND s.employee_id = t.employee_id
        WHERE EXISTS (
            SELECT s.employee_key, s.department_key, s.position_key, s.location_key, s.contract_type_key,
                   s.active_days, s.avg_fte, s.fte_eom, s.is_active_eom, s.is_hire, s.is_termination, s.age_years,
                   s.tenure_months
            EXCEPT
            SELECT t.employee_key, t.department_key, t.position_key, t.location_key, t.contract_type_key,
                   t.active_days, t.avg_fte, t.fte_eom, t.is_active_eom, t.is_hire, t.is_termination, t.age_years,
                   t.tenure_months
        );
        SET @updated = @@ROWCOUNT;

        INSERT INTO dwh.FactEmployment
            (month_key, employee_id, employee_key, department_key, position_key, location_key, contract_type_key,
             active_days, avg_fte, fte_eom, is_active_eom, is_hire, is_termination, age_years, tenure_months)
        SELECT s.month_key, s.employee_id, s.employee_key, s.department_key, s.position_key, s.location_key,
               s.contract_type_key, s.active_days, s.avg_fte, s.fte_eom, s.is_active_eom, s.is_hire,
               s.is_termination, s.age_years, s.tenure_months
        FROM #src AS s
        WHERE NOT EXISTS (
            SELECT 1 FROM dwh.FactEmployment AS t WHERE t.month_key = s.month_key AND t.employee_id = s.employee_id
        );
        SET @inserted = @@ROWCOUNT;

        COMMIT TRANSACTION;
    END TRY
    BEGIN CATCH
        IF XACT_STATE() <> 0 ROLLBACK TRANSACTION;
        THROW;
    END CATCH;

    SELECT table_name = N'FactEmployment', inserted = @inserted, updated = @updated, deleted = @deleted,
           skipped = 0;
END;
GO
