"""One index experiment end to end, so that every variant is measured in exactly the same way (stage 3.3b).

    python -m src.performance.experiment --variant baseline --recreate-database
    python -m src.performance.experiment --variant btree --recreate-database
    python -m src.performance.experiment --variant columnstore --recreate-database

Steps (each timed; the ETL cost of an index is part of the result, not only the query speed):
  1. rebuild the database (setup_db --recreate)       -> the working database is DROPPED and rebuilt from files,
  2. drop every analytic index that setup created, then create the variant's indexes on the empty tables
     (sql/indexes/experiments/drop.sql + <variant>.sql; baseline = clustered primary keys only),
  3. staging + warehouse load of the extract 2026-09-30 (first load: inserts),
  4. staging + warehouse load of the whole window      (incremental load),
  5. warehouse load again                              (idempotent run, nothing changes),
  6. post-load maintenance                             (<variant>_post_load.sql, if any; the warehouse load
                                                       already compresses columnstore delta groups),
  7. query benchmark                                   -> docs/performance/<variant>/ (+ etl_timings in summary.md).
"""

from __future__ import annotations

import argparse
import csv
import sys
import time
from collections.abc import Callable
from datetime import date
from pathlib import Path

import pyodbc

from src.etl.db import ScriptError, connection, run_script
from src.etl.load_staging import run_staging_load
from src.etl.load_warehouse import run_load
from src.etl.settings import REPO_ROOT, DbSettings, SettingsError, load_settings
from src.etl.setup_db import setup_database
from src.etl.staging import StagingError
from src.performance.benchmark import OUTPUT_DIR, BenchmarkError, benchmark

EXPERIMENT_DIR = REPO_ROOT / "sql" / "indexes" / "experiments"
VARIANTS = ("baseline", "btree", "columnstore")
EXTRACT_DIR = REPO_ROOT / "data" / "tmp_full_0930"
EXTRACT_CUTOFF = date(2026, 9, 30)
FULL_DIR = REPO_ROOT / "data" / "tmp_full_clean"


def apply_script(settings: DbSettings, path: Path) -> None:
    with connection(settings, admin=True, autocommit=True) as conn:
        run_script(conn, path)


def run_experiment(settings: DbSettings, variant: str, runs: int = 5,
                   log: Callable[[str], None] = print) -> list[tuple[str, float]]:
    if variant not in VARIANTS:
        raise SettingsError(f"Unknown variant {variant!r}; use one of {', '.join(VARIANTS)}")
    for folder in (EXTRACT_DIR, FULL_DIR):
        if not folder.is_dir():
            raise SettingsError(f"{folder} not found; generate it as in docs/00_verification.md, stage 3.2")

    timings: list[tuple[str, float]] = []

    def quiet(_: str) -> None:
        pass

    def timed(step: str, action: Callable[[], object]) -> None:
        started = time.perf_counter()
        action()
        seconds = time.perf_counter() - started
        timings.append((step, seconds))
        log(f"  {step:<40} {seconds:8.1f} s")

    create = EXPERIMENT_DIR / f"{variant}.sql"
    post_load = EXPERIMENT_DIR / f"{variant}_post_load.sql"

    timed("rebuild database", lambda: setup_database(settings, recreate=True, log=quiet))
    # setup_db creates the adopted indexes (sql/indexes); every variant starts from primary keys only.
    apply_script(settings, EXPERIMENT_DIR / "drop.sql")
    if create.is_file():
        timed("create variant indexes (empty tables)", lambda: apply_script(settings, create))
    timed("staging load: extract 2026-09-30", lambda: run_staging_load(settings, EXTRACT_DIR, log=quiet))
    timed("warehouse load: extract (inserts)", lambda: run_load(settings, "all", EXTRACT_CUTOFF, log=quiet))
    timed("staging load: whole window", lambda: run_staging_load(settings, FULL_DIR, log=quiet))
    timed("warehouse load: whole window (incr.)", lambda: run_load(settings, "all", log=quiet))
    timed("warehouse load: idempotent re-run", lambda: run_load(settings, "all", log=quiet))
    if post_load.is_file():
        timed("post-load index maintenance", lambda: apply_script(settings, post_load))

    benchmark(settings, variant, runs, log=log)
    write_timings(OUTPUT_DIR / variant, timings)
    return timings


def write_timings(target: Path, timings: list[tuple[str, float]]) -> None:
    with (target / "etl_timings.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(["step", "seconds"])
        writer.writerows((step, round(seconds, 2)) for step, seconds in timings)
    lines = ["", "## ETL timings (client clock, one run)", "", "| Step | Seconds |", "|------|--------:|"]
    lines += [f"| {step} | {seconds:.1f} |" for step, seconds in timings]
    with (target / "summary.md").open("a", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--variant", choices=VARIANTS, required=True)
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--recreate-database", action="store_true", required=True,
                        help="confirms that the working database is dropped and rebuilt from data/tmp_full_*")
    args = parser.parse_args(argv)
    try:
        settings = load_settings()
        print(f"Experiment '{args.variant}' on {settings.database} (database is rebuilt)")
        run_experiment(settings, args.variant, args.runs)
    except (SettingsError, ScriptError, StagingError, BenchmarkError, pyodbc.Error) as exc:
        print(f"Result: FAILED - {exc}", file=sys.stderr)
        return 1
    print(f"Result: PASSED - see docs/performance/{args.variant}/summary.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
