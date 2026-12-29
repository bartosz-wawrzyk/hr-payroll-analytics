"""Run control: the lock that allows one ETL run at a time, and the log tables run_log, run_step, run_table_change.

Log on a separate autocommit connection, so the entries survive a rolled-back load.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import pyodbc

from src.etl.db import connection, execute
from src.etl.settings import DbSettings

MESSAGE_MAX = 4000  # run_log.error_message and run_step.detail are NVARCHAR(4000)
LOCK_NAME = "hr_payroll_etl"
INTERRUPTED = "Interrupted: the process ended without reporting a result (found by the next run)."


class EtlBusyError(RuntimeError):
    """Another ETL command is working on this database."""


@contextmanager
def exclusive_run(settings: DbSettings) -> Iterator[pyodbc.Connection]:
    """Hold the database-wide ETL lock and yield its autocommit connection.

    Two runs at once would replace each other's staging batch. The lock belongs to the session, so SQL Server
    releases it by itself when the process dies.
    """
    with connection(settings, autocommit=True) as conn:
        granted = conn.execute(
            "SET NOCOUNT ON; DECLARE @result INT; "
            "EXEC @result = sys.sp_getapplock @Resource = ?, @LockMode = 'Exclusive', @LockOwner = 'Session', "
            "@LockTimeout = 0; SELECT @result;",
            LOCK_NAME,
        ).fetchval()
        if granted < 0:
            raise EtlBusyError(f"another ETL command is running on {settings.database}; try again when it has finished")
        try:
            yield conn
        finally:
            # Explicit: connection pooling can keep the session, and with it the lock, alive after close().
            # A broken connection has already lost the lock; its error must not hide the original one.
            try:
                execute(conn, "EXEC sys.sp_releaseapplock @Resource = ?, @LockOwner = 'Session';", LOCK_NAME)
            except pyodbc.Error:
                pass


def close_interrupted_runs(conn: pyodbc.Connection) -> int:
    """Mark runs left RUNNING by a killed process as FAILED. Call only while holding the lock."""
    execute(conn, "UPDATE etl.run_step SET status = 'FAILED', finished_at = SYSUTCDATETIME(), detail = ? "
                  "WHERE status = 'RUNNING';", INTERRUPTED)
    cursor = conn.execute("UPDATE etl.run_log SET status = 'FAILED', finished_at = SYSUTCDATETIME(), "
                          "error_message = ? WHERE status = 'RUNNING';", INTERRUPTED)
    return cursor.rowcount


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
        error_message[:MESSAGE_MAX] if error_message else None,
        run_id,
    )


def start_step(conn: pyodbc.Connection, run_id: int, number: int, name: str) -> None:
    execute(conn, "INSERT INTO etl.run_step (run_id, step_number, step_name) VALUES (?, ?, ?);", run_id, number, name)


def finish_step(conn: pyodbc.Connection, run_id: int, number: int, *, succeeded: bool, detail: str) -> None:
    execute(
        conn,
        "UPDATE etl.run_step SET status = ?, finished_at = SYSUTCDATETIME(), detail = ? "
        "WHERE run_id = ? AND step_number = ? AND status = 'RUNNING';",
        "SUCCEEDED" if succeeded else "FAILED", detail[:MESSAGE_MAX] or "unknown error", run_id, number,
    )


def record_table_change(
    conn: pyodbc.Connection, run_id: int, table: str, inserted: int, updated: int, deleted: int, skipped: int
) -> None:
    """Add to the counts of this run: one table can be changed by two steps (dimensions and facts)."""
    execute(
        conn,
        """
        SET NOCOUNT ON;
        DECLARE @run INT = ?, @table SYSNAME = ?, @i INT = ?, @u INT = ?, @d INT = ?, @s INT = ?;
        UPDATE etl.run_table_change
        SET rows_inserted += @i, rows_updated += @u, rows_deleted += @d, rows_skipped += @s
        WHERE run_id = @run AND table_name = @table;
        IF @@ROWCOUNT = 0
            INSERT INTO etl.run_table_change
                (run_id, table_name, rows_inserted, rows_updated, rows_deleted, rows_skipped)
            VALUES (@run, @table, @i, @u, @d, @s);
        """,
        run_id, table, inserted, updated, deleted, skipped,
    )
