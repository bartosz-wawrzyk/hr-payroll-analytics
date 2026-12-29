"""Command line: validate the current staging batch and write etl.rejected_records, as the least-privilege ETL login.

    python -m src.validation.validate_staging
    python -m src.validation.validate_staging --database HRPayrollDW_test

Run it after src.etl.load_staging and before src.etl.load_warehouse. A repeated run replaces the result of the same
batch. When the share of rejected rows exceeds quality.max_rejected_share the command fails, but the rejections are
kept, because they explain the failure. Log file and exit codes: src/etl/command.py.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pandas as pd
import pyodbc
import yaml

from src.etl.command import execute_command
from src.etl.db import connection, execute
from src.etl.load_warehouse import PARAMETERS_FILE
from src.etl.run_log import exclusive_run
from src.etl.settings import DbSettings, SettingsError, load_settings
from src.validation.catalogue import CALENDAR_COLUMNS, CASCADE, SCHEMA
from src.validation.rules import ModelLimits, validate

INSERT_CHUNK = 5_000    # payload is wide: smaller chunks than in the staging load keep the driver buffer small
MAX_BOUND_TEXT = 4_000  # longest NVARCHAR that fast_executemany can bind as an array


class ValidationError(RuntimeError):
    """The batch cannot be validated, or too much of it was rejected."""


@dataclass(frozen=True)
class QualityConfig:
    limits: ModelLimits
    max_rejected_share: float
    max_missing_share: float


@dataclass(frozen=True)
class ValidationResult:
    run_id: int
    rows: dict[str, int]       # table -> rows in staging
    rejections: pd.DataFrame   # table_name, source_row, rule_code, reason

    @property
    def rejected(self) -> dict[str, int]:
        counts = self.rejections["table_name"].value_counts()
        return {table: int(counts.get(table, 0)) for table in self.rows}


class QualityGateError(ValidationError):
    """Too many rejected rows. Carries the result, which is already stored in etl.rejected_records."""

    def __init__(self, message: str, result: ValidationResult):
        super().__init__(message)
        self.result = result


def read_quality_config(path: Path = PARAMETERS_FILE) -> QualityConfig:
    with path.open(encoding="utf-8") as handle:
        config = yaml.safe_load(handle)
    try:
        limits = ModelLimits(
            daily_hours=float(config["payroll"]["standard_daily_hours"]),
            max_overtime=float(config["payroll"]["max_daily_overtime_hours"]),
            fte_values=frozenset(float(v) for v in config["workforce"]["fte_values"]),
        )
        shares = {name: float(config["quality"][name]) for name in ("max_rejected_share", "max_missing_share")}
    except (KeyError, TypeError, ValueError) as exc:
        raise SettingsError(f"{path.name}: missing or invalid validation parameter ({exc})") from exc
    for name, share in shares.items():
        if not 0 <= share <= 1:
            raise SettingsError(f"{path.name}: quality.{name} must be between 0 and 1")
    return QualityConfig(limits, **shares)


def current_batch(conn: pyodbc.Connection) -> int:
    """run_id of the batch in staging. Every table must hold the same one."""
    parts = " UNION ".join(f"SELECT load_run_id FROM stg.[{table}]" for table in [*SCHEMA, "calendar"])
    runs = sorted(row[0] for row in conn.execute(parts + ";").fetchall())
    if len(runs) != 1:
        found = "staging is empty" if not runs else f"staging mixes batches {runs}"
        raise ValidationError(f"{found}; run python -m src.etl.load_staging first")
    return int(runs[0])


def read_staging(conn: pyodbc.Connection) -> dict[str, pd.DataFrame]:
    """{table: raw text columns, index = source_row, NULL = None}."""
    batch = {}
    for table, columns in {**{t: list(c) for t, c in SCHEMA.items()}, "calendar": CALENDAR_COLUMNS}.items():
        names = ", ".join(f"[{c}]" for c in ("source_row", *columns))
        rows = conn.execute(f"SELECT {names} FROM stg.[{table}] ORDER BY source_row;").fetchall()
        frame = pd.DataFrame([tuple(row) for row in rows], columns=["source_row", *columns], dtype=object)
        batch[table] = frame.set_index(frame.pop("source_row").astype("int64"))
    return batch


def rejection_rows(rejections: pd.DataFrame, batch: dict[str, pd.DataFrame], run_id: int) -> list[tuple]:
    """Rows for etl.rejected_records. A cascade row (C01) is valid itself, so its content is not copied."""
    rows: list[tuple] = []
    for table, group in rejections.groupby("table_name", sort=False):
        own = group.loc[group["rule_code"] != CASCADE, "source_row"]
        payload = {
            row: json.dumps(record, ensure_ascii=False)
            for row, record in zip(own, batch[table].loc[own].to_dict("records"))
        }
        rows.extend(
            (run_id, table, int(row), code, reason, payload.get(row))
            for row, code, reason in zip(group["source_row"], group["rule_code"], group["reason"])
        )
    return rows


def write_rejections(conn: pyodbc.Connection, run_id: int, rows: list[tuple]) -> None:
    """Replace the rejections of this batch. The caller owns the transaction."""
    execute(conn, "EXEC etl.usp_clear_rejected_records @load_run_id = ?;", run_id)
    cursor = conn.cursor()
    try:
        for start in range(0, len(rows), INSERT_CHUNK):
            chunk = rows[start:start + INSERT_CHUNK]
            width = max(len(row[5] or "") for row in chunk)
            cursor.fast_executemany = width <= MAX_BOUND_TEXT
            cursor.setinputsizes([
                (pyodbc.SQL_INTEGER, 0, 0), (pyodbc.SQL_WVARCHAR, 128, 0), (pyodbc.SQL_INTEGER, 0, 0),
                (pyodbc.SQL_VARCHAR, 10, 0), (pyodbc.SQL_WVARCHAR, 400, 0),
                (pyodbc.SQL_WVARCHAR, max(width, 1) if width <= MAX_BOUND_TEXT else 0, 0),
            ])
            cursor.executemany(
                "INSERT INTO etl.rejected_records "
                "(load_run_id, table_name, source_row, rule_code, reason, row_payload) "
                "VALUES (?, ?, ?, ?, ?, ?);",
                chunk,
            )
        written = cursor.execute(
            "SELECT COUNT(*) FROM etl.rejected_records WHERE load_run_id = ?;", run_id).fetchval()
    finally:
        cursor.close()
    if written != len(rows):
        raise ValidationError(f"{written} rejections in the table, {len(rows)} expected")


def check_quality_gate(result: ValidationResult, max_share: float) -> None:
    """Stop the ETL when a file lost too many rows: the warehouse would be complete in form but not in content."""
    over = [
        f"{table} {rejected / result.rows[table]:.1%}"
        for table, rejected in result.rejected.items()
        if result.rows[table] and rejected / result.rows[table] > max_share
    ]
    if over:
        raise QualityGateError(f"rejected share above {max_share:.0%}: {', '.join(over)} (run_id {result.run_id}, "
                               f"details in etl.rejected_records)", result)


def run_validation(
    settings: DbSettings, log: Callable[[str], None] = print, config: QualityConfig | None = None
) -> ValidationResult:
    """Validate the batch in staging, store the rejections in one transaction, then apply the quality gate."""
    config = config or read_quality_config()
    with connection(settings, autocommit=False) as conn:  # an exception rolls back on close
        run_id = current_batch(conn)
        batch = read_staging(conn)
        rejections = validate(batch, config.limits)
        write_rejections(conn, run_id, rejection_rows(rejections, batch, run_id))
        conn.commit()
    result = ValidationResult(run_id, {table: len(batch[table]) for table in SCHEMA}, rejections)

    log(f"run_id {run_id}: validation")
    for table, rejected in result.rejected.items():
        codes = rejections.loc[rejections["table_name"] == table, "rule_code"].value_counts().sort_index()
        detail = "  ".join(f"{code} {count:,}" for code, count in codes.items())
        share = rejected / result.rows[table] if result.rows[table] else 0.0
        log(f"  {table:<15} {result.rows[table]:>10,} rows  rejected {rejected:>7,} ({share:5.1%})  {detail}".rstrip())
    check_quality_gate(result, config.max_rejected_share)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--database", help="override MSSQL_DATABASE")
    args = parser.parse_args(argv)
    def action(log: Callable[[str], None]) -> str:
        started = time.perf_counter()
        settings = load_settings()
        if args.database:
            settings = settings.with_database(args.database)
        with exclusive_run(settings):
            result = run_validation(settings, log)
        return (f"run_id {result.run_id}, {len(result.rejections):,} of {sum(result.rows.values()):,} rows rejected, "
                f"{time.perf_counter() - started:.1f} s")

    return execute_command("validate", action, (SettingsError, ValidationError, pyodbc.Error), vars(args))


if __name__ == "__main__":
    sys.exit(main())
