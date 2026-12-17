"""Query benchmark for the performance report (stage 3.3b).

    python -m src.performance.benchmark --label baseline
    python -m src.performance.benchmark --label indexed --runs 5

Runs every sql/queries/benchmark/*.sql against the warehouse (as sa: read-only, the ETL login cannot read dwh)
with SET STATISTICS IO, TIME and XML. Each query: 1 warm-up run, then --runs measured runs (warm cache).
Reported per query:
  - logical reads (pages read from the buffer pool, incl. LOB/columnstore reads): deterministic, the main metric,
  - median server CPU and elapsed time, median client time (incl. fetching the rows),
  - operators that read tables in the actual plan, and the plan's missing-index suggestions.
Writes docs/performance/<label>/: results.csv, summary.md, plans/<query>.sqlplan (open in SSMS / ADS).
"""

from __future__ import annotations

import argparse
import csv
import re
import statistics
import sys
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import pyodbc

from src.etl.db import connection
from src.etl.settings import REPO_ROOT, DbSettings, SettingsError, load_settings

QUERY_DIR = REPO_ROOT / "sql" / "queries" / "benchmark"
OUTPUT_DIR = REPO_ROOT / "docs" / "performance"
SHOWPLAN_NS = {"sp": "http://schemas.microsoft.com/sqlserver/2004/07/showplan"}

_IO = re.compile(r"Table '(?P<table>[^']+)'\. Scan count (?P<scans>\d+), logical reads (?P<logical>\d+)")
_LOB = re.compile(r"lob logical reads (?P<lob>\d+)")
_TIME = re.compile(r"SQL Server Execution Times:\s*CPU time = (?P<cpu>\d+) ms,\s*elapsed time = (?P<elapsed>\d+) ms")
_LABEL = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
_XML_DECLARATION = re.compile(r"^\s*<\?xml[^>]*\?>")


class BenchmarkError(RuntimeError):
    pass


@dataclass
class RunStats:
    rows: int
    cpu_ms: int
    elapsed_ms: int
    client_ms: float
    reads: dict[str, int]  # table -> logical + lob logical reads
    plan_xml: str | None


@dataclass
class QueryResult:
    name: str
    rows: int
    cpu_ms: float
    elapsed_ms: float
    client_ms: float
    reads: dict[str, int]
    operators: list[str] = field(default_factory=list)
    missing_indexes: list[str] = field(default_factory=list)

    @property
    def total_reads(self) -> int:
        return sum(self.reads.values())


# --- parsing ---------------------------------------------------------------------------------------------------

def parse_io(messages: list[str]) -> dict[str, int]:
    """Logical + LOB logical reads per table from STATISTICS IO messages (worktables included)."""
    reads: dict[str, int] = {}
    for message in messages:
        match = _IO.search(message)
        if match:
            lob = _LOB.search(message)
            total = int(match["logical"]) + (int(lob["lob"]) if lob else 0)
            reads[match["table"]] = reads.get(match["table"], 0) + total
    return reads


def parse_time(messages: list[str]) -> tuple[int, int]:
    """(CPU ms, elapsed ms) summed over the statement's execution-time messages (compile time excluded)."""
    cpu = elapsed = 0
    found = False
    for message in messages:
        for match in _TIME.finditer(message):
            cpu += int(match["cpu"])
            elapsed += int(match["elapsed"])
            found = True
    if not found:
        raise BenchmarkError("No 'SQL Server Execution Times' message received (pyodbc >= 4.0.31 is required).")
    return cpu, elapsed


def _parse_plan(plan_xml: str) -> ET.Element:
    # A str must not carry an encoding declaration (the plan may declare utf-16); the parser rejects it.
    return ET.fromstring(_XML_DECLARATION.sub("", plan_xml, count=1))


def plan_operators(plan_xml: str) -> list[str]:
    """Operators that read a table or index, with actual rows.

    Example: 'Clustered Index Scan dwh.FactPayroll.PK_FactPayroll 54,472 rows'.
    """
    root = _parse_plan(plan_xml)
    result = []
    for relop in root.iter(f"{{{SHOWPLAN_NS['sp']}}}RelOp"):
        obj = None
        for child in relop:
            obj = child.find("sp:Object", SHOWPLAN_NS)
            if obj is not None:
                break
        if obj is None:
            continue
        actual = sum(int(c.get("ActualRows", "0"))
                     for c in relop.iterfind("sp:RunTimeInformation/sp:RunTimeCountersPerThread", SHOWPLAN_NS))
        parts = (obj.get("Schema", ""), obj.get("Table", ""), obj.get("Index", ""))
        name = ".".join(part.strip("[]") for part in parts if part)
        mode = relop.get("ActualExecutionMode") or relop.get("EstimatedExecutionMode") or ""
        result.append(f"{relop.get('PhysicalOp')} {name} {actual:,} rows{' (batch)' if mode == 'Batch' else ''}")
    return result


def missing_indexes(plan_xml: str) -> list[str]:
    """Missing-index suggestions of the optimizer: 'impact 95.1%: dwh.FactAttendance (employee_id) INCLUDE (...)'."""
    root = _parse_plan(plan_xml)
    result = []
    for group in root.iterfind(".//sp:MissingIndexGroup", SHOWPLAN_NS):
        for index in group.iterfind("sp:MissingIndex", SHOWPLAN_NS):
            parts = {"EQUALITY": [], "INEQUALITY": [], "INCLUDE": []}
            for column_group in index.iterfind("sp:ColumnGroup", SHOWPLAN_NS):
                names = [c.get("Name", "").strip("[]") for c in column_group.iterfind("sp:Column", SHOWPLAN_NS)]
                parts[column_group.get("Usage", "INCLUDE")].extend(names)
            table = f"{index.get('Schema', '').strip('[]')}.{index.get('Table', '').strip('[]')}"
            keys = ", ".join(parts["EQUALITY"] + parts["INEQUALITY"])
            include = f" INCLUDE ({', '.join(parts['INCLUDE'])})" if parts["INCLUDE"] else ""
            result.append(f"impact {float(group.get('Impact', 0)):.1f}%: {table} ({keys}){include}")
    return result


# --- execution -------------------------------------------------------------------------------------------------

def _messages(cursor: pyodbc.Cursor) -> list[str]:
    return [str(text) for _, text in (cursor.messages or [])]


def run_query(conn: pyodbc.Connection, sql: str) -> RunStats:
    """Run one query with statistics on; read its rows, messages and the actual plan."""
    cursor = conn.cursor()
    messages: list[str] = []
    rows = 0
    plan_xml = None
    started = time.perf_counter()
    cursor.execute(sql)
    while True:
        messages.extend(_messages(cursor))
        if cursor.description is not None:
            if cursor.description[0][0].startswith("Microsoft SQL Server") and "Showplan" in cursor.description[0][0]:
                plan_xml = str(cursor.fetchone()[0])
            else:
                rows += len(cursor.fetchall())
        if not cursor.nextset():
            break
    messages.extend(_messages(cursor))
    client_ms = (time.perf_counter() - started) * 1000
    cursor.close()
    cpu, elapsed = parse_time(messages)
    return RunStats(rows, cpu, elapsed, client_ms, parse_io(messages), plan_xml)


def benchmark(
    settings: DbSettings, label: str, runs: int = 5, output_dir: Path = OUTPUT_DIR,
    query_dir: Path = QUERY_DIR, log: Callable[[str], None] = print,
) -> list[QueryResult]:
    if not _LABEL.match(label):
        raise BenchmarkError("label: letters, digits, '_' and '-' only (max 40)")
    if runs < 1:
        raise BenchmarkError("runs must be >= 1")
    queries = sorted(query_dir.glob("*.sql"))
    if not queries:
        raise BenchmarkError(f"No queries in {query_dir}")
    target = output_dir / label
    (target / "plans").mkdir(parents=True, exist_ok=True)

    results = []
    with connection(settings, admin=True, autocommit=True) as conn:
        for statement in ("SET NOCOUNT ON;", "SET STATISTICS IO ON;", "SET STATISTICS TIME ON;",
                          "SET STATISTICS XML ON;"):
            conn.execute(statement)
        for path in queries:
            sql = path.read_text(encoding="utf-8")
            run_query(conn, sql)  # warm-up: compile the plan and load the pages into memory
            measured = [run_query(conn, sql) for _ in range(runs)]
            last = measured[-1]
            if last.plan_xml is None:
                raise BenchmarkError(f"{path.name}: no actual plan returned")
            (target / "plans" / f"{path.stem}.sqlplan").write_text(last.plan_xml, encoding="utf-8")
            result = QueryResult(
                name=path.stem,
                rows=last.rows,
                cpu_ms=statistics.median(r.cpu_ms for r in measured),
                elapsed_ms=statistics.median(r.elapsed_ms for r in measured),
                client_ms=statistics.median(r.client_ms for r in measured),
                reads=last.reads,
                operators=plan_operators(last.plan_xml),
                missing_indexes=missing_indexes(last.plan_xml),
            )
            results.append(result)
            log(f"  {result.name:<42} rows {result.rows:>6,}  reads {result.total_reads:>9,}  "
                f"cpu {result.cpu_ms:>7.0f} ms  elapsed {result.elapsed_ms:>7.0f} ms")
        for statement in ("SET STATISTICS XML OFF;", "SET STATISTICS TIME OFF;", "SET STATISTICS IO OFF;"):
            conn.execute(statement)
        sizes = table_sizes(conn)
        indexes = index_list(conn)
    write_outputs(target, label, runs, results, sizes, indexes)
    return results


def table_sizes(conn: pyodbc.Connection) -> list[tuple]:
    return [tuple(r) for r in conn.execute("""
        SELECT t.name, SUM(CASE WHEN p.index_id IN (0, 1, 5) THEN p.row_count ELSE 0 END) AS row_count,
               CAST(SUM(p.used_page_count) * 8 / 1024.0 AS DECIMAL(10, 1)) AS used_mb
        FROM sys.dm_db_partition_stats AS p
        JOIN sys.tables AS t ON t.object_id = p.object_id
        WHERE t.schema_id = SCHEMA_ID(N'dwh')
        GROUP BY t.name
        ORDER BY t.name;""").fetchall()]


def index_list(conn: pyodbc.Connection) -> list[tuple]:
    # Columnstore indexes list their columns as "included" (no key order); size = used pages of the index.
    return [tuple(r) for r in conn.execute("""
        SELECT t.name, i.name, i.type_desc,
               STRING_AGG(CASE WHEN ic.is_included_column = 0 AND ic.key_ordinal > 0 THEN c.name END, ', ')
                   WITHIN GROUP (ORDER BY ic.key_ordinal) AS key_columns,
               STRING_AGG(CASE WHEN ic.is_included_column = 1 OR ic.key_ordinal = 0 THEN c.name END, ', ')
                   AS included,
               (SELECT CAST(SUM(p.used_page_count) * 8 / 1024.0 AS DECIMAL(10, 1))
                FROM sys.dm_db_partition_stats AS p
                WHERE p.object_id = i.object_id AND p.index_id = i.index_id) AS used_mb
        FROM sys.indexes AS i
        JOIN sys.tables AS t ON t.object_id = i.object_id
        JOIN sys.index_columns AS ic ON ic.object_id = i.object_id AND ic.index_id = i.index_id
        JOIN sys.columns AS c ON c.object_id = ic.object_id AND c.column_id = ic.column_id
        WHERE t.schema_id = SCHEMA_ID(N'dwh') AND t.name LIKE N'Fact%'
        GROUP BY t.name, i.name, i.type_desc, i.object_id, i.index_id
        ORDER BY t.name, i.name;""").fetchall()]


def write_outputs(target: Path, label: str, runs: int, results: list[QueryResult], sizes: list[tuple],
                  indexes: list[tuple]) -> None:
    with (target / "results.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(["query", "rows", "logical_reads", "reads_by_table", "cpu_ms_median", "elapsed_ms_median",
                         "client_ms_median", "plan_operators", "missing_indexes"])
        for r in results:
            writer.writerow([r.name, r.rows, r.total_reads, "; ".join(f"{t}={n}" for t, n in r.reads.items()),
                             r.cpu_ms, r.elapsed_ms, round(r.client_ms, 1), " | ".join(r.operators),
                             " | ".join(r.missing_indexes)])

    lines = [f"# Benchmark: {label}", "",
             f"Warm cache, 1 warm-up + {runs} measured runs per query, medians. Logical reads = 8 KB pages read "
             "(incl. LOB/columnstore), the deterministic metric.", "",
             "| Query | Rows | Logical reads | CPU ms | Elapsed ms | Client ms |",
             "|-------|-----:|--------------:|-------:|-----------:|----------:|"]
    lines += [f"| {r.name} | {r.rows:,} | {r.total_reads:,} | {r.cpu_ms:.0f} | {r.elapsed_ms:.0f} | "
              f"{r.client_ms:.0f} |" for r in results]
    lines += ["", "## Plans (operators reading tables, actual rows)", ""]
    for r in results:
        lines.append(f"- **{r.name}**: " + "; ".join(r.operators))
        lines += [f"  - missing index: {m}" for m in r.missing_indexes]
    lines += ["", "## Tables", "", "| Table | Rows | Used MB |", "|-------|-----:|--------:|"]
    lines += [f"| {name} | {rows:,} | {mb} |" for name, rows, mb in sizes]
    lines += ["", "## Fact indexes", "", "| Table | Index | Type | Key | Included | Used MB |",
              "|---|---|---|---|---|--:|"]
    lines += [f"| {t} | {i} | {ty} | {k or ''} | {inc or ''} | {mb} |" for t, i, ty, k, inc, mb in indexes]
    (target / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--label", required=True, help="result folder name, e.g. baseline or indexed")
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--database", help="override MSSQL_DATABASE")
    args = parser.parse_args(argv)
    try:
        settings = load_settings()
        if args.database:
            settings = settings.with_database(args.database)
        print(f"Benchmark '{args.label}' on {settings.database}, {args.runs} runs per query")
        results = benchmark(settings, args.label, args.runs)
    except (SettingsError, BenchmarkError, pyodbc.Error) as exc:
        print(f"Result: FAILED - {exc}", file=sys.stderr)
        return 1
    print(f"Result: PASSED - {len(results)} queries; see docs/performance/{args.label}/summary.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
