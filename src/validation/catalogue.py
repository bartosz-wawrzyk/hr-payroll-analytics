"""What a valid source file looks like: columns, types, keys, enumerations and rule codes.

Documentation of the same rules for readers: docs/05_data_quality_rules.md.
The patterns are at least as strict as the typed views (sql/schema/070_staging_views.sql), so a row accepted here
never has has_type_error = 1 there.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Column:
    kind: str              # key of PATTERNS
    required: bool = True


# Regular expressions for the whole value. Dates are additionally checked against the calendar (2024-02-30).
PATTERNS = {
    "code": r"[A-Za-z0-9_]{1,20}",
    "text": r"(?s).{1,100}",
    "date": r"(?:19|20)[0-9]{2}-[0-9]{2}-[0-9]{2}",
    "bool": r"[01]",
    "int": r"-?[0-9]{1,4}",
    "fte": r"-?[0-9](?:\.[0-9]{1,2})?",             # DECIMAL(3, 2)
    "hours": r"-?[0-9]{1,2}(?:\.[0-9]{1,2})?",      # DECIMAL(4, 2)
    "rate": r"-?[0-9]{1,8}(?:\.[0-9]{1,2})?",       # DECIMAL(10, 2)
    "amount": r"-?[0-9]{1,10}(?:\.[0-9]{1,2})?",    # DECIMAL(12, 2)
    "budget": r"-?[0-9]{1,12}(?:\.[0-9]{1,2})?",    # DECIMAL(14, 2)
}
TEXT_KINDS = ("code", "text")

CODE, TEXT, DATE, AMOUNT = Column("code"), Column("text"), Column("date"), Column("amount")
OPEN_DATE = Column("date", required=False)

SCHEMA: dict[str, dict[str, Column]] = {
    "locations": {"location_id": CODE, "city": TEXT, "is_headquarters": Column("bool")},
    "departments": {
        "department_id": CODE, "department_code": CODE, "department_name": TEXT,
        "valid_from": DATE, "valid_to": OPEN_DATE, "modified_at": DATE,
    },
    "positions": {
        "position_id": CODE, "position_name": TEXT, "grade": Column("int"),
        "band_min": Column("rate"), "band_max": Column("rate"), "modified_at": DATE,
    },
    "employees": {"employee_id": CODE, "birth_date": DATE, "hire_date": DATE, "modified_at": DATE},
    "employment": {
        "employee_id": CODE, "valid_from": DATE, "valid_to": OPEN_DATE, "department_id": CODE,
        "position_id": CODE, "location_id": CODE, "contract_type": CODE, "fte": Column("fte"),
        "change_reason": CODE, "modified_at": DATE,
    },
    "salary_history": {
        "employee_id": CODE, "effective_date": DATE, "monthly_rate_fte1": Column("rate"),
        "change_reason": CODE, "modified_at": DATE,
    },
    "terminations": {
        "employee_id": CODE, "termination_date": DATE, "termination_type": CODE, "reason_code": CODE,
        "modified_at": DATE,
    },
    "payroll": {
        "employee_id": CODE, "pay_month": DATE, "base_salary": AMOUNT, "bonus": AMOUNT, "allowances": AMOUNT,
        "overtime_pay": AMOUNT, "gross_total": AMOUNT, "modified_at": DATE,
    },
    "attendance": {
        "employee_id": CODE, "work_date": DATE, "regular_hours": Column("hours"), "overtime_hours": Column("hours"),
    },
    "absences": {
        "absence_id": CODE, "employee_id": CODE, "absence_type": CODE, "start_date": DATE, "end_date": DATE,
        "modified_at": DATE,
    },
    "budget": {
        "department_id": CODE, "location_id": CODE, "budget_month": DATE, "planned_cost": Column("budget"),
        "modified_at": DATE,
    },
}

BUSINESS_KEYS = {
    "locations": ["location_id"],
    "departments": ["department_id"],
    "positions": ["position_id"],
    "employees": ["employee_id"],
    "employment": ["employee_id", "valid_from"],
    "salary_history": ["employee_id", "effective_date"],
    "terminations": ["employee_id"],
    "payroll": ["employee_id", "pay_month"],
    "attendance": ["employee_id", "work_date"],
    "absences": ["absence_id"],
    "budget": ["department_id", "location_id", "budget_month"],
}

# The calendar is generated master data. One rejected day would silently remove facts, so it has no row-level rules:
# dwh.usp_load_dim_date refuses a faulty calendar as a whole (errors 50020, 50101, 50104).
CALENDAR_COLUMNS = ["date", "is_working_day"]

CONTRACT_TYPES = {"PERMANENT", "FIXED_TERM", "PROBATION"}
EMPLOYMENT_REASONS = {
    "OPENING", "HIRE", "TRANSFER", "PROMOTION", "CONTRACT_CHANGE", "FTE_CHANGE", "REORGANIZATION",
}
SALARY_REASONS = {"OPENING", "HIRE", "ANNUAL_RAISE", "PROMOTION", "ADJUSTMENT"}
TERMINATION_REASONS = {
    "VOLUNTARY": {"RESIGNATION", "RETIREMENT", "MUTUAL_AGREEMENT"},
    "INVOLUNTARY": {"CONTRACT_EXPIRY", "REDUNDANCY", "PERFORMANCE", "DISCIPLINARY"},
}
ABSENCE_TYPES = {
    "ANNUAL_LEAVE", "PARENTAL_LEAVE", "UNPAID_LEAVE", "SICK_LEAVE", "UNEXCUSED", "SPECIAL_LEAVE",
}

RULES = {
    "D01": "exact duplicate of an earlier row (the first one is kept)",
    "D02": "same business key with different values (all versions are rejected)",
    "D03": "required value missing",
    "D04": "termination before the hire date",
    "D05": "impossible or unreadable date",
    "D06": "negative amount or hours",
    "D07": "reference to an unknown or rejected record",
    "D08": "employment periods overlap, leave a gap or end before they start",
    "D09": "gross_total differs from the sum of its components",
    "D10": "hours outside the time model",
    "D11": "attendance on an absence day",
    "D12": "absence ends before it starts",
    "D13": "record dated outside the employment of the employee",
    "D14": "FTE outside the allowed values",
    "V01": "value has the wrong type or format (other than a date)",
    "V02": "value outside the source specification (enumeration, first of month, working day, range)",
    "C01": "valid row of an excluded employee (master data or employment history rejected)",
}
CASCADE = "C01"
