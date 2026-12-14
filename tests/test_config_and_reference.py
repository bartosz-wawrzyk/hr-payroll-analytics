"""Configuration, statutory values and reference datasets."""

from datetime import date

import pytest

from src.generator.checks import run_config_checks, zus_cap_headroom
from src.generator.cli import build_datasets, export, main
from src.generator.config import ConfigError, load_config
from src.generator.economy import market_index, minimum_wage_on, zus_annual_cap
from src.generator.reference import build_departments, build_locations, build_positions


@pytest.mark.parametrize("profile", ["full", "ci"])
def test_all_config_checks_pass(profile):
    failed = [c for c in run_config_checks(load_config(profile)) if not c.ok]
    assert not failed, failed


def test_unknown_profile_is_rejected():
    with pytest.raises(ConfigError):
        load_config("does-not-exist")


def test_profile_overrides_period_and_workforce():
    full, ci = load_config("full"), load_config("ci")
    assert full.start_date == date(2022, 1, 1) and full.cutoff_date == date(2026, 11, 30)
    assert ci.start_date == date(2024, 1, 1) and ci.cutoff_date == date(2025, 6, 30)
    assert ci.params["workforce"]["opening_headcount"] == 80
    assert ci.params["payroll"]["employer_contribution_rate"] == 0.2048  # untouched sections survive the merge


def test_employer_rate_components_sum_to_parameter():
    assert round(9.76 + 6.50 + 1.67 + 2.45 + 0.10, 2) == 20.48


@pytest.mark.parametrize(
    ("day", "amount"),
    [
        (date(2022, 6, 30), 3010),
        (date(2023, 6, 30), 3490),
        (date(2023, 7, 1), 3600),
        (date(2024, 7, 1), 4300),
        (date(2026, 11, 30), 4806),
    ],
)
def test_minimum_wage_steps(day, amount):
    assert minimum_wage_on(load_config("full"), day) == amount


def test_zus_caps_are_thirty_times_forecast_average_wage():
    cfg = load_config("full")
    assert zus_annual_cap(cfg, 2025) == 30 * 8673
    assert zus_annual_cap(cfg, 2026) == 30 * 9420


def test_market_index_compounds_from_band_price_year():
    cfg = load_config("full")
    assert market_index(cfg, 2022) == 1.0
    assert market_index(cfg, 2023) == pytest.approx(1.09)
    assert market_index(cfg, 2024) == pytest.approx(1.09 * 1.07)


def test_worst_case_gross_never_exceeds_zus_cap():
    assert (zus_cap_headroom(load_config("full"))["headroom_pct"] >= 0).all()


def test_reference_row_counts():
    cfg = load_config("full")
    assert len(build_locations(cfg)) == 5
    assert len(build_departments(cfg)) == 13  # 12 at start + Customer Success created later
    assert len(build_positions(cfg)) == 40


def test_ci_profile_skips_department_closed_before_period():
    ci = build_departments(load_config("ci"))
    assert "LOG" not in set(ci["department_code"])  # closed 2022-12-31, before the ci window
    assert "CSU" in set(ci["department_code"])


def test_department_validity_and_modified_at():
    deps = build_departments(load_config("full")).set_index("department_code")
    assert deps.loc["LOG", "valid_to"] == date(2022, 12, 31)
    assert deps.loc["LOG", "modified_at"] == date(2023, 1, 1)
    assert deps.loc["CSU", "valid_from"] == date(2024, 7, 1)
    assert deps["modified_at"].ge(deps["valid_from"]).all()


def test_export_is_deterministic_and_csv_format_is_clean(tmp_path):
    cfg = load_config("ci")
    first = export(build_datasets(cfg), tmp_path / "a")
    second = export(build_datasets(cfg), tmp_path / "b")
    assert first == second
    raw = (tmp_path / "a" / "locations.csv").read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")  # no BOM
    assert b"\r" not in raw  # LF only
    assert b"LOC01,Warszawa,1" in raw  # booleans exported as 1/0


def test_cli_returns_zero_on_valid_config(tmp_path, capsys):
    assert main(["--profile", "ci", "--out", str(tmp_path)]) == 0
    assert "Result: PASSED" in capsys.readouterr().out
