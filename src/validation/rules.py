"""Validation rules on one staging batch. Pure pandas: no database access, input is never modified.

Principles (ADR-018):
  - Every rejected row gets exactly one code: the first rule it breaks, in the order of the code below. The order
    goes from "the row cannot be read" to "the row contradicts another record", so one cause is counted once.
  - Relations between records are judged only against records that are themselves valid. Example: a period with
    FTE 0 must not turn every attendance row of its employee into an hours violation.
  - An error in employees or employment excludes the whole employee: the remaining rows of the history would leave
    a gap, and facts could not be assigned to a department. Those rows are valid themselves and get code C01.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from src.validation.catalogue import (
    ABSENCE_TYPES,
    BUSINESS_KEYS,
    CASCADE,
    CONTRACT_TYPES,
    EMPLOYMENT_REASONS,
    PATTERNS,
    SALARY_REASONS,
    SCHEMA,
    TERMINATION_REASONS,
    TEXT_KINDS,
)

OPEN_END = pd.Timestamp("2200-01-01")  # stands for "no end date" in comparisons
CENT = 0.005                           # amounts have 2 decimals; half a cent absorbs binary float noise
PAYROLL_PARTS = ["base_salary", "bonus", "allowances", "overtime_pay"]
REJECTION_COLUMNS = ["table_name", "source_row", "rule_code", "reason"]


@dataclass(frozen=True)
class ModelLimits:
    """Limits of the time model, from config/parameters.yml."""

    daily_hours: float
    max_overtime: float
    fte_values: frozenset[float]


class Table:
    """One staging table: raw text, typed values and the first broken rule per row. Index = source_row."""

    def __init__(self, name: str, raw: pd.DataFrame):
        missing = [c for c in SCHEMA[name] if c not in raw.columns]
        if missing:
            raise ValueError(f"{name}: missing columns {missing}")
        if not raw.index.is_unique:
            raise ValueError(f"{name}: source_row is not unique")
        self.name = name
        self.raw = raw[list(SCHEMA[name])]
        self.code = pd.Series(None, index=raw.index, dtype=object)
        self.reason = pd.Series(None, index=raw.index, dtype=object)
        self.reject(self.raw.duplicated(keep="first"), "D01", "exact duplicate of an earlier row")
        self.typed = self._check_fields()
        self._check_key()

    @property
    def ok(self) -> pd.Series:
        return self.code.isna()

    @property
    def valid(self) -> pd.DataFrame:
        return self.typed[self.ok]

    def reject(self, mask: pd.Series, code: str, reason: str | pd.Series) -> None:
        """Mark rows; a row that already has a code keeps it."""
        new = mask.reindex(self.code.index, fill_value=False).astype(bool) & self.ok
        self.code[new] = code
        self.reason[new] = reason if isinstance(reason, str) else reason[new]

    def _check_fields(self) -> pd.DataFrame:
        typed, malformed = {}, {}
        for column, spec in SCHEMA[self.name].items():
            typed[column], malformed[column] = parse(self.raw[column], spec.kind)
        for column, spec in SCHEMA[self.name].items():
            if spec.required:
                self.reject(self.raw[column].isna(), "D03", f"{column} is missing")
        for wanted, code in ((True, "D05"), (False, "V01")):
            for column, spec in SCHEMA[self.name].items():
                if (spec.kind == "date") == wanted:
                    text = f"{column} is not a valid " + ("date" if wanted else f"{spec.kind} value")
                    self.reject(malformed[column], code, text)
        return pd.DataFrame(typed, index=self.raw.index)

    def _check_key(self) -> None:
        # Only among readable rows: an unreadable version says nothing against the readable one.
        key = BUSINESS_KEYS[self.name]
        conflict = self.typed.loc[self.ok, key].duplicated(keep=False)
        self.reject(conflict, "D02", f"conflicting rows for one key ({', '.join(key)})")

    def rejections(self) -> pd.DataFrame:
        bad = self.code[self.code.notna()]
        return pd.DataFrame({
            "table_name": self.name,
            "source_row": bad.index.to_numpy(),
            "rule_code": bad.to_numpy(),
            "reason": self.reason[bad.index].to_numpy(),
        }, columns=REJECTION_COLUMNS)


def parse(raw: pd.Series, kind: str) -> tuple[pd.Series, pd.Series]:
    """(typed values, mask of non-NULL values that do not match the type)."""
    present = raw.notna()
    # Each distinct value is parsed once: 1M attendance rows hold only a few thousand of them.
    codes, uniques = pd.factorize(raw)
    distinct = pd.Series(uniques, dtype=object)
    good = distinct.astype("string").str.fullmatch(PATTERNS[kind]).fillna(False).astype(bool)
    text = distinct.where(good, None)
    if kind in TEXT_KINDS:
        values = text
    elif kind == "date":
        values = pd.to_datetime(text, format="%Y-%m-%d", errors="coerce").astype("datetime64[ns]")
    else:
        values = pd.to_numeric(text, errors="coerce").astype("float64")
    typed = values.reindex(codes).set_axis(raw.index)  # code -1 (NULL) is not in the index -> missing
    return typed, present & typed.isna()


def validate(raw: dict[str, pd.DataFrame], limits: ModelLimits) -> pd.DataFrame:
    """All rejections of a batch: table_name, source_row, rule_code, reason."""
    t = {name: Table(name, raw[name]) for name in SCHEMA}
    calendar = raw["calendar"]
    dates, _ = parse(calendar["date"], "date")
    all_days = pd.DatetimeIndex(dates.dropna())
    working_days = pd.DatetimeIndex(dates[calendar["is_working_day"] == "1"].dropna()).sort_values()

    _master_data(t)
    _budget(t, all_days)
    _employment(t, limits)
    excluded = _excluded_employees(t)
    span = _employment_span(t, excluded)
    _salary_history(t)
    _terminations(t, span)
    _payroll(t, span)
    _absences(t, span, working_days)
    _attendance(t, span, working_days, limits, excluded)
    _cascade(t, excluded)
    return pd.concat([table.rejections() for table in t.values()], ignore_index=True)


# ------------------------------------------------------------------------------------------------- helpers
def _first_of_month(dates: pd.Series) -> pd.Series:
    return dates.dt.day == 1


def _known_employee(t: dict[str, Table], table: Table) -> None:
    """D07 means the id is in no row of employees.csv. An existing but rejected employee is a cascade (C01)."""
    known = t["employees"].raw["employee_id"].dropna()
    table.reject(~table.typed["employee_id"].isin(known), "D07", "employee_id not in employees")


def _lookup(ids: pd.Series, values: pd.Series) -> pd.Series:
    """values[id] per row, missing for an unknown id. Unlike Series.map it keeps the dtype when nothing matches."""
    return values.reindex(ids).set_axis(ids.index)


def _outside(table: Table, span: pd.DataFrame, first: pd.Series, last: pd.Series) -> pd.Series:
    """True when [first, last] is not covered by the employment. Excluded employees have no reliable span: False."""
    ids = table.typed.loc[first.index, "employee_id"]
    return (first < _lookup(ids, span["start"])) | (last > _lookup(ids, span["end"]))


# --------------------------------------------------------------------------------------------------- rules
def _master_data(t: dict[str, Table]) -> None:
    departments, positions = t["departments"], t["positions"]
    d, p = departments.typed, positions.typed
    departments.reject(d["valid_to"] < d["valid_from"], "V02", "valid_to before valid_from")
    positions.reject(~p["grade"].between(1, 8), "V02", "grade outside 1-8")
    positions.reject((p["band_min"] < 0) | (p["band_min"] > p["band_max"]), "V02", "invalid salary band")


def _budget(t: dict[str, Table], all_days: pd.DatetimeIndex) -> None:
    table = t["budget"]
    b = table.typed
    table.reject(b["planned_cost"] < 0, "D06", "negative planned_cost")
    for column, master in (("department_id", "departments"), ("location_id", "locations")):
        table.reject(~b[column].isin(t[master].valid[column]), "D07", f"{column} not in {master}")
    table.reject(~_first_of_month(b["budget_month"]) | ~b["budget_month"].isin(all_days), "V02",
                 "budget_month is not the first day of a calendar month")


def _employment(t: dict[str, Table], limits: ModelLimits) -> None:
    table = t["employment"]
    e = table.typed
    table.reject(~e["fte"].isin(limits.fte_values), "D14", "fte is not an allowed value")
    _known_employee(t, table)
    for column, master in (("department_id", "departments"), ("position_id", "positions"),
                           ("location_id", "locations")):
        table.reject(~e[column].isin(t[master].valid[column]), "D07", f"{column} not in {master}")
    table.reject(~e["contract_type"].isin(CONTRACT_TYPES), "V02", "unknown contract_type")
    table.reject(~e["change_reason"].isin(EMPLOYMENT_REASONS), "V02", "unknown change_reason")

    # Continuity needs only the dates, so rows rejected for another field still take part. Otherwise their
    # neighbours would be reported as a gap.
    end_known = table.raw["valid_to"].isna() | e["valid_to"].notna()
    usable = e["employee_id"].notna() & e["valid_from"].notna() & end_known & ~table.code.isin(["D01", "D02"])
    h = pd.DataFrame({"employee_id": e["employee_id"], "start": e["valid_from"],
                      "end": e["valid_to"].fillna(OPEN_END)})[usable].sort_values(["employee_id", "start"])
    following = h.groupby("employee_id")["start"].shift(-1)
    table.reject(h["end"] < h["start"], "D08", "valid_to before valid_from")
    table.reject(h["end"] >= following, "D08", "period overlaps the next one")
    # A gap is reported only when no unusable row of the employee could be the missing period.
    unusable = set(e.loc[~usable & (table.code != "D01"), "employee_id"].dropna())
    gap = (h["end"] + pd.Timedelta(days=1) < following) & ~h["employee_id"].isin(unusable)
    table.reject(gap, "D08", "gap before the next period")


def _excluded_employees(t: dict[str, Table]) -> pd.Series:
    """employee_id -> cause, for every employee with an error in employees or employment."""
    causes = []
    for name in ("employees", "employment"):
        table = t[name]
        bad = table.code.notna() & (table.code != "D01") & table.raw["employee_id"].notna()
        causes.append(pd.Series(
            [f"{name} row {row}: {code}" for row, code in table.code[bad].items()],
            index=table.raw.loc[bad, "employee_id"].to_numpy(), dtype=object))
    merged = pd.concat(causes)
    return merged[~merged.index.duplicated(keep="first")]


def _employment_span(t: dict[str, Table], excluded: pd.Series) -> pd.DataFrame:
    """First and last employed day. One interval is enough: histories of non-excluded employees have no gaps."""
    e = t["employment"].valid
    e = e[~e["employee_id"].isin(excluded.index)]
    grouped = e.assign(valid_to=e["valid_to"].fillna(OPEN_END)).groupby("employee_id")
    span = pd.DataFrame({"start": grouped["valid_from"].min(), "end": grouped["valid_to"].max()})
    # Employees without any employment row get an empty interval, so every dated record is outside it.
    ids = set(t["employees"].valid["employee_id"]) - set(excluded.index) - set(span.index)
    empty = pd.DataFrame({"start": OPEN_END, "end": pd.Timestamp("1900-01-01")}, index=sorted(ids))
    return pd.concat([span, empty]).astype("datetime64[ns]")


def _salary_history(t: dict[str, Table]) -> None:
    table = t["salary_history"]
    s = table.typed
    table.reject(s["monthly_rate_fte1"] < 0, "D06", "negative monthly_rate_fte1")
    _known_employee(t, table)
    table.reject(~s["change_reason"].isin(SALARY_REASONS), "V02", "unknown change_reason")


def _terminations(t: dict[str, Table], span: pd.DataFrame) -> None:
    table = t["terminations"]
    x = table.typed
    _known_employee(t, table)
    people = t["employees"].typed[t["employees"].code != "D01"].dropna(subset=["employee_id"])
    hired = people.drop_duplicates("employee_id").set_index("employee_id")["hire_date"]
    table.reject(x["termination_date"] < _lookup(x["employee_id"], hired), "D04", "termination_date before hire_date")
    allowed = {(kind, reason) for kind, reasons in TERMINATION_REASONS.items() for reason in reasons}
    pairs = pd.Series(list(zip(x["termination_type"], x["reason_code"])), index=x.index, dtype=object)
    table.reject(~pairs.isin(allowed), "V02", "invalid termination_type / reason_code")
    table.reject(_outside(table, span, x["termination_date"], x["termination_date"]), "D13",
                 "termination_date outside the employment")


def _payroll(t: dict[str, Table], span: pd.DataFrame) -> None:
    table = t["payroll"]
    p = table.typed
    table.reject((p[[*PAYROLL_PARTS, "gross_total"]] < 0).any(axis=1), "D06", "negative amount")
    difference = (p[PAYROLL_PARTS].sum(axis=1) - p["gross_total"]).abs()
    table.reject(difference > CENT, "D09", "gross_total differs from the sum of components")
    table.reject(p["gross_total"] < CENT, "V02", "gross_total is zero")
    table.reject(~_first_of_month(p["pay_month"]), "V02", "pay_month is not the first day of a month")
    _known_employee(t, table)
    # The month must touch the employment: compare its last day with the start and its first day with the end.
    ids, month_end = p["employee_id"], p["pay_month"] + pd.offsets.MonthEnd(0)
    outside = (month_end < _lookup(ids, span["start"])) | (p["pay_month"] > _lookup(ids, span["end"]))
    table.reject(outside, "D13", "pay_month outside the employment")


def _absences(t: dict[str, Table], span: pd.DataFrame, working_days: pd.DatetimeIndex) -> None:
    table = t["absences"]
    a = table.typed
    table.reject(a["end_date"] < a["start_date"], "D12", "end_date before start_date")
    _known_employee(t, table)
    table.reject(~a["absence_type"].isin(ABSENCE_TYPES), "V02", "unknown absence_type")
    a = a[table.ok]
    lo, hi = _working_day_range(a, working_days)
    has_days = hi > lo
    table.reject(pd.Series(~has_days, index=a.index), "V02", "no working day in the period")
    a, lo, hi = a[has_days], lo[has_days], hi[has_days]
    first = pd.Series(working_days[lo], index=a.index)
    last = pd.Series(working_days[hi - 1], index=a.index)
    table.reject(_outside(table, span, first, last), "D13", "absence outside the employment")


def _working_day_range(events: pd.DataFrame, working_days: pd.DatetimeIndex) -> tuple[np.ndarray, np.ndarray]:
    """Half-open positions [lo, hi) of the working days covered by each event."""
    lo = working_days.searchsorted(events["start_date"].to_numpy(), side="left")
    hi = working_days.searchsorted(events["end_date"].to_numpy(), side="right")
    return np.asarray(lo), np.asarray(hi)


def _absence_days(t: dict[str, Table], working_days: pd.DatetimeIndex) -> pd.DataFrame:
    """One row per employee and working day covered by a valid absence."""
    a = t["absences"].valid
    lo, hi = _working_day_range(a, working_days)
    n = hi - lo
    offset = np.arange(n.sum()) - np.repeat(np.cumsum(n) - n, n)
    return pd.DataFrame({
        "employee_id": np.repeat(a["employee_id"].to_numpy(dtype=object), n),
        "work_date": working_days[np.repeat(lo, n) + offset],
    }).drop_duplicates()


def _attendance(t: dict[str, Table], span: pd.DataFrame, working_days: pd.DatetimeIndex, limits: ModelLimits,
                excluded: pd.Series) -> None:
    table = t["attendance"]
    a = table.typed
    table.reject((a["regular_hours"] < 0) | (a["overtime_hours"] < 0), "D06", "negative hours")
    # D11 before D10: hours on an absence day are wrong whatever their number.
    joined = a[["employee_id", "work_date"]].merge(
        _absence_days(t, working_days), on=["employee_id", "work_date"], how="left", indicator=True)
    on_absence = pd.Series((joined["_merge"] == "both").to_numpy(), index=a.index)
    table.reject(on_absence, "D11", "attendance on an absence day")
    table.reject((a["regular_hours"] > limits.daily_hours) | (a["overtime_hours"] > limits.max_overtime), "D10",
                 "hours above the daily limit")
    table.reject(~a["work_date"].isin(working_days), "V02", "work_date is not a working day")
    _known_employee(t, table)
    table.reject(_outside(table, span, a["work_date"], a["work_date"]), "D13", "work_date outside the employment")

    # Regular hours depend on the FTE valid on that day.
    e = t["employment"].valid
    periods = e.loc[~e["employee_id"].isin(excluded.index), ["employee_id", "valid_from", "fte"]]
    left = a.loc[table.ok & ~a["employee_id"].isin(excluded.index), ["employee_id", "work_date", "regular_hours"]]
    left = left.rename_axis("source_row").reset_index().sort_values("work_date")
    dated = pd.merge_asof(left, periods.sort_values("valid_from"), left_on="work_date", right_on="valid_from",
                          by="employee_id")
    too_long = dated["regular_hours"] > limits.daily_hours * dated["fte"] + CENT
    table.reject(pd.Series(True, index=dated.loc[too_long, "source_row"]), "D10", "regular hours above 8 h x FTE")


def _cascade(t: dict[str, Table], excluded: pd.Series) -> None:
    for table in t.values():
        if "employee_id" in table.raw.columns:
            cause = table.raw["employee_id"].map(excluded)
            table.reject(cause.notna(), CASCADE, "employee excluded, cause: " + cause.astype("string").fillna(""))
