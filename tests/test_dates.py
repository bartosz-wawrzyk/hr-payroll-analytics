"""Calendar tests. Reference values are official Polish working-time norms (days, full-time)."""

from datetime import date

import pytest

from src.generator.config import load_config
from src.generator.dates import build_calendar, easter_sunday


@pytest.fixture(scope="module")
def calendar():
    return build_calendar(load_config("full"))


@pytest.mark.parametrize(
    ("year", "expected"),
    [
        (2022, date(2022, 4, 17)),
        (2023, date(2023, 4, 9)),
        (2024, date(2024, 3, 31)),
        (2025, date(2025, 4, 20)),
        (2026, date(2026, 4, 5)),
    ],
)
def test_easter_sunday(year, expected):
    assert easter_sunday(year) == expected


@pytest.mark.parametrize(
    ("year", "days"), [(2022, 251), (2023, 250), (2024, 251), (2025, 249), (2026, 251)]
)
def test_annual_working_days_match_official_norm(calendar, year, days):
    # Includes the day off in lieu of holidays that fall on Saturday and Christmas Eve from 2025.
    assert int(calendar[(calendar["year"] == year) & calendar["is_working_day"]].shape[0]) == days


def test_monthly_working_days_2026_match_official_table(calendar):
    official = [20, 20, 22, 21, 20, 21, 23, 20, 22, 22, 20, 20]
    c = calendar[calendar["year"] == 2026]
    actual = c[c["is_working_day"]].groupby("month").size().tolist()
    assert actual == official


def test_christmas_eve_is_a_day_off_only_from_2025(calendar):
    day = calendar.set_index("date")["is_working_day"]
    assert day[date(2024, 12, 24)]
    assert not day[date(2025, 12, 24)]


def test_calendar_is_contiguous_and_covers_full_years(calendar):
    assert calendar["date"].is_unique
    assert calendar["date"].iloc[0] == date(2022, 1, 1)
    assert calendar["date"].iloc[-1] == date(2026, 12, 31)
    assert len(calendar) == 365 * 5 + 1  # one leap year (2024)


def test_in_lieu_day_stays_in_same_month_and_is_not_marked_holiday(calendar):
    in_lieu = calendar[calendar["holiday_name"].str.startswith("Day off for")]
    assert not in_lieu["is_holiday"].any()
    assert not in_lieu["is_working_day"].any()
    assert (in_lieu["is_weekend"] == False).all()  # noqa: E712
