"""Command line: load the warehouse from the current staging batch, as the least-privilege ETL login.

    python -m src.etl.load_warehouse                           # dimensions + facts, cutoff from config
    python -m src.etl.load_warehouse --cutoff 2026-09-30       # extract with an earlier closed month
    python -m src.etl.load_warehouse --step dimensions         # dimensions | facts | all (default)

Before loading, the cutoff date and the employer contribution rate are written to etl.load_parameter
(source: config/parameters.yml; --cutoff overrides the date). The procedures validate them.
The load logic lives in T-SQL procedures (ADR-002); this module only calls them and prints their result rows.
This command writes no run log; the logged way to load the warehouse is src/etl/run.py.
"""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

import pyodbc
import yaml

from src.etl.command import execute_command
from src.etl.db import connection, execute
from src.etl.run_log import exclusive_run
from src.etl.settings import REPO_ROOT, DbSettings, SettingsError, load_settings

PARAMETERS_FILE = REPO_ROOT / "config" / "parameters.yml"
PROCEDURES = {
    "dimensions": "dwh.usp_load_dimensions",
    "facts": "dwh.usp_load_facts",
    "all": "dwh.usp_load_warehouse",
}


@dataclass(frozen=True)
class TableChange:
    table: str
    inserted: int
    updated: int
    deleted: int
    skipped: int  # source rows dated after the cutoff, not loaded


@dataclass(frozen=True)
class LoadParameters:
    cutoff: date
    employer_rate: Decimal
    source: str


def read_parameters(cutoff: date | None = None, path: Path = PARAMETERS_FILE) -> LoadParameters:
    """Cutoff and employer rate from the config file; `cutoff` overrides the file's date."""
    with path.open(encoding="utf-8") as handle:
        config = yaml.safe_load(handle)
    try:
        file_cutoff = config["period"]["cutoff_date"]
        # str() first: YAML gives a float, Decimal(float) would carry binary noise (0.2048000000000000153...).
        rate = Decimal(str(config["payroll"]["employer_contribution_rate"]))
    except (KeyError, TypeError) as exc:
        raise SettingsError(f"{path.name}: missing period.cutoff_date or payroll.employer_contribution_rate") from exc
    if not isinstance(file_cutoff, date):
        raise SettingsError(f"{path.name}: period.cutoff_date must be a date (YYYY-MM-DD)")
    source = f"{path.relative_to(REPO_ROOT).as_posix()}" + (" + --cutoff" if cutoff else "")
    return LoadParameters(cutoff or file_cutoff, rate, source)


def call_procedure(conn: pyodbc.Connection, procedure: str, *params: object) -> list[tuple]:
    """EXEC `procedure` with positional parameters. Returns the rows of every result set, nested procedures included."""
    cursor = conn.cursor()
    rows: list[tuple] = []
    try:
        cursor.execute(f"EXEC {procedure} {', '.join('?' * len(params))};", *params)
        while True:
            if cursor.description is not None:
                rows.extend(tuple(row) for row in cursor.fetchall())
            if not cursor.nextset():  # an error raised later in the procedure surfaces here
                break
    finally:
        cursor.close()
    return rows


def combine_changes(rows: list[tuple]) -> list[TableChange]:
    """One TableChange per table: facts removed by the DimEmployee load are added to those of the fact load."""
    totals: dict[str, list[int]] = {}
    for table, *counts in rows:
        current = totals.setdefault(str(table), [0, 0, 0, 0])
        totals[str(table)] = [a + int(b) for a, b in zip(current, counts)]
    return [TableChange(table, *counts) for table, counts in totals.items()]


def run_load(
    settings: DbSettings,
    step: str = "all",
    cutoff: date | None = None,
    log: Callable[[str], None] = print,
    parameters: LoadParameters | None = None,
) -> list[TableChange]:
    """Write the load parameters, run the step's procedure, return one TableChange per table.

    `parameters` replaces the config file entirely (tests); otherwise `cutoff` overrides only the date.
    """
    if step not in PROCEDURES:
        raise SettingsError(f"Unknown step {step!r}; use one of {', '.join(PROCEDURES)}")
    params = parameters or read_parameters(cutoff)
    # autocommit: every procedure manages its own transaction (one per target table).
    with connection(settings, autocommit=True) as conn:
        execute(
            conn,
            "EXEC etl.usp_set_load_parameters @data_cutoff_date = ?, @employer_contribution_rate = ?, @source = ?;",
            params.cutoff, params.employer_rate, params.source,
        )
        log(f"  parameters: cutoff {params.cutoff}, employer rate {params.employer_rate} ({params.source})")
        rows = call_procedure(conn, PROCEDURES[step])
    changes = combine_changes(rows)
    for c in changes:
        log(f"  {c.table:<16} inserted {c.inserted:>9,}  updated {c.updated:>9,}  deleted {c.deleted:>7,}"
            f"  skipped {c.skipped:>5,}")
    return changes


def load_dimensions(settings: DbSettings, log: Callable[[str], None] = print) -> list[TableChange]:
    return run_load(settings, "dimensions", log=log)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--database", help="override MSSQL_DATABASE")
    parser.add_argument("--step", choices=sorted(PROCEDURES), default="all")
    parser.add_argument("--cutoff", type=date.fromisoformat, help="last closed day (month end), YYYY-MM-DD")
    args = parser.parse_args(argv)
    def action(log: Callable[[str], None]) -> str:
        settings = load_settings()
        if args.database:
            settings = settings.with_database(args.database)
        log(f"Loading {args.step} in {settings.database}")
        started = time.perf_counter()
        with exclusive_run(settings):
            changes = run_load(settings, args.step, args.cutoff, log)
        return f"{len(changes)} tables, {time.perf_counter() - started:.1f} s"

    return execute_command("load_warehouse", action, (SettingsError, pyodbc.Error), vars(args))


if __name__ == "__main__":
    sys.exit(main())
