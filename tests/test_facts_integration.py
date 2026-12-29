"""Stage 3.3 against SQL Server: facts. Run with: pytest -m integration

Scenario (ci profile, clean data): extract through 2025-01-31 loaded with cutoff 2025-01-31, then the whole
window with the profile cutoff 2025-06-30, like two monthly ETL runs. Expected values are computed here in Python
from the generator's tables, independently of the SQL.
"""

import csv
import os
import shutil
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import pyodbc
import pytest

from src.etl.db import connection
from src.etl.load_staging import run_staging_load
from src.etl.load_warehouse import LoadParameters, read_parameters, run_load
from src.etl.settings import REPO_ROOT, DbSettings, load_settings
from src.etl.setup_db import setup_database
from src.generator.cli import export, produce
from src.generator.config import load_config

pytestmark = pytest.mark.integration

CFG = load_config("ci")
CUTOFF = CFG.cutoff_date                     # 2025-06-30
EARLY = date(2025, 1, 31)
RATE = read_parameters().employer_rate       # 0.2048 from config/parameters.yml
FACTS = ["FactBudget", "FactEmployment", "FactPayroll", "FactAttendance", "FactAbsence", "FactTermination"]


def quiet(_: str) -> None:
    pass


def query(settings: DbSettings, sql: str, *params) -> list[tuple]:
    with connection(settings, admin=True, autocommit=True) as conn:
        cursor = conn.execute(sql, *params)
        return [tuple(row) for row in cursor.fetchall()] if cursor.description else []


def scalar(settings: DbSettings, sql: str, *params):
    return query(settings, sql, *params)[0][0]


def changes_by_table(changes) -> dict:
    return {c.table: c for c in changes}


def month_end(d: date) -> date:
    return (d.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)


def fact_counts(settings: DbSettings) -> dict[str, int]:
    return {fact: scalar(settings, f"SELECT COUNT_BIG(*) FROM dwh.{fact};") for fact in FACTS}


@pytest.fixture(scope="module")
def db() -> DbSettings:
    base = load_settings()
    settings = base.with_database(os.environ.get("MSSQL_TEST_DATABASE", "HRPayrollDW_test"))
    assert settings.database != base.database, "integration tests must not run on the working database"
    setup_database(settings, recreate=True, log=quiet)
    return settings


@pytest.fixture(scope="module")
def loaded(db, tmp_path_factory):
    """Two runs: early extract (cutoff 2025-01-31), then the whole window (cutoff 2025-06-30)."""
    runs = {}
    for label, through, cutoff in [("early", EARLY, EARLY), ("final", None, CUTOFF)]:
        out = tmp_path_factory.mktemp(label)
        _, exported, _ = produce(CFG, through, clean=True)
        export(exported, out)
        run_staging_load(db, out, log=quiet)
        runs[label] = {"dir": out, "tables": exported,
                       "changes": changes_by_table(run_load(db, "all", cutoff, log=quiet))}
    return runs


def test_both_runs_load_every_fact(loaded):
    for label in ("early", "final"):
        assert set(FACTS) <= set(loaded[label]["changes"])
    assert all(loaded["early"]["changes"][f].inserted > 0 for f in FACTS)
    assert loaded["final"]["changes"]["FactAttendance"].inserted > 0  # five more months


def test_payroll_matches_source_and_employer_cost_is_applied_once(db, loaded):
    pay = loaded["final"]["tables"]["payroll"]
    pay = pay[pay["pay_month"] <= CUTOFF]
    gross = [Decimal(str(g)).quantize(Decimal("0.01")) for g in pay["gross_total"]]
    employer = sum((g * RATE).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) for g in gross)
    assert query(db, "SELECT COUNT(*), SUM(gross_total), SUM(employer_cost), SUM(total_cost) FROM dwh.FactPayroll;") \
        == [(len(pay), sum(gross), employer, sum(gross) + employer)]


def test_attendance_matches_source(db, loaded):
    att = loaded["final"]["tables"]["attendance"]
    att = att[att["work_date"] <= CUTOFF]
    expected = (len(att), Decimal(str(att["regular_hours"].sum())), Decimal(str(att["overtime_hours"].sum())))
    actual = query(db, "SELECT COUNT(*), SUM(regular_hours), SUM(overtime_hours) FROM dwh.FactAttendance;")[0]
    assert actual == expected


def _fte_on(employment, employee_id: str, day: date) -> float:
    rows = employment[(employment["employee_id"] == employee_id) & (employment["valid_from"] <= day)]
    rows = rows[[vt is None or vt != vt or vt >= day for vt in rows["valid_to"]]]  # NaN != NaN: open period
    assert len(rows) == 1, (employee_id, day)
    return float(rows["fte"].iloc[0])


def test_absences_are_split_by_month_on_working_days(db, loaded):
    tables = loaded["final"]["tables"]
    calendar = tables["calendar"]
    working = {d for d, w in zip(calendar["date"], calendar["is_working_day"], strict=True) if int(w) == 1}
    segments: dict[tuple[str, date], list[float]] = {}
    for a in tables["absences"].itertuples():
        day = a.start_date
        while day <= min(a.end_date, CUTOFF):
            if day in working:
                fte = _fte_on(tables["employment"], a.employee_id, day)
                segments.setdefault((a.absence_id, day.replace(day=1)), []).append(fte)
            day += timedelta(days=1)
    expected = (len(segments), sum(len(v) for v in segments.values()),
                Decimal(str(sum(8 * f for v in segments.values() for f in v))).quantize(Decimal("0.01")))
    actual = query(db, "SELECT COUNT(*), SUM(absence_days), SUM(absence_hours) FROM dwh.FactAbsence;")[0]
    assert actual == expected


def test_terminations_and_budget_match_source(db, loaded):
    tables = loaded["final"]["tables"]
    terms = tables["terminations"]
    terms = terms[terms["termination_date"] <= CUTOFF]
    assert query(db, "SELECT COUNT(*), SUM(CAST(is_voluntary AS INT)) FROM dwh.FactTermination;") == [
        (len(terms), int((terms["termination_type"] == "VOLUNTARY").sum()))]
    budget = tables["budget"]
    assert query(db, "SELECT COUNT(*), SUM(planned_cost) FROM dwh.FactBudget;") == [
        (len(budget), sum(Decimal(str(c)).quantize(Decimal("0.01")) for c in budget["planned_cost"]))]


def test_monthly_headcount_and_fte_match_the_employee_records(db, loaded):
    tables = loaded["final"]["tables"]
    hires = dict(zip(tables["employees"]["employee_id"], tables["employees"]["hire_date"], strict=True))
    ends = dict(zip(tables["terminations"]["employee_id"], tables["terminations"]["termination_date"], strict=True))
    month = CFG.start_date
    while month <= CUTOFF:
        last = month_end(month)
        expected = sum(1 for e, h in hires.items() if h <= last and (e not in ends or ends[e] >= last))
        actual = scalar(db, "SELECT SUM(CAST(is_active_eom AS INT)) FROM dwh.FactEmployment WHERE month_key = ?;",
                        month.year * 10000 + month.month * 100 + 1)
        assert actual == expected, month
        month = last + timedelta(days=1)


def test_partial_months_give_partial_fte(db, loaded):
    # Hired or terminated within a month: avg_fte = FTE x active days / calendar days; not active at month end.
    rows = query(db, """
        SELECT f.active_days, f.avg_fte, e.fte, d.month_end_date, f.is_active_eom, f.fte_eom, f.is_termination
        FROM dwh.FactEmployment f
        JOIN dwh.DimEmployee e ON e.employee_key = f.employee_key
        JOIN dwh.DimDate d ON d.date_key = f.month_key
        WHERE f.is_hire = 1 OR f.is_termination = 1;""")
    assert rows
    for days, avg_fte, fte, month_last, active_eom, fte_eom, is_term in rows:
        assert abs(float(avg_fte) - float(fte) * days / month_last.day) < 1e-6
        if is_term:  # nobody is hired and terminated in the same month, so active at month end = full month
            full_month = days == month_last.day
            assert (active_eom, float(fte_eom)) == (full_month, float(fte) if full_month else 0.0)


def test_july_transfer_keeps_june_cost_in_the_old_department(db, loaded):
    """The SCD2 example from the specification: reorganization S06 on 2024-07-01 (Sales/Support -> CSU)."""
    rows = query(db, """
        SELECT june.department_code, july.department_code
        FROM dwh.DimEmployee v
        JOIN dwh.FactPayroll p6 ON p6.employee_id = v.employee_id AND p6.month_key = 20240601
        JOIN dwh.FactPayroll p7 ON p7.employee_id = v.employee_id AND p7.month_key = 20240701
        JOIN dwh.DimDepartment june ON june.department_key = p6.department_key
        JOIN dwh.DimDepartment july ON july.department_key = p7.department_key
        WHERE v.valid_from = '2024-07-01' AND v.change_reason = 'REORGANIZATION';""")
    assert rows
    assert {june for june, _ in rows} <= {"SAL", "CSP"} and {july for _, july in rows} == {"CSU"}


def test_check_script_reports_no_failures(db, loaded):
    script = (REPO_ROOT / "sql" / "warehouse" / "check_facts.sql").read_text(encoding="utf-8")
    with connection(db, admin=True, autocommit=True) as conn:
        checks = [tuple(row) for row in conn.execute(script).fetchall()]
    assert len(checks) == 16
    assert [name for name, failures in checks if failures != 0] == []


def test_columnstore_holds_only_compressed_rowgroups_after_a_load(db, loaded):
    """ADR-016: the load compresses its delta rowgroups, so queries read the columnstore, not row by row."""
    states = dict(query(db, """
        SELECT rg.state_desc, COUNT(*)
        FROM sys.dm_db_column_store_row_group_physical_stats AS rg
        JOIN sys.indexes AS i ON i.object_id = rg.object_id AND i.index_id = rg.index_id
        WHERE i.name = N'NCCI_FactAttendance'
        GROUP BY rg.state_desc;"""))
    assert states.get("COMPRESSED", 0) >= 1
    assert states.get("OPEN", 0) == 0 and states.get("CLOSED", 0) == 0


def test_second_run_changes_nothing(db, loaded):
    changes = run_load(db, "all", CUTOFF, log=quiet)
    assert all((c.inserted, c.updated, c.deleted) == (0, 0, 0) for c in changes), changes


def test_employer_rate_change_updates_every_payroll_row(db, loaded):
    rows = scalar(db, "SELECT COUNT(*) FROM dwh.FactPayroll;")
    try:
        params = LoadParameters(CUTOFF, Decimal("0.25"), "integration test")
        changes = changes_by_table(run_load(db, "facts", parameters=params, log=quiet))
        assert changes["FactPayroll"].updated == rows
        wrong = "SELECT COUNT(*) FROM dwh.FactPayroll WHERE employer_cost <> ROUND(gross_total * 0.25, 2);"
        assert scalar(db, wrong) == 0
    finally:
        changes = changes_by_table(run_load(db, "facts", CUTOFF, log=quiet))
    assert changes["FactPayroll"].updated == rows


def test_older_cutoff_after_newer_load_is_refused(db, loaded):
    before = fact_counts(db)
    with pytest.raises(pyodbc.Error, match="after the cutoff"):
        run_load(db, "facts", EARLY, log=quiet)
    assert fact_counts(db) == before
    run_load(db, "facts", CUTOFF, log=quiet)  # restore the parameters


def test_cutoff_must_be_a_month_end(db, loaded):
    with pytest.raises(pyodbc.Error, match="last day of a month"):
        run_load(db, "facts", date(2025, 6, 15), log=quiet)
    run_load(db, "facts", CUTOFF, log=quiet)


def _reload_final(db, loaded) -> None:
    run_staging_load(db, loaded["final"]["dir"], log=quiet)
    run_load(db, "all", CUTOFF, log=quiet)


def _append_row(path: Path, row: dict[str, str]) -> None:
    with path.open("a", encoding="utf-8", newline="") as handle:
        csv.DictWriter(handle, fieldnames=list(row), lineterminator="\n").writerow(row)


def test_payroll_after_termination_stops_the_load(db, loaded, tmp_path):
    """D13 without a rejection: the row matches no employment period."""
    broken = tmp_path / "d13"
    shutil.copytree(loaded["final"]["dir"], broken)
    terms = loaded["final"]["tables"]["terminations"]
    leaver = terms[terms["termination_date"] < date(2025, 5, 1)].iloc[0]
    month = (month_end(leaver["termination_date"]) + timedelta(days=1)).isoformat()
    _append_row(broken / "payroll.csv", {"employee_id": leaver["employee_id"], "pay_month": month,
                                          "base_salary": "1000.00", "bonus": "0.00", "allowances": "0.00",
                                          "overtime_pay": "0.00", "gross_total": "1000.00", "modified_at": month})
    before = fact_counts(db)
    try:
        run_staging_load(db, broken, log=quiet)
        with pytest.raises(pyodbc.Error, match="outside every employment period"):
            run_load(db, "all", CUTOFF, log=quiet)
        assert fact_counts(db) == before
    finally:
        _reload_final(db, loaded)


def test_absence_ending_before_start_stops_the_load(db, loaded, tmp_path):
    """D12 without a rejection."""
    broken = tmp_path / "d12"
    shutil.copytree(loaded["final"]["dir"], broken)
    first = loaded["final"]["tables"]["absences"].iloc[0]
    _append_row(broken / "absences.csv", {"absence_id": "A999999", "employee_id": first["employee_id"],
                                           "absence_type": "SICK_LEAVE", "start_date": "2025-03-10",
                                           "end_date": "2025-03-07", "modified_at": "2025-03-10"})
    try:
        run_staging_load(db, broken, log=quiet)
        with pytest.raises(pyodbc.Error, match="end before they start"):
            run_load(db, "all", CUTOFF, log=quiet)
    finally:
        _reload_final(db, loaded)


def test_excluded_employee_loses_versions_and_facts_and_gets_them_back(db, loaded):
    """ADR-019: an employee rejected as a whole is removed together with the facts, not stopped by the foreign key."""
    employee = scalar(db, "SELECT MIN(employee_id) FROM dwh.FactAbsence;")
    before = fact_counts(db)
    own = {f: scalar(db, f"SELECT COUNT(*) FROM dwh.{f} WHERE employee_id = ?;", employee)
           for f in FACTS if f != "FactBudget"}
    assert own["FactPayroll"] and own["FactAttendance"] and own["FactAbsence"]
    try:
        for table in ("employees", "employment", "terminations", "payroll", "attendance", "absences"):
            query(db, f"INSERT INTO etl.rejected_records (load_run_id, table_name, source_row, rule_code, reason) "
                      f"SELECT load_run_id, N'{table}', source_row, 'TEST', N'integration test' FROM stg.{table} "
                      f"WHERE employee_id = ?;", employee)
        changes = changes_by_table(run_load(db, "all", CUTOFF, log=quiet))
        assert {f: changes[f].deleted for f in own} == own
        assert fact_counts(db) == {f: n - own.get(f, 0) for f, n in before.items()}
    finally:
        query(db, "DELETE FROM etl.rejected_records WHERE rule_code = 'TEST';")
        changes = changes_by_table(run_load(db, "all", CUTOFF, log=quiet))
    assert {f: changes[f].inserted for f in own} == own
    assert fact_counts(db) == before


def test_employee_missing_in_the_source_stops_the_load(db, loaded, tmp_path):
    """A truncated export must not delete history: leavers stay in the source, so nobody ever disappears."""
    broken = tmp_path / "truncated"
    shutil.copytree(loaded["final"]["dir"], broken)
    path = broken / "employment.csv"
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    employee = lines[1].split(",")[0]
    path.write_text("".join(line for line in lines if not line.startswith(employee + ",")), encoding="utf-8",
                    newline="")
    before = fact_counts(db)
    try:
        run_staging_load(db, broken, log=quiet)
        with pytest.raises(pyodbc.Error, match="missing in the source"):
            run_load(db, "all", CUTOFF, log=quiet)
        assert fact_counts(db) == before
    finally:
        _reload_final(db, loaded)


@pytest.mark.parametrize("fact", FACTS)
def test_etl_login_cannot_read_or_change_facts_directly(db, loaded, fact):
    with connection(db, autocommit=True) as conn:
        with pytest.raises(pyodbc.Error):
            conn.execute(f"SELECT TOP (1) * FROM dwh.{fact};")
        with pytest.raises(pyodbc.Error):
            conn.execute(f"DELETE FROM dwh.{fact};")
