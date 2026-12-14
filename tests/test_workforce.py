"""Workforce simulation: invariants, planted scenarios, determinism and sensitivity of the checks themselves."""

import copy
from dataclasses import replace
from datetime import date, timedelta

import pytest

from src.generator.config import load_config
from src.generator.scenario_log import build_scenario_log
from src.generator.workforce import add_months, simulate_workforce
from src.generator.workforce_checks import check_workforce, workforce_summary


@pytest.fixture(scope="module")
def ci():
    cfg = load_config("ci")
    return cfg, simulate_workforce(cfg)


@pytest.fixture(scope="module")
def full():
    cfg = load_config("full")
    return cfg, simulate_workforce(cfg)


def failed(cfg, tables):
    return [c.name for c in check_workforce(cfg, tables) if not c.ok]


# --- invariants -------------------------------------------------------------------------------------
def test_ci_workforce_passes_all_checks(ci):
    assert failed(*ci) == []


def test_full_workforce_passes_all_checks(full):
    assert failed(*full) == []


def test_full_headcount_follows_the_plan(full):
    cfg, t = full
    summary = workforce_summary(cfg, t)
    assert summary["headcount_start"].iloc[0] == 800
    assert 950 <= summary["headcount_end"].iloc[-1] <= 1050
    assert summary["turnover_annualized_pct"].between(5, 25).all()


# --- determinism ------------------------------------------------------------------------------------
def test_same_seed_gives_identical_tables(ci):
    cfg, first = ci
    second = simulate_workforce(cfg)
    for name, df in first.items():
        assert df.equals(second[name]), name


def test_different_seed_changes_the_data(ci):
    cfg, first = ci
    params = copy.deepcopy(cfg.params)
    params["project"]["seed"] = cfg.seed + 1
    other = simulate_workforce(replace(cfg, params=params))
    assert not first["employees"].equals(other["employees"])


# --- planted scenarios ------------------------------------------------------------------------------
def test_s05_all_logistics_staff_moved_to_operations_on_the_closing_date(full):
    cfg, t = full
    em = t["employment"]
    moved = em[(em["valid_from"] == date(2023, 1, 1)) & (em["change_reason"] == "REORGANIZATION")]
    last_day = em[(em["valid_to"] == date(2022, 12, 31)) & (em["department_id"] == "DEP08")]
    assert len(moved) == len(last_day) > 50
    assert set(moved["department_id"]) == {"DEP07"}  # Operations


def test_s06_sixty_employees_move_into_the_new_department(full):
    cfg, t = full
    em = t["employment"]
    moved = em[(em["valid_from"] == date(2024, 7, 1)) & (em["change_reason"] == "REORGANIZATION")]
    assert len(moved) == 60
    previous = em.merge(moved[["employee_id"]], on="employee_id")
    sources = previous[previous["valid_to"] == date(2024, 6, 30)]["department_id"].value_counts().to_dict()
    assert sources == {"DEP01": 25, "DEP03": 35}  # Sales, Customer Support


def test_annual_raises_are_dated_1_april_and_positive(full):
    cfg, t = full
    sal = t["salary_history"].sort_values(["employee_id", "effective_date"])
    raises = sal[sal["change_reason"] == "ANNUAL_RAISE"]
    assert {(d.month, d.day) for d in raises["effective_date"]} == {(4, 1)}
    previous_rate = sal.groupby("employee_id")["monthly_rate_fte1"].shift(1).loc[raises.index]
    assert (raises["monthly_rate_fte1"] > previous_rate).all()


def test_transfers_and_promotions_change_what_they_claim(full):
    cfg, t = full
    em = t["employment"].sort_values(["employee_id", "valid_from"])
    prev_dept = em.groupby("employee_id")["department_id"].shift(1)
    prev_pos = em.groupby("employee_id")["position_id"].shift(1)
    assert (
        em.loc[em["change_reason"] == "TRANSFER", "department_id"] != prev_dept[em["change_reason"] == "TRANSFER"]
    ).all()
    assert (
        em.loc[em["change_reason"] == "PROMOTION", "position_id"] != prev_pos[em["change_reason"] == "PROMOTION"]
    ).all()


def test_slowdown_year_hires_roughly_replace_leavers(full):
    cfg, t = full
    summary = workforce_summary(cfg, t).set_index("year")
    growth_2025 = summary.loc[2025, "headcount_end"] - summary.loc[2025, "headcount_start"]
    growth_2024 = summary.loc[2024, "headcount_end"] - summary.loc[2024, "headcount_start"]
    assert growth_2025 < growth_2024 / 2  # S12: replacements only (S14 adds a few IT hires)


# --- the checks must be able to fail ----------------------------------------------------------------
def test_check_detects_termination_before_hire(ci):
    cfg, t = ci
    broken = {k: v.copy() for k, v in t.items()}
    broken["terminations"].loc[0, "termination_date"] = date(1999, 1, 1)
    assert "terminations: after hire date" in failed(cfg, broken)


def test_check_detects_overlapping_employment(ci):
    cfg, t = ci
    broken = {k: v.copy() for k, v in t.items()}
    multi = broken["employment"][broken["employment"].duplicated("employee_id", keep=False)].index[1]
    broken["employment"].loc[multi, "valid_from"] -= timedelta(days=5)
    assert "employment: periods are contiguous, no overlap" in failed(cfg, broken)


def test_check_detects_salary_below_minimum_wage(ci):
    cfg, t = ci
    broken = {k: v.copy() for k, v in t.items()}
    broken["salary_history"].loc[0, "monthly_rate_fte1"] = 1000.0
    assert "salary: every rate at or above the minimum wage on its date" in failed(cfg, broken)


def test_check_detects_department_without_head(ci):
    cfg, t = ci
    broken = {k: v.copy() for k, v in t.items()}
    em = broken["employment"]
    em.loc[em["position_id"] == "P01", "position_id"] = "P02"
    assert any(name.startswith("structure:") for name in failed(cfg, broken))


# --- scenario log and helpers -----------------------------------------------------------------------
def test_scenario_log_lists_all_scenarios_of_the_full_period():
    log = build_scenario_log(load_config("full"))
    assert list(log["scenario_id"]) == [f"S{i:02d}" for i in range(1, 16)]
    assert (log["start"] <= log["end"]).all()


def test_scenario_log_skips_scenarios_outside_the_ci_period():
    log = build_scenario_log(load_config("ci"))
    assert "S05" not in set(log["scenario_id"])  # 2023-01-01, before the ci window
    assert "S06" in set(log["scenario_id"])


@pytest.mark.parametrize(
    ("day", "months", "expected"),
    [
        (date(2024, 1, 31), 1, date(2024, 2, 29)),
        (date(2024, 11, 15), 3, date(2025, 2, 15)),
        (date(2025, 3, 1), -3, date(2024, 12, 1)),
    ],
)
def test_add_months(day, months, expected):
    assert add_months(day, months) == expected
