/*
    Reporting layer for Power BI (ADR-017). The only objects the report login can read.

    Rules
      - One view per dimension and fact: a stable contract, so the warehouse can change behind it.
      - No measures and no KPI logic (they belong in DAX, docs/02_kpi_definitions.md). Allowed: renaming, hiding
        technical columns (dw_*), and categorizations reused by several report pages (age and tenure bands,
        closed-month flags from the load cutoff).
      - Data minimization: birth dates are not exposed; reports use age and age bands from the facts.
      - Snake_case column names; display names are set in Power Query (stage 5).
      - Employee views keep employee_id (durable key) next to employee_key (version).
    Views are recreated on every setup (CREATE OR ALTER).
*/

-------------------------------------------------------------------------------------------------------------------
-- Bands: inline table-valued functions (inlined by the optimizer, one definition for every view)
-------------------------------------------------------------------------------------------------------------------
CREATE OR ALTER FUNCTION dwh.itvf_age_band (@age_years INT)
RETURNS TABLE
AS
RETURN
    SELECT
        age_band = CASE
            WHEN @age_years IS NULL THEN NULL
            WHEN @age_years < 25 THEN N'< 25'
            WHEN @age_years < 35 THEN N'25-34'
            WHEN @age_years < 45 THEN N'35-44'
            WHEN @age_years < 55 THEN N'45-54'
            ELSE N'55+' END,
        age_band_order = CAST(CASE
            WHEN @age_years IS NULL THEN NULL
            WHEN @age_years < 25 THEN 1
            WHEN @age_years < 35 THEN 2
            WHEN @age_years < 45 THEN 3
            WHEN @age_years < 55 THEN 4
            ELSE 5 END AS TINYINT);
GO

CREATE OR ALTER FUNCTION dwh.itvf_tenure_band (@tenure_months INT)
RETURNS TABLE
AS
RETURN
    SELECT
        tenure_band = CASE
            WHEN @tenure_months IS NULL THEN NULL
            WHEN @tenure_months < 12 THEN N'< 1 year'
            WHEN @tenure_months < 36 THEN N'1-3 years'
            WHEN @tenure_months < 60 THEN N'3-5 years'
            WHEN @tenure_months < 120 THEN N'5-10 years'
            ELSE N'10+ years' END,
        tenure_band_order = CAST(CASE
            WHEN @tenure_months IS NULL THEN NULL
            WHEN @tenure_months < 12 THEN 1
            WHEN @tenure_months < 36 THEN 2
            WHEN @tenure_months < 60 THEN 3
            WHEN @tenure_months < 120 THEN 4
            ELSE 5 END AS TINYINT);
GO

-------------------------------------------------------------------------------------------------------------------
-- Load parameters: always exactly one row (NULLs if the warehouse was never loaded)
-------------------------------------------------------------------------------------------------------------------
CREATE OR ALTER VIEW rpt.LoadParameters
AS
SELECT
    data_cutoff_date           = MAX(CASE WHEN parameter_name = 'data_cutoff_date' THEN date_value END),
    cutoff_date_key            = MAX(CASE WHEN parameter_name = 'data_cutoff_date'
                                          THEN YEAR(date_value) * 10000 + MONTH(date_value) * 100 + DAY(date_value) END),
    cutoff_month_key           = MAX(CASE WHEN parameter_name = 'data_cutoff_date'
                                          THEN YEAR(date_value) * 10000 + MONTH(date_value) * 100 + 1 END),
    employer_contribution_rate = MAX(CASE WHEN parameter_name = 'employer_contribution_rate' THEN decimal_value END),
    parameters_source          = MAX(source),
    parameters_updated_at_utc  = MAX(updated_at)
FROM etl.load_parameter;
GO

-------------------------------------------------------------------------------------------------------------------
-- Dimensions
-------------------------------------------------------------------------------------------------------------------
CREATE OR ALTER VIEW rpt.Calendar
AS
SELECT
    d.date_key, d.[date], d.[year], d.[quarter], d.[month], d.month_name, d.year_month, d.year_quarter,
    d.month_start_date, d.month_end_date, d.iso_week, d.day_of_week, d.is_weekend, d.is_holiday, d.holiday_name,
    d.is_working_day, d.is_month_end, d.working_days_in_month,
    -- Rule B3 and "incomplete period": months after the cutoff are not closed and hold no actuals.
    is_after_cutoff = CAST(CASE WHEN d.[date] > p.data_cutoff_date THEN 1 ELSE 0 END AS BIT),
    is_closed_month = CAST(CASE WHEN d.month_end_date <= p.data_cutoff_date THEN 1 ELSE 0 END AS BIT)
FROM dwh.DimDate AS d
CROSS JOIN rpt.LoadParameters AS p;   -- one row, so no multiplication; NULL flags before the first load
GO

CREATE OR ALTER VIEW rpt.Employee
AS
SELECT
    employee_key, employee_id, valid_from, valid_to, is_current, version_number, fte, change_reason,
    hire_date, termination_date
FROM dwh.DimEmployee;
GO

CREATE OR ALTER VIEW rpt.Department
AS
SELECT department_key, department_id, department_code, department_name, valid_from, valid_to, is_active
FROM dwh.DimDepartment;
GO

CREATE OR ALTER VIEW rpt.Position
AS
SELECT position_key, position_id, position_name, grade, band_min, band_max
FROM dwh.DimPosition;
GO

CREATE OR ALTER VIEW rpt.Location
AS
SELECT location_key, location_id, city, is_headquarters
FROM dwh.DimLocation;
GO

CREATE OR ALTER VIEW rpt.ContractType
AS
SELECT contract_type_key, contract_type_code, contract_type_name, is_permanent
FROM dwh.DimContractType;
GO

CREATE OR ALTER VIEW rpt.AbsenceType
AS
SELECT absence_type_key, absence_type_code, absence_type_name, is_planned, employer_pay_share
FROM dwh.DimAbsenceType;
GO

-------------------------------------------------------------------------------------------------------------------
-- Facts
-------------------------------------------------------------------------------------------------------------------
CREATE OR ALTER VIEW rpt.Payroll
AS
SELECT
    month_key, employee_id, employee_key, department_key, position_key, location_key, contract_type_key,
    base_salary, bonus, allowances, overtime_pay, gross_total, employer_cost, total_cost
FROM dwh.FactPayroll;
GO

CREATE OR ALTER VIEW rpt.Employment
AS
SELECT
    f.month_key, f.employee_id, f.employee_key, f.department_key, f.position_key, f.location_key,
    f.contract_type_key, f.active_days, f.avg_fte, f.fte_eom, f.is_active_eom, f.is_hire, f.is_termination,
    f.age_years, a.age_band, a.age_band_order, f.tenure_months, t.tenure_band, t.tenure_band_order
FROM dwh.FactEmployment AS f
CROSS APPLY dwh.itvf_age_band(f.age_years) AS a
CROSS APPLY dwh.itvf_tenure_band(f.tenure_months) AS t;
GO

CREATE OR ALTER VIEW rpt.Attendance
AS
SELECT
    date_key, employee_id, employee_key, department_key, position_key, location_key, contract_type_key,
    regular_hours, overtime_hours
FROM dwh.FactAttendance;
GO

CREATE OR ALTER VIEW rpt.Absence
AS
SELECT
    month_key, absence_id, employee_id, employee_key, department_key, position_key, location_key,
    contract_type_key, absence_type_key, start_date_key, end_date_key, absence_days, absence_hours
FROM dwh.FactAbsence;
GO

CREATE OR ALTER VIEW rpt.Termination
AS
SELECT
    f.date_key, f.employee_id, f.employee_key, f.department_key, f.position_key, f.location_key,
    f.contract_type_key, f.termination_type, f.reason_code, f.is_voluntary, f.tenure_days,
    tenure_months = m.tenure_months, t.tenure_band, t.tenure_band_order,
    f.age_years, a.age_band, a.age_band_order
FROM dwh.FactTermination AS f
JOIN dwh.DimEmployee AS e ON e.employee_key = f.employee_key
JOIN dwh.DimDate AS d ON d.date_key = f.date_key
-- Full months from hire to the last day: the same rule as FactEmployment.tenure_months.
CROSS APPLY (SELECT tenure_months = DATEDIFF(MONTH, e.hire_date, d.[date])
                                    - CASE WHEN DAY(d.[date]) < DAY(e.hire_date) THEN 1 ELSE 0 END) AS m
CROSS APPLY dwh.itvf_tenure_band(m.tenure_months) AS t
CROSS APPLY dwh.itvf_age_band(f.age_years) AS a;
GO

CREATE OR ALTER VIEW rpt.Budget
AS
SELECT month_key, department_key, location_key, planned_cost
FROM dwh.FactBudget;
GO

-------------------------------------------------------------------------------------------------------------------
-- Data quality (rule B4): actual cost in a department x location x closed month without a budget row.
-- Listed for the data-quality page; the variance measures return BLANK for these cells (DAX).
-------------------------------------------------------------------------------------------------------------------
CREATE OR ALTER VIEW rpt.UnbudgetedCost
AS
SELECT
    f.month_key, f.department_key, f.location_key,
    actual_cost = SUM(f.total_cost),
    employees   = COUNT(*)
FROM dwh.FactPayroll AS f
WHERE NOT EXISTS (
    SELECT 1 FROM dwh.FactBudget AS b
    WHERE b.month_key = f.month_key AND b.department_key = f.department_key AND b.location_key = f.location_key
)
GROUP BY f.month_key, f.department_key, f.location_key;
GO
