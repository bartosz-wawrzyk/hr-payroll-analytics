"""Tests of controlled defects (D01-D14), retroactive corrections and incremental extracts (stage 2.5)."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from src.generator.cli import main, produce
from src.generator.config import load_config
from src.generator.defects import check_defects, inject_defects
from src.generator.pipeline import generate_all
from src.generator.versions import KEYS, make_extract

THROUGH = date(2024, 12, 31)


@pytest.fixture(scope="module")
def cfg():
    return load_config("ci")


@pytest.fixture(scope="module")
def gen(cfg):
    return generate_all(cfg)


@pytest.fixture(scope="module")
def defective(cfg, gen):
    return inject_defects(cfg, gen.tables)


def test_every_defect_code_is_injected(defective):
    _, log = defective
    assert set(log["defect_code"]) == {f"D{i:02d}" for i in range(1, 15)}


def test_defects_detectable_by_independent_rules_equal_the_log(defective):
    tables, log = defective
    failed = [text for text, ok, _ in check_defects(tables, log) if not ok]
    assert not failed


def test_input_tables_are_not_modified_by_injection(cfg, gen):
    before = gen.tables["payroll"].copy()
    inject_defects(cfg, gen.tables)
    assert before.equals(gen.tables["payroll"])


def test_defect_selection_is_stable_across_extracts(cfg, gen, defective):
    """A record gets the same defect in every extract (needed for incremental load tests)."""
    _, full_log = defective
    part = make_extract(cfg, gen.tables, gen.history, THROUGH)
    _, part_log = inject_defects(cfg, part, THROUGH)
    for code in ("D06", "D10"):  # many rows, so the 'at least one' fallback never applies
        full_keys = set(full_log.loc[full_log["defect_code"] == code, "record_key"])
        part_keys = set(part_log.loc[part_log["defect_code"] == code, "record_key"])
        assert part_keys and part_keys <= full_keys


def test_clean_mode_has_no_defect_log(cfg):
    _, _, ground = produce(cfg, clean=True)
    assert "defect_log" not in ground


def test_extract_through_cutoff_is_the_full_dataset(cfg, gen):
    assert make_extract(cfg, gen.tables, gen.history, cfg.cutoff_date) is gen.tables


def test_extract_contains_no_row_from_the_future(cfg, gen):
    part = make_extract(cfg, gen.tables, gen.history, THROUGH)
    for name, df in part.items():
        if name == "attendance":
            assert (df["work_date"] <= THROUGH).all()
        elif "modified_at" in df.columns:
            assert (df["modified_at"] <= THROUGH).all(), name
            assert not df.duplicated(KEYS[name]).any(), name  # latest version only


def test_extracts_are_cumulative_and_later_one_has_more_rows(cfg, gen):
    a = make_extract(cfg, gen.tables, gen.history, date(2024, 6, 30))
    b = make_extract(cfg, gen.tables, gen.history, date(2024, 12, 31))
    for name in ("employees", "payroll", "attendance", "absences"):
        assert len(a[name]) < len(b[name]), name


def test_retroactive_correction_shows_first_then_corrected_value(cfg, gen):
    row = gen.corrections.query("file == 'payroll'").iloc[0]
    emp, month = row["record_key"].split("|")
    before = make_extract(cfg, gen.tables, gen.history, row["corrected_modified_at"] - timedelta(days=1))
    after = make_extract(cfg, gen.tables, gen.history, row["corrected_modified_at"])

    def pick(tables):
        pay = tables["payroll"]
        return pay[(pay["employee_id"] == emp) & (pay["pay_month"].astype(str) == month)]

    assert pick(before)["base_salary"].iloc[0] == pytest.approx(row["first_value"])
    assert pick(after)["base_salary"].iloc[0] == pytest.approx(row["corrected_value"])


def test_rows_closed_later_were_exported_open_first(cfg, gen):
    em = gen.tables["employment"]
    closed = em[em["valid_to"].notna() & (em["modified_at"] > em["valid_from"])].iloc[0]
    early = make_extract(cfg, gen.tables, gen.history, closed["modified_at"] - timedelta(days=1))["employment"]
    row = early[(early["employee_id"] == closed["employee_id"]) & (early["valid_from"] == closed["valid_from"])]
    assert len(row) == 1 and row["valid_to"].isna().all()


def test_cli_extract_and_clean_flags(tmp_path, capsys):
    code = main(["--profile", "ci", "--out", str(tmp_path), "--extract-through", "2024-12-31"])
    assert code == 0
    assert (tmp_path / "ground_truth" / "defect_log.csv").is_file()
    code = main(["--profile", "ci", "--out", str(tmp_path / "clean"), "--clean"])
    assert code == 0
    assert not (tmp_path / "clean" / "ground_truth" / "defect_log.csv").exists()
    assert "Result: PASSED" in capsys.readouterr().out
