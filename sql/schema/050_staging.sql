/*
    Staging tables: one per source file, table name = file name without .csv.
      - Business columns mirror the CSV header in the same order and are all NVARCHAR(255) NULL:
        staging must accept every row as delivered, including defects (e.g. 'not a date' in a date column, D05).
        Typing and validation happen in the ETL (stage 4). Empty string in the file = NULL (source spec, section 1).
      - source_row: 1-based data row number in the file (header = line 1, so file line = source_row + 1).
        Rejected records will point back to the file through it.
      - load_run_id: etl.run_log.run_id of the load. File-level metadata lives in etl.stg_load_log.
    Staging is transient: every load replaces the whole content. No foreign keys, no other indexes.
    This DDL is the single source of truth for the expected file layout: the loader compares CSV headers with it.
*/

IF OBJECT_ID(N'stg.locations', N'U') IS NULL
CREATE TABLE stg.locations
(
    source_row          INT           NOT NULL,
    load_run_id         INT           NOT NULL,
    location_id         NVARCHAR(255) NULL,
    city                NVARCHAR(255) NULL,
    is_headquarters     NVARCHAR(255) NULL,
    CONSTRAINT PK_stg_locations PRIMARY KEY CLUSTERED (source_row)
);
GO

IF OBJECT_ID(N'stg.departments', N'U') IS NULL
CREATE TABLE stg.departments
(
    source_row          INT           NOT NULL,
    load_run_id         INT           NOT NULL,
    department_id       NVARCHAR(255) NULL,
    department_code     NVARCHAR(255) NULL,
    department_name     NVARCHAR(255) NULL,
    valid_from          NVARCHAR(255) NULL,
    valid_to            NVARCHAR(255) NULL,
    modified_at         NVARCHAR(255) NULL,
    CONSTRAINT PK_stg_departments PRIMARY KEY CLUSTERED (source_row)
);
GO

IF OBJECT_ID(N'stg.positions', N'U') IS NULL
CREATE TABLE stg.positions
(
    source_row          INT           NOT NULL,
    load_run_id         INT           NOT NULL,
    position_id         NVARCHAR(255) NULL,
    position_name       NVARCHAR(255) NULL,
    grade               NVARCHAR(255) NULL,
    band_min            NVARCHAR(255) NULL,
    band_max            NVARCHAR(255) NULL,
    modified_at         NVARCHAR(255) NULL,
    CONSTRAINT PK_stg_positions PRIMARY KEY CLUSTERED (source_row)
);
GO

IF OBJECT_ID(N'stg.employees', N'U') IS NULL
CREATE TABLE stg.employees
(
    source_row          INT           NOT NULL,
    load_run_id         INT           NOT NULL,
    employee_id         NVARCHAR(255) NULL,
    birth_date          NVARCHAR(255) NULL,
    hire_date           NVARCHAR(255) NULL,
    modified_at         NVARCHAR(255) NULL,
    CONSTRAINT PK_stg_employees PRIMARY KEY CLUSTERED (source_row)
);
GO

IF OBJECT_ID(N'stg.employment', N'U') IS NULL
CREATE TABLE stg.employment
(
    source_row          INT           NOT NULL,
    load_run_id         INT           NOT NULL,
    employee_id         NVARCHAR(255) NULL,
    valid_from          NVARCHAR(255) NULL,
    valid_to            NVARCHAR(255) NULL,
    department_id       NVARCHAR(255) NULL,
    position_id         NVARCHAR(255) NULL,
    location_id         NVARCHAR(255) NULL,
    contract_type       NVARCHAR(255) NULL,
    fte                 NVARCHAR(255) NULL,
    change_reason       NVARCHAR(255) NULL,
    modified_at         NVARCHAR(255) NULL,
    CONSTRAINT PK_stg_employment PRIMARY KEY CLUSTERED (source_row)
);
GO

IF OBJECT_ID(N'stg.salary_history', N'U') IS NULL
CREATE TABLE stg.salary_history
(
    source_row          INT           NOT NULL,
    load_run_id         INT           NOT NULL,
    employee_id         NVARCHAR(255) NULL,
    effective_date      NVARCHAR(255) NULL,
    monthly_rate_fte1   NVARCHAR(255) NULL,
    change_reason       NVARCHAR(255) NULL,
    modified_at         NVARCHAR(255) NULL,
    CONSTRAINT PK_stg_salary_history PRIMARY KEY CLUSTERED (source_row)
);
GO

IF OBJECT_ID(N'stg.terminations', N'U') IS NULL
CREATE TABLE stg.terminations
(
    source_row          INT           NOT NULL,
    load_run_id         INT           NOT NULL,
    employee_id         NVARCHAR(255) NULL,
    termination_date    NVARCHAR(255) NULL,
    termination_type    NVARCHAR(255) NULL,
    reason_code         NVARCHAR(255) NULL,
    modified_at         NVARCHAR(255) NULL,
    CONSTRAINT PK_stg_terminations PRIMARY KEY CLUSTERED (source_row)
);
GO

IF OBJECT_ID(N'stg.payroll', N'U') IS NULL
CREATE TABLE stg.payroll
(
    source_row          INT           NOT NULL,
    load_run_id         INT           NOT NULL,
    employee_id         NVARCHAR(255) NULL,
    pay_month           NVARCHAR(255) NULL,
    base_salary         NVARCHAR(255) NULL,
    bonus               NVARCHAR(255) NULL,
    allowances          NVARCHAR(255) NULL,
    overtime_pay        NVARCHAR(255) NULL,
    gross_total         NVARCHAR(255) NULL,
    modified_at         NVARCHAR(255) NULL,
    CONSTRAINT PK_stg_payroll PRIMARY KEY CLUSTERED (source_row)
);
GO

IF OBJECT_ID(N'stg.attendance', N'U') IS NULL
CREATE TABLE stg.attendance
(
    source_row          INT           NOT NULL,
    load_run_id         INT           NOT NULL,
    employee_id         NVARCHAR(255) NULL,
    work_date           NVARCHAR(255) NULL,
    regular_hours       NVARCHAR(255) NULL,
    overtime_hours      NVARCHAR(255) NULL,
    CONSTRAINT PK_stg_attendance PRIMARY KEY CLUSTERED (source_row)
);
GO

IF OBJECT_ID(N'stg.absences', N'U') IS NULL
CREATE TABLE stg.absences
(
    source_row          INT           NOT NULL,
    load_run_id         INT           NOT NULL,
    absence_id          NVARCHAR(255) NULL,
    employee_id         NVARCHAR(255) NULL,
    absence_type        NVARCHAR(255) NULL,
    start_date          NVARCHAR(255) NULL,
    end_date            NVARCHAR(255) NULL,
    modified_at         NVARCHAR(255) NULL,
    CONSTRAINT PK_stg_absences PRIMARY KEY CLUSTERED (source_row)
);
GO

IF OBJECT_ID(N'stg.budget', N'U') IS NULL
CREATE TABLE stg.budget
(
    source_row          INT           NOT NULL,
    load_run_id         INT           NOT NULL,
    department_id       NVARCHAR(255) NULL,
    location_id         NVARCHAR(255) NULL,
    budget_month        NVARCHAR(255) NULL,
    planned_cost        NVARCHAR(255) NULL,
    modified_at         NVARCHAR(255) NULL,
    CONSTRAINT PK_stg_budget PRIMARY KEY CLUSTERED (source_row)
);
GO

IF OBJECT_ID(N'stg.calendar', N'U') IS NULL
CREATE TABLE stg.calendar
(
    source_row          INT           NOT NULL,
    load_run_id         INT           NOT NULL,
    date                NVARCHAR(255) NULL,
    year                NVARCHAR(255) NULL,
    quarter             NVARCHAR(255) NULL,
    month               NVARCHAR(255) NULL,
    month_name          NVARCHAR(255) NULL,
    iso_week            NVARCHAR(255) NULL,
    day_of_week         NVARCHAR(255) NULL,
    is_weekend          NVARCHAR(255) NULL,
    is_holiday          NVARCHAR(255) NULL,
    holiday_name        NVARCHAR(255) NULL,
    is_working_day      NVARCHAR(255) NULL,
    CONSTRAINT PK_stg_calendar PRIMARY KEY CLUSTERED (source_row)
);
GO
