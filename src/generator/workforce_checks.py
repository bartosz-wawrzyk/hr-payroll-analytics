"""Independent consistency checks of the simulated workforce tables.

The checks deliberately re-derive their expectations from configuration instead of reusing simulator code, so a
bug in the simulator cannot hide itself.
"""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pandas as pd

from src.generator.checks import Check
from src.generator.config import Config
from src.generator.dates import build_calendar
from src.generator.economy import minimum_wage_on

TERMINATION_REASONS = {
    "VOLUNTARY": {"RESIGNATION", "RETIREMENT", "MUTUAL_AGREEMENT"},
    "INVOLUNTARY": {"CONTRACT_EXPIRY", "REDUNDANCY", "PERFORMANCE", "DISCIPLINARY"},
}
EMPLOYMENT_REASONS = {"OPENING", "HIRE", "TRANSFER", "PROMOTION", "CONTRACT_CHANGE", "FTE_CHANGE", "REORGANIZATION"}
SALARY_REASONS = {"OPENING", "HIRE", "ANNUAL_RAISE", "PROMOTION", "ADJUSTMENT"}


def _month_ends(cfg: Config) -> list[date]:
    return [d.date() for d in pd.date_range(cfg.start_date, cfg.cutoff_date, freq="ME")]


def active_on(employment: pd.DataFrame, day: date) -> pd.DataFrame:
    """Employment rows valid on `day` (valid_to empty = still valid)."""
    return employment[
        (employment["valid_from"] <= day) & (employment["valid_to"].isna() | (employment["valid_to"] >= day))
    ]


def _allowed_positions(cfg: Config) -> dict[str, set[str]]:
    """department_id -> allowed position ids, derived straight from organization.yml."""
    allowed: dict[str, set[str]] = {}
    for dep in cfg.organization["departments"]:
        allowed[dep["id"]] = {
            p["id"]
            for p in cfg.organization["positions"]
            if "per_department" in p or p["departments"] == "all" or dep["code"] in p["departments"]
        }
    return allowed


def check_workforce(cfg: Config, tables: dict[str, pd.DataFrame]) -> list[Check]:
    emp, em = tables["employees"], tables["employment"]
    sal, term = tables["salary_history"], tables["terminations"]
    org = cfg.organization
    start, cutoff = cfg.start_date, cfg.cutoff_date
    checks: list[Check] = []

    def add(name: str, ok: bool, detail: str = "") -> None:
        checks.append(Check(name, bool(ok), detail))

    working = set(build_calendar(cfg).query("is_working_day")["date"])
    emp_ids = set(emp["employee_id"])

    # --- keys and references -----------------------------------------------------------------------
    add("employees: unique ids", emp["employee_id"].is_unique, f"{len(emp):,} employees")
    add("employment: unique (employee, valid_from)", not em.duplicated(["employee_id", "valid_from"]).any())
    add(
        "salary_history: unique (employee, effective_date)", not sal.duplicated(["employee_id", "effective_date"]).any()
    )
    add("terminations: one per employee", term["employee_id"].is_unique)
    add(
        "references: all employee ids exist",
        set(em["employee_id"]) <= emp_ids
        and set(sal["employee_id"]) <= emp_ids
        and set(term["employee_id"]) <= emp_ids,
    )

    # --- dates -------------------------------------------------------------------------------------
    merged = term.merge(emp, on="employee_id")
    add("terminations: after hire date", (merged["termination_date"] > merged["hire_date"]).all())
    add("terminations: not after cutoff", (term["termination_date"] <= cutoff).all())
    hired_in_window = emp[emp["hire_date"] >= start]
    add("hires: on working days", hired_in_window["hire_date"].isin(working).all(), f"{len(hired_in_window):,} hires")
    expiries_on_working_day = term["termination_date"].isin(working).all()
    add("terminations: on working days", expiries_on_working_day)
    age_at_hire = (emp["hire_date"] - emp["birth_date"]).map(lambda d: d.days) / 365.25
    add("employees: aged 18+ at hire", (age_at_hire >= 18).all(), f"min {age_at_hire.min():.1f}")
    last_day = term.set_index("employee_id")["termination_date"].reindex(emp["employee_id"]).fillna(cutoff)
    age_at_end = pd.Series([(end - born).days / 365.25 for end, born in zip(last_day.values, emp["birth_date"].values)])
    add("employees: not older than 65 at end of employment", (age_at_end <= 65.1).all(), f"max {age_at_end.max():.1f}")

    # --- employment history continuity -------------------------------------------------------------
    em = em.sort_values(["employee_id", "valid_from"]).reset_index(drop=True)
    nxt = em.groupby("employee_id")["valid_from"].shift(-1)
    gap_ok = nxt.isna() | (nxt == em["valid_to"].map(lambda d: d + timedelta(days=1) if pd.notna(d) else None))
    add("employment: periods are contiguous, no overlap", gap_ok.all(), f"{(~gap_ok).sum()} breaks")
    first = em.groupby("employee_id").first().join(emp.set_index("employee_id")["hire_date"])
    first_ok = first["valid_from"] == first["hire_date"].map(lambda d: max(d, start))
    add("employment: first row starts at hire (or window start)", first_ok.all())
    # note: groupby.last() skips empty valid_to values, so take the final row explicitly
    last = (
        em.drop_duplicates("employee_id", keep="last")
        .set_index("employee_id")
        .join(term.set_index("employee_id")["termination_date"])
    )
    last_ok = (last["valid_to"].isna() & last["termination_date"].isna()) | (
        last["valid_to"] == last["termination_date"]
    )
    add("employment: last row ends at termination, active rows open", last_ok.all())

    # --- business validity of every employment row -------------------------------------------------
    dept_by_id = {d["id"]: d for d in org["departments"]}
    allowed = _allowed_positions(cfg)
    bad_pos = [r for r in em.itertuples() if r.position_id not in allowed.get(r.department_id, set())]
    add("employment: position valid for department", not bad_pos, f"{len(bad_pos)} invalid")
    bad_loc = [r for r in em.itertuples() if r.location_id not in dept_by_id[r.department_id]["locations"]]
    add("employment: location valid for department", not bad_loc, f"{len(bad_loc)} invalid")
    out_of_life = []
    for r in em.itertuples():
        dep = dept_by_id[r.department_id]
        if r.valid_from < dep.get("valid_from", start) or (
            dep.get("valid_to") is not None and (r.valid_to if pd.notna(r.valid_to) else cutoff) > dep["valid_to"]
        ):
            out_of_life.append(r)
    add("employment: rows lie within department validity", not out_of_life, f"{len(out_of_life)} outside")
    add(
        "employment: fte in allowed set",
        em["fte"].isin([float(v) for v in cfg.params["workforce"]["fte_values"]]).all(),
    )
    add("employment: contract types valid", em["contract_type"].isin({"PERMANENT", "FIXED_TERM", "PROBATION"}).all())
    add("employment: change reasons valid", em["change_reason"].isin(EMPLOYMENT_REASONS).all())
    add(
        "terminations: type and reason consistent",
        all(r in TERMINATION_REASONS.get(t, set()) for t, r in zip(term["termination_type"], term["reason_code"])),
    )

    # --- headcount and structure -------------------------------------------------------------------
    opening = len(active_on(em, start)["employee_id"].unique())
    add(
        "headcount: opening equals configuration", opening == cfg.params["workforce"]["opening_headcount"], str(opening)
    )
    head_problems = []
    for day in _month_ends(cfg):
        # a head leaving on the last day of the month is not counted: the successor is already in place
        rows = active_on(em, day)
        rows = rows[~rows["employee_id"].isin(term.loc[term["termination_date"] == day, "employee_id"])]
        heads = rows[rows["position_id"] == "P01"].groupby("department_id").size()
        for dep_id in rows["department_id"].unique():
            if heads.get(dep_id, 0) != 1:
                head_problems.append((day, dep_id, int(heads.get(dep_id, 0))))
    add(
        "structure: exactly one head per active department at every month end",
        not head_problems,
        f"{len(head_problems)} violations, first: {head_problems[:1]}",
    )
    final = len(active_on(em, cutoff)["employee_id"].unique())
    target = cfg.params["workforce"]["target_headcount_at_cutoff"]
    add(
        "headcount: near target at cutoff (+/-10 %, scenarios S12-S14 shift it)",
        abs(final - target) / target <= 0.10,
        f"{final:,} vs {target:,}",
    )

    # --- salaries ----------------------------------------------------------------------------------
    add("salary: change reasons valid", sal["change_reason"].isin(SALARY_REASONS).all())
    minimum_at_row = sal["effective_date"].map(lambda d: minimum_wage_on(cfg, d))
    add(
        "salary: every rate at or above the minimum wage on its date",
        (sal["monthly_rate_fte1"] >= minimum_at_row).all(),
    )
    steps = sorted({s["from"] for s in cfg.statutory["minimum_wage"] if start <= s["from"] <= cutoff} | {start})
    below = 0
    sal_sorted = sal.sort_values("effective_date")
    for day in steps:
        rows = active_on(em, day)[["employee_id"]].drop_duplicates()
        hist = sal_sorted[sal_sorted["effective_date"] <= day]
        current = hist.groupby("employee_id")["monthly_rate_fte1"].last()
        below += int((rows["employee_id"].map(current) < minimum_wage_on(cfg, day)).sum())
    add("salary: nobody below the minimum wage when it changes", below == 0, f"{below} cases over {len(steps)} dates")
    rate = sal.sort_values("effective_date").groupby("employee_id")["monthly_rate_fte1"].last()
    now = active_on(em, cutoff).drop_duplicates("employee_id").set_index("employee_id")
    grade = now["position_id"].map({p["id"]: p["grade"] for p in org["positions"]})
    rho = pd.concat([grade, rate.reindex(grade.index)], axis=1).corr(method="spearman").iloc[0, 1]
    add("salary: rises with grade (Spearman > 0.6)", rho > 0.6, f"rho = {rho:.2f}")

    # --- scenarios visible in the data -------------------------------------------------------------
    s05, s06 = cfg.scenarios["scenarios"]["S05"], cfg.scenarios["scenarios"]["S06"]
    if start < s05["date"] <= cutoff:
        closed = dept_by_id[next(d["id"] for d in org["departments"] if d["code"] == s05["close_department"])]
        leftover = active_on(em, s05["date"])
        add("S05: nobody left in the closed department", (leftover["department_id"] != closed["id"]).all())
    if start <= s06["date"] <= cutoff:
        csu = next(d["id"] for d in org["departments"] if d["code"] == s06["create_department"])
        in_csu = int((active_on(em, month_end_of(s06["date"]))["department_id"] == csu).sum())
        add("S06: new department staffed at creation", in_csu >= 2, f"{in_csu} employees")

    # attrition spikes S08 / S09: voluntary leaving rate inside the window vs outside (same department)
    last_dept = em.groupby("employee_id")["department_id"].last()
    leavers = term[term["termination_type"] == "VOLUNTARY"].assign(dept=lambda t: t["employee_id"].map(last_dept))
    month_starts = [d.date() for d in pd.date_range(start, cutoff, freq="MS")]
    for sid in ("S08", "S09"):
        sc = cfg.scenarios["scenarios"][sid]
        if not (sc["start"] >= start and sc["end"] <= cutoff):
            continue
        dep_id = next(d["id"] for d in org["departments"] if d["code"] == sc["departments"][0])
        inside = {"exposure": 0, "leavers": 0}
        outside = {"exposure": 0, "leavers": 0}
        for d0 in month_starts:
            d1 = month_end_of(d0)
            bucket = inside if (sc["start"] <= d1 and sc["end"] >= d0) else outside
            rows = active_on(em, d0)
            bucket["exposure"] += int((rows["department_id"] == dep_id).sum())
            left = leavers[(leavers["dept"] == dep_id) & leavers["termination_date"].between(d0, d1)]
            bucket["leavers"] += len(left)
        if inside["exposure"] < 300 or outside["exposure"] < 300 or outside["leavers"] == 0:
            continue  # too little exposure for a meaningful rate (small profile)
        ratio = (inside["leavers"] / inside["exposure"]) / (outside["leavers"] / outside["exposure"])
        add(
            f"{sid}: voluntary leaving rate in window is at least 1.5x the rest",
            ratio >= 1.5,
            f"{ratio:.1f}x (planted {sc['multiplier']}x)",
        )
    return checks


def month_end_of(day: date) -> date:
    return (pd.Timestamp(day) + pd.offsets.MonthEnd(0)).date()


def workforce_summary(cfg: Config, tables: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Per year: opening and closing headcount, hires, leavers, turnover and voluntary share."""
    em, emp, term = tables["employment"], tables["employees"], tables["terminations"]
    rows = []
    for year in cfg.years:
        y0 = max(date(year, 1, 1), cfg.start_date)
        y1 = min(date(year, 12, 31), cfg.cutoff_date)
        hc0 = len(active_on(em, y0 - timedelta(days=1) if y0 > cfg.start_date else y0)["employee_id"].unique())
        hc1 = len(active_on(em, y1)["employee_id"].unique())
        leavers = term[(term["termination_date"] >= y0) & (term["termination_date"] <= y1)]
        hires = emp[(emp["hire_date"] >= y0) & (emp["hire_date"] <= y1)]
        months = (y1.year - y0.year) * 12 + y1.month - y0.month + 1
        turnover = len(leavers) / ((hc0 + hc1) / 2) * 12 / months * 100
        rows.append(
            {
                "year": year,
                "headcount_start": hc0,
                "headcount_end": hc1,
                "hires": len(hires),
                "leavers": len(leavers),
                "turnover_annualized_pct": round(turnover, 1),
                "voluntary_pct": round((leavers["termination_type"] == "VOLUNTARY").mean() * 100, 1)
                if len(leavers)
                else np.nan,
            }
        )
    return pd.DataFrame(rows)
