"""Command line: the whole ETL in one command, as the least-privilege ETL login.

    python -m src.etl.run --mode incremental --source data/tmp_full_clean
    python -m src.etl.run --mode incremental --source data/tmp_full_0930 --cutoff 2026-09-30
    python -m src.etl.run --mode full --source data/tmp_full_clean

Steps: staging -> validation -> extract check -> (reset, only --mode full) -> dimensions -> facts -> checks.
The extract must contain the payroll of the cutoff month, which is exported in the first days of the next month.
  incremental  reconciles the warehouse with the extract: only new, changed and no longer valid rows are written.
               Refuses an extract that is older than the last one or lacks records already loaded (ADR-020).
  full         empties the facts and DimEmployee first and rebuilds them. Reports see incomplete data meanwhile.
               Compares nothing with the last load: the way to go back to an older extract on purpose.

One row in etl.run_log per run, one in etl.run_step per step, one in etl.run_table_change per table. A failure is
recorded with its reason and re-raised. Every step commits its own work, so the way to recover is to fix the cause
and run the same command again: the loads are idempotent. Log file and exit codes: src/etl/command.py.
"""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import pyodbc

from src.etl.command import execute_command
from src.etl.db import connection, execute
from src.etl.load_staging import load_batch
from src.etl.load_warehouse import LoadParameters, TableChange, call_procedure, read_parameters, run_load
from src.etl.run_log import (
    close_interrupted_runs,
    exclusive_run,
    finish_run,
    finish_step,
    record_table_change,
    start_run,
    start_step,
)
from src.etl.settings import DbSettings, SettingsError, load_settings
from src.etl.staging import StagingError
from src.validation.validate_staging import (
    QualityConfig,
    QualityGateError,
    ValidationError,
    read_quality_config,
    run_validation,
)

MODES = ("full", "incremental")
CHECK_PROCEDURES = ("dwh.usp_check_dimensions", "dwh.usp_check_facts", "dwh.usp_check_reporting")


class ExtractError(RuntimeError):
    """The extract does not cover the period it is loaded for."""


class CheckError(RuntimeError):
    """The warehouse was loaded but is not consistent."""


@dataclass
class RunSummary:
    """Filled step by step, so a failed run still reports how far it got."""

    run_id: int
    rows_read: int | None = None
    rows_rejected: int | None = None
    changes: dict[str, TableChange] = field(default_factory=dict)
    steps: list[str] = field(default_factory=list)

    @property
    def rows_written(self) -> int | None:
        return sum(c.inserted + c.updated for c in self.changes.values()) if self.changes else None

    def add(self, change: TableChange) -> None:
        old = self.changes.get(change.table, TableChange(change.table, 0, 0, 0, 0))
        self.changes[change.table] = TableChange(
            change.table, old.inserted + change.inserted, old.updated + change.updated,
            old.deleted + change.deleted, old.skipped + change.skipped)


@dataclass
class _Step:
    detail: str = ""


class _Run:
    """Logging of one run and its steps on the connection that holds the ETL lock."""

    def __init__(self, conn: pyodbc.Connection, run_id: int, log: Callable[[str], None]):
        self.conn, self.log, self.summary = conn, log, RunSummary(run_id)

    @contextmanager
    def step(self, name: str) -> Iterator[_Step]:
        self.summary.steps.append(name)
        number, step, started = len(self.summary.steps), _Step(), time.perf_counter()
        self.log(f"[{number}] {name}")
        start_step(self.conn, self.summary.run_id, number, name)
        try:
            yield step
        except BaseException as exc:
            self.try_to_log(finish_step, self.summary.run_id, number, succeeded=False, detail=describe(exc))
            raise
        finish_step(self.conn, self.summary.run_id, number, succeeded=True, detail=step.detail or "done")
        self.log(f"    {step.detail or 'done'}, {time.perf_counter() - started:.1f} s")

    def try_to_log(self, write: Callable[..., None], *args, **kwargs) -> None:
        """Record a failure. If the log is unreachable too, say so, but keep the original error."""
        try:
            write(self.conn, *args, **kwargs)
        except pyodbc.Error as exc:
            self.log(f"  could not write the run log: {exc}")


def describe(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


def reset_warehouse(settings: DbSettings) -> None:
    with connection(settings, autocommit=True) as conn:
        call_procedure(conn, "dwh.usp_reset_warehouse")


def check_extract(settings: DbSettings, max_missing_share: float) -> dict[str, tuple[int, int]]:
    """Refuse an older or truncated extract. {source file: (records loaded before, of these missing now)}."""
    with connection(settings, autocommit=True) as conn:
        execute(conn, "EXEC etl.usp_assert_extract_not_older;")
        rows = call_procedure(conn, "dwh.usp_assert_source_complete", max_missing_share)
    return {str(table): (int(loaded), int(missing)) for table, loaded, missing in rows}


def set_watermarks(settings: DbSettings, run_id: int) -> None:
    with connection(settings, autocommit=True) as conn:
        execute(conn, "EXEC etl.usp_set_watermarks @run_id = ?;", run_id)


def last_payroll_month(settings: DbSettings) -> date | None:
    with connection(settings, autocommit=True) as conn:
        return conn.execute("SELECT MAX(pay_month) FROM stg.v_payroll;").fetchval()


def assert_payroll_covers(last_month: date | None, cutoff: date) -> None:
    """Without the payroll of the cutoff month the reports would show its headcount at no cost."""
    if last_month is None or last_month < cutoff.replace(day=1):
        found = f"the last one is {last_month:%Y-%m}" if last_month else "there is none"
        raise ExtractError(f"no payroll for {cutoff:%Y-%m}, the month of the cutoff {cutoff} ({found}). "
                           "Use an extract made after the payroll run, or an earlier cutoff")


def run_checks(settings: DbSettings) -> dict[str, int]:
    """{check name: failures} of every integrity check."""
    with connection(settings, autocommit=True) as conn:
        rows = [row for procedure in CHECK_PROCEDURES for row in call_procedure(conn, procedure)]
    return {str(name): int(failures) for name, failures in rows}


def run_pipeline(
    settings: DbSettings,
    mode: str,
    source_dir: Path,
    cutoff: date | None = None,
    log: Callable[[str], None] = print,
    parameters: LoadParameters | None = None,
    quality: QualityConfig | None = None,
) -> RunSummary:
    """Run every step. `parameters` and `quality` replace the config file (tests)."""
    if mode not in MODES:
        raise SettingsError(f"Unknown mode {mode!r}; use one of {', '.join(MODES)}")
    source = source_dir.resolve()
    with exclusive_run(settings) as conn:
        interrupted = close_interrupted_runs(conn)
        if interrupted:
            log(f"{interrupted} earlier run(s) never finished; marked as FAILED")
        run = _Run(conn, start_run(conn, mode.upper(), str(source)), log)
        summary = run.summary
        log(f"run_id {summary.run_id}: {mode} load of {source} into {settings.database}")
        try:
            _execute_steps(run, settings, mode, source, parameters or read_parameters(cutoff),
                           quality or read_quality_config())
        except BaseException as exc:  # also Ctrl+C: a run must never stay RUNNING
            run.try_to_log(finish_run, summary.run_id, succeeded=False, rows_read=summary.rows_read,
                           rows_loaded=summary.rows_written, rows_rejected=summary.rows_rejected,
                           error_message=f"step {summary.steps[-1]}: {describe(exc)}" if summary.steps
                           else describe(exc))
            raise
        finish_run(conn, summary.run_id, succeeded=True, rows_read=summary.rows_read,
                   rows_loaded=summary.rows_written, rows_rejected=summary.rows_rejected)
    return summary


def _execute_steps(
    run: _Run, settings: DbSettings, mode: str, source: Path, parameters: LoadParameters,
    quality: QualityConfig,
) -> None:
    summary, log = run.summary, run.log

    with run.step("staging") as step:
        files = load_batch(settings, source, summary.run_id, log)
        summary.rows_read = sum(f.rows for f in files)
        step.detail = f"{len(files)} files, {summary.rows_read:,} rows"

    with run.step("validation") as step:
        try:
            result = run_validation(settings, log, quality)
        except QualityGateError as exc:
            summary.rows_rejected = len(exc.result.rejections)
            raise
        summary.rows_rejected = len(result.rejections)
        step.detail = f"{summary.rows_rejected:,} rows rejected"

    with run.step("extract check") as step:
        if mode == "incremental":
            compared = check_extract(settings, quality.max_missing_share)
            gone = [f"{table} {missing:,} of {loaded:,}" for table, (loaded, missing) in compared.items() if missing]
            step.detail = "loaded records missing in the source: " + (", ".join(gone) or "none")
        else:
            step.detail = "full mode, not compared with the last load"
        assert_payroll_covers(last_payroll_month(settings), parameters.cutoff)

    # Only after every check of the source: a bad extract must not cost the content of the warehouse.
    if mode == "full":
        with run.step("reset") as step:
            reset_warehouse(settings)
            step.detail = "facts and DimEmployee emptied"

    for name in ("dimensions", "facts"):
        with run.step(name) as step:
            changes = run_load(settings, name, log=log, parameters=parameters)
            for change in changes:
                summary.add(change)
                record_table_change(run.conn, summary.run_id, change.table, change.inserted, change.updated,
                                    change.deleted, change.skipped)
            step.detail = (f"{sum(c.inserted for c in changes):,} inserted, {sum(c.updated for c in changes):,} "
                           f"updated, {sum(c.deleted for c in changes):,} deleted")
            if name == "facts":  # the warehouse now holds this extract, whatever the checks say
                set_watermarks(settings, summary.run_id)

    with run.step("checks") as step:
        checks = run_checks(settings)
        failed = {name: failures for name, failures in checks.items() if failures}
        if failed or not checks:
            raise CheckError("failed checks: " + (", ".join(f"{n} ({f})" for n, f in failed.items()) or "none ran"))
        step.detail = f"{len(checks)} checks, 0 failures"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--mode", choices=MODES, required=True)
    parser.add_argument("--source", type=Path, required=True, help="directory with the source *.csv files")
    parser.add_argument("--cutoff", type=date.fromisoformat, help="last closed day (month end), YYYY-MM-DD")
    parser.add_argument("--database", help="override MSSQL_DATABASE")
    args = parser.parse_args(argv)
    def action(log: Callable[[str], None]) -> str:
        started = time.perf_counter()
        settings = load_settings()
        if args.database:
            settings = settings.with_database(args.database)
        summary = run_pipeline(settings, args.mode, args.source, args.cutoff, log)
        return (f"run_id {summary.run_id}, {summary.rows_read:,} rows read, {summary.rows_rejected:,} rejected, "
                f"{summary.rows_written:,} written, {time.perf_counter() - started:.1f} s")

    expected = (SettingsError, StagingError, ValidationError, ExtractError, CheckError, pyodbc.Error)
    return execute_command("run", action, expected, vars(args))


if __name__ == "__main__":
    sys.exit(main())
