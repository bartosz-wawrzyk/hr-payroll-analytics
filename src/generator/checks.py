"""Consistency checks of the configuration. Run before any data is generated."""

from __future__ import annotations

import calendar as std_calendar
from dataclasses import dataclass
from datetime import date

import pandas as pd

from src.generator.config import Config
from src.generator.economy import (
    band_price_year,
    market_index,
    market_raise,
    minimum_wage_on,
    zus_annual_cap,
)


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str = ""


def zus_cap_headroom(cfg: Config) -> pd.DataFrame:
    """Worst-case annual gross of each position per year compared with the ZUS annual cap.

    Worst case = band maximum, raised every year by the market raise x maximum performance 
    multiplier, with the maximum seniority allowance and the maximum bonus. 
    If this stays below the cap, ignoring the cap in the cost model is exact. 
    The generator re-checks every real employee-year at runtime (stage 2.4).
    """
    comp = cfg.params["compensation"]
    pay = cfg.params["payroll"]
    bonus_mult = comp["bonus_max_quarter_factor"] * comp["bonus_max_performance_factor"]

    level = 1.0
    rows = []
    for year in range(band_price_year(cfg), cfg.cutoff_date.year + 1):
        level *= 1.0 + market_raise(cfg, year) * comp["raise_max_performance_multiplier"]
        if year < cfg.start_date.year:
            continue  # raises of earlier years still compound into the level
        cap = zus_annual_cap(cfg, year)
        for pos in cfg.organization["positions"]:
            bonus = comp["bonus_target_by_grade"][pos["grade"]] * bonus_mult
            worst = pos["band"][1] * level * 12 * (1 + pay["seniority_allowance_cap"] + bonus)
            rows.append(
                {
                    "position_id": pos["id"],
                    "grade": pos["grade"],
                    "year": year,
                    "worst_case_gross": round(worst),
                    "zus_cap": cap,
                    "headroom_pct": round((cap - worst) / cap * 100, 1),
                }
            )
    return pd.DataFrame(rows)


def run_config_checks(cfg: Config) -> list[Check]:
    org = cfg.organization
    dep_codes = {d["code"] for d in org["departments"]}
    checks: list[Check] = []

    def add(name: str, ok: bool, detail: str = "") -> None:
        checks.append(Check(name, bool(ok), detail))

    # --- period -----------------------------------------------------------------------------------
    last_day = std_calendar.monthrange(cfg.cutoff_date.year, cfg.cutoff_date.month)[1]
    add(
        "period: start < cutoff",
        cfg.start_date < cfg.cutoff_date,
        f"{cfg.start_date} -> {cfg.cutoff_date}",
    )
    add("period: cutoff is a month end", cfg.cutoff_date.day == last_day, str(cfg.cutoff_date))
    add("period: start is a month start", cfg.start_date.day == 1, str(cfg.start_date))

    # --- shares -----------------------------------------------------------------------------------
    for label, total in {
        "locations share sum = 1": sum(x["headcount_share"] for x in org["locations"]),
        "departments share sum = 1": sum(x["share"] for x in org["departments"]),
        "FTE shares sum = 1": sum(cfg.params["workforce"]["fte_values"].values()),
    }.items():
        add(label, abs(total - 1) < 1e-9, f"sum = {total:.4f}")

    # --- organization -----------------------------------------------------------------------------
    pos_ids = [p["id"] for p in org["positions"]]
    add("positions: unique ids", len(pos_ids) == len(set(pos_ids)), f"{len(pos_ids)} positions")
    add(
        "positions: band_min < band_max", all(p["band"][0] < p["band"][1] for p in org["positions"])
    )
    bad_refs = [
        p["id"]
        for p in org["positions"]
        if p["departments"] != "all" and not set(p["departments"]) <= dep_codes
    ]
    add("positions: department codes exist", not bad_refs, ", ".join(bad_refs))
    loc_ids = {x["id"] for x in org["locations"]}
    bad_locs = [d["code"] for d in org["departments"] if not set(d["locations"]) <= loc_ids]
    add("departments: location ids exist", not bad_locs, ", ".join(bad_locs))
    thin = [
        d["code"]
        for d in org["departments"]
        if sum(
            1
            for p in org["positions"]
            if "per_department" not in p
            and (p["departments"] == "all" or d["code"] in p["departments"])
        )
        < 3
    ]
    add("departments: at least 3 non-head positions", not thin, ", ".join(thin))

    # --- scenarios --------------------------------------------------------------------------------
    scenario_problems = []
    for sid, sc in cfg.scenarios["scenarios"].items():
        for code in sc.get("departments", []):
            if code not in dep_codes:
                scenario_problems.append(f"{sid}: unknown department {code}")
        if "start" in sc and sc["start"] > sc["end"]:
            scenario_problems.append(f"{sid}: start after end")
    add(
        "scenarios: references and windows valid",
        not scenario_problems,
        "; ".join(scenario_problems),
    )
    raise_years = range(band_price_year(cfg), cfg.cutoff_date.year + 1)
    missing_raise = [
        y for y in raise_years if y not in cfg.scenarios["scenarios"]["S03"]["raise_by_year"]
    ]
    add("scenarios: raise defined for every year", not missing_raise, str(missing_raise))

    # --- statutory --------------------------------------------------------------------------------
    missing_caps = [y for y in cfg.years if y not in cfg.statutory["zus_annual_cap"]]
    add("statutory: ZUS cap defined for every year", not missing_caps, str(missing_caps))
    add(
        "statutory: minimum wage defined at start",
        minimum_wage_on(cfg, cfg.start_date) > 0,
        f"{minimum_wage_on(cfg, cfg.start_date):.0f} PLN",
    )
    headroom = zus_cap_headroom(cfg)
    worst = headroom.loc[headroom["headroom_pct"].idxmin()]
    add(
        "statutory: worst-case gross stays below ZUS cap",
        (headroom["headroom_pct"] >= 0).all(),
        f"min headroom {worst['headroom_pct']}% ({worst['position_id']}, {int(worst['year'])})",
    )
    return checks


def minimum_wage_pressure(cfg: Config, year: int) -> list[str]:
    """Positions whose band minimum, at the hire price level of `year`, is below the minimum wage.

    Informational: the generator lifts such salaries to the minimum wage (x FTE), 
    which compresses the low end.
    """
    level = market_index(cfg, year)
    floor = minimum_wage_on(cfg, date(year, 12, 31))
    return [p["id"] for p in cfg.organization["positions"] if p["band"][0] * level < floor]
