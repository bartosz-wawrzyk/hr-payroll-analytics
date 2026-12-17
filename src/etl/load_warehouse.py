"""Command line: load the warehouse from the current staging batch, as the least-privilege ETL login.

    python -m src.etl.load_warehouse                       # dimensions (stage 3.2)
    python -m src.etl.load_warehouse --database HRPayrollDW_test

The load logic lives in T-SQL procedures (ADR-002); this module only calls them and prints their result sets.
Run logging in etl.run_log and the facts are added in stages 3.3 and 4.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from dataclasses import dataclass

import pyodbc

from src.etl.db import connection
from src.etl.settings import DbSettings, SettingsError, load_settings

DIMENSIONS_PROCEDURE = "dwh.usp_load_dimensions"


@dataclass(frozen=True)
class TableChange:
    table: str
    inserted: int
    updated: int
    deleted: int


def call_procedure(conn: pyodbc.Connection, procedure: str) -> list[tuple]:
    """EXEC `procedure` and return the rows of every result set it produced (nested procedures included)."""
    cursor = conn.cursor()
    rows: list[tuple] = []
    try:
        cursor.execute(f"EXEC {procedure};")
        while True:
            if cursor.description is not None:
                rows.extend(tuple(row) for row in cursor.fetchall())
            if not cursor.nextset():
                break
    finally:
        cursor.close()
    return rows


def load_dimensions(settings: DbSettings, log: Callable[[str], None] = print) -> list[TableChange]:
    # autocommit: every procedure manages its own transaction (one per target table).
    with connection(settings, autocommit=True) as conn:
        rows = call_procedure(conn, DIMENSIONS_PROCEDURE)
    changes = [TableChange(str(table), int(ins), int(upd), int(dele)) for table, ins, upd, dele in rows]
    for change in changes:
        log(f"  {change.table:<16} inserted {change.inserted:>7,}  updated {change.updated:>7,}  "
            f"deleted {change.deleted:>7,}")
    return changes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--database", help="override MSSQL_DATABASE")
    args = parser.parse_args(argv)
    try:
        settings = load_settings()
        if args.database:
            settings = settings.with_database(args.database)
        print(f"Loading dimensions in {settings.database}")
        changes = load_dimensions(settings)
    except (SettingsError, pyodbc.Error) as exc:
        print(f"Result: FAILED - {exc}", file=sys.stderr)
        return 1
    print(f"Result: PASSED - {len(changes)} dimensions")
    return 0


if __name__ == "__main__":
    sys.exit(main())
