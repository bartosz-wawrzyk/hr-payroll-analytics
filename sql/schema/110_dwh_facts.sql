/*
    Fact tables of the star schema (docs/03_architecture.md, section 3; ADR-015).

    Conventions
      - Monthly facts use month_key = date_key of the FIRST day of the month (payroll's pay_month is the 1st);
        daily and event facts use the date_key of the day.
      - Employee facts store employee_id (durable key, defines the grain) and the point-in-time keys copied from
        the DimEmployee version valid at the fact's date: employee, department, position, location, contract type.
        A cost of January stays with January's department after a July transfer.
      - Primary key = grain, clustered with the date first: loads append in time order and date-range queries
        read a contiguous range. Analytic indexes follow in stage 3.3b, after a baseline measurement.
      - Foreign keys to every dimension. CHECK constraints repeat the source model's limits as a last line of
        defence; the load procedures check the same rules earlier and report them with row numbers.
      - Nothing dated after etl.load_parameter.data_cutoff_date is loaded, except FactBudget (rule B3 needs the
        full-year budget for the forecast).
    Tables are created only when missing; after a change here use python -m src.etl.setup_db --recreate.
*/

-------------------------------------------------------------------------------------------------------------------
-- FactEmployment: employee x month snapshot, derived from DimEmployee (no source file of its own)
-------------------------------------------------------------------------------------------------------------------
IF OBJECT_ID(N'dwh.FactEmployment', N'U') IS NULL
CREATE TABLE dwh.FactEmployment
(
    month_key          INT            NOT NULL,
    employee_id        VARCHAR(20)    NOT NULL,
    employee_key       INT            NOT NULL,   -- version on the last active day of the month
    department_key     INT            NOT NULL,
    position_key       INT            NOT NULL,
    location_key       INT            NOT NULL,
    contract_type_key  INT            NOT NULL,
    active_days        TINYINT        NOT NULL,   -- calendar days employed in the month
    avg_fte            DECIMAL(9, 6)  NOT NULL,   -- sum over active days of FTE / calendar days of the month
    fte_eom            DECIMAL(3, 2)  NOT NULL,   -- FTE on the last day of the month, 0 if not employed then
    is_active_eom      BIT            NOT NULL,   -- employed on the last day of the month (headcount)
    is_hire            BIT            NOT NULL,   -- hire_date in this month
    is_termination     BIT            NOT NULL,   -- termination_date in this month
    age_years          TINYINT        NOT NULL,   -- on the last active day of the month
    tenure_months      SMALLINT       NOT NULL,   -- full months since hire on the last active day
    dw_inserted_at     DATETIME2(3)   NOT NULL CONSTRAINT DF_FactEmployment_ins DEFAULT (SYSUTCDATETIME()),
    dw_updated_at      DATETIME2(3)   NOT NULL CONSTRAINT DF_FactEmployment_upd DEFAULT (SYSUTCDATETIME()),
    CONSTRAINT PK_FactEmployment PRIMARY KEY CLUSTERED (month_key, employee_id),
    CONSTRAINT FK_FactEmployment_month FOREIGN KEY (month_key) REFERENCES dwh.DimDate (date_key),
    CONSTRAINT FK_FactEmployment_employee FOREIGN KEY (employee_key) REFERENCES dwh.DimEmployee (employee_key),
    CONSTRAINT FK_FactEmployment_department FOREIGN KEY (department_key) REFERENCES dwh.DimDepartment (department_key),
    CONSTRAINT FK_FactEmployment_position FOREIGN KEY (position_key) REFERENCES dwh.DimPosition (position_key),
    CONSTRAINT FK_FactEmployment_location FOREIGN KEY (location_key) REFERENCES dwh.DimLocation (location_key),
    CONSTRAINT FK_FactEmployment_contract FOREIGN KEY (contract_type_key)
        REFERENCES dwh.DimContractType (contract_type_key),
    CONSTRAINT CK_FactEmployment_month CHECK (month_key % 100 = 1),
    CONSTRAINT CK_FactEmployment_days CHECK (active_days BETWEEN 1 AND 31),
    CONSTRAINT CK_FactEmployment_fte CHECK (avg_fte > 0 AND avg_fte <= 1 AND fte_eom >= 0 AND fte_eom <= 1),
    CONSTRAINT CK_FactEmployment_eom CHECK ((is_active_eom = 1 AND fte_eom > 0) OR (is_active_eom = 0 AND fte_eom = 0))
);
GO

-------------------------------------------------------------------------------------------------------------------
-- FactPayroll: employee x month, from payroll.csv
-------------------------------------------------------------------------------------------------------------------
IF OBJECT_ID(N'dwh.FactPayroll', N'U') IS NULL
CREATE TABLE dwh.FactPayroll
(
    month_key          INT             NOT NULL,
    employee_id        VARCHAR(20)     NOT NULL,
    employee_key       INT             NOT NULL,   -- latest version overlapping the month (same rule as FactEmployment)
    department_key     INT             NOT NULL,
    position_key       INT             NOT NULL,
    location_key       INT             NOT NULL,
    contract_type_key  INT             NOT NULL,
    base_salary        DECIMAL(12, 2)  NOT NULL,
    bonus              DECIMAL(12, 2)  NOT NULL,
    allowances         DECIMAL(12, 2)  NOT NULL,
    overtime_pay       DECIMAL(12, 2)  NOT NULL,
    gross_total        DECIMAL(12, 2)  NOT NULL,
    employer_cost      DECIMAL(12, 2)  NOT NULL,   -- ROUND(gross_total x employer_contribution_rate, 2), applied once here
    total_cost         AS (gross_total + employer_cost) PERSISTED,
    dw_inserted_at     DATETIME2(3)    NOT NULL CONSTRAINT DF_FactPayroll_ins DEFAULT (SYSUTCDATETIME()),
    dw_updated_at      DATETIME2(3)    NOT NULL CONSTRAINT DF_FactPayroll_upd DEFAULT (SYSUTCDATETIME()),
    CONSTRAINT PK_FactPayroll PRIMARY KEY CLUSTERED (month_key, employee_id),
    CONSTRAINT FK_FactPayroll_month FOREIGN KEY (month_key) REFERENCES dwh.DimDate (date_key),
    CONSTRAINT FK_FactPayroll_employee FOREIGN KEY (employee_key) REFERENCES dwh.DimEmployee (employee_key),
    CONSTRAINT FK_FactPayroll_department FOREIGN KEY (department_key) REFERENCES dwh.DimDepartment (department_key),
    CONSTRAINT FK_FactPayroll_position FOREIGN KEY (position_key) REFERENCES dwh.DimPosition (position_key),
    CONSTRAINT FK_FactPayroll_location FOREIGN KEY (location_key) REFERENCES dwh.DimLocation (location_key),
    CONSTRAINT FK_FactPayroll_contract FOREIGN KEY (contract_type_key)
        REFERENCES dwh.DimContractType (contract_type_key),
    CONSTRAINT CK_FactPayroll_month CHECK (month_key % 100 = 1),
    CONSTRAINT CK_FactPayroll_amounts CHECK (
        base_salary >= 0 AND bonus >= 0 AND allowances >= 0 AND overtime_pay >= 0 AND employer_cost >= 0
    ),
    CONSTRAINT CK_FactPayroll_gross CHECK (gross_total = base_salary + bonus + allowances + overtime_pay),
    CONSTRAINT CK_FactPayroll_positive CHECK (gross_total > 0)   -- the source has no row when gross = 0
);
GO

-------------------------------------------------------------------------------------------------------------------
-- FactAttendance: employee x worked day, from attendance.csv (about 1M rows)
-------------------------------------------------------------------------------------------------------------------
IF OBJECT_ID(N'dwh.FactAttendance', N'U') IS NULL
CREATE TABLE dwh.FactAttendance
(
    date_key           INT            NOT NULL,
    employee_id        VARCHAR(20)    NOT NULL,
    employee_key       INT            NOT NULL,
    department_key     INT            NOT NULL,
    position_key       INT            NOT NULL,
    location_key       INT            NOT NULL,
    contract_type_key  INT            NOT NULL,
    regular_hours      DECIMAL(4, 2)  NOT NULL,
    overtime_hours     DECIMAL(4, 2)  NOT NULL,
    dw_inserted_at     DATETIME2(3)   NOT NULL CONSTRAINT DF_FactAttendance_ins DEFAULT (SYSUTCDATETIME()),
    dw_updated_at      DATETIME2(3)   NOT NULL CONSTRAINT DF_FactAttendance_upd DEFAULT (SYSUTCDATETIME()),
    CONSTRAINT PK_FactAttendance PRIMARY KEY CLUSTERED (date_key, employee_id),
    CONSTRAINT FK_FactAttendance_date FOREIGN KEY (date_key) REFERENCES dwh.DimDate (date_key),
    CONSTRAINT FK_FactAttendance_employee FOREIGN KEY (employee_key) REFERENCES dwh.DimEmployee (employee_key),
    CONSTRAINT FK_FactAttendance_department FOREIGN KEY (department_key)
        REFERENCES dwh.DimDepartment (department_key),
    CONSTRAINT FK_FactAttendance_position FOREIGN KEY (position_key) REFERENCES dwh.DimPosition (position_key),
    CONSTRAINT FK_FactAttendance_location FOREIGN KEY (location_key) REFERENCES dwh.DimLocation (location_key),
    CONSTRAINT FK_FactAttendance_contract FOREIGN KEY (contract_type_key)
        REFERENCES dwh.DimContractType (contract_type_key),
    -- Time model: at most 8 h regular (x FTE, checked in the load) and 4 h overtime per day.
    CONSTRAINT CK_FactAttendance_hours CHECK (
        regular_hours >= 0 AND regular_hours <= 8 AND overtime_hours >= 0 AND overtime_hours <= 4
    )
);
GO

-------------------------------------------------------------------------------------------------------------------
-- FactAbsence: absence event x month; events spanning months are split; only working days count
-------------------------------------------------------------------------------------------------------------------
IF OBJECT_ID(N'dwh.FactAbsence', N'U') IS NULL
CREATE TABLE dwh.FactAbsence
(
    month_key          INT            NOT NULL,
    absence_id         VARCHAR(20)    NOT NULL,
    employee_id        VARCHAR(20)    NOT NULL,
    employee_key       INT            NOT NULL,   -- version on the last absence day within the month
    department_key     INT            NOT NULL,
    position_key       INT            NOT NULL,
    location_key       INT            NOT NULL,
    contract_type_key  INT            NOT NULL,
    absence_type_key   INT            NOT NULL,
    start_date_key     INT            NOT NULL,   -- of the whole event (drill-through)
    end_date_key       INT            NOT NULL,
    absence_days       TINYINT        NOT NULL,   -- working days of the event in this month (up to the cutoff)
    absence_hours      DECIMAL(6, 2)  NOT NULL,   -- sum over those days of 8 h x FTE of the day
    dw_inserted_at     DATETIME2(3)   NOT NULL CONSTRAINT DF_FactAbsence_ins DEFAULT (SYSUTCDATETIME()),
    dw_updated_at      DATETIME2(3)   NOT NULL CONSTRAINT DF_FactAbsence_upd DEFAULT (SYSUTCDATETIME()),
    CONSTRAINT PK_FactAbsence PRIMARY KEY CLUSTERED (month_key, absence_id),
    CONSTRAINT FK_FactAbsence_month FOREIGN KEY (month_key) REFERENCES dwh.DimDate (date_key),
    CONSTRAINT FK_FactAbsence_start FOREIGN KEY (start_date_key) REFERENCES dwh.DimDate (date_key),
    CONSTRAINT FK_FactAbsence_end FOREIGN KEY (end_date_key) REFERENCES dwh.DimDate (date_key),
    CONSTRAINT FK_FactAbsence_employee FOREIGN KEY (employee_key) REFERENCES dwh.DimEmployee (employee_key),
    CONSTRAINT FK_FactAbsence_department FOREIGN KEY (department_key) REFERENCES dwh.DimDepartment (department_key),
    CONSTRAINT FK_FactAbsence_position FOREIGN KEY (position_key) REFERENCES dwh.DimPosition (position_key),
    CONSTRAINT FK_FactAbsence_location FOREIGN KEY (location_key) REFERENCES dwh.DimLocation (location_key),
    CONSTRAINT FK_FactAbsence_contract FOREIGN KEY (contract_type_key)
        REFERENCES dwh.DimContractType (contract_type_key),
    CONSTRAINT FK_FactAbsence_type FOREIGN KEY (absence_type_key) REFERENCES dwh.DimAbsenceType (absence_type_key),
    CONSTRAINT CK_FactAbsence_month CHECK (month_key % 100 = 1),
    CONSTRAINT CK_FactAbsence_event CHECK (start_date_key <= end_date_key),
    CONSTRAINT CK_FactAbsence_days CHECK (absence_days BETWEEN 1 AND 23),
    CONSTRAINT CK_FactAbsence_hours CHECK (absence_hours > 0 AND absence_hours <= absence_days * 8)
);
GO

-------------------------------------------------------------------------------------------------------------------
-- FactTermination: one row per termination (one employment spell per employee)
-------------------------------------------------------------------------------------------------------------------
IF OBJECT_ID(N'dwh.FactTermination', N'U') IS NULL
CREATE TABLE dwh.FactTermination
(
    date_key           INT            NOT NULL,   -- termination_date = last day of employment
    employee_id        VARCHAR(20)    NOT NULL,
    employee_key       INT            NOT NULL,   -- version valid on the last day
    department_key     INT            NOT NULL,
    position_key       INT            NOT NULL,
    location_key       INT            NOT NULL,
    contract_type_key  INT            NOT NULL,
    termination_type   VARCHAR(20)    NOT NULL,
    reason_code        VARCHAR(20)    NOT NULL,
    is_voluntary       AS (CAST(CASE WHEN termination_type = 'VOLUNTARY' THEN 1 ELSE 0 END AS BIT)) PERSISTED,
    tenure_days        INT            NOT NULL,   -- hire_date to termination_date, both inclusive
    age_years          TINYINT        NOT NULL,   -- on the termination date
    dw_inserted_at     DATETIME2(3)   NOT NULL CONSTRAINT DF_FactTermination_ins DEFAULT (SYSUTCDATETIME()),
    dw_updated_at      DATETIME2(3)   NOT NULL CONSTRAINT DF_FactTermination_upd DEFAULT (SYSUTCDATETIME()),
    CONSTRAINT PK_FactTermination PRIMARY KEY CLUSTERED (date_key, employee_id),
    CONSTRAINT UQ_FactTermination_employee UNIQUE (employee_id),
    CONSTRAINT FK_FactTermination_date FOREIGN KEY (date_key) REFERENCES dwh.DimDate (date_key),
    CONSTRAINT FK_FactTermination_employee FOREIGN KEY (employee_key) REFERENCES dwh.DimEmployee (employee_key),
    CONSTRAINT FK_FactTermination_department FOREIGN KEY (department_key)
        REFERENCES dwh.DimDepartment (department_key),
    CONSTRAINT FK_FactTermination_position FOREIGN KEY (position_key) REFERENCES dwh.DimPosition (position_key),
    CONSTRAINT FK_FactTermination_location FOREIGN KEY (location_key) REFERENCES dwh.DimLocation (location_key),
    CONSTRAINT FK_FactTermination_contract FOREIGN KEY (contract_type_key)
        REFERENCES dwh.DimContractType (contract_type_key),
    CONSTRAINT CK_FactTermination_type CHECK (termination_type IN ('VOLUNTARY', 'INVOLUNTARY')),
    CONSTRAINT CK_FactTermination_reason CHECK (
        (termination_type = 'VOLUNTARY' AND reason_code IN ('RESIGNATION', 'RETIREMENT', 'MUTUAL_AGREEMENT'))
        OR (termination_type = 'INVOLUNTARY'
            AND reason_code IN ('CONTRACT_EXPIRY', 'REDUNDANCY', 'PERFORMANCE', 'DISCIPLINARY'))
    ),
    CONSTRAINT CK_FactTermination_tenure CHECK (tenure_days >= 1)
);
GO

-------------------------------------------------------------------------------------------------------------------
-- FactBudget: department x location x month, from budget.csv. All plan months, also after the cutoff (rule B3).
-------------------------------------------------------------------------------------------------------------------
IF OBJECT_ID(N'dwh.FactBudget', N'U') IS NULL
CREATE TABLE dwh.FactBudget
(
    month_key        INT             NOT NULL,
    department_key   INT             NOT NULL,
    location_key     INT             NOT NULL,
    planned_cost     DECIMAL(14, 2)  NOT NULL,   -- gross + employer contribution (rule B1)
    dw_inserted_at   DATETIME2(3)    NOT NULL CONSTRAINT DF_FactBudget_ins DEFAULT (SYSUTCDATETIME()),
    dw_updated_at    DATETIME2(3)    NOT NULL CONSTRAINT DF_FactBudget_upd DEFAULT (SYSUTCDATETIME()),
    CONSTRAINT PK_FactBudget PRIMARY KEY CLUSTERED (month_key, department_key, location_key),
    CONSTRAINT FK_FactBudget_month FOREIGN KEY (month_key) REFERENCES dwh.DimDate (date_key),
    CONSTRAINT FK_FactBudget_department FOREIGN KEY (department_key) REFERENCES dwh.DimDepartment (department_key),
    CONSTRAINT FK_FactBudget_location FOREIGN KEY (location_key) REFERENCES dwh.DimLocation (location_key),
    CONSTRAINT CK_FactBudget_month CHECK (month_key % 100 = 1),
    CONSTRAINT CK_FactBudget_cost CHECK (planned_cost >= 0)
);
GO
