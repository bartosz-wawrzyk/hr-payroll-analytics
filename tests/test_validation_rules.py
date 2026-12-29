"""Validation rules (stage 4.1) without a database: ground truth of the generator, single rules, quality gate."""

from __future__ import annotations

import csv
import json
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import pytest

from src.etl.settings import SettingsError
from src.generator.cli import export, produce
from src.generator.config import load_config
from src.validation.catalogue import BUSINESS_KEYS, RULES, SCHEMA
from src.validation.rules import validate
from src.validation.validate_staging import (
    ValidationError,
    ValidationResult,
    check_quality_gate,
    read_quality_config,
    rejection_rows,
)

LIMITS = read_quality_config().limits
CFG = load_config("ci")


def read_batch(folder: Path) -> dict[str, pd.DataFrame]:
    """CSV files as the staging load delivers them: text, empty string = None, index = source_row."""
    batch = {}
    for table in [*SCHEMA, "calendar"]:
        with (folder / f"{table}.csv").open(encoding="utf-8", newline="") as handle:
            header, *rows = list(csv.reader(handle))
        frame = pd.DataFrame([[v or None for v in row] for row in rows], columns=header, dtype=object)
        frame.index = pd.RangeIndex(1, len(frame) + 1)
        batch[table] = frame
    return batch


def generate(folder: Path, through: date | None, clean: bool) -> tuple[dict[str, pd.DataFrame], pd.DataFrame | None]:
    _, exported, ground = produce(CFG, through, clean=clean)
    export(exported, folder)
    return read_batch(folder), ground.get("defect_log")


# ------------------------------------------------------------------------------------- ground truth
@pytest.mark.parametrize("through", [None, date(2025, 1, 31)])
def test_rejections_equal_the_defect_log(tmp_path, through):
    """Every injected defect is found with its own code, and nothing else is rejected except cascades."""
    batch, log = generate(tmp_path, through, clean=False)
    result = validate(batch, LIMITS)
    found = set()
    for row in result[result["rule_code"] != "C01"].itertuples():
        record = batch[row.table_name].loc[row.source_row]
        found.add((row.rule_code, row.table_name, "|".join(str(record[k]) for k in BUSINESS_KEYS[row.table_name])))
    expected = set()
    for d in log.itertuples():
        key = d.record_key
        if d.defect_code == "D07" and d.file == "payroll":  # the log has the original id, the file the injected one
            key = f"{d.injected_value}|{key.split('|')[1]}"
        expected.add((d.defect_code, d.file, key))
    assert found == expected
    assert not result.duplicated(["table_name", "source_row"]).any()  # one code per record
    assert set(result["rule_code"]) <= set(RULES)


@pytest.mark.parametrize("through", [None, date(2025, 1, 31)])
def test_clean_data_has_no_rejections(tmp_path, through):
    batch, _ = generate(tmp_path, through, clean=True)
    assert validate(batch, LIMITS).empty


def test_accepted_rows_satisfy_the_warehouse_guards(tmp_path):
    """Written with plain loops, independently of the rules: what is left must pass the T-SQL guards 501xx."""
    batch, _ = generate(tmp_path, None, clean=False)
    result = validate(batch, LIMITS)
    kept = {}
    for table, frame in batch.items():
        rejected = result.loc[result["table_name"] == table, "source_row"]
        kept[table] = frame.drop(index=rejected).to_dict("records")

    employees = {r["employee_id"] for r in kept["employees"]}
    assert len(employees) == len(kept["employees"])
    history: dict[str, list[tuple[date, date, float]]] = {}
    for r in kept["employment"]:
        end = date.fromisoformat(r["valid_to"]) if r["valid_to"] else date.max
        history.setdefault(r["employee_id"], []).append((date.fromisoformat(r["valid_from"]), end, float(r["fte"])))
    assert set(history) <= employees                                                          # 50103
    for periods in history.values():
        periods.sort()
        assert all(b[0] - a[1] == timedelta(days=1) for a, b in zip(periods, periods[1:]))    # 50104

    def fte_on(employee: str, day: date) -> float | None:
        return next((f for start, end, f in history.get(employee, []) if start <= day <= end), None)

    months = set()
    for r in kept["payroll"]:
        month = date.fromisoformat(r["pay_month"])
        last = (month + timedelta(days=31)).replace(day=1) - timedelta(days=1)
        assert any(s <= last and e >= month for s, e, _ in history[r["employee_id"]])         # 50103
        parts = [round(float(r[c]) * 100) for c in ("base_salary", "bonus", "allowances", "overtime_pay")]
        assert min(parts) >= 0 and sum(parts) == round(float(r["gross_total"]) * 100) > 0     # 50106
        months.add((r["employee_id"], month))
    assert len(months) == len(kept["payroll"])                                                # 50102
    working = {r["date"] for r in batch["calendar"].to_dict("records") if r["is_working_day"] == "1"}
    absent = set()
    for r in kept["absences"]:
        day, end = date.fromisoformat(r["start_date"]), date.fromisoformat(r["end_date"])
        days = [day + timedelta(days=i) for i in range((end - day).days + 1)]
        days = [d for d in days if d.isoformat() in working]
        assert days and all(fte_on(r["employee_id"], d) for d in days)                        # 50103, 50106
        absent |= {(r["employee_id"], d.isoformat()) for d in days}
    for r in kept["attendance"]:
        fte = fte_on(r["employee_id"], date.fromisoformat(r["work_date"]))
        assert fte and r["work_date"] in working                                              # 50103, 50106
        assert 0 <= float(r["regular_hours"]) <= 8 * fte and 0 <= float(r["overtime_hours"]) <= 4
        assert (r["employee_id"], r["work_date"]) not in absent                               # D11
    for r in kept["terminations"]:
        assert fte_on(r["employee_id"], date.fromisoformat(r["termination_date"]))            # 50103


# ------------------------------------------------------------------------------------- single rules
@pytest.fixture
def small() -> dict[str, pd.DataFrame]:
    """Two employees, January to March 2024; E2 works half time and changes to full time on 1 March."""
    m = "2024-01-01"
    rows = {
        "locations": [["LOC01", "Kraków", "1"]],
        "departments": [["DEP01", "ITD", "IT", m, None, m]],
        "positions": [["P01", "Developer", "4", "8000", "12000", m]],
        "employees": [["E1", "1990-05-01", m, m], ["E2", "1985-07-01", m, m]],
        "employment": [
            ["E1", m, None, "DEP01", "P01", "LOC01", "PERMANENT", "1.0", "OPENING", m],
            ["E2", m, "2024-02-29", "DEP01", "P01", "LOC01", "PERMANENT", "0.5", "OPENING", m],
            ["E2", "2024-03-01", "2024-03-15", "DEP01", "P01", "LOC01", "PERMANENT", "1.0", "FTE_CHANGE", m],
        ],
        "salary_history": [["E1", m, "9000.00", "OPENING", m], ["E2", m, "9000.00", "OPENING", m]],
        "terminations": [["E2", "2024-03-15", "VOLUNTARY", "RESIGNATION", m]],
        "payroll": [["E1", m, "9000.00", "0.00", "90.10", "0.00", "9090.10", m],
                    ["E2", "2024-03-01", "4500.00", "0.00", "0.00", "0.00", "4500.00", m]],
        "attendance": [["E1", "2024-01-08", "8.0", "2.0"], ["E2", "2024-01-08", "4.0", "0.0"],
                       ["E2", "2024-03-04", "8.0", "0.0"]],
        "absences": [["A1", "E1", "SICK_LEAVE", "2024-01-09", "2024-01-10", m]],
        "budget": [["DEP01", "LOC01", m, "20000.00", m]],
    }
    batch = {}
    for table, columns in SCHEMA.items():
        batch[table] = pd.DataFrame(rows[table], columns=list(columns), dtype=object)
    days = [date(2024, 1, 1) + timedelta(days=i) for i in range(91)]
    batch["calendar"] = pd.DataFrame(
        [[d.isoformat(), "1" if d.weekday() < 5 and d != date(2024, 1, 1) else "0"] for d in days],
        columns=["date", "is_working_day"], dtype=object)
    for frame in batch.values():
        frame.index = pd.RangeIndex(1, len(frame) + 1)
    return batch


def codes(batch: dict[str, pd.DataFrame]) -> dict[tuple[str, int], str]:
    return {(r.table_name, r.source_row): r.rule_code for r in validate(batch, LIMITS).itertuples()}


def append(batch: dict[str, pd.DataFrame], table: str, row: list) -> None:
    batch[table].loc[len(batch[table]) + 1] = row


def test_small_batch_is_valid(small):
    assert codes(small) == {}


@pytest.mark.parametrize(("table", "row", "column", "value", "code"), [
    ("payroll", 1, "bonus", None, "D03"),
    ("payroll", 1, "base_salary", "9000.001", "V01"),       # would be rounded silently
    ("payroll", 1, "gross_total", "9090.11", "D09"),        # one grosz
    ("payroll", 1, "pay_month", "2024-01-02", "V02"),
    ("payroll", 2, "pay_month", "2024-04-01", "D13"),
    ("payroll", 2, "pay_month", "2023-12-01", "D13"),
    ("attendance", 2, "regular_hours", "8.0", "D10"),       # above 8 h x 0.5 on that day
    ("attendance", 1, "overtime_hours", "4.5", "D10"),
    ("attendance", 1, "work_date", "2024-01-09", "D11"),
    ("attendance", 1, "work_date", "2024-01-06", "V02"),    # Saturday
    ("attendance", 1, "work_date", "2024-1-8", "D05"),
    ("attendance", 3, "work_date", "2024-03-18", "D13"),
    ("absences", 1, "end_date", "2024-01-08", "D12"),
    ("absences", 1, "absence_type", "HOLIDAY", "V02"),
    ("terminations", 1, "termination_date", "2023-12-31", "D04"),
    ("terminations", 1, "termination_date", "2024-03-16", "D13"),
    ("terminations", 1, "reason_code", "REDUNDANCY", "V02"),  # involuntary reason with VOLUNTARY
    ("budget", 1, "planned_cost", "-1.00", "D06"),
    ("budget", 1, "budget_month", "2025-01-01", "V02"),       # outside the calendar
])
def test_single_defect_gets_its_code_and_nothing_else_is_rejected(small, table, row, column, value, code):
    small[table].loc[row, column] = value
    assert codes(small) == {(table, row): code}


def test_exact_duplicate_keeps_the_first_row_and_conflict_rejects_both(small):
    append(small, "payroll", list(small["payroll"].loc[1]))
    append(small, "payroll", ["E2", "2024-03-01", "4600.00", "0.00", "0.00", "0.00", "4600.00", "2024-04-03"])
    assert codes(small) == {("payroll", 3): "D01", ("payroll", 2): "D02", ("payroll", 4): "D02"}


def test_unreadable_version_does_not_remove_the_readable_one(small):
    append(small, "payroll", ["E1", "2024-01-01", None, "0.00", "0.00", "0.00", "9090.10", "2024-02-05"])
    assert codes(small) == {("payroll", 3): "D03"}


@pytest.mark.parametrize(("row", "column", "value", "code"), [
    (2, "fte", "0.0", "D14"),
    (2, "department_id", "DEP99", "D07"),
    (2, "valid_to", "2024-03-10", "D08"),   # overlap
    (2, "valid_to", "2024-02-20", "D08"),   # gap
    (2, "valid_to", "31/12/2024", "D05"),
    (3, "contract_type", None, "D03"),
])
def test_employment_error_excludes_the_employee_with_one_root_cause(small, row, column, value, code):
    small["employment"].loc[row, column] = value
    result = codes(small)
    assert result.pop(("employment", row)) == code
    assert result == {
        ("employees", 2): "C01", ("employment", 5 - row): "C01", ("salary_history", 2): "C01",
        ("terminations", 1): "C01", ("payroll", 2): "C01", ("attendance", 2): "C01", ("attendance", 3): "C01",
    }


def test_rejected_department_excludes_its_employees(small):
    small["departments"].loc[1, "department_code"] = None
    result = codes(small)
    assert result[("departments", 1)] == "D03" and result[("budget", 1)] == "D07"
    assert {result[("employment", r)] for r in (1, 2, 3)} == {"D07"}
    assert result[("payroll", 1)] == "C01"


def test_unknown_employee_is_an_orphan_not_a_cascade(small):
    small["payroll"].loc[1, "employee_id"] = "E900001"
    assert codes(small) == {("payroll", 1): "D07"}


def test_reason_of_a_cascade_names_the_cause(small):
    small["employees"].loc[1, "birth_date"] = "2024-02-30"
    result = validate(small, LIMITS)
    cascade = result[result["rule_code"] == "C01"]
    assert set(cascade["reason"]) == {"employee excluded, cause: employees row 1: D05"}


# --------------------------------------------------------------------------------- output and gate
def test_payload_holds_the_raw_row_except_for_cascades(small):
    small["employment"].loc[1, "fte"] = "1.5"
    rows = rejection_rows(validate(small, LIMITS), small, 7)
    payload = {(table, row, code): text for run, table, row, code, _, text in rows if run == 7}
    assert json.loads(payload[("employment", 1, "D14")])["fte"] == "1.5"
    assert payload[("payroll", 1, "C01")] is None


def test_quality_gate():
    rejected = pd.DataFrame({"table_name": ["payroll"] * 11})
    result = ValidationResult(1, {"payroll": 100, "budget": 0}, rejected)
    check_quality_gate(result, 0.11)  # the limit itself is accepted
    with pytest.raises(ValidationError, match=r"payroll 11\.0%"):
        check_quality_gate(result, 0.10)


def test_quality_config_is_required(tmp_path):
    path = tmp_path / "parameters.yml"
    path.write_text("payroll: {standard_daily_hours: 8}\n", encoding="utf-8")
    with pytest.raises(SettingsError):
        read_quality_config(path)
