"""Command line: load one directory of source files into staging, with a row in etl.run_log.

    python -m src.etl.load_staging --source data/raw/full
    python -m src.etl.load_staging --source data/sample --database HRPayrollDW_test

Connects with the least-privilege ETL login. Exit code 0 = SUCCEEDED, 1 = FAILED (reason in etl.run_log).
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from pathlib import Path

import pyodbc

from src.etl.db import connection
from src.etl.run_log import EtlBusyError, exclusive_run, finish_run, start_run
from src.etl.settings import DbSettings, SettingsError, load_settings
from src.etl.staging import FileResult, StagingError, load_staging


def load_batch(
    settings: DbSettings, source_dir: Path, run_id: int, log: Callable[[str], None] = print
) -> list[FileResult]:
    """Load `source_dir` into stg for an existing run, in one transaction (closing the connection rolls back)."""
    with connection(settings, autocommit=False) as conn:
        results = load_staging(conn, source_dir.resolve(), run_id, log)
        conn.commit()
    return results


def run_staging_load(
    settings: DbSettings, source_dir: Path, log: Callable[[str], None] = print
) -> tuple[int, list[FileResult]]:
    """Load `source_dir` into stg in one transaction. Returns (run_id, per-file results).

    On any failure the transaction is rolled back (staging keeps the previous batch), the run is marked FAILED
    with the reason, and the exception is re-raised: errors are recorded, never swallowed.
    """
    source = source_dir.resolve()
    with connection(settings, autocommit=True) as log_conn:
        run_id = start_run(log_conn, "STAGING", str(source))
        log(f"run_id {run_id}: loading {source}")
        try:
            results = load_batch(settings, source, run_id, log)
        except BaseException as exc:  # also Ctrl+C: a run must never stay RUNNING
            finish_run(log_conn, run_id, succeeded=False, error_message=f"{type(exc).__name__}: {exc}")
            raise
        total = sum(result.rows for result in results)
        finish_run(log_conn, run_id, succeeded=True, rows_read=total, rows_loaded=total)
    return run_id, results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", type=Path, required=True, help="directory with the source *.csv files")
    parser.add_argument("--database", help="override MSSQL_DATABASE")
    args = parser.parse_args(argv)
    try:
        settings = load_settings()
        if args.database:
            settings = settings.with_database(args.database)
        with exclusive_run(settings):
            run_id, results = run_staging_load(settings, args.source)
    except (SettingsError, StagingError, EtlBusyError, pyodbc.Error) as exc:
        print(f"Result: FAILED - {exc}", file=sys.stderr)
        return 1
    total = sum(result.rows for result in results)
    seconds = sum(result.seconds for result in results)
    print(f"Result: PASSED - run_id {run_id}, {len(results)} files, {total:,} rows, {seconds:.1f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
