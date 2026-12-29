"""Stage 4.2 against SQL Server: the pipeline from files to checked warehouse. Run with: pytest -m integration

Main property: whatever happened before (earlier extract, defects, a failure half way), an incremental run ends with
the same warehouse content as a full rebuild from the same files. Surrogate keys may differ and are not compared.
"""

import os
import shutil
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import pyodbc
import pytest

from src.etl.db import connection
from src.etl.load_warehouse import run_load
from src.etl.run import ExtractError, run_checks, run_pipeline
from src.etl.run_log import EtlBusyError, exclusive_run
from src.etl.settings import DbSettings, load_settings
from src.etl.setup_db import setup_database
from src.generator.cli import export, produce
from src.generator.config import load_config
from src.validation.validate_staging import QualityGateError, read_quality_config

pytestmark = pytest.mark.integration

CFG = load_config("ci")
CUTOFF = CFG.cutoff_date
EARLY = date(2025, 1, 31)
EARLY_EXTRACT = date(2025, 2, 5)  # after the payroll run: January is exported on the 3rd working day of February

CONTENT = {
    "DimEmployee": """
        SELECT e.employee_id, e.valid_from, e.valid_to, e.is_current, e.version_number, d.department_id, p.position_id,
               l.location_id, c.contract_type_code, e.fte, e.change_reason, e.birth_date, e.hire_date,
               e.termination_date
        FROM dwh.DimEmployee e JOIN dwh.DimDepartment d ON d.department_key = e.department_key
        JOIN dwh.DimPosition p ON p.position_key = e.position_key
        JOIN dwh.DimLocation l ON l.location_key = e.location_key
        JOIN dwh.DimContractType c ON c.contract_type_key = e.contract_type_key WHERE e.employee_key <> -1;""",
    "FactEmployment": "SELECT f.month_key, f.employee_id, e.valid_from, f.active_days, f.avg_fte, f.fte_eom, "
                      "f.is_active_eom, f.is_hire, f.is_termination FROM dwh.FactEmployment f "
                      "JOIN dwh.DimEmployee e ON e.employee_key = f.employee_key;",
    "FactPayroll": "SELECT f.month_key, f.employee_id, e.valid_from, f.gross_total, f.employer_cost "
                   "FROM dwh.FactPayroll f JOIN dwh.DimEmployee e ON e.employee_key = f.employee_key;",
    "FactAttendance": "SELECT f.date_key, f.employee_id, e.valid_from, f.regular_hours, f.overtime_hours "
                      "FROM dwh.FactAttendance f JOIN dwh.DimEmployee e ON e.employee_key = f.employee_key;",
    "FactAbsence": "SELECT f.absence_id, f.month_key, f.employee_id, e.valid_from, f.absence_days, f.absence_hours "
                   "FROM dwh.FactAbsence f JOIN dwh.DimEmployee e ON e.employee_key = f.employee_key;",
    "FactTermination": "SELECT f.date_key, f.employee_id, e.valid_from, f.termination_type, f.reason_code "
                       "FROM dwh.FactTermination f JOIN dwh.DimEmployee e ON e.employee_key = f.employee_key;",
    "FactBudget": "SELECT f.month_key, d.department_id, l.location_id, f.planned_cost FROM dwh.FactBudget f "
                  "JOIN dwh.DimDepartment d ON d.department_key = f.department_key "
                  "JOIN dwh.DimLocation l ON l.location_key = f.location_key;",
}


def quiet(_: str) -> None:
    pass


def query(settings: DbSettings, sql: str, *params) -> list[tuple]:
    with connection(settings, admin=True, autocommit=True) as conn:
        cursor = conn.execute(sql, *params)
        return [tuple(row) for row in cursor.fetchall()] if cursor.description else []


def content(settings: DbSettings) -> dict[str, set[tuple]]:
    result = {}
    for table, sql in CONTENT.items():
        rows = query(settings, sql)
        result[table] = set(rows)
        assert rows and len(result[table]) == len(rows), table
    return result


def run(settings: DbSettings, mode: str, source: Path, cutoff: date = CUTOFF, **kwargs):
    return run_pipeline(settings, mode, source, cutoff, log=quiet, **kwargs)


def last_run(settings: DbSettings) -> tuple:
    return query(settings, "SELECT TOP (1) run_id, run_type, status, rows_read, rows_loaded, rows_rejected, "
                           "error_message FROM etl.run_log ORDER BY run_id DESC;")[0]


@pytest.fixture(scope="module")
def db() -> DbSettings:
    base = load_settings()
    settings = base.with_database(os.environ.get("MSSQL_TEST_DATABASE", "HRPayrollDW_test"))
    assert settings.database != base.database, "integration tests must not run on the working database"
    setup_database(settings, recreate=True, log=quiet)
    return settings


@pytest.fixture(scope="module")
def sources(tmp_path_factory) -> dict[str, Path]:
    folders = {}
    for name, through, clean in [("month_end", EARLY, True), ("early", EARLY_EXTRACT, True), ("clean", None, True),
                                 ("defects", None, False)]:
        folders[name] = tmp_path_factory.mktemp(name)
        export(produce(CFG, through, clean=clean)[1], folders[name])
    return folders


@pytest.fixture(scope="module")
def expected(db, sources) -> dict[str, dict[str, set[tuple]]]:
    """Content after a full rebuild from each complete extract."""
    result = {}
    for name in ("clean", "defects"):
        run(db, "full", sources[name])
        result[name] = content(db)
    assert result["clean"] != result["defects"]
    return result


def test_two_incremental_runs_equal_a_full_load(db, sources, expected):
    run(db, "full", sources["early"], EARLY)  # also: a full run may go back to an earlier cutoff
    second = run(db, "incremental", sources["clean"])
    assert content(db) == expected["clean"]
    assert second.changes["FactAttendance"].deleted == 0 and second.changes["FactAttendance"].inserted > 0
    third = run(db, "incremental", sources["clean"])
    assert third.rows_written == 0 and all(c.deleted == 0 for c in third.changes.values())


def test_employees_excluded_later_lose_their_facts_and_get_them_back(db, sources, expected):
    run(db, "full", sources["clean"])
    worse = run(db, "incremental", sources["defects"])
    assert worse.changes["DimEmployee"].deleted > 0 and worse.changes["FactPayroll"].deleted > 0
    assert content(db) == expected["defects"]
    run(db, "incremental", sources["clean"])
    assert content(db) == expected["clean"]


def test_only_new_and_changed_rows_are_written(db, sources):
    """The timestamps of the rows, not only the counters: everything else keeps the time of the first load."""
    run(db, "full", sources["early"], EARLY)
    keys = {"FactPayroll": "month_key", "FactAttendance": "date_key"}
    sql = "SELECT {}, employee_id, dw_updated_at FROM dwh.{};"
    before = {t: {row[:2]: row[2] for row in query(db, sql.format(k, t))} for t, k in keys.items()}
    summary = run(db, "incremental", sources["clean"])
    for table, key in keys.items():
        after = {row[:2]: row[2] for row in query(db, sql.format(key, table))}
        touched = sum(1 for k, stamp in before[table].items() if after[k] != stamp)
        change = summary.changes[table]
        assert (change.inserted, change.updated) == (len(after) - len(before[table]), touched)
        assert 0 < change.inserted and touched < len(before[table])


def cut(source: Path, target: Path, table: str, keep: float) -> Path:
    """Copy of an extract whose `table` ends after the given share of its rows."""
    shutil.copytree(source, target)
    path = target / f"{table}.csv"
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    path.write_text("".join(lines[: 1 + int((len(lines) - 1) * keep)]), encoding="utf-8", newline="")
    return target


@pytest.mark.parametrize("table", ["payroll", "attendance", "absences", "budget"])
def test_truncated_file_is_refused(db, sources, expected, tmp_path, table):
    run(db, "full", sources["clean"])
    # Either guard may fire: a cut can also remove the latest change date.
    with pytest.raises(pyodbc.Error, match="incomplete|older than the last load"):
        run(db, "incremental", cut(sources["clean"], tmp_path / "cut", table, 0.95))
    assert content(db) == expected["clean"]


def test_missing_records_are_counted_against_the_limit(db, sources, tmp_path):
    """The guard itself, without the watermark: 10 % of the budget rows gone."""
    run(db, "full", sources["clean"])
    broken = cut(sources["clean"], tmp_path / "cut", "budget", 0.9)
    with pytest.raises(pyodbc.Error, match=r"budget \d+ of \d+"):
        run(db, "incremental", broken)
    tolerant = replace(read_quality_config(), max_missing_share=0.2)
    assert run(db, "incremental", broken, quality=tolerant).changes["FactBudget"].deleted > 0


def test_older_extract_is_refused_but_can_be_forced_by_a_full_run(db, sources, expected):
    run(db, "full", sources["clean"])
    marks = query(db, "SELECT table_name, watermark_date FROM etl.watermark ORDER BY table_name;")
    assert len(marks) == 10
    # The later cutoff on purpose: the cutoff guard 50107 must not be what stops the run.
    with pytest.raises(pyodbc.Error, match="older than the last load"):
        run(db, "incremental", sources["early"])
    assert content(db) == expected["clean"]
    assert query(db, "SELECT table_name, watermark_date FROM etl.watermark ORDER BY table_name;") == marks
    run(db, "full", sources["early"], EARLY)
    assert dict(query(db, "SELECT table_name, watermark_date FROM etl.watermark;"))["attendance"] == EARLY_EXTRACT


def test_extract_without_the_payroll_of_the_cutoff_month_is_refused(db, sources, expected):
    """An extract made on the last day of the month: headcount of January, but no cost."""
    run(db, "full", sources["clean"])
    with pytest.raises(ExtractError, match="no payroll for 2025-01"):
        run(db, "full", sources["month_end"], EARLY)
    assert content(db) == expected["clean"]
    run(db, "full", sources["early"], EARLY)
    assert query(db, "SELECT COUNT(*) FROM dwh.FactPayroll WHERE month_key = 20250101;")[0][0] > 0


def test_leaver_of_the_extract_day_is_accepted_only_after_the_cutoff(db, sources, tmp_path):
    """The termination is exported on the last day of work, the closed employment period one day later."""
    tables = produce(CFG, None, clean=True)[1]
    last_days = tables["terminations"]["termination_date"]
    day = min(d for d in last_days if d > EARLY_EXTRACT and 10 <= d.day < 28)  # payroll of the month before is there
    cutoff = day.replace(day=1) - timedelta(days=1)
    exported = produce(CFG, day, clean=True)[1]
    leaver = exported["terminations"].query("termination_date == @day")["employee_id"].iloc[0]
    periods = exported["employment"]
    assert periods.loc[periods["employee_id"] == leaver, "valid_to"].isna().any()  # the case is really in the data
    export(exported, tmp_path)
    run(db, "full", tmp_path, cutoff)  # raises CheckError when a check fails

    name = "last version ends on termination date"
    query(db, "UPDATE dwh.DimEmployee SET valid_to = '9999-12-31' WHERE employee_key = (SELECT MIN(employee_key) "
              "FROM dwh.DimEmployee WHERE is_current = 1 AND termination_date <= ?);", cutoff)
    assert run_checks(db)[name] == 1  # before the cutoff an open period is still an error
    run(db, "incremental", sources["clean"])
    assert run_checks(db)[name] == 0


def test_future_date_does_not_become_a_watermark(db, sources, tmp_path):
    broken = tmp_path / "future"
    shutil.copytree(sources["clean"], broken)
    path = broken / "positions.csv"
    lines = path.read_text(encoding="utf-8").splitlines()
    lines[1] = lines[1].rsplit(",", 1)[0] + ",2098-01-01"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="")
    run(db, "full", broken)
    assert query(db, "SELECT COUNT(*) FROM etl.watermark WHERE watermark_date > SYSUTCDATETIME();") == [(0,)]
    run(db, "incremental", sources["clean"])


def test_run_is_logged_with_steps_and_changes(db, sources):
    summary = run(db, "full", sources["defects"])
    run_id, run_type, status, read, loaded, rejected, error = last_run(db)
    assert (run_id, run_type, status, error) == (summary.run_id, "FULL", "SUCCEEDED", None)
    assert read == query(db, "SELECT SUM(rows_loaded) FROM etl.stg_load_log WHERE run_id = ?;", run_id)[0][0]
    assert rejected == query(db, "SELECT COUNT(*) FROM etl.rejected_records WHERE load_run_id = ?;", run_id)[0][0] > 0
    steps = query(db, "SELECT step_name, status FROM etl.run_step WHERE run_id = ? ORDER BY step_number;", run_id)
    assert steps == [(s, "SUCCEEDED") for s in ("staging", "validation", "extract check", "reset", "dimensions",
                                               "facts", "checks")]
    written = query(db, "SELECT SUM(rows_inserted + rows_updated) FROM etl.run_table_change WHERE run_id = ?;", run_id)
    assert written[0][0] == loaded
    payroll = query(db, "SELECT rows_inserted FROM etl.run_table_change WHERE run_id = ? AND "
                        "table_name = N'FactPayroll';", run_id)
    assert payroll == query(db, "SELECT COUNT(*) FROM dwh.FactPayroll;")


@pytest.mark.parametrize("mode", ["incremental", "full"])
def test_failure_half_way_is_recorded_and_the_next_run_recovers(db, sources, expected, mode):
    """FactAbsence cannot be written: dimensions and the facts before it are already committed."""
    run(db, "full", sources["early"], EARLY)
    query(db, "ALTER TABLE dwh.FactAbsence WITH NOCHECK ADD CONSTRAINT CK_test_block CHECK (absence_days < 0);")
    try:
        with pytest.raises(pyodbc.Error, match="CK_test_block"):
            run(db, mode, sources["clean"])
        run_id, _, status, _, _, _, error = last_run(db)
        assert status == "FAILED" and error.startswith("step facts:") and "CK_test_block" in error
        steps = query(db, "SELECT step_name, status FROM etl.run_step WHERE run_id = ? ORDER BY step_number;", run_id)
        assert steps[-1] == ("facts", "FAILED") and {s for _, s in steps[:-1]} == {"SUCCEEDED"}
    finally:
        query(db, "ALTER TABLE dwh.FactAbsence DROP CONSTRAINT CK_test_block;")
    run(db, "incremental", sources["clean"])
    assert content(db) == expected["clean"]


def test_quality_gate_keeps_the_warehouse_even_in_full_mode(db, sources, expected):
    run(db, "full", sources["clean"])
    with pytest.raises(QualityGateError):
        run(db, "full", sources["defects"], quality=replace(read_quality_config(), max_rejected_share=0.0))
    assert content(db) == expected["clean"]
    assert last_run(db)[2] == "FAILED" and last_run(db)[5] > 0


def test_second_run_at_the_same_time_is_refused(db, sources):
    before = last_run(db)
    with exclusive_run(db):
        with pytest.raises(EtlBusyError):
            run(db, "incremental", sources["clean"])
    assert last_run(db) == before
    run(db, "incremental", sources["clean"])  # the lock is released


def test_run_of_a_killed_process_is_closed_by_the_next_run(db, sources):
    dead = query(db, "SET NOCOUNT ON; INSERT INTO etl.run_log (run_type, source_path) OUTPUT inserted.run_id "
                     "VALUES ('FULL', N'killed');")[0][0]
    query(db, "INSERT INTO etl.run_step (run_id, step_number, step_name) VALUES (?, 1, 'staging');", dead)
    run(db, "incremental", sources["clean"])
    assert query(db, "SELECT l.status, s.status FROM etl.run_log l JOIN etl.run_step s ON s.run_id = l.run_id "
                     "WHERE l.run_id = ?;", dead) == [("FAILED", "FAILED")]


def test_etl_login_runs_all_checks_and_they_detect_damage(db, sources):
    run(db, "incremental", sources["clean"])
    checks = run_checks(db)
    assert len(checks) == 32 and set(checks.values()) == {0}
    query(db, "UPDATE dwh.FactPayroll SET employer_cost = employer_cost + 1 "
              "WHERE month_key = (SELECT MAX(month_key) FROM dwh.FactPayroll);")
    query(db, "EXEC (N'CREATE VIEW rpt.Leak AS SELECT birth_date FROM dwh.DimEmployee;');")
    try:
        broken = {name for name, failures in run_checks(db).items() if failures}
        assert broken == {"employer cost = ROUND(gross x rate, 2)", "no dw_* or birth_date columns in rpt"}
    finally:
        query(db, "DROP VIEW rpt.Leak;")
        run_load(db, "facts", CUTOFF, log=quiet)
    assert set(run_checks(db).values()) == {0}
