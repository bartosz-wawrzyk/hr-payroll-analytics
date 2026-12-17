/*
    Dimensions of the star schema (docs/03_architecture.md, section 3).

    Conventions
      - Surrogate key <name>_key INT; business key from the source kept as a UNIQUE column.
      - Unknown member with key -1 in every dimension except DimDate (see below), for facts whose reference
        cannot be resolved. Dimension loads themselves never map to -1: an unresolved reference stops the load.
      - dw_inserted_at / dw_updated_at (UTC) show when the warehouse row was created or last changed.
      - Members are never deleted by Type 1 loads: facts may reference them.
    DimDate has no unknown member: Power BI requires a date table with unique, non-blank, contiguous dates.
    A fact without a valid date is rejected before the load instead.
    Tables are created only when missing; after a change here use python -m src.etl.setup_db --recreate.
*/

-------------------------------------------------------------------------------------------------------------------
-- DimDate: one row per calendar day, key yyyymmdd. Loaded from the calendar file (whole years).
-------------------------------------------------------------------------------------------------------------------
IF OBJECT_ID(N'dwh.DimDate', N'U') IS NULL
CREATE TABLE dwh.DimDate
(
    date_key              INT            NOT NULL,
    [date]                DATE           NOT NULL,
    [year]                SMALLINT       NOT NULL,
    [quarter]             TINYINT        NOT NULL,
    [month]               TINYINT        NOT NULL,
    month_name            NVARCHAR(20)   NOT NULL,
    year_month            CHAR(7)        NOT NULL,   -- 2024-01, sortable label
    year_quarter          CHAR(7)        NOT NULL,   -- 2024-Q1
    month_start_date      DATE           NOT NULL,
    month_end_date        DATE           NOT NULL,
    iso_week              TINYINT        NOT NULL,
    day_of_week           TINYINT        NOT NULL,   -- 1 = Monday ... 7 = Sunday
    is_weekend            BIT            NOT NULL,
    is_holiday            BIT            NOT NULL,
    holiday_name          NVARCHAR(100)  NULL,
    is_working_day        BIT            NOT NULL,
    is_month_end          BIT            NOT NULL,
    working_days_in_month TINYINT        NOT NULL,   -- denominator of the scheduled-hours KPIs
    dw_inserted_at        DATETIME2(3)   NOT NULL CONSTRAINT DF_DimDate_ins DEFAULT (SYSUTCDATETIME()),
    dw_updated_at         DATETIME2(3)   NOT NULL CONSTRAINT DF_DimDate_upd DEFAULT (SYSUTCDATETIME()),
    CONSTRAINT PK_DimDate PRIMARY KEY CLUSTERED (date_key),
    CONSTRAINT UQ_DimDate_date UNIQUE ([date]),
    CONSTRAINT CK_DimDate_key CHECK (date_key = YEAR([date]) * 10000 + MONTH([date]) * 100 + DAY([date])),
    CONSTRAINT CK_DimDate_parts CHECK (
        [year] = YEAR([date]) AND [month] = MONTH([date]) AND [quarter] = DATEPART(QUARTER, [date])
        AND day_of_week BETWEEN 1 AND 7 AND iso_week BETWEEN 1 AND 53
    ),
    CONSTRAINT CK_DimDate_working CHECK (is_working_day = 0 OR (is_weekend = 0 AND is_holiday = 0))
);
GO

-------------------------------------------------------------------------------------------------------------------
-- Type 1 dimensions from source files
-------------------------------------------------------------------------------------------------------------------
IF OBJECT_ID(N'dwh.DimLocation', N'U') IS NULL
CREATE TABLE dwh.DimLocation
(
    location_key     INT IDENTITY(1, 1) NOT NULL,
    location_id      VARCHAR(20)    NOT NULL,
    city             NVARCHAR(100)  NOT NULL,
    is_headquarters  BIT            NOT NULL,
    dw_inserted_at   DATETIME2(3)   NOT NULL CONSTRAINT DF_DimLocation_ins DEFAULT (SYSUTCDATETIME()),
    dw_updated_at    DATETIME2(3)   NOT NULL CONSTRAINT DF_DimLocation_upd DEFAULT (SYSUTCDATETIME()),
    CONSTRAINT PK_DimLocation PRIMARY KEY CLUSTERED (location_key),
    CONSTRAINT UQ_DimLocation_id UNIQUE (location_id)
);
GO

IF OBJECT_ID(N'dwh.DimDepartment', N'U') IS NULL
CREATE TABLE dwh.DimDepartment
(
    department_key   INT IDENTITY(1, 1) NOT NULL,
    department_id    VARCHAR(20)    NOT NULL,
    department_code  VARCHAR(20)    NOT NULL,
    department_name  NVARCHAR(100)  NOT NULL,
    valid_from       DATE           NOT NULL,   -- department opened
    valid_to         DATE           NULL,       -- department closed (inclusive); NULL = still active
    is_active        AS (CAST(CASE WHEN valid_to IS NULL THEN 1 ELSE 0 END AS BIT)),
    dw_inserted_at   DATETIME2(3)   NOT NULL CONSTRAINT DF_DimDepartment_ins DEFAULT (SYSUTCDATETIME()),
    dw_updated_at    DATETIME2(3)   NOT NULL CONSTRAINT DF_DimDepartment_upd DEFAULT (SYSUTCDATETIME()),
    CONSTRAINT PK_DimDepartment PRIMARY KEY CLUSTERED (department_key),
    CONSTRAINT UQ_DimDepartment_id UNIQUE (department_id),
    CONSTRAINT CK_DimDepartment_period CHECK (valid_to IS NULL OR valid_to >= valid_from)
);
GO

IF OBJECT_ID(N'dwh.DimPosition', N'U') IS NULL
CREATE TABLE dwh.DimPosition
(
    position_key     INT IDENTITY(1, 1) NOT NULL,
    position_id      VARCHAR(20)    NOT NULL,
    position_name    NVARCHAR(100)  NOT NULL,
    grade            TINYINT        NOT NULL,   -- 1-8; 0 only for the unknown member
    band_min         DECIMAL(10, 2) NOT NULL,   -- monthly rate for 1.0 FTE at 2022 prices
    band_max         DECIMAL(10, 2) NOT NULL,
    dw_inserted_at   DATETIME2(3)   NOT NULL CONSTRAINT DF_DimPosition_ins DEFAULT (SYSUTCDATETIME()),
    dw_updated_at    DATETIME2(3)   NOT NULL CONSTRAINT DF_DimPosition_upd DEFAULT (SYSUTCDATETIME()),
    CONSTRAINT PK_DimPosition PRIMARY KEY CLUSTERED (position_key),
    CONSTRAINT UQ_DimPosition_id UNIQUE (position_id),
    CONSTRAINT CK_DimPosition_grade CHECK (grade BETWEEN 0 AND 8),
    CONSTRAINT CK_DimPosition_band CHECK (band_min >= 0 AND band_min <= band_max)
);
GO

-------------------------------------------------------------------------------------------------------------------
-- Static reference dimensions: values defined by the source specification (section 2, enumerations),
-- maintained here, not loaded from files. Explicit keys keep them identical in every environment.
-------------------------------------------------------------------------------------------------------------------
IF OBJECT_ID(N'dwh.DimContractType', N'U') IS NULL
CREATE TABLE dwh.DimContractType
(
    contract_type_key   INT           NOT NULL,
    contract_type_code  VARCHAR(20)   NOT NULL,
    contract_type_name  NVARCHAR(50)  NOT NULL,
    is_permanent        BIT           NOT NULL,
    CONSTRAINT PK_DimContractType PRIMARY KEY CLUSTERED (contract_type_key),
    CONSTRAINT UQ_DimContractType_code UNIQUE (contract_type_code)
);
GO

IF OBJECT_ID(N'dwh.DimAbsenceType', N'U') IS NULL
CREATE TABLE dwh.DimAbsenceType
(
    absence_type_key    INT           NOT NULL,
    absence_type_code   VARCHAR(20)   NOT NULL,
    absence_type_name   NVARCHAR(50)  NOT NULL,
    is_planned          BIT           NOT NULL,   -- planned vs unplanned absence rate (KPI definitions)
    employer_pay_share  DECIMAL(3, 2) NOT NULL,   -- share of salary paid by the employer (payroll model)
    CONSTRAINT PK_DimAbsenceType PRIMARY KEY CLUSTERED (absence_type_key),
    CONSTRAINT UQ_DimAbsenceType_code UNIQUE (absence_type_code),
    CONSTRAINT CK_DimAbsenceType_share CHECK (employer_pay_share BETWEEN 0 AND 1)
);
GO

-------------------------------------------------------------------------------------------------------------------
-- DimEmployee, SCD Type 2 (ADR-014). One version per employment period of the source history.
--   Type 2 (new version): department, position, location, contract type, FTE.
--   Type 1 (overwritten in every version): birth_date, hire_date, termination_date.
--   valid_to is inclusive; the open version has 9999-12-31. is_current = latest version of the employee
--   (also for a terminated employee; employment status comes from termination_date and the facts).
--   Age and tenure bands are NOT stored here: they change with time, so they belong to the monthly snapshot fact.
-------------------------------------------------------------------------------------------------------------------
IF OBJECT_ID(N'dwh.DimEmployee', N'U') IS NULL
CREATE TABLE dwh.DimEmployee
(
    employee_key       INT IDENTITY(1, 1) NOT NULL,
    employee_id        VARCHAR(20)    NOT NULL,
    valid_from         DATE           NOT NULL,
    valid_to           DATE           NOT NULL,
    is_current         BIT            NOT NULL,
    version_number     SMALLINT       NOT NULL,
    department_key     INT            NOT NULL,
    position_key       INT            NOT NULL,
    location_key       INT            NOT NULL,
    contract_type_key  INT            NOT NULL,
    fte                DECIMAL(3, 2)  NOT NULL,
    change_reason      VARCHAR(20)    NOT NULL,   -- why this version started
    birth_date         DATE           NOT NULL,
    hire_date          DATE           NOT NULL,
    termination_date   DATE           NULL,
    dw_inserted_at     DATETIME2(3)   NOT NULL CONSTRAINT DF_DimEmployee_ins DEFAULT (SYSUTCDATETIME()),
    dw_updated_at      DATETIME2(3)   NOT NULL CONSTRAINT DF_DimEmployee_upd DEFAULT (SYSUTCDATETIME()),
    CONSTRAINT PK_DimEmployee PRIMARY KEY CLUSTERED (employee_key),
    -- Business key of a version. Its index also serves point-in-time lookups; tuning follows in stage 3.3.
    CONSTRAINT UQ_DimEmployee_version UNIQUE (employee_id, valid_from),
    CONSTRAINT FK_DimEmployee_department FOREIGN KEY (department_key) REFERENCES dwh.DimDepartment (department_key),
    CONSTRAINT FK_DimEmployee_position FOREIGN KEY (position_key) REFERENCES dwh.DimPosition (position_key),
    CONSTRAINT FK_DimEmployee_location FOREIGN KEY (location_key) REFERENCES dwh.DimLocation (location_key),
    CONSTRAINT FK_DimEmployee_contract FOREIGN KEY (contract_type_key)
        REFERENCES dwh.DimContractType (contract_type_key),
    CONSTRAINT CK_DimEmployee_period CHECK (valid_from <= valid_to),
    CONSTRAINT CK_DimEmployee_fte CHECK (fte > 0 AND fte <= 1),
    CONSTRAINT CK_DimEmployee_version CHECK (version_number >= 1),
    CONSTRAINT CK_DimEmployee_reason CHECK (change_reason IN (
        'OPENING', 'HIRE', 'TRANSFER', 'PROMOTION', 'CONTRACT_CHANGE', 'FTE_CHANGE', 'REORGANIZATION', 'UNKNOWN'
    )),
    CONSTRAINT CK_DimEmployee_termination CHECK (termination_date IS NULL OR termination_date >= hire_date)
);
GO

-- Exactly one current version per employee.
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'UX_DimEmployee_current'
               AND object_id = OBJECT_ID(N'dwh.DimEmployee'))
    CREATE UNIQUE NONCLUSTERED INDEX UX_DimEmployee_current ON dwh.DimEmployee (employee_id) WHERE is_current = 1;
GO

-------------------------------------------------------------------------------------------------------------------
-- Unknown members (-1) and static reference rows. Idempotent: inserted only when missing, static rows corrected.
-------------------------------------------------------------------------------------------------------------------
IF NOT EXISTS (SELECT 1 FROM dwh.DimLocation WHERE location_key = -1)
BEGIN
    SET IDENTITY_INSERT dwh.DimLocation ON;
    INSERT INTO dwh.DimLocation (location_key, location_id, city, is_headquarters)
    VALUES (-1, 'UNKNOWN', N'Unknown', 0);
    SET IDENTITY_INSERT dwh.DimLocation OFF;
END;
GO

IF NOT EXISTS (SELECT 1 FROM dwh.DimDepartment WHERE department_key = -1)
BEGIN
    SET IDENTITY_INSERT dwh.DimDepartment ON;
    INSERT INTO dwh.DimDepartment (department_key, department_id, department_code, department_name, valid_from)
    VALUES (-1, 'UNKNOWN', 'UNK', N'Unknown', '1900-01-01');
    SET IDENTITY_INSERT dwh.DimDepartment OFF;
END;
GO

IF NOT EXISTS (SELECT 1 FROM dwh.DimPosition WHERE position_key = -1)
BEGIN
    SET IDENTITY_INSERT dwh.DimPosition ON;
    INSERT INTO dwh.DimPosition (position_key, position_id, position_name, grade, band_min, band_max)
    VALUES (-1, 'UNKNOWN', N'Unknown', 0, 0, 0);
    SET IDENTITY_INSERT dwh.DimPosition OFF;
END;
GO

-- Static rows: MERGE is used only here, on tiny constant sets (load procedures use explicit statements).
MERGE dwh.DimContractType AS t
USING (VALUES
    (-1, 'UNKNOWN',    N'Unknown',    0),
    ( 1, 'PERMANENT',  N'Permanent',  1),
    ( 2, 'FIXED_TERM', N'Fixed-term', 0),
    ( 3, 'PROBATION',  N'Probation',  0)
) AS s (contract_type_key, contract_type_code, contract_type_name, is_permanent)
ON t.contract_type_key = s.contract_type_key
WHEN MATCHED THEN UPDATE SET
    contract_type_code = s.contract_type_code, contract_type_name = s.contract_type_name,
    is_permanent = s.is_permanent
WHEN NOT MATCHED THEN INSERT (contract_type_key, contract_type_code, contract_type_name, is_permanent)
    VALUES (s.contract_type_key, s.contract_type_code, s.contract_type_name, s.is_permanent);
GO

-- employer_pay_share follows the payroll model (source spec, section 3): sick leave 80 %, parental leave paid
-- by ZUS, unpaid and unexcused absence not paid.
MERGE dwh.DimAbsenceType AS t
USING (VALUES
    (-1, 'UNKNOWN',        N'Unknown',        0, 0.00),
    ( 1, 'ANNUAL_LEAVE',   N'Annual leave',   1, 1.00),
    ( 2, 'PARENTAL_LEAVE', N'Parental leave', 1, 0.00),
    ( 3, 'UNPAID_LEAVE',   N'Unpaid leave',   1, 0.00),
    ( 4, 'SICK_LEAVE',     N'Sick leave',     0, 0.80),
    ( 5, 'UNEXCUSED',      N'Unexcused',      0, 0.00),
    ( 6, 'SPECIAL_LEAVE',  N'Special leave',  0, 1.00)
) AS s (absence_type_key, absence_type_code, absence_type_name, is_planned, employer_pay_share)
ON t.absence_type_key = s.absence_type_key
WHEN MATCHED THEN UPDATE SET
    absence_type_code = s.absence_type_code, absence_type_name = s.absence_type_name,
    is_planned = s.is_planned, employer_pay_share = s.employer_pay_share
WHEN NOT MATCHED THEN INSERT (absence_type_key, absence_type_code, absence_type_name, is_planned, employer_pay_share)
    VALUES (s.absence_type_key, s.absence_type_code, s.absence_type_name, s.is_planned, s.employer_pay_share);
GO

-- The unknown employee references the unknown members above, so it is inserted last.
IF NOT EXISTS (SELECT 1 FROM dwh.DimEmployee WHERE employee_key = -1)
BEGIN
    SET IDENTITY_INSERT dwh.DimEmployee ON;
    INSERT INTO dwh.DimEmployee
        (employee_key, employee_id, valid_from, valid_to, is_current, version_number, department_key, position_key,
         location_key, contract_type_key, fte, change_reason, birth_date, hire_date)
    VALUES (-1, 'UNKNOWN', '1900-01-01', '9999-12-31', 1, 1, -1, -1, -1, -1, 1.00, 'UNKNOWN',
            '1900-01-01', '1900-01-01');
    SET IDENTITY_INSERT dwh.DimEmployee OFF;
END;
GO
