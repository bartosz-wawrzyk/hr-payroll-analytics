"""Stage 3.1 against a running SQL Server (docker compose up -d). Not part of the default run:

    pytest -m integration

Uses a separate database (MSSQL_TEST_DATABASE, default HRPayrollDW_test), dropped and created by the fixture,
so the working database is never touched.
"""

import csv
import os
import shutil
from pathlib import Path

import pyodbc
import pytest

from src.etl.db import connection
from src.etl.load_staging import run_staging_load
from src.etl.settings import REPO_ROOT, DbSettings, load_settings
from src.etl.setup_db import setup_database
from src.etl.staging import StagingError, file_sha256

pytestmark = pytest.mark.integration

SAMPLE = REPO_ROOT / "data" / "sample"
TABLES = sorted(p.stem for p in SAMPLE.glob("*.csv"))


def quiet(_: str) -> None:
    pass


def csv_rows(path: Path) -> list[list[str]]:
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.reader(handle))[1:]


def query(settings: DbSettings, sql: str, *params) -> list[tuple]:
    with connection(settings, admin=True, autocommit=True) as conn:
        return [tuple(row) for row in conn.execute(sql, *params).fetchall()]


def run_ids_in_staging(settings: DbSettings) -> dict[str, set[int]]:
    return {
        table: {row[0] for row in query(settings, f"SELECT DISTINCT load_run_id FROM stg.[{table}];")}
        for table in TABLES
    }


@pytest.fixture(scope="module")
def db() -> DbSettings:
    base = load_settings()
    settings = base.with_database(os.environ.get("MSSQL_TEST_DATABASE", "HRPayrollDW_test"))
    assert settings.database != base.database, "integration tests must not run on the working database"
    setup_database(settings, recreate=True, log=quiet)
    return settings


def test_setup_creates_layers_and_is_idempotent(db):
    setup_database(db, log=quiet)  # second run on an existing database must not fail
    schemas = {row[0] for row in query(db, "SELECT name FROM sys.schemas WHERE name IN ('stg','etl','dwh','rpt');")}
    assert schemas == {"stg", "etl", "dwh", "rpt"}
    staging = {row[0] for row in query(db, "SELECT name FROM sys.tables WHERE schema_id = SCHEMA_ID('stg');")}
    assert sorted(staging) == TABLES
    options = query(db, "SELECT recovery_model_desc, is_read_committed_snapshot_on FROM sys.databases "
                        "WHERE name = DB_NAME();")
    assert options == [("SIMPLE", True)]


def test_sample_load_reconciles_with_files(db):
    run_id, results = run_staging_load(db, SAMPLE, log=quiet)
    assert sorted(result.table for result in results) == TABLES
    for table in TABLES:
        path = SAMPLE / f"{table}.csv"
        assert query(db, f"SELECT COUNT_BIG(*) FROM stg.[{table}];")[0][0] == len(csv_rows(path))
        logged = query(
            db, "SELECT file_sha256, rows_in_file FROM etl.stg_load_log WHERE run_id = ? AND table_name = ?;",
            run_id, table,
        )
        assert logged == [(file_sha256(path), len(csv_rows(path)))]
    total = sum(len(csv_rows(SAMPLE / f"{table}.csv")) for table in TABLES)
    status = query(
        db, "SELECT status, rows_read, rows_loaded, error_message FROM etl.run_log WHERE run_id = ?;", run_id
    )
    assert status == [("SUCCEEDED", total, total, None)]


def test_values_are_loaded_as_delivered(db):
    run_staging_load(db, SAMPLE, log=quiet)
    employment = csv_rows(SAMPLE / "employment.csv")
    empty_valid_to = sum(1 for row in employment if row[2] == "")
    assert query(db, "SELECT COUNT(*) FROM stg.employment WHERE valid_to IS NULL;")[0][0] == empty_valid_to
    assert query(db, "SELECT COUNT(*) FROM stg.employment WHERE valid_to = N'';")[0][0] == 0
    # First data row, field by field, exactly as in the file
    first = query(db, "SELECT employee_id, valid_from, fte FROM stg.employment WHERE source_row = 1;")[0]
    assert first == (employment[0][0], employment[0][1], employment[0][7])
    # Polish characters survive (NVARCHAR, UTF-8 file)
    cities = {row[1] for row in csv_rows(SAMPLE / "locations.csv")}
    assert {row[0] for row in query(db, "SELECT city FROM stg.locations;")} == cities


def test_reload_replaces_content_without_duplicates(db):
    first, _ = run_staging_load(db, SAMPLE, log=quiet)
    second, _ = run_staging_load(db, SAMPLE, log=quiet)
    assert second > first
    assert all(ids == {second} for ids in run_ids_in_staging(db).values())
    assert query(db, "SELECT COUNT_BIG(*) FROM stg.attendance;")[0][0] == len(csv_rows(SAMPLE / "attendance.csv"))


def test_failed_load_rolls_back_and_is_logged(db, tmp_path):
    good, _ = run_staging_load(db, SAMPLE, log=quiet)
    broken = tmp_path / "broken"
    shutil.copytree(SAMPLE, broken)
    # payroll is loaded after absences, attendance, ... employment: those tables were already replaced in the
    # transaction when the error happens, so this proves the rollback covers all files.
    payroll = broken / "payroll.csv"
    payroll.write_text(payroll.read_text(encoding="utf-8").replace("gross_total", "gross", 1), encoding="utf-8")

    with pytest.raises(StagingError, match="payroll.csv"):
        run_staging_load(db, broken, log=quiet)

    failed = query(db, "SELECT TOP (1) run_id, status, error_message FROM etl.run_log ORDER BY run_id DESC;")[0]
    assert failed[1] == "FAILED" and "payroll.csv" in failed[2]
    assert all(ids == {good} for ids in run_ids_in_staging(db).values())
    assert query(db, "SELECT COUNT(*) FROM etl.stg_load_log WHERE run_id = ?;", failed[0])[0][0] == 0


def test_missing_file_fails(db, tmp_path):
    incomplete = tmp_path / "incomplete"
    shutil.copytree(SAMPLE, incomplete)
    (incomplete / "budget.csv").unlink()
    with pytest.raises(StagingError, match="budget.csv"):
        run_staging_load(db, incomplete, log=quiet)


@pytest.mark.parametrize(
    "statement",
    [
        "CREATE TABLE stg.intruder (id INT);",
        "TRUNCATE TABLE stg.locations;",
        "DELETE FROM etl.run_log;",
        "DROP TABLE stg.locations;",
        "EXEC etl.usp_truncate_staging_table @table_name = N'run_log';",  # not a stg table
        "EXEC etl.usp_truncate_staging_table @table_name = N'locations; DROP TABLE stg.calendar';",
    ],
)
def test_etl_login_has_least_privilege(db, statement):
    with connection(db, autocommit=True) as conn, pytest.raises(pyodbc.Error):
        conn.execute(statement)
    assert sorted(row[0] for row in query(db, "SELECT name FROM sys.tables WHERE schema_id = SCHEMA_ID('stg');")) \
        == TABLES
