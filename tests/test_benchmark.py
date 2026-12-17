"""Stage 3.3b without a database: parsing of statistics messages and showplan XML."""

import pytest

from src.performance.benchmark import BenchmarkError, missing_indexes, parse_io, parse_time, plan_operators

PREFIX = "[01000] [Microsoft][ODBC Driver 18 for SQL Server][SQL Server]"

MESSAGES = [
    PREFIX + "SQL Server parse and compile time: \n   CPU time = 16 ms, elapsed time = 20 ms.",
    PREFIX + "Table 'FactAttendance'. Scan count 5, logical reads 7066, physical reads 0, page server reads 0, "
             "read-ahead reads 0, page server read-ahead reads 0, lob logical reads 120, lob physical reads 0.",
    PREFIX + "Table 'Worktable'. Scan count 0, logical reads 0, physical reads 0, lob logical reads 0.",
    PREFIX + "Table 'DimDate'. Scan count 1, logical reads 15, physical reads 0, lob logical reads 0.",
    PREFIX + " SQL Server Execution Times:\n   CPU time = 250 ms,  elapsed time = 98 ms.",
]

PLAN = """<?xml version="1.0" encoding="utf-16"?>
<ShowPlanXML xmlns="http://schemas.microsoft.com/sqlserver/2004/07/showplan"><BatchSequence><Batch><Statements>
<StmtSimple><QueryPlan>
  <MissingIndexes><MissingIndexGroup Impact="93.4"><MissingIndex Database="[HRPayrollDW]" Schema="[dwh]"
      Table="[FactAttendance]">
    <ColumnGroup Usage="EQUALITY"><Column Name="[employee_id]" ColumnId="2"/></ColumnGroup>
    <ColumnGroup Usage="INCLUDE"><Column Name="[regular_hours]"/><Column Name="[overtime_hours]"/></ColumnGroup>
  </MissingIndex></MissingIndexGroup></MissingIndexes>
  <RelOp PhysicalOp="Hash Match" LogicalOp="Inner Join">
    <Hash>
      <RelOp PhysicalOp="Clustered Index Scan" LogicalOp="Clustered Index Scan" EstimatedExecutionMode="Row">
        <RunTimeInformation>
          <RunTimeCountersPerThread Thread="1" ActualRows="600"/>
          <RunTimeCountersPerThread Thread="2" ActualRows="400"/>
        </RunTimeInformation>
        <IndexScan><Object Database="[HRPayrollDW]" Schema="[dwh]" Table="[FactAttendance]"
            Index="[PK_FactAttendance]"/></IndexScan>
      </RelOp>
    </Hash>
  </RelOp>
</QueryPlan></StmtSimple></Statements></Batch></BatchSequence></ShowPlanXML>"""


def test_io_sums_logical_and_lob_reads_per_table():
    assert parse_io(MESSAGES) == {"FactAttendance": 7186, "Worktable": 0, "DimDate": 15}


def test_time_uses_execution_times_only():
    assert parse_time(MESSAGES) == (250, 98)


def test_missing_time_message_is_an_error():
    with pytest.raises(BenchmarkError):
        parse_time(MESSAGES[1:4])


def test_plan_operators_list_table_access_with_actual_rows():
    assert plan_operators(PLAN) == [
        "Clustered Index Scan dwh.FactAttendance.PK_FactAttendance 1,000 rows"
    ]


def test_missing_index_suggestions_are_reported():
    assert missing_indexes(PLAN) == [
        "impact 93.4%: dwh.FactAttendance (employee_id) INCLUDE (regular_hours, overtime_hours)"
    ]


def test_experiment_rejects_unknown_variant_and_missing_data(monkeypatch, tmp_path):
    import src.performance.experiment as experiment
    from src.etl.settings import DbSettings, SettingsError

    settings = DbSettings("nowhere", 1, "db", "driver", False, "hr_etl", "x", "")
    with pytest.raises(SettingsError, match="Unknown variant"):
        experiment.run_experiment(settings, "hash")
    monkeypatch.setattr(experiment, "EXTRACT_DIR", tmp_path / "missing")
    with pytest.raises(SettingsError, match="not found"):
        experiment.run_experiment(settings, "baseline")


def test_every_variant_except_baseline_has_a_script():
    from src.performance.experiment import EXPERIMENT_DIR, VARIANTS

    assert [v for v in VARIANTS if not (EXPERIMENT_DIR / f"{v}.sql").is_file()] == ["baseline"]
