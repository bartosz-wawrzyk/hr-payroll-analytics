"""Stage 3.1 without a database: script handling, settings, staging DDL vs source files, CSV reading rules."""

import csv
import re
from pathlib import Path

import pytest

from src.etl.db import ScriptError, render, split_batches
from src.etl.settings import REPO_ROOT, DbSettings, SettingsError, validate_identifier
from src.etl.setup_db import schema_scripts
from src.etl.staging import MAX_TEXT_LENGTH, TECHNICAL_COLUMNS, StagingError, read_rows

SAMPLE = REPO_ROOT / "data" / "sample"
STAGING_DDL = REPO_ROOT / "sql" / "schema" / "050_staging.sql"
SOURCE_FILES = sorted(p.stem for p in SAMPLE.glob("*.csv"))


def ddl_layout() -> dict[str, list[str]]:
    """Parse 050_staging.sql into {table: all columns} (simple regex, the file has a fixed format)."""
    layout = {}
    for table, body in re.findall(r"CREATE TABLE stg\.(\w+)\s*\((.*?)\n\);", STAGING_DDL.read_text(), re.S):
        layout[table] = re.findall(r"^\s{4}(\w+)\s+(?:INT|NVARCHAR)", body, re.M)
    return layout


def write(tmp_path: Path, text: str, name: str = "t.csv") -> Path:
    path = tmp_path / name
    path.write_bytes(text.encode("utf-8"))
    return path


def all_rows(path: Path, columns: list[str], chunk_rows: int = 1000) -> list[tuple]:
    return [row for chunk in read_rows(path, columns, chunk_rows) for row in chunk]


# --- scripts ---------------------------------------------------------------------------------------------------

def test_split_batches_on_go_lines_only():
    sql = "SELECT 1;\nGO\n  go  -- comment\nSELECT 2;\nGOTO label;\nSELECT 'GO';\nGO"
    assert split_batches(sql) == ["SELECT 1;", "SELECT 2;\nGOTO label;\nSELECT 'GO';"]


def test_go_with_count_is_rejected():
    with pytest.raises(ScriptError):
        split_batches("SELECT 1;\nGO 5\n")


def test_render_replaces_known_and_rejects_unknown_variables():
    assert render("CREATE USER [$(ETL_USER)];", {"ETL_USER": "hr_etl"}) == "CREATE USER [hr_etl];"
    with pytest.raises(ScriptError, match="OTHER"):
        render("$(ETL_USER) $(OTHER)", {"ETL_USER": "x"})


def test_scripts_run_tables_first_then_procedures_each_in_numbered_order():
    scripts = schema_scripts()
    folders = [p.parent.name for p in scripts]
    assert folders == sorted(folders, key=["schema", "procedures", "indexes"].index)  # tables, procedures, indexes
    assert all("experiments" not in p.parts for p in scripts)
    for folder in ("schema", "procedures", "indexes"):
        names = [p.name for p in scripts if p.parent.name == folder]
        assert names == sorted(names)
    for script in scripts:
        variables = {"ETL_USER": "hr_etl", "REPORT_USER": "hr_report"}
        assert split_batches(render(script.read_text(encoding="utf-8"), variables))


# --- settings --------------------------------------------------------------------------------------------------

def settings(**overrides) -> DbSettings:
    values = dict(host="localhost", port=1433, database="HRPayrollDW", driver="ODBC Driver 18 for SQL Server",
                  trust_server_certificate=True, etl_user="hr_etl", etl_password="a;b}c=d", sa_password="")
    return DbSettings(**{**values, **overrides})


def test_connection_string_quotes_password_and_never_shows_it_in_repr():
    s = settings()
    assert "PWD={a;b}}c=d}" in s.connection_string(admin=False)
    assert "a;b" not in repr(s)


def test_three_logins_have_their_own_credentials():
    s = settings(sa_password="admin", report_password="viewer")
    assert "UID=sa;" in s.connection_string(admin=True)
    assert "UID=hr_report;PWD={viewer}" in s.connection_string(admin=False, report=True)
    assert "UID=hr_etl;" in s.connection_string(admin=False)
    assert "viewer" not in repr(s)
    with pytest.raises(SettingsError):
        s.connection_string(admin=True, report=True)


def test_empty_admin_password_is_an_error():
    with pytest.raises(SettingsError):
        settings().connection_string(admin=True)


@pytest.mark.parametrize("bad", ["", "1abc", "a-b", "a]b", "x" * 129, "db; DROP"])
def test_identifiers_are_validated(bad):
    with pytest.raises(SettingsError):
        validate_identifier(bad, "name")


# --- staging layout --------------------------------------------------------------------------------------------

def test_staging_ddl_has_one_table_per_source_file():
    assert sorted(ddl_layout()) == SOURCE_FILES and len(SOURCE_FILES) == 12


@pytest.mark.parametrize("table", SOURCE_FILES)
def test_staging_columns_equal_csv_header(table):
    with (SAMPLE / f"{table}.csv").open(encoding="utf-8", newline="") as handle:
        header = next(csv.reader(handle))
    columns = ddl_layout()[table]
    assert tuple(columns[:2]) == TECHNICAL_COLUMNS
    assert columns[2:] == header


def view_definitions() -> dict[str, str]:
    text = (REPO_ROOT / "sql" / "schema" / "070_staging_views.sql").read_text()
    return dict(re.findall(r"CREATE OR ALTER VIEW stg\.v_(\w+)\n(.*?)\nGO", text, re.S))


def test_every_staging_table_has_one_typed_view():
    assert sorted(view_definitions()) == SOURCE_FILES


@pytest.mark.parametrize("table", SOURCE_FILES)
def test_typed_view_converts_every_column_and_excludes_rejects(table):
    body = view_definitions()[table]
    assert f"FROM stg.{table} AS s" in body
    assert f"r.table_name = N'{table}'" in body  # reject filter points at its own table
    for column in ddl_layout()[table][2:]:
        name = f"[{column}]" if column in {"date", "year", "month", "quarter"} else column
        assert f"t.{name}," in body, f"{column} not exposed"
        assert f"(s.{name} IS NOT NULL AND t.{name} IS NULL)" in body, f"{column} not checked for type errors"
        assert re.search(rf"^\s+{re.escape(name)}\s+= ", body, re.M), f"{column} not converted"


# --- reading rules ---------------------------------------------------------------------------------------------

def test_rows_are_numbered_empty_is_null_text_is_untouched(tmp_path):
    path = write(tmp_path, 'a,b,c\n1,,x\n2, y ,"q,1"\n3,"multi\nline",not a date\n')
    assert all_rows(path, ["a", "b", "c"], chunk_rows=2) == [
        (1, "1", None, "x"),
        (2, "2", " y ", "q,1"),
        (3, "3", "multi\nline", "not a date"),
    ]


def test_chunks_respect_chunk_size(tmp_path):
    path = write(tmp_path, "a\n" + "".join(f"{i}\n" for i in range(5)))
    assert [len(chunk) for chunk in read_rows(path, ["a"], chunk_rows=2)] == [2, 2, 1]


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("a,c\n1,2\n", "header does not match"),
        ("b,a\n1,2\n", "header does not match"),
        ("a,b\n1,2\n3\n", "line 3: 1 fields"),
        ("a,b\n1,2\n\n", "0 fields"),  # a blank line is not silently skipped
        ("a,b\n1,2,3\n", "3 fields"),
        ("", "empty"),
        ("a,b\n1," + "x" * (MAX_TEXT_LENGTH + 1) + "\n", f"staging allows {MAX_TEXT_LENGTH}"),
    ],
)
def test_structural_problems_fail_the_file(tmp_path, content, message):
    with pytest.raises(StagingError, match=message):
        all_rows(write(tmp_path, content), ["a", "b"])


def test_bom_and_invalid_utf8_fail(tmp_path):
    (tmp_path / "bom.csv").write_bytes(b"\xef\xbb\xbfa\n1\n")
    (tmp_path / "bad.csv").write_bytes(b"a\n\xff\xfe\n")
    with pytest.raises(StagingError, match="BOM"):
        all_rows(tmp_path / "bom.csv", ["a"])
    with pytest.raises(StagingError):
        all_rows(tmp_path / "bad.csv", ["a"])


@pytest.mark.parametrize("table", SOURCE_FILES)
def test_every_sample_row_is_read(table):
    path = SAMPLE / f"{table}.csv"
    with path.open(encoding="utf-8", newline="") as handle:
        expected = sum(1 for _ in csv.reader(handle)) - 1
    rows = all_rows(path, ddl_layout()[table][2:], chunk_rows=5000)
    assert len(rows) == expected
    assert [row[0] for row in rows] == list(range(1, expected + 1))


def test_injected_bad_dates_reach_staging_unchanged():
    log = list(csv.DictReader((SAMPLE / "ground_truth" / "defect_log.csv").open(encoding="utf-8")))
    d05 = [entry for entry in log if entry["defect_code"] == "D05"]
    assert d05
    for file in {entry["file"] for entry in d05}:
        columns = ddl_layout()[file][2:]
        values = {value for row in all_rows(SAMPLE / f"{file}.csv", columns) for value in row[1:]}
        assert {entry["injected_value"] for entry in d05 if entry["file"] == file} <= values


# --- reporting layer -------------------------------------------------------------------------------------------

def test_reporting_layer_has_one_view_per_table_and_hides_technical_and_personal_columns():
    text = (REPO_ROOT / "sql" / "schema" / "120_rpt_views.sql").read_text(encoding="utf-8")
    views = set(re.findall(r"CREATE OR ALTER VIEW rpt\.(\w+)", text))
    assert views == {"LoadParameters", "Calendar", "Employee", "Department", "Position", "Location", "ContractType",
                     "AbsenceType", "Payroll", "Employment", "Attendance", "Absence", "Termination", "Budget",
                     "UnbudgetedCost"}
    assert not re.search(r"\bdw_\w+", text)
    assert "birth_date" not in text
