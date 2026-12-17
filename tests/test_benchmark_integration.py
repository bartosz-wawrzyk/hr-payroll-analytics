"""Stage 3.3b against SQL Server: every benchmark query runs and its statistics and plan are captured.
Run with: pytest -m integration (ci profile, clean data, separate test database)."""

import os

import pytest

from src.etl.load_staging import run_staging_load
from src.etl.load_warehouse import run_load
from src.etl.settings import load_settings
from src.etl.setup_db import setup_database
from src.generator.cli import export, produce
from src.generator.config import load_config
from src.performance.benchmark import QUERY_DIR, benchmark
from src.performance.experiment import EXPERIMENT_DIR, apply_script

pytestmark = pytest.mark.integration


def quiet(_: str) -> None:
    pass


@pytest.fixture(scope="module")
def db(tmp_path_factory):
    base = load_settings()
    settings = base.with_database(os.environ.get("MSSQL_TEST_DATABASE", "HRPayrollDW_test"))
    assert settings.database != base.database, "integration tests must not run on the working database"
    setup_database(settings, recreate=True, log=quiet)
    cfg = load_config("ci")
    source = tmp_path_factory.mktemp("ci")
    export(produce(cfg, None, clean=True)[1], source)
    run_staging_load(settings, source, log=quiet)
    run_load(settings, "all", cfg.cutoff_date, log=quiet)
    return settings


def test_every_query_returns_rows_reads_and_a_plan(db, tmp_path):
    results = benchmark(db, "test", runs=1, output_dir=tmp_path, log=quiet)
    assert [r.name for r in results] == sorted(p.stem for p in QUERY_DIR.glob("*.sql"))
    for r in results:
        assert r.rows > 0, r.name
        assert r.total_reads > 0, r.name
        assert any(op.split(" dwh.")[1].startswith("Fact") for op in r.operators if " dwh." in op), r.name
        assert (tmp_path / "test" / "plans" / f"{r.name}.sqlplan").read_text(encoding="utf-8").lstrip().startswith("<")
    summary = (tmp_path / "test" / "summary.md").read_text(encoding="utf-8")
    assert "FactAttendance" in summary and "PK_FactAttendance" in summary
    assert (tmp_path / "test" / "results.csv").read_text(encoding="utf-8").count("\n") == len(results) + 1


@pytest.mark.parametrize("variant", ["btree", "columnstore"])
def test_index_variants_keep_results_and_etl_working(db, tmp_path, variant):
    """The experiment scripts apply on a loaded warehouse, the ETL still runs, every query returns the same rows."""
    baseline = {r.name: r.rows for r in benchmark(db, "before", runs=1, output_dir=tmp_path, log=quiet)}
    try:
        apply_script(db, EXPERIMENT_DIR / f"{variant}.sql")
        post_load = EXPERIMENT_DIR / f"{variant}_post_load.sql"
        if post_load.is_file():
            apply_script(db, post_load)
        changes = run_load(db, "all", load_config("ci").cutoff_date, log=quiet)
        assert all((c.inserted, c.updated, c.deleted) == (0, 0, 0) for c in changes)
        results = benchmark(db, variant, runs=1, output_dir=tmp_path, log=quiet)
        assert {r.name: r.rows for r in results} == baseline
        summary = (tmp_path / variant / "summary.md").read_text(encoding="utf-8")
        expected = "NCCI_FactAttendance" if variant == "columnstore" else "IX_FactAttendance_employee"
        assert expected in summary
    finally:
        apply_script(db, EXPERIMENT_DIR / "drop.sql")
