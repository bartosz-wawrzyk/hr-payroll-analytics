"""Load the source CSV files into the stg schema, unchanged. Command line: src/etl/load_staging.py.

Rules (docs/03_architecture.md, ADR-010):
  - The staging DDL (sql/schema/050_staging.sql) is the expected layout: one table per file, header = columns.
  - Values are loaded as text; empty string becomes NULL. Nothing is trimmed, typed or corrected.
  - Structural problems (missing file, wrong header, wrong field count, invalid UTF-8, value over 255 characters)
    fail the whole load. Field-level defects are loaded as delivered and rejected later by the ETL.
  - All files are loaded in ONE transaction: staging holds either the complete new batch or the previous one.
"""

from __future__ import annotations

import csv
import hashlib
import io
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import pyodbc

from src.etl.db import execute

TECHNICAL_COLUMNS = ("source_row", "load_run_id")
MAX_TEXT_LENGTH = 255  # width of every business column in stg
CHUNK_ROWS = 20_000  # rows per executemany call; bounds memory, large enough for fast_executemany throughput
_BOM = b"\xef\xbb\xbf"


class StagingError(RuntimeError):
    """A source file cannot be loaded into staging as delivered."""


@dataclass(frozen=True)
class FileResult:
    table: str
    path: Path
    sha256: str
    size_bytes: int
    rows: int
    seconds: float


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def read_rows(path: Path, expected_columns: list[str], chunk_rows: int = CHUNK_ROWS) -> Iterator[list[tuple]]:
    """Yield chunks of (source_row, *values) tuples. Validates header, field count, encoding and length.

    The file is streamed, never held in memory as a whole (attendance has about 1M rows).
    """
    with path.open("rb") as raw:
        if raw.read(len(_BOM)) == _BOM:
            raise StagingError(f"{path.name}: UTF-8 BOM found; the source format is UTF-8 without BOM")
        raw.seek(0)
        # newline="" lets the csv module handle quoted line breaks; strict decoding fails on invalid UTF-8.
        text = io.TextIOWrapper(raw, encoding="utf-8", errors="strict", newline="")
        reader = csv.reader(text, strict=True)
        try:
            header = next(reader)
        except StopIteration:
            raise StagingError(f"{path.name}: file is empty (no header)") from None
        except (csv.Error, UnicodeDecodeError) as exc:
            raise StagingError(f"{path.name}: header cannot be read: {exc}") from exc
        if header != expected_columns:
            raise StagingError(
                f"{path.name}: header does not match stg layout.\n  expected: {expected_columns}\n  found:    {header}"
            )

        width = len(expected_columns)
        chunk: list[tuple] = []
        source_row = 0
        try:
            for record in reader:
                source_row += 1
                if len(record) != width:
                    raise StagingError(
                        f"{path.name}, line {reader.line_num}: {len(record)} fields, expected {width}"
                    )
                for column, value in zip(expected_columns, record):
                    if len(value) > MAX_TEXT_LENGTH:
                        raise StagingError(
                            f"{path.name}, line {reader.line_num}: {column} has {len(value)} characters, "
                            f"staging allows {MAX_TEXT_LENGTH}"
                        )
                chunk.append((source_row, *(value if value != "" else None for value in record)))
                if len(chunk) == chunk_rows:
                    yield chunk
                    chunk = []
        except (csv.Error, UnicodeDecodeError) as exc:
            raise StagingError(f"{path.name}, near line {reader.line_num}: {exc}") from exc
        if chunk:
            yield chunk


def staging_layout(conn: pyodbc.Connection) -> dict[str, list[str]]:
    """{table: business columns in DDL order} for every table in schema stg."""
    rows = conn.execute(
        """
        SELECT t.name, c.name
        FROM sys.tables AS t
        JOIN sys.columns AS c ON c.object_id = t.object_id
        WHERE t.schema_id = SCHEMA_ID(N'stg')
        ORDER BY t.name, c.column_id;
        """
    ).fetchall()
    layout: dict[str, list[str]] = {}
    for table, column in rows:
        layout.setdefault(table, []).append(column)
    if not layout:
        raise StagingError("Schema stg has no tables; run python -m src.etl.setup_db first")
    for table, columns in layout.items():
        if tuple(columns[: len(TECHNICAL_COLUMNS)]) != TECHNICAL_COLUMNS:
            raise StagingError(f"stg.{table} must start with columns {TECHNICAL_COLUMNS}")
        layout[table] = columns[len(TECHNICAL_COLUMNS):]
    return layout


def _load_file(conn: pyodbc.Connection, table: str, columns: list[str], path: Path, run_id: int) -> FileResult:
    cursor = conn.cursor()
    # Server clock (same as finished_at below), already at the column precision, so rounding cannot reorder them.
    started = cursor.execute("SELECT CAST(SYSUTCDATETIME() AS DATETIME2(3));").fetchval()

    cursor.execute("EXEC etl.usp_truncate_staging_table @table_name = ?;", table)

    names = ", ".join(f"[{name}]" for name in (*TECHNICAL_COLUMNS, *columns))
    marks = ", ".join("?" * (len(TECHNICAL_COLUMNS) + len(columns)))
    insert = f"INSERT INTO stg.[{table}] ({names}) VALUES ({marks});"
    cursor.fast_executemany = True
    # Explicit parameter types: no per-chunk type guessing, NULLs bind as NVARCHAR(255).
    sizes = [(pyodbc.SQL_INTEGER, 0, 0)] * 2 + [(pyodbc.SQL_WVARCHAR, MAX_TEXT_LENGTH, 0)] * len(columns)

    rows = 0
    for chunk in read_rows(path, columns):
        cursor.setinputsizes(sizes)
        # (source_row, values...) -> (source_row, run_id, values...)
        cursor.executemany(insert, [(row[0], run_id, *row[1:]) for row in chunk])
        rows += len(chunk)

    # Reconciliation in the database, not only in Python: exact count, and only this run's rows.
    loaded, min_run, max_run = cursor.execute(
        f"SELECT COUNT_BIG(*), MIN(load_run_id), MAX(load_run_id) FROM stg.[{table}];"
    ).fetchone()
    if loaded != rows or (rows and (min_run, max_run) != (run_id, run_id)):
        raise StagingError(f"stg.{table}: {loaded} rows in table after load, {rows} rows read from {path.name}")

    sha = file_sha256(path)
    size = path.stat().st_size
    execute(
        conn,
        """
        INSERT INTO etl.stg_load_log
            (run_id, table_name, source_file, file_sha256, file_bytes, rows_in_file, rows_loaded,
             started_at, finished_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, SYSUTCDATETIME());
        """,
        run_id, table, path.name, sha, size, rows, int(loaded), started,
    )
    finished = cursor.execute("SELECT SYSUTCDATETIME();").fetchval()
    cursor.close()
    return FileResult(table, path, sha, size, rows, (finished - started).total_seconds())


def load_staging(
    conn: pyodbc.Connection, source_dir: Path, run_id: int, log: Callable[[str], None] = print
) -> list[FileResult]:
    """Replace the content of every stg table with its source file. Caller owns the transaction (commit/rollback)."""
    if conn.autocommit:
        raise StagingError("load_staging needs a connection with autocommit=False (one transaction for all files)")
    if not source_dir.is_dir():
        raise StagingError(f"Source directory not found: {source_dir}")

    layout = staging_layout(conn)
    missing = sorted(f"{table}.csv" for table in layout if not (source_dir / f"{table}.csv").is_file())
    if missing:
        raise StagingError(f"Missing source files in {source_dir}: {', '.join(missing)}")
    extra = sorted(p.name for p in source_dir.glob("*.csv") if p.stem not in layout)
    if extra:
        log(f"  ignored (no staging table): {', '.join(extra)}")

    execute(conn, "SET XACT_ABORT ON;")  # any SQL error aborts the whole transaction
    results = []
    for table in sorted(layout):
        result = _load_file(conn, table, layout[table], source_dir / f"{table}.csv", run_id)
        rate = result.rows / result.seconds if result.seconds > 0 else float("nan")
        log(f"  stg.{table:<15} {result.rows:>10,} rows  {result.seconds:8.2f} s  {rate:>10,.0f} rows/s")
        results.append(result)
    return results
