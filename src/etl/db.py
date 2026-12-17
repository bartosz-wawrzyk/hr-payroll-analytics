"""Connections and execution of T-SQL script files.

Script files follow sqlcmd conventions, so they also run with
`sqlcmd -I -i file.sql -v ETL_USER=hr_etl REPORT_USER=hr_report`:
  - batches are separated by a line containing only `GO`,
  - `$(NAME)` is replaced by a variable value.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pyodbc

from src.etl.settings import DbSettings

_GO_LINE = re.compile(r"^\s*GO\s*(?:--.*)?$", re.IGNORECASE)
_VARIABLE = re.compile(r"\$\((\w+)\)")


class ScriptError(RuntimeError):
    """A script file is malformed or one of its batches failed."""


@contextmanager
def connection(
    settings: DbSettings, *, admin: bool = False, database: str | None = None, autocommit: bool = False,
    report: bool = False,
) -> Iterator[pyodbc.Connection]:
    """Open a connection and always close it. (pyodbc's own `with conn:` commits but does not close.)

    Without autocommit, uncommitted work is rolled back on close.
    """
    conn = pyodbc.connect(settings.connection_string(admin=admin, database=database, report=report),
                          autocommit=autocommit)
    try:
        yield conn
    finally:
        conn.close()


def execute(conn: pyodbc.Connection, sql: str, *params: Any) -> None:
    """Execute one batch and drain every result set, so an error in any statement of the batch is raised."""
    cursor = conn.cursor()
    try:
        cursor.execute(sql, *params)
        while cursor.nextset():
            pass
    finally:
        cursor.close()


def split_batches(sql: str) -> list[str]:
    """Split a script on `GO` lines. Empty batches are dropped. `GO <count>` is not supported (never needed)."""
    batches, current = [], []
    for line in sql.splitlines():
        if _GO_LINE.match(line):
            batches.append("\n".join(current))
            current = []
        elif re.match(r"^\s*GO\s+\d+\s*$", line, re.IGNORECASE):
            raise ScriptError(f"'GO <count>' is not supported: {line.strip()!r}")
        else:
            current.append(line)
    batches.append("\n".join(current))
    return [batch for batch in batches if batch.strip()]


def render(sql: str, variables: Mapping[str, str]) -> str:
    """Replace `$(NAME)`. An unknown name is an error, never left in the SQL text."""
    missing = sorted({name for name in _VARIABLE.findall(sql) if name not in variables})
    if missing:
        raise ScriptError(f"Undefined script variables: {', '.join(missing)}")
    return _VARIABLE.sub(lambda match: variables[match.group(1)], sql)


def run_script(conn: pyodbc.Connection, path: Path, variables: Mapping[str, str] | None = None) -> int:
    """Execute every batch of `path` on `conn`. Returns the number of batches executed."""
    batches = split_batches(render(path.read_text(encoding="utf-8"), variables or {}))
    for number, batch in enumerate(batches, start=1):
        try:
            execute(conn, batch)
        except pyodbc.Error as exc:
            raise ScriptError(f"{path.name}, batch {number}: {exc}") from exc
    return len(batches)
