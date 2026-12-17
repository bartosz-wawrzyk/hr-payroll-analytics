"""Writes to etl.run_log. Use a separate autocommit connection, so the run row survives a rolled-back load."""

from __future__ import annotations

import pyodbc

from src.etl.db import execute

ERROR_MESSAGE_MAX = 4000  # etl.run_log.error_message is NVARCHAR(4000)


def start_run(conn: pyodbc.Connection, run_type: str, source_path: str) -> int:
    row = conn.execute(
        "SET NOCOUNT ON; INSERT INTO etl.run_log (run_type, source_path) OUTPUT inserted.run_id VALUES (?, ?);",
        run_type,
        source_path,
    ).fetchone()
    return int(row[0])


def finish_run(
    conn: pyodbc.Connection,
    run_id: int,
    *,
    succeeded: bool,
    rows_read: int | None = None,
    rows_loaded: int | None = None,
    rows_rejected: int | None = None,
    error_message: str | None = None,
) -> None:
    if not succeeded and not error_message:
        error_message = "unknown error"  # the table requires a reason for every failed run
    execute(
        conn,
        """
        UPDATE etl.run_log
        SET status = ?, finished_at = SYSUTCDATETIME(),
            rows_read = ?, rows_loaded = ?, rows_rejected = ?, error_message = ?
        WHERE run_id = ? AND status = 'RUNNING';
        """,
        "SUCCEEDED" if succeeded else "FAILED",
        rows_read,
        rows_loaded,
        rows_rejected,
        error_message[:ERROR_MESSAGE_MAX] if error_message else None,
        run_id,
    )
