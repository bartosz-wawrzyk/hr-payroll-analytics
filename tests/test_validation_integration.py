"""Stage 4.1 against SQL Server: staging with defects -> validation -> warehouse. Run with: pytest -m integration

Expected contents of the warehouse are derived from the clean generator tables and the defect log, not from the
validation code.
"""

import os
from dataclasses import replace
from decimal import Decimal

import pyodbc
import pytest

from src.etl.db import connection
from src.etl.load_staging import run_staging_load
from src.etl.load_warehouse import run_load
from src.etl.settings import REPO_ROOT, DbSettings, load_settings
from src.etl.setup_db import setup_database
from src.generator.cli import export, produce
from src.generator.config import load_config
from src.validation.validate_staging import ValidationError, read_quality_config, run_validation

pytestmark = pytest.mark.integration

CFG = load_config("ci")


def quiet(_: str) -> None:
    pass


def query(settings: DbSettings, sql: str, *params) -> list[tuple]:
    with connection(settings, admin=True, autocommit=True) as conn:
        return [tuple(row) for row in conn.execute(sql, *params).fetchall()]


def stored(settings: DbSettings, run_id: int) -> dict[tuple[str, str], int]:
    rows = query(settings, "SELECT table_name, rule_code, COUNT(*) FROM etl.rejected_records "
                           "WHERE load_run_id = ? GROUP BY table_name, rule_code;", run_id)
    return {(table, code): count for table, code, count in rows}


@pytest.fixture(scope="module")
def db() -> DbSettings:
    base = load_settings()
    settings = base.with_database(os.environ.get("MSSQL_TEST_DATABASE", "HRPayrollDW_test"))
    assert settings.database != base.database, "integration tests must not run on the working database"
    setup_database(settings, recreate=True, log=quiet)
    return settings


@pytest.fixture(scope="module")
def loaded(db, tmp_path_factory):
    out = tmp_path_factory.mktemp("defects")
    generated, exported, ground = produce(CFG, None, clean=False)
    export(exported, out)
    run_staging_load(db, out, log=quiet)
    result = run_validation(db, log=quiet)
    run_load(db, "all", CFG.cutoff_date, log=quiet)
    log = ground["defect_log"]
    in_file = log["file"].eq("employees") | log["file"].eq("employment")
    keys = log.loc[in_file & log["defect_code"].ne("D01"), "record_key"]
    return {"result": result, "clean": generated.tables, "log": log, "dir": out,
            "excluded": set(keys.str.split("|").str[0])}


def surviving(loaded, table: str, keys: list[str]):
    """Clean rows without a defect of their own and without excluded employees."""
    log, frame = loaded["log"], loaded["clean"][table]
    # D01 keeps the original row; D11 and D13 are additional rows.
    bad = set(log.loc[log["file"].eq(table) & ~log["defect_code"].isin(["D01", "D11", "D13"]), "record_key"])
    record = frame[keys].astype(str).agg("|".join, axis=1)
    return frame[~record.isin(bad) & ~frame["employee_id"].isin(loaded["excluded"])]


def test_stored_rejections_match_the_result(db, loaded):
    result = loaded["result"]
    expected = result.rejections.groupby(["table_name", "rule_code"]).size().to_dict()
    assert stored(db, result.run_id) == expected
    unexplained = query(db, "SELECT COUNT(*) FROM etl.rejected_records "
                            "WHERE (rule_code = 'C01' AND row_payload IS NOT NULL) "
                            "OR (rule_code <> 'C01' AND ISNULL(ISJSON(row_payload), 0) <> 1);")
    assert unexplained == [(0,)]


def test_warehouse_holds_exactly_the_valid_records(db, loaded):
    pay = surviving(loaded, "payroll", ["employee_id", "pay_month"])
    gross = sum(Decimal(str(g)).quantize(Decimal("0.01")) for g in pay["gross_total"])
    assert query(db, "SELECT COUNT(*), SUM(gross_total) FROM dwh.FactPayroll;") == [(len(pay), gross)]
    att = surviving(loaded, "attendance", ["employee_id", "work_date"])
    hours = Decimal(str(att["regular_hours"].sum() + att["overtime_hours"].sum()))
    assert query(db, "SELECT COUNT(*), SUM(regular_hours + overtime_hours) FROM dwh.FactAttendance;") \
        == [(len(att), hours)]
    absences = surviving(loaded, "absences", ["absence_id"])
    assert query(db, "SELECT COUNT(DISTINCT absence_id) FROM dwh.FactAbsence;") == [(len(absences),)]
    terms = surviving(loaded, "terminations", ["employee_id"])
    assert query(db, "SELECT COUNT(*) FROM dwh.FactTermination;") == [(len(terms),)]
    ids = {row[0] for row in query(db, "SELECT employee_id FROM dwh.DimEmployee WHERE employee_key <> -1;")}
    assert ids == set(loaded["clean"]["employees"]["employee_id"]) - loaded["excluded"]


@pytest.mark.parametrize("script", ["check_dimensions.sql", "check_facts.sql", "check_rpt.sql"])
def test_check_scripts_report_no_failures(db, loaded, script):
    checks = query(db, (REPO_ROOT / "sql" / "warehouse" / script).read_text(encoding="utf-8"))
    assert checks and [row for row in checks if row[1] != 0] == []


def test_repeated_validation_replaces_its_own_result(db, loaded):
    run_id = loaded["result"].run_id
    before = stored(db, run_id)
    assert run_validation(db, log=quiet).run_id == run_id
    assert stored(db, run_id) == before
    assert all((c.inserted, c.updated, c.deleted) == (0, 0, 0)
               for c in run_load(db, "all", CFG.cutoff_date, log=quiet))


def test_quality_gate_stops_but_keeps_the_rejections(db, loaded):
    run_id = loaded["result"].run_id
    before = stored(db, run_id)
    strict = replace(read_quality_config(), max_rejected_share=0.0)
    with pytest.raises(ValidationError, match="rejected share above"):
        run_validation(db, log=quiet, config=strict)
    assert stored(db, run_id) == before


def test_rejections_of_earlier_batches_are_kept(db, loaded):
    first = loaded["result"].run_id
    before = stored(db, first)
    run_staging_load(db, loaded["dir"], log=quiet)
    second = run_validation(db, log=quiet).run_id
    assert second > first and stored(db, second) == before and stored(db, first) == before
    with connection(db, autocommit=True) as conn:
        with pytest.raises(pyodbc.Error, match="not in staging"):
            conn.execute("EXEC etl.usp_clear_rejected_records @load_run_id = ?;", first)
        with pytest.raises(pyodbc.Error):
            conn.execute("DELETE FROM etl.rejected_records;")
