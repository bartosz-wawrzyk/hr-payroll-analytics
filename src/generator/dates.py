"""Polish public holidays and the master calendar (calendar.csv / DimDate source)."""

from __future__ import annotations

import calendar as std_calendar
from datetime import date, timedelta
from typing import Any

import pandas as pd

from src.generator.config import Config


def easter_sunday(year: int) -> date:
    """Gregorian Easter Sunday (anonymous / Meeus algorithm)."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    ell = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * ell) // 451
    month, day = divmod(h + ell - 7 * m + 114, 31)
    return date(year, month, day + 1)


def public_holidays(year: int, rules: dict[str, Any]) -> dict[date, str]:
    """All statutory days off of `year` (date -> English name)."""
    holidays: dict[date, str] = {}
    for rule in rules["fixed"]:
        if year >= rule.get("from_year", 0):
            holidays[date(year, rule["month"], rule["day"])] = rule["name"]
    easter = easter_sunday(year)
    for rule in rules["movable"]:
        holidays[easter + timedelta(days=rule["offset"])] = rule["name"]
    return holidays


def _in_lieu_day(holiday: date, blocked: set[date]) -> date:
    """Day off given for a holiday that falls on Saturday.

    Polish law lowers the working-time norm of the month in which the holiday falls, 
    so the replacement day is placed inside the same month: the nearest earlier free weekday, 
    otherwise the nearest later one. The employer's real choice is arbitrary; 
    this deterministic rule reproduces the official monthly norms.
    """
    for step in (-1, 1):
        day = holiday + timedelta(days=step)
        while day.month == holiday.month:
            if day.weekday() < 5 and day not in blocked:
                return day
            day += timedelta(days=step)
    raise ValueError(f"No free weekday for the day off in lieu of {holiday}")


def build_calendar(cfg: Config) -> pd.DataFrame:
    """Calendar from start_date to the end of the cutoff year, one row per day."""
    start, end = cfg.start_date, cfg.calendar_end
    rules = cfg.statutory["public_holidays"]

    holidays: dict[date, str] = {}
    in_lieu: dict[date, str] = {}
    for year in range(start.year, end.year + 1):
        year_holidays = public_holidays(year, rules)
        holidays.update(year_holidays)
        blocked = set(holidays)
        for day, name in sorted(year_holidays.items()):
            if day.weekday() == 5:  # Saturday
                replacement = _in_lieu_day(day, blocked | set(in_lieu))
                in_lieu[replacement] = f"Day off for {name}"

    rows = []
    for day in pd.date_range(start, end, freq="D").date:
        weekday = day.weekday()
        is_holiday = day in holidays
        is_in_lieu = day in in_lieu
        rows.append(
            {
                "date": day,
                "year": day.year,
                "quarter": (day.month - 1) // 3 + 1,
                "month": day.month,
                "month_name": std_calendar.month_name[day.month],
                "iso_week": day.isocalendar()[1],
                "day_of_week": weekday + 1,  # ISO: Monday = 1
                "is_weekend": weekday >= 5,
                "is_holiday": is_holiday,
                "holiday_name": holidays.get(day) or in_lieu.get(day) or "",
                "is_working_day": weekday < 5 and not is_holiday and not is_in_lieu,
            }
        )
    return pd.DataFrame(rows)
