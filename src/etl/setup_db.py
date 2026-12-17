"""Create or update the warehouse database. Uses the `sa` login; run once per environment and after DDL changes.

    python -m src.etl.setup_db                     # database from MSSQL_DATABASE
    python -m src.etl.setup_db --database HRPayrollDW_test
    python -m src.etl.setup_db --recreate          # drop the database first (all data is lost)

Steps: (1) create the database if missing, (2) create the ETL and report logins or reset their passwords to .env,
(3) run sql/schema/*.sql, sql/procedures/*.sql, then sql/indexes/*.sql, each in file-name order, inside the database
    (sql/indexes/experiments/ is not part of the setup).
Every step is idempotent.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pyodbc

from src.etl.db import ScriptError, connection, execute, run_script
from src.etl.settings import REPO_ROOT, DbSettings, SettingsError, load_settings

# Tables and views first, then procedures (they reference the tables), then analytic indexes.
# Order inside a folder = file name; subfolders are not included.
SCRIPT_DIRS = (REPO_ROOT / "sql" / "schema", REPO_ROOT / "sql" / "procedures", REPO_ROOT / "sql" / "indexes")

# Names and the password travel as parameters and are quoted by QUOTENAME inside SQL Server: no injection,
# no password in any script file. QUOTENAME returns NULL above 128 characters, hence the length check in Python.
_CREATE_DATABASE = """
SET NOCOUNT ON;
DECLARE @db SYSNAME = ?;
IF DB_ID(@db) IS NULL
BEGIN
    DECLARE @sql NVARCHAR(400) = N'CREATE DATABASE ' + QUOTENAME(@db) + N';';
    EXEC sys.sp_executesql @sql;
END;
"""

_DROP_DATABASE = """
SET NOCOUNT ON;
DECLARE @db SYSNAME = ?;
IF DB_ID(@db) IS NOT NULL
BEGIN
    DECLARE @sql NVARCHAR(400) =
        N'ALTER DATABASE ' + QUOTENAME(@db) + N' SET SINGLE_USER WITH ROLLBACK IMMEDIATE; '
        + N'DROP DATABASE ' + QUOTENAME(@db) + N';';
    EXEC sys.sp_executesql @sql;
END;
"""

_UPSERT_LOGIN = """
SET NOCOUNT ON;
DECLARE @login SYSNAME = ?, @password NVARCHAR(128) = ?;
DECLARE @sql NVARCHAR(600) =
    CASE WHEN SUSER_ID(@login) IS NULL THEN N'CREATE LOGIN ' ELSE N'ALTER LOGIN ' END
    + QUOTENAME(@login) + N' WITH PASSWORD = ' + QUOTENAME(@password, N'''')
    + CASE WHEN SUSER_ID(@login) IS NULL THEN N', CHECK_POLICY = ON' ELSE N'' END + N';';
EXEC sys.sp_executesql @sql;
"""


def schema_scripts(directories: tuple[Path, ...] = SCRIPT_DIRS) -> list[Path]:
    scripts = []
    for directory in directories:
        found = sorted(directory.glob("*.sql"))
        if not found:
            raise ScriptError(f"No *.sql files in {directory}")
        scripts.extend(found)
    return scripts


def setup_database(settings: DbSettings, *, recreate: bool = False, log=print) -> None:
    logins = [("MSSQL_ETL", settings.etl_user, settings.etl_password),
              ("MSSQL_REPORT", settings.report_user, settings.report_password)]
    for prefix, user, password in logins:
        if user.lower() == "sa":
            raise SettingsError(f"{prefix}_USER must not be sa: every application has its own least-privilege login")
        if not password:
            raise SettingsError(f"{prefix}_PASSWORD is not set (see .env.example)")
        if len(password) > 128:
            raise SettingsError(f"{prefix}_PASSWORD is longer than 128 characters")
    if settings.etl_user.lower() == settings.report_user.lower():
        raise SettingsError("MSSQL_ETL_USER and MSSQL_REPORT_USER must be different logins")

    with connection(settings, admin=True, database="master", autocommit=True) as conn:
        if recreate:
            execute(conn, _DROP_DATABASE, settings.database)
            log(f"  dropped database {settings.database}")
        execute(conn, _CREATE_DATABASE, settings.database)
        log(f"  database {settings.database}: ready")
        for _, user, password in logins:
            execute(conn, _UPSERT_LOGIN, user, password)
            log(f"  login {user}: created or password reset")

    variables = {"ETL_USER": settings.etl_user, "REPORT_USER": settings.report_user}
    # autocommit: ALTER DATABASE cannot run inside a user transaction; the scripts are idempotent instead.
    with connection(settings, admin=True, autocommit=True) as conn:
        for script in schema_scripts():
            batches = run_script(conn, script, variables)
            log(f"  {script.relative_to(REPO_ROOT).as_posix()}: {batches} batches OK")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--database", help="override MSSQL_DATABASE (e.g. a test database)")
    parser.add_argument("--recreate", action="store_true", help="drop the database first; all data is lost")
    args = parser.parse_args(argv)
    try:
        settings = load_settings()
        if args.database:
            settings = settings.with_database(args.database)
        print(f"Setting up {settings.database} on {settings.host},{settings.port}")
        setup_database(settings, recreate=args.recreate)
    except (SettingsError, ScriptError, pyodbc.Error) as exc:
        print(f"Result: FAILED - {exc}", file=sys.stderr)
        return 1
    print("Result: PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
