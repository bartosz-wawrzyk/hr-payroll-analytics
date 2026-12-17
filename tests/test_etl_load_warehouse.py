"""Stage 3.3 without a database: load parameters and step validation."""

from datetime import date
from decimal import Decimal

import pytest

from src.etl.load_warehouse import PROCEDURES, read_parameters, run_load
from src.etl.settings import DbSettings, SettingsError


def test_parameters_come_from_the_config_file():
    params = read_parameters()
    assert params.cutoff == date(2026, 11, 30)
    assert params.employer_rate == Decimal("0.2048")  # exact, no binary float noise
    assert params.source == "config/parameters.yml"


def test_cutoff_override_keeps_the_rate_and_is_recorded():
    params = read_parameters(date(2026, 9, 30))
    assert (params.cutoff, params.employer_rate) == (date(2026, 9, 30), Decimal("0.2048"))
    assert params.source.endswith("--cutoff")


@pytest.mark.parametrize("content", ["period: {}\npayroll: {}\n", "period:\n  cutoff_date: soon\npayroll:\n"
                                     "  employer_contribution_rate: 0.2\n"])
def test_incomplete_config_is_an_error(tmp_path, content):
    path = tmp_path / "parameters.yml"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(SettingsError):
        read_parameters(path=path)


def test_unknown_step_fails_before_connecting():
    settings = DbSettings("nowhere", 1, "db", "driver", False, "hr_etl", "x", "")
    with pytest.raises(SettingsError, match="Unknown step"):
        run_load(settings, "everything")
    assert set(PROCEDURES) == {"dimensions", "facts", "all"}
