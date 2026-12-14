"""Employment cost budget per department x location x month.

The budget is built from information available BEFORE the plan year (rule: current-year actuals never leak in):
- planned FTE  = FTE of the cell on 15 Dec of the previous year x company hiring path (approved hiring plan),
- planned cost per FTE = prior-year cost per FTE of the same department and month x (1 + planned raise),
- first plan year: average opening rate of the department x (1 + first-year add-on) - there is no history yet.
Cost = gross + employer contribution (rule B1). One-off payments (S15) are unplanned and excluded from the base.
After reorganizations later months are restated on the new structure (rule B5).
"""

from __future__ import annotations

from datetime import date

import pandas as pd

from src.generator.config import Config
from src.generator.economy import market_raise
from src.generator.timekeeping import month_starts


def _fte_on(employment: pd.DataFrame, day: date) -> pd.DataFrame:
    """FTE per department and location of employment rows valid on `day`."""
    d = pd.Timestamp(day)
    valid_from = pd.to_datetime(employment["valid_from"])
    valid_to = pd.to_datetime(employment["valid_to"]).astype("datetime64[ns]").fillna(pd.Timestamp.max)
    rows = employment[(valid_from <= d) & (valid_to >= d)]
    return rows.groupby(["department_id", "location_id"], as_index=False)["fte"].sum()


def generate_budget(cfg: Config, tables: dict[str, pd.DataFrame], facts: pd.DataFrame) -> pd.DataFrame:
    rate = cfg.params["payroll"]["employer_contribution_rate"]
    addon = cfg.params["budget"]["first_year_addon_share"]
    wf = cfg.params["workforce"]
    employment = tables["employment"]
    salary = tables["salary_history"]
    starts = month_starts(cfg)
    first_year = cfg.start_date.year

    # --- actual cost per FTE by department, year and month (history for the following year's plan) ------
    facts = facts.assign(
        year=[starts[m].year for m in facts["month"]],
        cal_month=[starts[m].month for m in facts["month"]],
        cost=(facts["gross_total"] - facts["one_off"]) * (1 + rate),
    )
    by_dept = facts.groupby(["department_id", "year", "cal_month"])[["cost", "avg_fte"]].sum()
    by_company = facts.groupby(["year", "cal_month"])[["cost", "avg_fte"]].sum()

    def prior_cost_per_fte(dep: str, year: int, month: int) -> float | None:
        for frame, key in ((by_dept, (dep, year - 1, month)), (by_company, (year - 1, month))):
            if key in frame.index and frame.loc[key, "avg_fte"] > 0:
                return float(frame.loc[key, "cost"] / frame.loc[key, "avg_fte"])
        return None

    # opening average FTE-1 rate per department: the only information available for the first plan year
    opening_rate = salary[salary["effective_date"] <= cfg.start_date].merge(
        employment[employment["valid_from"] <= cfg.start_date][["employee_id", "department_id"]], on="employee_id"
    )
    opening_rate = opening_rate.groupby("department_id")["monthly_rate_fte1"].mean()
    company_opening = float(opening_rate.mean())

    # --- hiring path: planned company FTE per month relative to the base month -------------------------
    n = len(starts)
    opening, final = wf["opening_headcount"], wf["target_headcount_at_cutoff"]

    def path(k: int) -> float:  # approved company headcount at month k (k = -1 is the opening state)
        return opening + (final - opening) * (k + 1) / n

    rows = []
    for year in sorted({d.year for d in starts}):
        base_day = date(year - 1, 12, 15) if year > first_year else cfg.start_date
        base = _fte_on(employment, base_day)
        base_k = (date(year - 1, 12, 1).year - first_year) * 12 + 11 if year > first_year else -1
        for month in range(1, 13):
            k = (year - first_year) * 12 + month - 1
            growth = path(min(k, n - 1 + 12)) / path(base_k)
            raise_ = market_raise(cfg, year if month >= 4 else year - 1) if year > first_year else 0.0
            for rec in base.itertuples():
                if year == first_year:
                    per_fte = opening_rate.get(rec.department_id, company_opening) * (1 + addon) * (1 + rate)
                else:
                    prev = prior_cost_per_fte(rec.department_id, year, month)
                    per_fte = prev * (1 + raise_) if prev is not None else None
                if per_fte is None:
                    continue
                rows.append((rec.department_id, rec.location_id, date(year, month, 1), rec.fte * growth, per_fte, year))
    plan = pd.DataFrame(rows, columns=["department_id", "location_id", "budget_month", "fte", "per_fte", "year"])
    plan["planned_cost"] = plan["fte"] * plan["per_fte"]

    plan = _restate(cfg, tables, plan)
    plan = plan.groupby(["department_id", "location_id", "budget_month"], as_index=False)["planned_cost"].sum()
    plan["planned_cost"] = plan["planned_cost"].round(2)
    plan = plan[plan["planned_cost"] > 0]

    # a plan is approved in January of its year (the first plan year at the start); restated rows on the reorg date
    approved = {y: max(date(y, 1, 1), cfg.start_date) for y in {d.year for d in plan["budget_month"]}}
    plan["modified_at"] = [approved[d.year] for d in plan["budget_month"]]
    plan = plan.assign(_k=plan["budget_month"]).sort_values(["_k", "department_id", "location_id"])
    return plan.drop(columns="_k").reset_index(drop=True)


def _restate(cfg: Config, tables: dict[str, pd.DataFrame], plan: pd.DataFrame) -> pd.DataFrame:
    """Rule B5: move planned cost of reorganized units to the new structure from the reorganization date."""
    scen = cfg.scenarios["scenarios"]
    dep_id = {d["code"]: d["id"] for d in cfg.organization["departments"]}
    employment = tables["employment"].sort_values(["employee_id", "valid_from"])
    plan = plan.assign(_restated=False)

    # S05: the closed department's plan goes to the receiving department in the same location
    s05 = scen["S05"]
    mask = (plan["department_id"] == dep_id[s05["close_department"]]) & (plan["budget_month"] >= s05["date"])
    plan.loc[mask, "department_id"] = dep_id[s05["move_to"]]
    plan.loc[mask, "_restated"] = True

    # S06: the planned cost of employees moved to the new department follows them
    s06 = scen["S06"]
    new_dep = dep_id[s06["create_department"]]
    previous = employment.groupby("employee_id").shift(1)
    moved = employment[
        (employment["department_id"] == new_dep)
        & (employment["valid_from"] == s06["date"])
        & previous["department_id"].notna()
        & (previous["department_id"] != new_dep)
    ]
    prev_rows = previous.loc[moved.index]
    leaving = (
        pd.DataFrame(
            {
                "department_id": prev_rows["department_id"],
                "location_id": prev_rows["location_id"],
                "fte": prev_rows["fte"],
            }
        )
        .groupby(["department_id", "location_id"], as_index=False)["fte"]
        .sum()
    )
    # CSU plan = FTE of the new department on the reorganization date (approved together with the reorganization)
    csu = _fte_on(employment, s06["date"])
    csu = csu[csu["department_id"] == new_dep]
    # only the plan year of the reorganization is affected: later plans start from the already reorganized structure
    late = plan[(plan["budget_month"] >= s06["date"]) & (plan["year"] == s06["date"].year)]
    extra = []
    for month, grp in late.groupby("budget_month"):
        company_per_fte = float(grp["planned_cost"].sum() / grp["fte"].sum())
        for rec in leaving.itertuples():
            cell = grp[(grp["department_id"] == rec.department_id) & (grp["location_id"] == rec.location_id)]
            per_fte = float(cell["per_fte"].iloc[0]) if len(cell) else company_per_fte
            extra.append((rec.department_id, rec.location_id, month, -rec.fte, per_fte))
        for rec in csu.itertuples():
            extra.append((new_dep, rec.location_id, month, rec.fte, company_per_fte))
    if extra:
        add = pd.DataFrame(extra, columns=["department_id", "location_id", "budget_month", "fte", "per_fte"])
        add["planned_cost"] = add["fte"] * add["per_fte"]
        add["_restated"] = True
        plan = pd.concat([plan, add], ignore_index=True)
    return plan.drop(columns="_restated")
