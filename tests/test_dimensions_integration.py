"""Stage 3.2 against SQL Server: dimensions, SCD2 history, guards. Run with: pytest -m integration

Scenario (ci profile, clean data, i.e. without injected defects): three incremental extracts are loaded one after
another, like three ETL runs:
  e1 = through 2024-01-15  (E00059's open contract still has the wrong value FIXED_TERM, corrected on 2024-01-26)
  e2 = through 2025-01-31  (open versions that are closed later)
  final = whole ci window (2024-01-01 to 2025-06-30)
"""

import csv
import os
from datetime import date
from pathlib import Path

import pyodbc
import pytest

from src.etl.db import connection
from src.etl.load_staging import run_staging_load
from src.etl.load_warehouse import load_dimensions
from src.etl.settings import REPO_ROOT, DbSettings, load_settings
from src.etl.setup_db import setup_database
from src.generator.cli import export, produce
from src.generator.config import load_config

pytestmark = pytest.mark.integration

EXTRACTS = [("e1", date(2024, 1, 15)), ("e2", date(2025, 1, 31)), ("final", None)]
OPEN_END = date(9999, 12, 31)


def quiet(_: str) -> None:
    pass


def query(settings: DbSettings, sql: str, *params) -> list[tuple]:
    with connection(settings, admin=True, autocommit=True) as conn:
        cursor = conn.execute(sql, *params)
        return [tuple(row) for row in cursor.fetchall()] if cursor.description else []


def csv_rows(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def employee_versions(settings: DbSettings) -> dict[tuple[str, date], tuple]:
    """{(employee_id, valid_from): (employee_key, valid_to, is_current, contract code, department code)}"""
    rows = query(settings, """
        SELECT e.employee_id, e.valid_from, e.employee_key, e.valid_to, e.is_current, c.contract_type_code,
               d.department_code
        FROM dwh.DimEmployee e
        JOIN dwh.DimContractType c ON c.contract_type_key = e.contract_type_key
        JOIN dwh.DimDepartment d ON d.department_key = e.department_key
        WHERE e.employee_key <> -1;""")
    return {(r[0], r[1]): r[2:] for r in rows}


def staging_run(settings: DbSettings) -> int:
    return query(settings, "SELECT MAX(load_run_id) FROM stg.employment;")[0][0]


def reject(settings: DbSettings, table: str, source_rows: list[int]) -> None:
    run = staging_run(settings)
    for row in source_rows:
        query(settings, "INSERT INTO etl.rejected_records (load_run_id, table_name, source_row, rule_code, reason) "
                        "VALUES (?, ?, ?, 'TEST', N'integration test');", run, table, row)


def clear_rejections(settings: DbSettings) -> None:
    query(settings, "DELETE FROM etl.rejected_records WHERE rule_code = 'TEST';")


@pytest.fixture(scope="module")
def db() -> DbSettings:
    base = load_settings()
    settings = base.with_database(os.environ.get("MSSQL_TEST_DATABASE", "HRPayrollDW_test"))
    assert settings.database != base.database, "integration tests must not run on the working database"
    setup_database(settings, recreate=True, log=quiet)
    return settings


@pytest.fixture(scope="module")
def history(db, tmp_path_factory):
    """Load the three extracts in order; keep the files, the change counts and the dimension after each run."""
    cfg = load_config("ci")
    runs = {}
    for label, through in EXTRACTS:
        out = tmp_path_factory.mktemp(label)
        _, exported, ground = produce(cfg, through, clean=True)
        export(exported, out)
        run_staging_load(db, out, log=quiet)
        changes = {c.table: c for c in load_dimensions(db, log=quiet)}
        runs[label] = {"dir": out, "changes": changes, "versions": employee_versions(db), "ground": ground}
    return runs


def test_final_dimension_equals_source_history(db, history):
    source = csv_rows(history["final"]["dir"] / "employment.csv")
    rows = query(db, """
        SELECT e.employee_id, e.valid_from, e.valid_to, d.department_id, p.position_id, l.location_id,
               c.contract_type_code, e.fte, e.change_reason
        FROM dwh.DimEmployee e
        JOIN dwh.DimDepartment d ON d.department_key = e.department_key
        JOIN dwh.DimPosition p ON p.position_key = e.position_key
        JOIN dwh.DimLocation l ON l.location_key = e.location_key
        JOIN dwh.DimContractType c ON c.contract_type_key = e.contract_type_key
        WHERE e.employee_key <> -1;""")
    actual = {(r[0], r[1].isoformat()): (r[2], *r[3:7], float(r[7]), r[8]) for r in rows}
    expected = {
        (s["employee_id"], s["valid_from"]): (
            date.fromisoformat(s["valid_to"]) if s["valid_to"] else OPEN_END,
            s["department_id"], s["position_id"], s["location_id"], s["contract_type"], float(s["fte"]),
            s["change_reason"],
        )
        for s in source
    }
    assert actual == expected


def test_type1_dimensions_match_files(db, history):
    files = history["final"]["dir"]
    for table, dim in [("locations", "DimLocation"), ("departments", "DimDepartment"), ("positions", "DimPosition")]:
        key = {"DimLocation": "location_key", "DimDepartment": "department_key", "DimPosition": "position_key"}[dim]
        count = query(db, f"SELECT COUNT(*) FROM dwh.{dim} WHERE {key} <> -1;")[0][0]
        assert count == len(csv_rows(files / f"{table}.csv")), dim
    calendar = csv_rows(files / "calendar.csv")
    assert query(db, "SELECT COUNT(*), SUM(CAST(is_working_day AS INT)) FROM dwh.DimDate;")[0] == (
        len(calendar), sum(int(r["is_working_day"]) for r in calendar))
    # Official norms tested in stage 2: 251 working days in 2024, 249 in 2025.
    assert query(db, "SELECT [year], SUM(CAST(is_working_day AS INT)) FROM dwh.DimDate GROUP BY [year] "
                     "ORDER BY [year];") == [(2024, 251), (2025, 249)]


def test_history_is_contiguous_with_one_current_version(db, history):
    assert query(db, """
        SELECT COUNT(*) FROM (
            SELECT valid_from, LAG(valid_to) OVER (PARTITION BY employee_id ORDER BY valid_from) AS prev_to
            FROM dwh.DimEmployee WHERE employee_key <> -1) x
        WHERE prev_to IS NOT NULL AND DATEDIFF(DAY, prev_to, valid_from) <> 1;""")[0][0] == 0
    employees, current = query(db, "SELECT COUNT(DISTINCT employee_id), SUM(CAST(is_current AS INT)) "
                                    "FROM dwh.DimEmployee WHERE employee_key <> -1;")[0]
    assert employees == current == len(csv_rows(history["final"]["dir"] / "employees.csv"))


def test_check_script_reports_no_failures(db, history):
    script = (REPO_ROOT / "sql" / "warehouse" / "check_dimensions.sql").read_text(encoding="utf-8")
    with connection(db, admin=True, autocommit=True) as conn:
        checks = [tuple(row) for row in conn.execute(script).fetchall()]
    assert len(checks) == 8
    assert [name for name, failures in checks if failures != 0] == []


def test_surrogate_keys_never_change(history):
    for earlier, later in [("e1", "e2"), ("e2", "final")]:
        before, after = history[earlier]["versions"], history[later]["versions"]
        assert set(before) <= set(after)  # no version disappears between clean extracts
        assert all(before[k][0] == after[k][0] for k in before), f"keys changed between {earlier} and {later}"


def test_open_versions_are_closed_in_place(history):
    before, after = history["e2"]["versions"], history["final"]["versions"]
    closed = [k for k in before if before[k][1] == OPEN_END and after[k][1] != OPEN_END]
    assert closed, "the scenario must close at least one open version"
    assert history["final"]["changes"]["DimEmployee"].updated >= len(closed)
    assert all(after[k][0] == before[k][0] for k in closed)


def test_retroactive_correction_overwrites_the_version(history):
    log = history["final"]["ground"]["corrections_log"]
    corrected = log[(log["file"] == "employment") & (log["first_modified_at"] <= date(2024, 1, 15))
                    & (log["corrected_modified_at"] > date(2024, 1, 15))]
    assert len(corrected) >= 1
    for record_key in corrected["record_key"]:
        employee_id, valid_from = record_key.split("|")
        key = (employee_id, date.fromisoformat(valid_from))
        first, last = history["e1"]["versions"][key], history["final"]["versions"][key]
        assert (first[3], last[3]) == ("FIXED_TERM", "PERMANENT")  # index 3 = contract code
        assert first[0] == last[0]  # same surrogate key: a correction, not a new version


def test_reorganization_s06_creates_customer_success_versions(db, history):
    rows = query(db, """
        SELECT cur.department_code, prev.department_code
        FROM dwh.DimEmployee e
        JOIN dwh.DimDepartment cur ON cur.department_key = e.department_key
        JOIN dwh.DimEmployee p ON p.employee_id = e.employee_id AND p.version_number = e.version_number - 1
        JOIN dwh.DimDepartment prev ON prev.department_key = p.department_key
        WHERE e.valid_from = '2024-07-01' AND e.change_reason = 'REORGANIZATION';""")
    expected = sum(1 for r in csv_rows(history["final"]["dir"] / "employment.csv")
                   if r["valid_from"] == "2024-07-01" and r["change_reason"] == "REORGANIZATION")
    assert len(rows) == expected > 0
    assert {cur for cur, _ in rows} == {"CSU"} and {prev for _, prev in rows} <= {"SAL", "CSP"}


def test_second_run_changes_nothing(db, history):
    before = employee_versions(db)
    changes = load_dimensions(db, log=quiet)
    assert all((c.inserted, c.updated, c.deleted) == (0, 0, 0) for c in changes), changes
    assert employee_versions(db) == before


def test_vanished_version_is_deleted_and_comes_back_with_a_new_key(db, history):
    # The open version of an employee with several versions disappears (e.g. rejected in a later run).
    victim = query(db, """
        SELECT TOP (1) s.source_row, s.employee_id, s.valid_from
        FROM stg.v_employment s
        WHERE s.valid_to IS NULL
          AND (SELECT COUNT(*) FROM stg.v_employment o WHERE o.employee_id = s.employee_id) >= 2
        ORDER BY s.source_row;""")[0]
    old_key = employee_versions(db)[(victim[1], victim[2])][0]
    try:
        reject(db, "employment", [victim[0]])
        changes = {c.table: c for c in load_dimensions(db, log=quiet)}["DimEmployee"]
        assert (changes.deleted, changes.inserted) == (1, 0) and changes.updated >= 1  # previous version -> current
        assert (victim[1], victim[2]) not in employee_versions(db)
    finally:
        clear_rejections(db)
    changes = {c.table: c for c in load_dimensions(db, log=quiet)}["DimEmployee"]
    assert (changes.deleted, changes.inserted) == (0, 1)
    assert employee_versions(db)[(victim[1], victim[2])][0] != old_key


def test_gap_in_history_stops_the_load(db, history):
    middle = query(db, """
        SELECT TOP (1) s.source_row FROM stg.v_employment s
        WHERE s.valid_from > (SELECT MIN(o.valid_from) FROM stg.v_employment o WHERE o.employee_id = s.employee_id)
          AND s.valid_from < (SELECT MAX(o.valid_from) FROM stg.v_employment o WHERE o.employee_id = s.employee_id)
        ORDER BY s.source_row;""")
    assert middle, "the scenario needs an employee with at least three versions"
    before = employee_versions(db)
    try:
        reject(db, "employment", [middle[0][0]])
        with pytest.raises(pyodbc.Error, match="gap"):
            load_dimensions(db, log=quiet)
        assert employee_versions(db) == before  # nothing loaded partially
    finally:
        clear_rejections(db)


def test_unconvertible_values_stop_the_load(db, history):
    """data/sample contains defects (e.g. D05 'not a date'). Without rejections the guard must stop the load."""
    before = employee_versions(db)
    try:
        run_staging_load(db, REPO_ROOT / "data" / "sample", log=quiet)
        with pytest.raises(pyodbc.Error, match="cannot be converted"):
            load_dimensions(db, log=quiet)
        assert employee_versions(db) == before
    finally:
        run_staging_load(db, history["final"]["dir"], log=quiet)
        load_dimensions(db, log=quiet)


@pytest.mark.parametrize(
    "statement",
    [
        "SELECT TOP (1) * FROM dwh.DimEmployee;",
        "UPDATE dwh.DimEmployee SET fte = 1;",
        "DELETE FROM dwh.DimDate;",
        "TRUNCATE TABLE dwh.DimPosition;",
    ],
)
def test_etl_login_reaches_dwh_only_through_procedures(db, history, statement):
    with connection(db, autocommit=True) as conn, pytest.raises(pyodbc.Error):
        conn.execute(statement)
