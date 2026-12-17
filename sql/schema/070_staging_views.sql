/*
    Typed views over staging (ADR-013). The only way the warehouse reads stg.

    Each view:
      - converts the text columns to their target types (style 23 = yyyy-mm-dd; codes = ASCII letters, digits, _),
      - excludes rows listed in etl.rejected_records for the staging batch (filled by the ETL in stage 4),
      - flags has_type_error = 1 when a non-NULL source value could not be converted.
    TRY_CONVERT alone would turn a bad value into NULL silently. The load procedures therefore call
    etl.usp_assert_no_type_errors first: a non-rejected row with a type error stops the load.
    Decimal patterns refuse more decimal places than the target scale, so nothing is rounded silently.
*/

CREATE OR ALTER VIEW stg.v_locations
AS
SELECT
    s.load_run_id,
    s.source_row,
    t.location_id,
    t.city,
    t.is_headquarters,
    CAST(CASE WHEN (s.location_id IS NOT NULL AND t.location_id IS NULL)
              OR (s.city IS NOT NULL AND t.city IS NULL)
              OR (s.is_headquarters IS NOT NULL AND t.is_headquarters IS NULL)
         THEN 1 ELSE 0 END AS BIT) AS has_type_error
FROM stg.locations AS s
CROSS APPLY (
    SELECT
        location_id     = CASE WHEN LEN(s.location_id) <= 20 AND s.location_id COLLATE Latin1_General_BIN NOT LIKE '%[^A-Za-z0-9_]%'
                               THEN CONVERT(VARCHAR(20), s.location_id) END,
        city            = CASE WHEN LEN(s.city) <= 100 THEN CONVERT(NVARCHAR(100), s.city) END,
        is_headquarters = CAST(CASE s.is_headquarters WHEN N'1' THEN 1 WHEN N'0' THEN 0 END AS BIT)
) AS t
WHERE NOT EXISTS (
    SELECT 1 FROM etl.rejected_records AS r
    WHERE r.load_run_id = s.load_run_id AND r.table_name = N'locations' AND r.source_row = s.source_row
);
GO

CREATE OR ALTER VIEW stg.v_departments
AS
SELECT
    s.load_run_id,
    s.source_row,
    t.department_id,
    t.department_code,
    t.department_name,
    t.valid_from,
    t.valid_to,
    t.modified_at,
    CAST(CASE WHEN (s.department_id IS NOT NULL AND t.department_id IS NULL)
              OR (s.department_code IS NOT NULL AND t.department_code IS NULL)
              OR (s.department_name IS NOT NULL AND t.department_name IS NULL)
              OR (s.valid_from IS NOT NULL AND t.valid_from IS NULL)
              OR (s.valid_to IS NOT NULL AND t.valid_to IS NULL)
              OR (s.modified_at IS NOT NULL AND t.modified_at IS NULL)
         THEN 1 ELSE 0 END AS BIT) AS has_type_error
FROM stg.departments AS s
CROSS APPLY (
    SELECT
        department_id   = CASE WHEN LEN(s.department_id) <= 20 AND s.department_id COLLATE Latin1_General_BIN NOT LIKE '%[^A-Za-z0-9_]%'
                               THEN CONVERT(VARCHAR(20), s.department_id) END,
        department_code = CASE WHEN LEN(s.department_code) <= 20 AND s.department_code COLLATE Latin1_General_BIN NOT LIKE '%[^A-Za-z0-9_]%'
                               THEN CONVERT(VARCHAR(20), s.department_code) END,
        department_name = CASE WHEN LEN(s.department_name) <= 100 THEN CONVERT(NVARCHAR(100), s.department_name) END,
        valid_from      = CASE WHEN s.valid_from COLLATE Latin1_General_BIN LIKE '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' THEN TRY_CONVERT(DATE, s.valid_from, 23) END,
        valid_to        = CASE WHEN s.valid_to COLLATE Latin1_General_BIN LIKE '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' THEN TRY_CONVERT(DATE, s.valid_to, 23) END,
        modified_at     = CASE WHEN s.modified_at COLLATE Latin1_General_BIN LIKE '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' THEN TRY_CONVERT(DATE, s.modified_at, 23) END
) AS t
WHERE NOT EXISTS (
    SELECT 1 FROM etl.rejected_records AS r
    WHERE r.load_run_id = s.load_run_id AND r.table_name = N'departments' AND r.source_row = s.source_row
);
GO

CREATE OR ALTER VIEW stg.v_positions
AS
SELECT
    s.load_run_id,
    s.source_row,
    t.position_id,
    t.position_name,
    t.grade,
    t.band_min,
    t.band_max,
    t.modified_at,
    CAST(CASE WHEN (s.position_id IS NOT NULL AND t.position_id IS NULL)
              OR (s.position_name IS NOT NULL AND t.position_name IS NULL)
              OR (s.grade IS NOT NULL AND t.grade IS NULL)
              OR (s.band_min IS NOT NULL AND t.band_min IS NULL)
              OR (s.band_max IS NOT NULL AND t.band_max IS NULL)
              OR (s.modified_at IS NOT NULL AND t.modified_at IS NULL)
         THEN 1 ELSE 0 END AS BIT) AS has_type_error
FROM stg.positions AS s
CROSS APPLY (
    SELECT
        position_id   = CASE WHEN LEN(s.position_id) <= 20 AND s.position_id COLLATE Latin1_General_BIN NOT LIKE '%[^A-Za-z0-9_]%'
                             THEN CONVERT(VARCHAR(20), s.position_id) END,
        position_name = CASE WHEN LEN(s.position_name) <= 100 THEN CONVERT(NVARCHAR(100), s.position_name) END,
        grade         = TRY_CONVERT(INT, s.grade),
        band_min      = CASE WHEN s.band_min NOT LIKE '%.___%' THEN TRY_CONVERT(DECIMAL(10, 2), s.band_min) END,
        band_max      = CASE WHEN s.band_max NOT LIKE '%.___%' THEN TRY_CONVERT(DECIMAL(10, 2), s.band_max) END,
        modified_at   = CASE WHEN s.modified_at COLLATE Latin1_General_BIN LIKE '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' THEN TRY_CONVERT(DATE, s.modified_at, 23) END
) AS t
WHERE NOT EXISTS (
    SELECT 1 FROM etl.rejected_records AS r
    WHERE r.load_run_id = s.load_run_id AND r.table_name = N'positions' AND r.source_row = s.source_row
);
GO

CREATE OR ALTER VIEW stg.v_employees
AS
SELECT
    s.load_run_id,
    s.source_row,
    t.employee_id,
    t.birth_date,
    t.hire_date,
    t.modified_at,
    CAST(CASE WHEN (s.employee_id IS NOT NULL AND t.employee_id IS NULL)
              OR (s.birth_date IS NOT NULL AND t.birth_date IS NULL)
              OR (s.hire_date IS NOT NULL AND t.hire_date IS NULL)
              OR (s.modified_at IS NOT NULL AND t.modified_at IS NULL)
         THEN 1 ELSE 0 END AS BIT) AS has_type_error
FROM stg.employees AS s
CROSS APPLY (
    SELECT
        employee_id = CASE WHEN LEN(s.employee_id) <= 20 AND s.employee_id COLLATE Latin1_General_BIN NOT LIKE '%[^A-Za-z0-9_]%'
                           THEN CONVERT(VARCHAR(20), s.employee_id) END,
        birth_date  = CASE WHEN s.birth_date COLLATE Latin1_General_BIN LIKE '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' THEN TRY_CONVERT(DATE, s.birth_date, 23) END,
        hire_date   = CASE WHEN s.hire_date COLLATE Latin1_General_BIN LIKE '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' THEN TRY_CONVERT(DATE, s.hire_date, 23) END,
        modified_at = CASE WHEN s.modified_at COLLATE Latin1_General_BIN LIKE '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' THEN TRY_CONVERT(DATE, s.modified_at, 23) END
) AS t
WHERE NOT EXISTS (
    SELECT 1 FROM etl.rejected_records AS r
    WHERE r.load_run_id = s.load_run_id AND r.table_name = N'employees' AND r.source_row = s.source_row
);
GO

CREATE OR ALTER VIEW stg.v_employment
AS
SELECT
    s.load_run_id,
    s.source_row,
    t.employee_id,
    t.valid_from,
    t.valid_to,
    t.department_id,
    t.position_id,
    t.location_id,
    t.contract_type,
    t.fte,
    t.change_reason,
    t.modified_at,
    CAST(CASE WHEN (s.employee_id IS NOT NULL AND t.employee_id IS NULL)
              OR (s.valid_from IS NOT NULL AND t.valid_from IS NULL)
              OR (s.valid_to IS NOT NULL AND t.valid_to IS NULL)
              OR (s.department_id IS NOT NULL AND t.department_id IS NULL)
              OR (s.position_id IS NOT NULL AND t.position_id IS NULL)
              OR (s.location_id IS NOT NULL AND t.location_id IS NULL)
              OR (s.contract_type IS NOT NULL AND t.contract_type IS NULL)
              OR (s.fte IS NOT NULL AND t.fte IS NULL)
              OR (s.change_reason IS NOT NULL AND t.change_reason IS NULL)
              OR (s.modified_at IS NOT NULL AND t.modified_at IS NULL)
         THEN 1 ELSE 0 END AS BIT) AS has_type_error
FROM stg.employment AS s
CROSS APPLY (
    SELECT
        employee_id   = CASE WHEN LEN(s.employee_id) <= 20 AND s.employee_id COLLATE Latin1_General_BIN NOT LIKE '%[^A-Za-z0-9_]%'
                             THEN CONVERT(VARCHAR(20), s.employee_id) END,
        valid_from    = CASE WHEN s.valid_from COLLATE Latin1_General_BIN LIKE '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' THEN TRY_CONVERT(DATE, s.valid_from, 23) END,
        valid_to      = CASE WHEN s.valid_to COLLATE Latin1_General_BIN LIKE '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' THEN TRY_CONVERT(DATE, s.valid_to, 23) END,
        department_id = CASE WHEN LEN(s.department_id) <= 20 AND s.department_id COLLATE Latin1_General_BIN NOT LIKE '%[^A-Za-z0-9_]%'
                             THEN CONVERT(VARCHAR(20), s.department_id) END,
        position_id   = CASE WHEN LEN(s.position_id) <= 20 AND s.position_id COLLATE Latin1_General_BIN NOT LIKE '%[^A-Za-z0-9_]%'
                             THEN CONVERT(VARCHAR(20), s.position_id) END,
        location_id   = CASE WHEN LEN(s.location_id) <= 20 AND s.location_id COLLATE Latin1_General_BIN NOT LIKE '%[^A-Za-z0-9_]%'
                             THEN CONVERT(VARCHAR(20), s.location_id) END,
        contract_type = CASE WHEN LEN(s.contract_type) <= 20 AND s.contract_type COLLATE Latin1_General_BIN NOT LIKE '%[^A-Za-z0-9_]%'
                             THEN CONVERT(VARCHAR(20), s.contract_type) END,
        fte           = CASE WHEN s.fte NOT LIKE '%.___%' THEN TRY_CONVERT(DECIMAL(3, 2), s.fte) END,
        change_reason = CASE WHEN LEN(s.change_reason) <= 20 AND s.change_reason COLLATE Latin1_General_BIN NOT LIKE '%[^A-Za-z0-9_]%'
                             THEN CONVERT(VARCHAR(20), s.change_reason) END,
        modified_at   = CASE WHEN s.modified_at COLLATE Latin1_General_BIN LIKE '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' THEN TRY_CONVERT(DATE, s.modified_at, 23) END
) AS t
WHERE NOT EXISTS (
    SELECT 1 FROM etl.rejected_records AS r
    WHERE r.load_run_id = s.load_run_id AND r.table_name = N'employment' AND r.source_row = s.source_row
);
GO

CREATE OR ALTER VIEW stg.v_salary_history
AS
SELECT
    s.load_run_id,
    s.source_row,
    t.employee_id,
    t.effective_date,
    t.monthly_rate_fte1,
    t.change_reason,
    t.modified_at,
    CAST(CASE WHEN (s.employee_id IS NOT NULL AND t.employee_id IS NULL)
              OR (s.effective_date IS NOT NULL AND t.effective_date IS NULL)
              OR (s.monthly_rate_fte1 IS NOT NULL AND t.monthly_rate_fte1 IS NULL)
              OR (s.change_reason IS NOT NULL AND t.change_reason IS NULL)
              OR (s.modified_at IS NOT NULL AND t.modified_at IS NULL)
         THEN 1 ELSE 0 END AS BIT) AS has_type_error
FROM stg.salary_history AS s
CROSS APPLY (
    SELECT
        employee_id       = CASE WHEN LEN(s.employee_id) <= 20 AND s.employee_id COLLATE Latin1_General_BIN NOT LIKE '%[^A-Za-z0-9_]%'
                                 THEN CONVERT(VARCHAR(20), s.employee_id) END,
        effective_date    = CASE WHEN s.effective_date COLLATE Latin1_General_BIN LIKE '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' THEN TRY_CONVERT(DATE, s.effective_date, 23) END,
        monthly_rate_fte1 = CASE WHEN s.monthly_rate_fte1 NOT LIKE '%.___%' THEN TRY_CONVERT(DECIMAL(10, 2), s.monthly_rate_fte1) END,
        change_reason     = CASE WHEN LEN(s.change_reason) <= 20 AND s.change_reason COLLATE Latin1_General_BIN NOT LIKE '%[^A-Za-z0-9_]%'
                                 THEN CONVERT(VARCHAR(20), s.change_reason) END,
        modified_at       = CASE WHEN s.modified_at COLLATE Latin1_General_BIN LIKE '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' THEN TRY_CONVERT(DATE, s.modified_at, 23) END
) AS t
WHERE NOT EXISTS (
    SELECT 1 FROM etl.rejected_records AS r
    WHERE r.load_run_id = s.load_run_id AND r.table_name = N'salary_history' AND r.source_row = s.source_row
);
GO

CREATE OR ALTER VIEW stg.v_terminations
AS
SELECT
    s.load_run_id,
    s.source_row,
    t.employee_id,
    t.termination_date,
    t.termination_type,
    t.reason_code,
    t.modified_at,
    CAST(CASE WHEN (s.employee_id IS NOT NULL AND t.employee_id IS NULL)
              OR (s.termination_date IS NOT NULL AND t.termination_date IS NULL)
              OR (s.termination_type IS NOT NULL AND t.termination_type IS NULL)
              OR (s.reason_code IS NOT NULL AND t.reason_code IS NULL)
              OR (s.modified_at IS NOT NULL AND t.modified_at IS NULL)
         THEN 1 ELSE 0 END AS BIT) AS has_type_error
FROM stg.terminations AS s
CROSS APPLY (
    SELECT
        employee_id      = CASE WHEN LEN(s.employee_id) <= 20 AND s.employee_id COLLATE Latin1_General_BIN NOT LIKE '%[^A-Za-z0-9_]%'
                                THEN CONVERT(VARCHAR(20), s.employee_id) END,
        termination_date = CASE WHEN s.termination_date COLLATE Latin1_General_BIN LIKE '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' THEN TRY_CONVERT(DATE, s.termination_date, 23) END,
        termination_type = CASE WHEN LEN(s.termination_type) <= 20 AND s.termination_type COLLATE Latin1_General_BIN NOT LIKE '%[^A-Za-z0-9_]%'
                                THEN CONVERT(VARCHAR(20), s.termination_type) END,
        reason_code      = CASE WHEN LEN(s.reason_code) <= 20 AND s.reason_code COLLATE Latin1_General_BIN NOT LIKE '%[^A-Za-z0-9_]%'
                                THEN CONVERT(VARCHAR(20), s.reason_code) END,
        modified_at      = CASE WHEN s.modified_at COLLATE Latin1_General_BIN LIKE '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' THEN TRY_CONVERT(DATE, s.modified_at, 23) END
) AS t
WHERE NOT EXISTS (
    SELECT 1 FROM etl.rejected_records AS r
    WHERE r.load_run_id = s.load_run_id AND r.table_name = N'terminations' AND r.source_row = s.source_row
);
GO

CREATE OR ALTER VIEW stg.v_payroll
AS
SELECT
    s.load_run_id,
    s.source_row,
    t.employee_id,
    t.pay_month,
    t.base_salary,
    t.bonus,
    t.allowances,
    t.overtime_pay,
    t.gross_total,
    t.modified_at,
    CAST(CASE WHEN (s.employee_id IS NOT NULL AND t.employee_id IS NULL)
              OR (s.pay_month IS NOT NULL AND t.pay_month IS NULL)
              OR (s.base_salary IS NOT NULL AND t.base_salary IS NULL)
              OR (s.bonus IS NOT NULL AND t.bonus IS NULL)
              OR (s.allowances IS NOT NULL AND t.allowances IS NULL)
              OR (s.overtime_pay IS NOT NULL AND t.overtime_pay IS NULL)
              OR (s.gross_total IS NOT NULL AND t.gross_total IS NULL)
              OR (s.modified_at IS NOT NULL AND t.modified_at IS NULL)
         THEN 1 ELSE 0 END AS BIT) AS has_type_error
FROM stg.payroll AS s
CROSS APPLY (
    SELECT
        employee_id  = CASE WHEN LEN(s.employee_id) <= 20 AND s.employee_id COLLATE Latin1_General_BIN NOT LIKE '%[^A-Za-z0-9_]%'
                            THEN CONVERT(VARCHAR(20), s.employee_id) END,
        pay_month    = CASE WHEN s.pay_month COLLATE Latin1_General_BIN LIKE '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' THEN TRY_CONVERT(DATE, s.pay_month, 23) END,
        base_salary  = CASE WHEN s.base_salary NOT LIKE '%.___%' THEN TRY_CONVERT(DECIMAL(12, 2), s.base_salary) END,
        bonus        = CASE WHEN s.bonus NOT LIKE '%.___%' THEN TRY_CONVERT(DECIMAL(12, 2), s.bonus) END,
        allowances   = CASE WHEN s.allowances NOT LIKE '%.___%' THEN TRY_CONVERT(DECIMAL(12, 2), s.allowances) END,
        overtime_pay = CASE WHEN s.overtime_pay NOT LIKE '%.___%' THEN TRY_CONVERT(DECIMAL(12, 2), s.overtime_pay) END,
        gross_total  = CASE WHEN s.gross_total NOT LIKE '%.___%' THEN TRY_CONVERT(DECIMAL(12, 2), s.gross_total) END,
        modified_at  = CASE WHEN s.modified_at COLLATE Latin1_General_BIN LIKE '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' THEN TRY_CONVERT(DATE, s.modified_at, 23) END
) AS t
WHERE NOT EXISTS (
    SELECT 1 FROM etl.rejected_records AS r
    WHERE r.load_run_id = s.load_run_id AND r.table_name = N'payroll' AND r.source_row = s.source_row
);
GO

CREATE OR ALTER VIEW stg.v_attendance
AS
SELECT
    s.load_run_id,
    s.source_row,
    t.employee_id,
    t.work_date,
    t.regular_hours,
    t.overtime_hours,
    CAST(CASE WHEN (s.employee_id IS NOT NULL AND t.employee_id IS NULL)
              OR (s.work_date IS NOT NULL AND t.work_date IS NULL)
              OR (s.regular_hours IS NOT NULL AND t.regular_hours IS NULL)
              OR (s.overtime_hours IS NOT NULL AND t.overtime_hours IS NULL)
         THEN 1 ELSE 0 END AS BIT) AS has_type_error
FROM stg.attendance AS s
CROSS APPLY (
    SELECT
        employee_id    = CASE WHEN LEN(s.employee_id) <= 20 AND s.employee_id COLLATE Latin1_General_BIN NOT LIKE '%[^A-Za-z0-9_]%'
                              THEN CONVERT(VARCHAR(20), s.employee_id) END,
        work_date      = CASE WHEN s.work_date COLLATE Latin1_General_BIN LIKE '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' THEN TRY_CONVERT(DATE, s.work_date, 23) END,
        regular_hours  = CASE WHEN s.regular_hours NOT LIKE '%.___%' THEN TRY_CONVERT(DECIMAL(4, 2), s.regular_hours) END,
        overtime_hours = CASE WHEN s.overtime_hours NOT LIKE '%.___%' THEN TRY_CONVERT(DECIMAL(4, 2), s.overtime_hours) END
) AS t
WHERE NOT EXISTS (
    SELECT 1 FROM etl.rejected_records AS r
    WHERE r.load_run_id = s.load_run_id AND r.table_name = N'attendance' AND r.source_row = s.source_row
);
GO

CREATE OR ALTER VIEW stg.v_absences
AS
SELECT
    s.load_run_id,
    s.source_row,
    t.absence_id,
    t.employee_id,
    t.absence_type,
    t.start_date,
    t.end_date,
    t.modified_at,
    CAST(CASE WHEN (s.absence_id IS NOT NULL AND t.absence_id IS NULL)
              OR (s.employee_id IS NOT NULL AND t.employee_id IS NULL)
              OR (s.absence_type IS NOT NULL AND t.absence_type IS NULL)
              OR (s.start_date IS NOT NULL AND t.start_date IS NULL)
              OR (s.end_date IS NOT NULL AND t.end_date IS NULL)
              OR (s.modified_at IS NOT NULL AND t.modified_at IS NULL)
         THEN 1 ELSE 0 END AS BIT) AS has_type_error
FROM stg.absences AS s
CROSS APPLY (
    SELECT
        absence_id   = CASE WHEN LEN(s.absence_id) <= 20 AND s.absence_id COLLATE Latin1_General_BIN NOT LIKE '%[^A-Za-z0-9_]%'
                            THEN CONVERT(VARCHAR(20), s.absence_id) END,
        employee_id  = CASE WHEN LEN(s.employee_id) <= 20 AND s.employee_id COLLATE Latin1_General_BIN NOT LIKE '%[^A-Za-z0-9_]%'
                            THEN CONVERT(VARCHAR(20), s.employee_id) END,
        absence_type = CASE WHEN LEN(s.absence_type) <= 20 AND s.absence_type COLLATE Latin1_General_BIN NOT LIKE '%[^A-Za-z0-9_]%'
                            THEN CONVERT(VARCHAR(20), s.absence_type) END,
        start_date   = CASE WHEN s.start_date COLLATE Latin1_General_BIN LIKE '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' THEN TRY_CONVERT(DATE, s.start_date, 23) END,
        end_date     = CASE WHEN s.end_date COLLATE Latin1_General_BIN LIKE '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' THEN TRY_CONVERT(DATE, s.end_date, 23) END,
        modified_at  = CASE WHEN s.modified_at COLLATE Latin1_General_BIN LIKE '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' THEN TRY_CONVERT(DATE, s.modified_at, 23) END
) AS t
WHERE NOT EXISTS (
    SELECT 1 FROM etl.rejected_records AS r
    WHERE r.load_run_id = s.load_run_id AND r.table_name = N'absences' AND r.source_row = s.source_row
);
GO

CREATE OR ALTER VIEW stg.v_budget
AS
SELECT
    s.load_run_id,
    s.source_row,
    t.department_id,
    t.location_id,
    t.budget_month,
    t.planned_cost,
    t.modified_at,
    CAST(CASE WHEN (s.department_id IS NOT NULL AND t.department_id IS NULL)
              OR (s.location_id IS NOT NULL AND t.location_id IS NULL)
              OR (s.budget_month IS NOT NULL AND t.budget_month IS NULL)
              OR (s.planned_cost IS NOT NULL AND t.planned_cost IS NULL)
              OR (s.modified_at IS NOT NULL AND t.modified_at IS NULL)
         THEN 1 ELSE 0 END AS BIT) AS has_type_error
FROM stg.budget AS s
CROSS APPLY (
    SELECT
        department_id = CASE WHEN LEN(s.department_id) <= 20 AND s.department_id COLLATE Latin1_General_BIN NOT LIKE '%[^A-Za-z0-9_]%'
                             THEN CONVERT(VARCHAR(20), s.department_id) END,
        location_id   = CASE WHEN LEN(s.location_id) <= 20 AND s.location_id COLLATE Latin1_General_BIN NOT LIKE '%[^A-Za-z0-9_]%'
                             THEN CONVERT(VARCHAR(20), s.location_id) END,
        budget_month  = CASE WHEN s.budget_month COLLATE Latin1_General_BIN LIKE '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' THEN TRY_CONVERT(DATE, s.budget_month, 23) END,
        planned_cost  = CASE WHEN s.planned_cost NOT LIKE '%.___%' THEN TRY_CONVERT(DECIMAL(14, 2), s.planned_cost) END,
        modified_at   = CASE WHEN s.modified_at COLLATE Latin1_General_BIN LIKE '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' THEN TRY_CONVERT(DATE, s.modified_at, 23) END
) AS t
WHERE NOT EXISTS (
    SELECT 1 FROM etl.rejected_records AS r
    WHERE r.load_run_id = s.load_run_id AND r.table_name = N'budget' AND r.source_row = s.source_row
);
GO

CREATE OR ALTER VIEW stg.v_calendar
AS
SELECT
    s.load_run_id,
    s.source_row,
    t.[date],
    t.[year],
    t.[quarter],
    t.[month],
    t.month_name,
    t.iso_week,
    t.day_of_week,
    t.is_weekend,
    t.is_holiday,
    t.holiday_name,
    t.is_working_day,
    CAST(CASE WHEN (s.[date] IS NOT NULL AND t.[date] IS NULL)
              OR (s.[year] IS NOT NULL AND t.[year] IS NULL)
              OR (s.[quarter] IS NOT NULL AND t.[quarter] IS NULL)
              OR (s.[month] IS NOT NULL AND t.[month] IS NULL)
              OR (s.month_name IS NOT NULL AND t.month_name IS NULL)
              OR (s.iso_week IS NOT NULL AND t.iso_week IS NULL)
              OR (s.day_of_week IS NOT NULL AND t.day_of_week IS NULL)
              OR (s.is_weekend IS NOT NULL AND t.is_weekend IS NULL)
              OR (s.is_holiday IS NOT NULL AND t.is_holiday IS NULL)
              OR (s.holiday_name IS NOT NULL AND t.holiday_name IS NULL)
              OR (s.is_working_day IS NOT NULL AND t.is_working_day IS NULL)
         THEN 1 ELSE 0 END AS BIT) AS has_type_error
FROM stg.calendar AS s
CROSS APPLY (
    SELECT
        [date]         = CASE WHEN s.[date] COLLATE Latin1_General_BIN LIKE '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' THEN TRY_CONVERT(DATE, s.[date], 23) END,
        [year]         = TRY_CONVERT(INT, s.[year]),
        [quarter]      = TRY_CONVERT(INT, s.[quarter]),
        [month]        = TRY_CONVERT(INT, s.[month]),
        month_name     = CASE WHEN LEN(s.month_name) <= 20 THEN CONVERT(NVARCHAR(20), s.month_name) END,
        iso_week       = TRY_CONVERT(INT, s.iso_week),
        day_of_week    = TRY_CONVERT(INT, s.day_of_week),
        is_weekend     = CAST(CASE s.is_weekend WHEN N'1' THEN 1 WHEN N'0' THEN 0 END AS BIT),
        is_holiday     = CAST(CASE s.is_holiday WHEN N'1' THEN 1 WHEN N'0' THEN 0 END AS BIT),
        holiday_name   = CASE WHEN LEN(s.holiday_name) <= 100 THEN CONVERT(NVARCHAR(100), s.holiday_name) END,
        is_working_day = CAST(CASE s.is_working_day WHEN N'1' THEN 1 WHEN N'0' THEN 0 END AS BIT)
) AS t
WHERE NOT EXISTS (
    SELECT 1 FROM etl.rejected_records AS r
    WHERE r.load_run_id = s.load_run_id AND r.table_name = N'calendar' AND r.source_row = s.source_row
);
GO

