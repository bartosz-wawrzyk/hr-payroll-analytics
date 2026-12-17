"""Stage 3.4 against SQL Server: reporting views and the read-only report login. Run with: pytest -m integration"""

import os
from datetime import date, timedelta
from decimal import Decimal

import pandas as pd
import pyodbc
import pytest

from src.etl.db import connection
from src.etl.load_staging import run_staging_load
from src.etl.load_warehouse import run_load
from src.etl.settings import REPO_ROOT, DbSettings, load_settings
from src.etl.setup_db import setup_database
from src.generator.cli import export, produce
from src.generator.config import load_config

pytestmark = pytest.mark.integration

CFG = load_config("ci")
VIEWS = ["Calendar", "Employee", "Department", "Position", "Location", "ContractType", "AbsenceType", "Payroll",
         "Employment", "Attendance", "Absence", "Termination", "Budget", "UnbudgetedCost", "LoadParameters"]


def quiet(_: str) -> None:
    pass


def query(settings: DbSettings, sql: str, *params, **login) -> list[tuple]:
    with connection(settings, autocommit=True, **login) as conn:
        cursor = conn.execute(sql, *params)
        return [tuple(row) for row in cursor.fetchall()] if cursor.description else []


@pytest.fixture(scope="module")
def loaded(tmp_path_factory):
    base = load_settings()
    settings = base.with_database(os.environ.get("MSSQL_TEST_DATABASE", "HRPayrollDW_test"))
    assert settings.database != base.database, "integration tests must not run on the working database"
    setup_database(settings, recreate=True, log=quiet)
    source = tmp_path_factory.mktemp("ci")
    tables = produce(CFG, None, clean=True)[1]
    export(tables, source)
    run_staging_load(settings, source, log=quiet)
    run_load(settings, "all", CFG.cutoff_date, log=quiet)
    return settings, tables


@pytest.mark.parametrize("view", VIEWS)
def test_report_login_reads_every_view(loaded, view):
    settings, _ = loaded
    assert query(settings, f"SELECT TOP (1) * FROM rpt.[{view}];", report=True)


@pytest.mark.parametrize(
    "statement",
    [
        "SELECT TOP (1) * FROM dwh.FactPayroll;",
        "SELECT TOP (1) * FROM dwh.DimEmployee;",
        "SELECT TOP (1) * FROM stg.employees;",
        "SELECT TOP (1) * FROM etl.run_log;",
        "EXEC dwh.usp_load_warehouse;",
        "DELETE FROM rpt.Budget;",
        "CREATE VIEW rpt.Intruder AS SELECT 1 AS x;",
    ],
)
def test_report_login_cannot_reach_anything_else(loaded, statement):
    settings, _ = loaded
    with connection(settings, autocommit=True, report=True) as conn, pytest.raises(pyodbc.Error):
        conn.execute(statement)


def test_etl_login_cannot_read_reports(loaded):
    settings, _ = loaded
    with connection(settings, autocommit=True) as conn, pytest.raises(pyodbc.Error):
        conn.execute("SELECT TOP (1) * FROM rpt.Payroll;")


def test_check_script_reports_no_failures(loaded):
    settings, _ = loaded
    script = (REPO_ROOT / "sql" / "warehouse" / "check_rpt.sql").read_text(encoding="utf-8")
    with connection(settings, admin=True, autocommit=True) as conn:
        checks = [tuple(row) for row in conn.execute(script).fetchall()]
    assert len(checks) == 8
    assert [name for name, failures in checks if failures != 0] == []


def test_load_parameters_are_visible_to_reports(loaded):
    settings, _ = loaded
    cutoff = CFG.cutoff_date
    assert query(settings, "SELECT data_cutoff_date, cutoff_month_key, employer_contribution_rate "
                           "FROM rpt.LoadParameters;", report=True) == [
        (cutoff, cutoff.year * 10000 + cutoff.month * 100 + 1, Decimal("0.204800"))]


@pytest.mark.parametrize(
    ("function", "values", "expected"),
    [
        ("dwh.itvf_age_band", [24, 25, 34, 35, 44, 45, 54, 55],
         ["< 25", "25-34", "25-34", "35-44", "35-44", "45-54", "45-54", "55+"]),
        ("dwh.itvf_tenure_band", [11, 12, 35, 36, 59, 60, 119, 120],
         ["< 1 year", "1-3 years", "1-3 years", "3-5 years", "3-5 years", "5-10 years", "5-10 years", "10+ years"]),
    ],
)
def test_band_boundaries(loaded, function, values, expected):
    settings, _ = loaded
    actual = [query(settings, f"SELECT * FROM {function}(?);", v, admin=True)[0][0] for v in values]
    assert actual == expected


def test_unbudgeted_cost_lists_actual_cells_without_budget(loaded):
    """Rule B4, computed independently: department/location of the version valid in the paid month."""
    settings, tables = loaded
    employment = tables["employment"].copy()
    employment["end"] = [d if d is not None and not pd.isna(d) else date(9999, 12, 31) for d in employment["valid_to"]]
    paid = tables["payroll"].merge(employment, on="employee_id")
    paid["month_end"] = [(m.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
                         for m in paid["pay_month"]]
    paid = paid[(paid["valid_from"] <= paid["month_end"]) & (paid["end"] >= paid["pay_month"])]
    paid = paid.sort_values("valid_from").groupby(["employee_id", "pay_month"]).tail(1)
    actual = set(zip(paid["department_id"], paid["location_id"], paid["pay_month"], strict=True))
    budget = set(zip(tables["budget"]["department_id"], tables["budget"]["location_id"],
                     tables["budget"]["budget_month"], strict=True))
    expected = len(actual - budget)
    assert expected > 0, "the ci scenario has cost cells without budget"
    assert query(settings, "SELECT COUNT(*) FROM rpt.UnbudgetedCost;", report=True)[0][0] == expected
