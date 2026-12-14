"""Monthly payroll: base salary, bonus, allowances and overtime pay per employee.

Formulas are documented in docs/04_source_data_spec.md (payroll formulas). The employer contribution is NOT part
of the export; the ETL derives it from `employer_contribution_rate`.
"""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

from src.generator.config import Config
from src.generator.dates import build_calendar
from src.generator.economy import zus_annual_cap
from src.generator.rng import stream
from src.generator.timekeeping import CODE, SICK_CODE, UNPAID_CODES, Timeline
from src.generator.workforce import add_months, month_end


class GenerationError(RuntimeError):
    """The generated data violates a modelling assumption (for example the ZUS cap)."""


def _third_working_day_of_next_month(cfg: Config, starts: list[date]) -> list[date]:
    cal = build_calendar(cfg)
    working = cal.loc[cal["is_working_day"], "date"].tolist()
    out = []
    for d0 in starts:
        following = add_months(d0, 1)
        days = [d for d in working if d >= following][:3]
        out.append(min(days[-1], cfg.cutoff_date))  # the last month is final at the cutoff
    return out


def _asof(left: pd.DataFrame, right: pd.DataFrame, left_on: str, right_on: str, cols: list[str]) -> pd.DataFrame:
    """Latest `right` row per employee with right_on <= left_on."""
    merged = pd.merge_asof(
        left.sort_values(left_on),
        right.sort_values(right_on)[["employee_id", right_on, *cols]],
        left_on=left_on,
        right_on=right_on,
        by="employee_id",
        direction="backward",
    )
    return merged.sort_values(["emp", "month"]).reset_index(drop=True)


def generate_payroll(
    cfg: Config,
    tables: dict[str, pd.DataFrame],
    latent: pd.DataFrame,
    tl: Timeline,
    absent: np.ndarray,
    atype: np.ndarray,
    overtime: np.ndarray,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Returns (payroll export, employee-month facts used internally by the budget and the checks)."""
    pay, comp = cfg.params["payroll"], cfg.params["compensation"]
    scenarios = cfg.scenarios["scenarios"]
    n_emp, months = len(tl.emp_ids), len(tl.month_starts)

    # --- employee-month grid from the employee-day grid ----------------------------------------------
    days = pd.DataFrame(
        {
            "emp": tl.emp_idx,
            "month": tl.month,
            "fte": tl.fte,
            "day": tl.day_idx,
            "unpaid": absent & np.isin(atype, UNPAID_CODES),
            "sick": atype == SICK_CODE,
            "ot": overtime,
        }
    )
    em = (
        days.groupby(["emp", "month"], sort=True)
        .agg(
            n_days=("fte", "size"),
            fte=("fte", "last"),
            day=("day", "last"),
            unpaid=("unpaid", "sum"),
            sick=("sick", "sum"),
            ot=("ot", "sum"),
        )
        .reset_index()
    )
    em["employee_id"] = tl.emp_ids[em["emp"]]
    em["anchor"] = pd.to_datetime(tl.wd[em["day"].to_numpy()])  # last employed working day of the month
    em["month_start"] = pd.to_datetime([tl.month_starts[m] for m in em["month"]])

    # rate, department, location and position in force on the anchor day
    salary = tables["salary_history"].assign(effective=lambda d: pd.to_datetime(d["effective_date"]))
    em = _asof(em, salary, "anchor", "effective", ["monthly_rate_fte1"])
    employment = tables["employment"].assign(valid=lambda d: pd.to_datetime(d["valid_from"]))
    em = _asof(em, employment, "anchor", "valid", ["department_id", "location_id", "position_id"])
    emp_info = tables["employees"].set_index("employee_id")
    em["hire_date"] = em["employee_id"].map(emp_info["hire_date"])
    perf = latent.set_index("employee_id")["performance"]
    em["perf"] = em["employee_id"].map(perf)

    cal = build_calendar(cfg)
    wd_month = cal[cal["is_working_day"]].groupby(["year", "month"]).size()
    m_dates = [tl.month_starts[m] for m in em["month"]]
    em["wd_month"] = [int(wd_month[(d.year, d.month)]) for d in m_dates]

    # --- base salary, allowance, overtime pay ---------------------------------------------------------
    paid_days = (em["n_days"] - em["unpaid"] - (1 - pay["sick_pay_rate"]) * em["sick"]).clip(lower=0)
    em["base"] = (em["monthly_rate_fte1"] * em["fte"] * paid_days / em["wd_month"]).round(2)
    tenure_years = np.maximum(
        0, np.floor([(d - h).days / 365.25 for d, h in zip(m_dates, em["hire_date"], strict=True)])
    )
    allowance_pct = np.minimum(pay["seniority_allowance_cap"], pay["seniority_allowance_per_year"] * tenure_years)
    em["allowances"] = (em["base"] * allowance_pct).round(2)
    hourly = em["monthly_rate_fte1"] / (em["wd_month"] * pay["standard_daily_hours"])
    em["overtime_pay"] = (em["ot"] * hourly * pay["overtime_multiplier"]).round(2)

    # --- quarterly bonus (S04): previous quarter's base x grade target x payout and performance factors --
    base_matrix = np.zeros((n_emp, months + 3))  # column j holds month j - 3; the first 3 are pre-period estimates
    base_matrix[em["emp"].to_numpy(), em["month"].to_numpy() + 3] = em["base"].to_numpy()
    first_salary = salary.sort_values("effective").groupby("employee_id")["monthly_rate_fte1"].first()
    first_fte = employment.sort_values("valid").groupby("employee_id")["fte"].first()
    estimate = (first_salary * first_fte).reindex(tl.emp_ids).to_numpy()
    hires = emp_info["hire_date"].reindex(tl.emp_ids).tolist()
    for j in range(3):  # months before the period exist only for employees hired before them
        pre_month_end = month_end(add_months(cfg.start_date, j - 3))
        employed = np.array([h <= pre_month_end for h in hires])
        base_matrix[:, j] = np.where(employed, estimate, 0.0)
    rows, cols = em["emp"].to_numpy()[:, None], em["month"].to_numpy()[:, None] + np.arange(3)
    previous_quarter = base_matrix[rows, cols].sum(axis=1)

    s04 = scenarios["S04"]
    payout_factor = np.array([s04["payout_factor_by_month"].get(d.month, 0.0) for d in m_dates])
    grade = em["position_id"].map({p["id"]: p["grade"] for p in cfg.organization["positions"]})
    target = grade.map(comp["bonus_target_by_grade"]).to_numpy()
    performance_factor = np.clip(1 + 0.1 * em["perf"].to_numpy(), 0.8, comp["bonus_max_performance_factor"])
    term = tables["terminations"].set_index("employee_id")["termination_date"]
    payout_day = [date(d.year, d.month, 10) for d in m_dates]
    still_employed = [
        (td := term.get(emp)) is None or td >= pd_ for emp, pd_ in zip(em["employee_id"], payout_day, strict=True)
    ]
    hired = np.array([h <= pd_ for h, pd_ in zip(em["hire_date"], payout_day, strict=True)])
    eligible = hired & np.array(still_employed)
    em["bonus"] = np.where(eligible, target * previous_quarter * payout_factor * performance_factor, 0.0).round(2)

    # --- one-off retention bonus (S15): a random share of the department in one month ------------------
    em["one_off"] = 0.0
    s15 = scenarios["S15"]
    if cfg.start_date <= s15["month"] <= cfg.cutoff_date:
        rng = stream(cfg, "compensation")
        dep_ids = [d["id"] for d in cfg.organization["departments"] if d["code"] in s15["departments"]]
        rows = em.index[(em["month_start"] == pd.Timestamp(s15["month"])) & em["department_id"].isin(dep_ids)]
        chosen = rng.choice(rows.to_numpy(), size=int(round(s15["share_of_department"] * len(rows))), replace=False)
        em.loc[chosen, "one_off"] = float(s15["amount"])
        em.loc[chosen, "bonus"] = (em.loc[chosen, "bonus"] + s15["amount"]).round(2)

    em["gross_total"] = (em["base"] + em["bonus"] + em["allowances"] + em["overtime_pay"]).round(2)
    em["avg_fte"] = em["fte"] * em["n_days"] / em["wd_month"]

    # --- exports ---------------------------------------------------------------------------------------
    modified = _third_working_day_of_next_month(cfg, tl.month_starts)
    em["modified_at"] = [modified[m] for m in em["month"]]
    paid = em[em["gross_total"] > 0]
    payroll = pd.DataFrame(
        {
            "employee_id": paid["employee_id"].to_numpy(),
            "pay_month": [tl.month_starts[m] for m in paid["month"]],
            "base_salary": paid["base"].to_numpy(),
            "bonus": paid["bonus"].to_numpy(),
            "allowances": paid["allowances"].to_numpy(),
            "overtime_pay": paid["overtime_pay"].to_numpy(),
            "gross_total": paid["gross_total"].to_numpy(),
            "modified_at": paid["modified_at"].to_numpy(),
        }
    )
    facts = em[
        [
            "employee_id",
            "month",
            "department_id",
            "location_id",
            "position_id",
            "fte",
            "avg_fte",
            "gross_total",
            "one_off",
        ]
    ].copy()
    return payroll, facts


def zus_cap_usage(cfg: Config, payroll: pd.DataFrame) -> pd.DataFrame:
    """Annual gross per employee and year against the ZUS cap on the base for pension and disability."""
    yearly = (
        payroll.assign(year=[d.year for d in payroll["pay_month"]])
        .groupby(["employee_id", "year"], as_index=False)["gross_total"]
        .sum()
    )
    yearly["cap"] = yearly["year"].map(lambda y: zus_annual_cap(cfg, int(y)))
    yearly["usage"] = yearly["gross_total"] / yearly["cap"]
    return yearly


def assert_below_zus_cap(cfg: Config, payroll: pd.DataFrame) -> float:
    """The cost model ignores the cap, which is exact only if nobody reaches it. Returns the highest usage."""
    usage = zus_cap_usage(cfg, payroll)
    over = usage[usage["usage"] > 1]
    if len(over):
        raise GenerationError(
            f"{len(over)} employee-years exceed the ZUS annual cap, worst: "
            f"{over.sort_values('usage').iloc[-1][['employee_id', 'year', 'gross_total', 'cap']].to_dict()}"
        )
    return float(usage["usage"].max())


__all__ = ["CODE", "GenerationError", "assert_below_zus_cap", "generate_payroll", "zus_cap_usage"]
