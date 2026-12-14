"""Independent checks of payroll, attendance, absences and budget (stage 2.4).

Expectations come from configuration and from the other tables, never from the generator code of these tables.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from src.generator.checks import Check
from src.generator.config import Config
from src.generator.dates import build_calendar
from src.generator.payroll import zus_cap_usage
from src.generator.timekeeping import ABSENCE_TYPES, month_starts

TOL = 0.011  # rounding tolerance for sums of money amounts


def _dep_id(cfg: Config, code: str) -> str:
    return next(d["id"] for d in cfg.organization["departments"] if d["code"] == code)


def budget_vs_actual(cfg: Config, tables: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Actual total cost (gross + employer contribution) against the budget per department x location x month."""
    rate = cfg.params["payroll"]["employer_contribution_rate"]
    em = tables["employment"]
    pay = tables["payroll"].copy()
    pay["month_end"] = [pd.Timestamp(d) + pd.offsets.MonthEnd(0) for d in pay["pay_month"]]
    # department and location in force on the last day of the pay month, or on the last employed day
    keyed = pay.merge(em[["employee_id", "valid_from", "valid_to", "department_id", "location_id"]], on="employee_id")
    vf, vt = (
        pd.to_datetime(keyed["valid_from"]),
        pd.to_datetime(keyed["valid_to"]).astype("datetime64[ns]").fillna(pd.Timestamp.max),
    )
    month_start = pd.to_datetime(keyed["pay_month"])
    keyed = keyed[(vf <= keyed["month_end"]) & (vt >= month_start)]
    keyed = keyed.assign(
        vt=pd.to_datetime(keyed["valid_to"]).astype("datetime64[ns]").fillna(pd.Timestamp.max)
    ).sort_values("vt")
    keyed = keyed.drop_duplicates(["employee_id", "pay_month"], keep="last")  # the row valid latest in the month
    actual = (
        keyed.assign(cost=keyed["gross_total"] * (1 + rate))
        .groupby(["department_id", "location_id", "pay_month"], as_index=False)["cost"]
        .sum()
        .rename(columns={"pay_month": "budget_month"})
    )
    return tables["budget"].merge(actual, on=["department_id", "location_id", "budget_month"], how="outer")


def check_payroll(cfg: Config, tables: dict[str, pd.DataFrame], max_zus_usage: float | None = None) -> list[Check]:
    pay, att, absn, bud = tables["payroll"], tables["attendance"], tables["absences"], tables["budget"]
    em, emp = tables["employment"], tables["employees"]
    p = cfg.params
    sc = cfg.scenarios["scenarios"]
    starts = month_starts(cfg)
    checks: list[Check] = []

    def add(name: str, ok: bool, detail: str = "") -> None:
        checks.append(Check(name, bool(ok), detail))

    cal = build_calendar(cfg)
    working = set(cal.loc[cal["is_working_day"], "date"])
    emp_ids = set(emp["employee_id"])

    # ------------------------------------------------------------------------------------- payroll
    add("payroll: one row per employee and month", not pay.duplicated(["employee_id", "pay_month"]).any())
    add("payroll: employees exist", pay["employee_id"].isin(emp_ids).all())
    money = ["base_salary", "bonus", "allowances", "overtime_pay", "gross_total"]
    add("payroll: no negative amounts", (pay[money] >= 0).all().all())
    gap = (pay[["base_salary", "bonus", "allowances", "overtime_pay"]].sum(axis=1) - pay["gross_total"]).abs().max()
    add("payroll: gross_total = sum of components", gap <= TOL, f"max gap {gap:.3f}")
    add("payroll: pay months are first days of months in the period", pay["pay_month"].isin(starts).all())

    # a pay month must overlap at least one employment period of the employee
    span = pay[["employee_id", "pay_month"]].merge(em[["employee_id", "valid_from", "valid_to"]], on="employee_id")
    month_end = [d + pd.offsets.MonthEnd(0) for d in pd.to_datetime(span["pay_month"])]
    overlaps = (pd.to_datetime(span["valid_from"]) <= month_end) & (
        pd.to_datetime(span["valid_to"]).astype("datetime64[ns]").fillna(pd.Timestamp.max)
        >= pd.to_datetime(span["pay_month"])
    )
    covered = span[overlaps].drop_duplicates(["employee_id", "pay_month"])
    add("payroll: only months of employment are paid", len(covered) == len(pay))

    zus = zus_cap_usage(cfg, pay)
    add(
        "payroll: annual gross below the ZUS cap (cost model exact)",
        (zus["usage"] <= 1).all(),
        f"highest usage {zus['usage'].max():.1%}",
    )
    if max_zus_usage is not None:
        add("payroll: generator ZUS assertion agrees with the check", abs(max_zus_usage - zus["usage"].max()) < 1e-9)

    # bonus only in payout months (+ the one-off S15 month)
    s04, s15 = sc["S04"], sc["S15"]
    pm = pd.to_datetime(pay["pay_month"])
    bonus_rows = pay[pay["bonus"] > 0]
    ok_months = set(s04["payout_months"])
    bonus_month = pd.to_datetime(bonus_rows["pay_month"])
    stray = bonus_rows[~bonus_month.dt.month.isin(ok_months) & (bonus_month != pd.Timestamp(s15["month"]))]
    add("payroll: bonus only in payout months (S04) and the S15 month", stray.empty, f"stray rows {len(stray)}")
    if cfg.start_date <= s15["month"] <= cfg.cutoff_date:
        itd = _dep_id(cfg, "ITD")
        in_month = pay[pm == pd.Timestamp(s15["month"])].merge(
            em[(em["valid_from"] <= s15["month"]) & (em["valid_to"].isna() | (em["valid_to"] >= s15["month"]))][
                ["employee_id", "department_id"]
            ],
            on="employee_id",
        )
        itd_rows = in_month[in_month["department_id"] == itd]
        # the one-off is a flat amount: a share of the department receives >= amount on top of the regular bonus
        paid = (itd_rows["bonus"] >= s15["amount"]).mean() if len(itd_rows) else 0
        add(
            "S15: about the configured share of IT gets the one-off bonus",
            abs(paid - s15["share_of_department"]) < 0.1,
            f"{paid:.0%} vs {s15['share_of_department']:.0%}",
        )

    jan = pay[pd.to_datetime(pay["pay_month"]).dt.month == 1]["bonus"].sum()
    apr = pay[pd.to_datetime(pay["pay_month"]).dt.month == 4]["bonus"].sum()
    add(
        "S04: January payout is the largest quarter (x1.3 of the base quarter)", jan > apr, f"Jan/Apr = {jan / apr:.2f}"
    )

    # ---------------------------------------------------------------------------------- attendance
    add("attendance: one row per employee and day", not att.duplicated(["employee_id", "work_date"]).any())
    add("attendance: only working days", att["work_date"].isin(working).all())
    add("attendance: employees exist", att["employee_id"].isin(emp_ids).all())
    add(
        "attendance: overtime within 0..max daily hours",
        att["overtime_hours"].between(0, p["payroll"]["max_daily_overtime_hours"]).all(),
    )
    add("attendance: overtime only on full-time rows", _ot_only_full_time(att, em))
    add("attendance: regular hours in (0, 8]", att["regular_hours"].between(0.01, 8).all())

    # attendance and absences are mutually exclusive and together cover every employed working day
    cal_days = np.array(sorted(working), dtype="datetime64[D]")
    abs_lo = np.searchsorted(cal_days, np.array(absn["start_date"], dtype="datetime64[D]"), side="left")
    abs_hi = np.searchsorted(cal_days, np.array(absn["end_date"], dtype="datetime64[D]"), side="right")
    n_abs_days = int((abs_hi - abs_lo).sum())
    add(
        "absences: start and end on working days",
        absn["start_date"].isin(working).all() and absn["end_date"].isin(working).all(),
    )
    add("absences: end not before start", (absn["end_date"] >= absn["start_date"]).all())
    add("absences: known types only", absn["absence_type"].isin(ABSENCE_TYPES).all())
    add("absences: unique ids", absn["absence_id"].is_unique)
    ordered = absn.sort_values(["employee_id", "start_date"])
    overlap = (ordered["employee_id"] == ordered["employee_id"].shift()) & (
        ordered["start_date"] <= ordered["end_date"].shift()
    )
    add("absences: no overlapping events per employee", not overlap.any())

    # completeness: every employed working day is either worked or absent
    employed_days = 0
    for row in em.itertuples():
        end = row.valid_to if row.valid_to is not None and not pd.isna(row.valid_to) else cfg.cutoff_date
        lo = np.searchsorted(cal_days, np.datetime64(row.valid_from), side="left")
        hi = np.searchsorted(cal_days, np.datetime64(min(end, cfg.cutoff_date)), side="right")
        employed_days += max(hi - lo, 0)
    add(
        "attendance + absence days = employed working days",
        len(att) + n_abs_days == employed_days,
        f"{len(att):,} + {n_abs_days:,} vs {employed_days:,}",
    )

    # --------------------------------------------------------------------------- seasonality (S01/S02/S07)
    absn_m = absn.assign(month=[d.month for d in absn["start_date"]])
    sick = absn_m[absn_m["absence_type"] == "SICK_LEAVE"].groupby("month").size()
    winter, summer = sick.reindex([11, 12, 1, 2]).mean(), sick.reindex([6, 7, 8]).mean()
    add(
        "S01: sick-leave events higher in Nov-Feb than Jun-Aug (>= 1.3x)",
        winter / summer >= 1.3,
        f"{winter / summer:.2f}x",
    )
    # complete years only: in a partial last year the leave entitlement is squeezed into the available months
    complete = absn_m[absn_m["start_date"].map(lambda d: d.year) < cfg.cutoff_date.year]
    leave = (
        complete[complete["absence_type"] == "ANNUAL_LEAVE"].groupby("month").size().reindex(range(1, 13), fill_value=0)
    )
    peak = leave.loc[[7, 8]].mean() / leave.drop([7, 8]).mean()
    add("S02: annual leave in Jul-Aug at least 1.3x the average of other months", peak >= 1.3, f"{peak:.2f}x")

    s07 = sc["S07"]
    csp = _dep_id(cfg, s07["departments"][0])
    ot = att.merge(
        pd.concat([em.assign(d=em["valid_from"]), em]).drop_duplicates()[
            ["employee_id", "valid_from", "valid_to", "department_id"]
        ],
        on="employee_id",
    )
    ot = ot[(ot["work_date"] >= ot["valid_from"]) & (ot["valid_to"].isna() | (ot["work_date"] <= ot["valid_to"]))]
    ot = ot[ot["department_id"] == csp]
    ot_month = ot.groupby(pd.to_datetime(ot["work_date"]).dt.to_period("M"))["overtime_hours"].sum()
    if cfg.start_date <= s07["start"] and s07["end"] <= cfg.cutoff_date:
        window = pd.period_range(s07["start"], s07["end"], freq="M")
        before = pd.period_range(pd.Timestamp(s07["start"]) - pd.DateOffset(months=3), periods=3, freq="M")
        ratio = ot_month.reindex(window).mean() / ot_month.reindex(before).mean()
        add("S07: Customer Support overtime surge (>= 1.8x the three months before)", ratio >= 1.8, f"{ratio:.2f}x")

    # --------------------------------------------------------------------------------------- budget
    add(
        "budget: unique grain (department, location, month)",
        not bud.duplicated(["department_id", "location_id", "budget_month"]).any(),
    )
    add("budget: positive planned cost", (bud["planned_cost"] > 0).all())
    add(
        "budget: departments and locations exist",
        bud["department_id"].isin(tables["departments"]["department_id"]).all()
        and bud["location_id"].isin(tables["locations"]["location_id"]).all(),
    )
    log, csu = _dep_id(cfg, "LOG"), _dep_id(cfg, "CSU")
    s05, s06 = sc["S05"], sc["S06"]
    add(
        "B5: no budget for the closed department after S05",
        bud[(bud["department_id"] == log) & (bud["budget_month"] >= s05["date"])].empty,
    )
    add(
        "B5: no budget for the new department before S06",
        bud[(bud["department_id"] == csu) & (bud["budget_month"] < s06["date"])].empty,
    )

    bva = budget_vs_actual(cfg, tables)
    within = bva[bva["budget_month"] <= cfg.cutoff_date]
    unbudgeted = within[within["planned_cost"].isna() & within["cost"].notna()]
    add(
        "B4: actual cost without a budget row is negligible (< 3 % of cost)",
        unbudgeted["cost"].sum() < 0.03 * within["cost"].sum(),
        f"{unbudgeted['cost'].sum():,.0f} PLN",
    )
    both = within.dropna(subset=["planned_cost", "cost"])
    yearly = both.groupby(pd.to_datetime(both["budget_month"]).dt.year)[["cost", "planned_cost"]].sum()
    var = yearly["cost"] / yearly["planned_cost"] - 1
    add(
        "budget: company variance within +-6 % in every year",
        var.abs().max() <= 0.06,
        ", ".join(f"{y}: {v:+.1%}" for y, v in var.items()),
    )
    s12 = sc["S12"]
    if cfg.start_date <= s12["start"] and s12["end"] <= cfg.cutoff_date:
        add("S12: hiring slowdown year ends below budget", var.get(s12["start"].year, 0) < 0)

    s13 = sc["S13"]
    if cfg.start_date <= s13["start"] and s13["end"] <= cfg.cutoff_date:
        prd = both[
            (both["department_id"] == _dep_id(cfg, s13["departments"][0]))
            & (pd.to_datetime(both["budget_month"]).dt.year == s13["start"].year)
        ]
        v13 = prd["cost"].sum() / prd["planned_cost"].sum() - 1
        lo, hi = s13["target_overrun_range"]
        add("S13: Production overruns its budget by 8-12 %", lo <= v13 <= hi, f"{v13:+.1%}")
    s14 = sc["S14"]
    if cfg.start_date <= s14["start"] and s14["end"] <= cfg.cutoff_date:
        itd = both[both["department_id"] == _dep_id(cfg, s14["departments"][0])]
        month = pd.to_datetime(itd["budget_month"])
        after = itd[month > pd.Timestamp(s14["end"])]
        before = itd[
            (month < pd.Timestamp(s14["start"])) & (month >= pd.Timestamp(s14["start"]) - pd.DateOffset(months=6))
        ]
        va = after["cost"].sum() / after["planned_cost"].sum() - 1
        vb = before["cost"].sum() / before["planned_cost"].sum() - 1
        add("S14: IT variance rises after the hiring above plan (>= +4 pp)", va - vb >= 0.04, f"{vb:+.1%} -> {va:+.1%}")
    return checks


def _ot_only_full_time(att: pd.DataFrame, em: pd.DataFrame) -> bool:
    """Overtime hours exist only on days when the employee's FTE was 1.0."""
    ot = att[att["overtime_hours"] > 0][["employee_id", "work_date"]]
    rows = ot.merge(em[["employee_id", "valid_from", "valid_to", "fte"]], on="employee_id")
    rows = rows[
        (rows["work_date"] >= rows["valid_from"]) & (rows["valid_to"].isna() | (rows["work_date"] <= rows["valid_to"]))
    ]
    return bool((rows["fte"] == 1.0).all())


def payroll_summary(cfg: Config, tables: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Yearly table for the report: cost, absence and overtime figures."""
    pay, att, absn = tables["payroll"], tables["attendance"], tables["absences"]
    rate = cfg.params["payroll"]["employer_contribution_rate"]
    year_of = lambda s: pd.to_datetime(s).dt.year  # noqa: E731
    gross = pay.groupby(year_of(pay["pay_month"]))["gross_total"].sum()
    out = pd.DataFrame({"gross_mPLN": gross / 1e6, "employer_cost_mPLN": gross * (1 + rate) / 1e6})
    out["avg_gross"] = pay.groupby(year_of(pay["pay_month"]))["gross_total"].mean()
    out["overtime_h"] = att.groupby(year_of(att["work_date"]))["overtime_hours"].sum()
    out["absence_events"] = absn.groupby(year_of(absn["start_date"])).size()
    bva = budget_vs_actual(cfg, tables)
    bva = bva[(bva["budget_month"] <= cfg.cutoff_date)].dropna(subset=["planned_cost", "cost"])
    y = bva.groupby(year_of(bva["budget_month"]))[["cost", "planned_cost"]].sum()
    out["budget_var_%"] = (y["cost"] / y["planned_cost"] - 1) * 100
    return out.round(2).reset_index(names="year")
