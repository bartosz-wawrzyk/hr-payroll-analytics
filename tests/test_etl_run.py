"""Stage 4.2 without a database: order of the steps, recording of failures, exit codes."""

from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pyodbc
import pytest

from src.etl import run as etl
from src.etl.load_warehouse import LoadParameters, TableChange, combine_changes
from src.etl.run_log import EtlBusyError
from src.etl.settings import DbSettings, SettingsError
from src.etl.staging import StagingError
from src.validation.validate_staging import QualityGateError

SETTINGS = DbSettings("nowhere", 1, "db", "driver", False, "hr_etl", "x", "")
PARAMS = LoadParameters(date(2025, 6, 30), Decimal("0.2"), "test")


@pytest.fixture
def world(monkeypatch):
    """Replaces everything that needs the database; `calls` is the order of work, `runs`/`steps` the log tables."""
    w = SimpleNamespace(calls=[], runs=[], steps=[], changes=[], watermarks=[], checks={"a": 0, "b": 0}, fail={},
                        last_payroll=date(2025, 6, 1))

    def action(name, result=None):
        def call(*args, **kwargs):
            w.calls.append(name)
            if name in w.fail:
                raise w.fail[name]
            return result() if callable(result) else result
        return call

    @contextmanager
    def lock(settings):
        yield "log connection"

    def load(settings, step, **kwargs):
        changes = {"dimensions": [TableChange("DimEmployee", 1, 2, 1, 0), TableChange("FactPayroll", 0, 0, 5, 0)],
                   "facts": [TableChange("FactPayroll", 7, 0, 1, 3)]}
        return action(step, changes[step])()

    monkeypatch.setattr(etl, "exclusive_run", lock)
    monkeypatch.setattr(etl, "close_interrupted_runs", lambda conn: 0)
    monkeypatch.setattr(etl, "start_run", lambda conn, mode, path: w.runs.append({"mode": mode}) or 7)
    monkeypatch.setattr(etl, "finish_run", lambda conn, run_id, **kw: w.runs[-1].update(kw))
    monkeypatch.setattr(etl, "start_step", lambda conn, run_id, number, name: w.steps.append([number, name, None]))
    monkeypatch.setattr(etl, "finish_step",
                        lambda conn, run_id, number, *, succeeded, detail: w.steps[-1].__setitem__(2, succeeded))
    monkeypatch.setattr(etl, "record_table_change", lambda conn, run_id, *change: w.changes.append(change))
    monkeypatch.setattr(etl, "load_batch", action("staging", [SimpleNamespace(rows=60), SimpleNamespace(rows=40)]))
    monkeypatch.setattr(etl, "run_validation",
                        action("validation", SimpleNamespace(rejections=pd.DataFrame({"x": [1, 2]}))))
    monkeypatch.setattr(etl, "reset_warehouse", action("reset"))
    monkeypatch.setattr(etl, "check_extract", action("extract check", {"payroll": (100, 1), "budget": (5, 0)}))
    monkeypatch.setattr(etl, "set_watermarks", lambda settings, run_id: w.watermarks.append(run_id))
    monkeypatch.setattr(etl, "last_payroll_month", lambda settings: w.last_payroll)
    monkeypatch.setattr(etl, "run_load", load)
    monkeypatch.setattr(etl, "run_checks", action("checks", lambda: w.checks))
    return w


def go(mode="incremental"):
    return etl.run_pipeline(SETTINGS, mode, Path("data"), log=lambda _: None, parameters=PARAMS)


def test_incremental_run_records_counts_and_changes(world):
    summary = go()
    assert world.calls == ["staging", "validation", "extract check", "dimensions", "facts", "checks"]
    assert world.steps == [[i + 1, name, True] for i, name in enumerate(world.calls)]
    assert world.runs == [{"mode": "INCREMENTAL", "succeeded": True, "rows_read": 100, "rows_rejected": 2,
                           "rows_loaded": 10}]  # 1 + 2 + 7 inserted or updated
    assert summary.changes["FactPayroll"] == TableChange("FactPayroll", 7, 0, 6, 3)
    assert len(world.changes) == 3 and world.watermarks == [7]


def test_full_run_resets_after_the_validation_and_compares_nothing(world):
    go("full")
    assert world.watermarks == [7]
    assert world.calls == ["staging", "validation", "reset", "dimensions", "facts", "checks"]  # nothing compared


@pytest.mark.parametrize("mode", ["full", "incremental"])
@pytest.mark.parametrize("step", ["staging", "validation", "dimensions", "facts", "checks"])
def test_failure_stops_the_run_and_is_recorded_and_raised(world, mode, step):
    world.fail[step] = pyodbc.Error("HY000", "boom")
    with pytest.raises(pyodbc.Error, match="boom"):
        go(mode)
    assert world.calls[-1] == step
    assert world.steps[-1][1:] == [step, False] and all(s[2] for s in world.steps[:-1])
    assert world.runs[0]["succeeded"] is False
    message = world.runs[0]["error_message"]
    assert message.startswith(f"step {step}: Error:") and "boom" in message


def test_quality_gate_leaves_the_warehouse_untouched_and_logs_the_rejections(world):
    result = SimpleNamespace(rejections=pd.DataFrame({"x": range(50)}))
    world.fail["validation"] = QualityGateError("too many", result)
    with pytest.raises(QualityGateError):
        go("full")
    assert "reset" not in world.calls
    assert (world.runs[0]["rows_read"], world.runs[0]["rows_rejected"], world.runs[0]["rows_loaded"]) == (100, 50, None)


def test_refused_extract_changes_nothing(world):
    world.fail["extract check"] = pyodbc.Error("42000", "older")
    with pytest.raises(pyodbc.Error, match="older"):
        go()
    assert world.calls[-1] == "extract check" and world.changes == [] and world.watermarks == []


@pytest.mark.parametrize(("step", "written"), [("dimensions", []), ("facts", []), ("checks", [7])])
def test_watermark_moves_only_when_the_facts_are_loaded(world, step, written):
    world.fail[step] = pyodbc.Error("HY000", "boom")
    with pytest.raises(pyodbc.Error):
        go()
    assert world.watermarks == written


@pytest.mark.parametrize("mode", ["full", "incremental"])
@pytest.mark.parametrize("last", [date(2025, 5, 1), None])
def test_missing_payroll_of_the_cutoff_month_stops_the_run(world, mode, last):
    world.last_payroll = last
    with pytest.raises(etl.ExtractError, match="no payroll for 2025-06"):
        go(mode)
    assert "reset" not in world.calls and "dimensions" not in world.calls
    assert world.steps[-1][1:] == ["extract check", False] and world.runs[0]["succeeded"] is False


@pytest.mark.parametrize(("checks", "message"), [({"a": 0, "b": 3}, r"b \(3\)"), ({}, "none ran")])
def test_failed_or_missing_checks_fail_the_run(world, checks, message):
    world.checks = checks
    with pytest.raises(etl.CheckError, match=message):
        go()
    assert world.runs[0]["succeeded"] is False


def test_interruption_by_the_user_is_recorded(world):
    world.fail["facts"] = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        go()
    assert world.runs[0]["succeeded"] is False


def test_unreachable_log_does_not_hide_the_original_error(world, monkeypatch):
    world.fail["facts"] = StagingError("the real reason")

    def broken(*args, **kwargs):
        raise pyodbc.Error("08S01", "connection lost")

    monkeypatch.setattr(etl, "finish_run", broken)
    with pytest.raises(StagingError, match="the real reason"):
        go()


def test_unknown_mode_is_refused_before_anything_runs(world):
    with pytest.raises(SettingsError, match="Unknown mode"):
        go("partial")
    assert world.runs == [] and world.calls == []


@pytest.mark.parametrize(("error", "code", "text"), [
    (None, 0, "Result: PASSED - run_id 7, 100 rows read, 2 rejected, 10 written"),
    (StagingError("bad file"), 1, "Result: FAILED - bad file"),
    (EtlBusyError("busy"), 3, "Result: NOT STARTED - busy"),
])
def test_exit_code_and_message(world, monkeypatch, capsys, error, code, text):
    monkeypatch.setattr(etl, "load_settings", lambda: SETTINGS)
    monkeypatch.setattr(etl, "read_parameters", lambda cutoff: PARAMS)
    if error:
        world.fail["staging"] = error
    assert etl.main(["--mode", "incremental", "--source", "data"]) == code
    output = capsys.readouterr()
    assert text in (output.err if error else output.out)


def test_changes_of_one_table_are_added_up():
    rows = [("DimEmployee", 0, 0, 1, 0), ("FactPayroll", 0, 0, 5, 0), ("FactPayroll", 2, 3, 1, 4)]
    assert combine_changes(rows) == [TableChange("DimEmployee", 0, 0, 1, 0), TableChange("FactPayroll", 2, 3, 6, 4)]
