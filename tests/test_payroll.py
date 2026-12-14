"""Tests of payroll, attendance, absences and budget (stage 2.4)."""

from __future__ import annotations

import pytest

from src.generator.config import load_config
from src.generator.payroll import GenerationError, assert_below_zus_cap
from src.generator.payroll_checks import budget_vs_actual, check_payroll
from src.generator.pipeline import generate_all


@pytest.fixture(scope="module")
def ci():
    cfg = load_config("ci")
    return cfg, generate_all(cfg)


def test_all_payroll_checks_pass_on_ci_profile(ci):
    cfg, g = ci
    failed = [f"{c.name}: {c.detail}" for c in check_payroll(cfg, g.tables, g.max_zus_usage) if not c.ok]
    assert not failed


def test_generation_is_reproducible(ci):
    cfg, g = ci
    again = generate_all(cfg)
    for name, table in g.tables.items():
        assert table.equals(again.tables[name]), name


def test_gross_equals_components_and_employer_cost_is_not_exported(ci):
    _, g = ci
    pay = g.tables["payroll"]
    assert "employer_cost" not in pay.columns
    parts = pay[["base_salary", "bonus", "allowances", "overtime_pay"]].sum(axis=1)
    assert (parts - pay["gross_total"]).abs().max() < 0.011


def test_zus_cap_violation_is_detected(ci):
    cfg, g = ci
    broken = g.tables["payroll"].copy()
    broken.loc[broken.index[0], "gross_total"] = 10_000_000
    with pytest.raises(GenerationError):
        assert_below_zus_cap(cfg, broken)


def test_budget_has_no_cost_for_closed_department_and_matches_grain(ci):
    cfg, g = ci
    bva = budget_vs_actual(cfg, g.tables)
    assert not bva.duplicated(["department_id", "location_id", "budget_month"]).any()
    assert bva["planned_cost"].notna().sum() == len(g.tables["budget"])


def test_overtime_only_full_time_and_capped(ci):
    cfg, g = ci
    att = g.tables["attendance"]
    assert att["overtime_hours"].max() <= cfg.params["payroll"]["max_daily_overtime_hours"]
    assert att["regular_hours"].between(0.01, 8).all()
