"""Time and attendance: the employee-day grid, absences and daily attendance (incl. overtime).

Everything works on one flat grid with a row per employee and working day of employment. Employees are stored
contiguously (`offsets`), so a single employee is a slice of the arrays.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import numpy as np
import pandas as pd

from src.generator.config import Config
from src.generator.dates import build_calendar
from src.generator.rng import stream
from src.generator.workforce import add_months, month_end

ABSENCE_TYPES = ["ANNUAL_LEAVE", "PARENTAL_LEAVE", "UNPAID_LEAVE", "SICK_LEAVE", "UNEXCUSED", "SPECIAL_LEAVE"]
CODE = {name: i + 1 for i, name in enumerate(ABSENCE_TYPES)}
UNPAID_CODES = [CODE["PARENTAL_LEAVE"], CODE["UNPAID_LEAVE"], CODE["UNEXCUSED"]]  # no base salary from the employer
SICK_CODE = CODE["SICK_LEAVE"]


@dataclass
class Timeline:
    wd: np.ndarray  # working days up to the cutoff, datetime64[D]
    emp_ids: np.ndarray  # employee ids, sorted
    emp_idx: np.ndarray  # per employee-day: index into emp_ids
    day_idx: np.ndarray  # per employee-day: index into wd
    fte: np.ndarray
    dept: np.ndarray  # per employee-day: index into dept_codes
    month: np.ndarray  # per employee-day: months since the start of the period
    offsets: np.ndarray  # employee e owns rows offsets[e]:offsets[e + 1]
    dept_codes: list[str]
    month_starts: list[date]


def month_starts(cfg: Config) -> list[date]:
    n = (cfg.cutoff_date.year - cfg.start_date.year) * 12 + cfg.cutoff_date.month - cfg.start_date.month + 1
    return [add_months(cfg.start_date, k) for k in range(n)]


def build_timeline(cfg: Config, tables: dict[str, pd.DataFrame]) -> Timeline:
    cal = build_calendar(cfg)
    wd = cal.loc[cal["is_working_day"] & (cal["date"] <= cfg.cutoff_date), "date"].to_numpy(dtype="datetime64[D]")
    em = tables["employment"].sort_values(["employee_id", "valid_from"]).reset_index(drop=True)
    emp_ids = np.array(sorted(tables["employees"]["employee_id"]), dtype=object)
    code = {e: i for i, e in enumerate(emp_ids)}

    valid_from = pd.to_datetime(em["valid_from"]).to_numpy(dtype="datetime64[D]")
    valid_to = pd.to_datetime(em["valid_to"]).fillna(pd.Timestamp(cfg.cutoff_date)).to_numpy(dtype="datetime64[D]")
    lo = np.searchsorted(wd, valid_from, side="left")
    hi = np.searchsorted(wd, valid_to, side="right")
    counts = np.maximum(hi - lo, 0)
    row_of = np.repeat(np.arange(len(em)), counts)
    starts = np.cumsum(counts) - counts
    day_idx = np.arange(counts.sum()) - np.repeat(starts, counts) + np.repeat(lo, counts)

    dept_codes = sorted(d["code"] for d in cfg.organization["departments"])
    dept_of_id = {d["id"]: dept_codes.index(d["code"]) for d in cfg.organization["departments"]}
    emp_idx = em["employee_id"].map(code).to_numpy()[row_of]
    first_month = np.datetime64(cfg.start_date, "M").astype(np.int64)
    month = wd.astype("datetime64[M]").astype(np.int64)[day_idx] - first_month
    return Timeline(
        wd=wd,
        emp_ids=emp_ids,
        emp_idx=emp_idx,
        day_idx=day_idx,
        fte=em["fte"].to_numpy(dtype=float)[row_of],
        dept=em["department_id"].map(dept_of_id).to_numpy()[row_of],
        month=month,
        offsets=np.concatenate([[0], np.cumsum(np.bincount(emp_idx, minlength=len(emp_ids)))]),
        dept_codes=dept_codes,
        month_starts=month_starts(cfg),
    )


def overtime_matrix(cfg: Config, tl: Timeline) -> np.ndarray:
    """Overtime multiplier per department and month from the scenarios (S07, S10, S11, S13)."""
    matrix = np.ones((len(tl.dept_codes), len(tl.month_starts)))
    for sc in cfg.scenarios["scenarios"].values():
        mult = sc["multiplier"] if sc["type"] == "overtime_multiplier" else sc.get("overtime_multiplier")
        if mult is None:
            continue
        for code in sc.get("departments", []):
            for k, d0 in enumerate(tl.month_starts):
                if "months" in sc:
                    active = d0.month in sc["months"]
                else:
                    active = sc["start"] <= month_end(d0) and sc["end"] >= d0
                if active:
                    matrix[tl.dept_codes.index(code), k] *= mult
    return matrix


# ------------------------------------------------------------------------------------------ absences
def _weighted_int(rng: np.random.Generator, buckets: list[list[float]]) -> int:
    weights = np.array([b[2] for b in buckets], dtype=float)
    lo, hi, _ = buckets[int(rng.choice(len(buckets), p=weights / weights.sum()))]
    return int(rng.integers(int(lo), int(hi) + 1))


def _place(rng: np.random.Generator, occupied: np.ndarray, lo: int, hi: int, length: int, tries: int = 6):
    """Free block of `length` working days starting in [lo, hi); truncated at the end of employment."""
    for _ in range(tries):
        start = int(rng.integers(lo, hi))
        end = min(start + length, len(occupied))
        if not occupied[start:end].any():
            return start, end
    return None


def generate_absences(
    cfg: Config, tl: Timeline, tables: dict[str, pd.DataFrame], ot_matrix: np.ndarray
) -> tuple[pd.DataFrame, np.ndarray, np.ndarray]:
    """Absence events plus per-employee-day flags (absent, type code)."""
    rng = stream(cfg, "absence")
    p = cfg.params["absence"]
    org = cfg.organization
    s01 = cfg.scenarios["scenarios"]["S01"]["month_multipliers"]
    s02 = cfg.scenarios["scenarios"]["S02"]["month_multipliers"]
    effect = cfg.scenarios["dependencies"]["sick_leave_prior_month_overtime_effect"]
    sick_factor = np.array(
        [next(d for d in org["departments"] if d["code"] == c)["sick_factor"] for c in tl.dept_codes]
    )

    emp = tables["employees"].set_index("employee_id").loc[tl.emp_ids]
    birth, hire = emp["birth_date"].tolist(), emp["hire_date"].tolist()
    cal = build_calendar(cfg)
    working_days_in_year = cal[cal["is_working_day"]].groupby("year").size().to_dict()
    month_dates = tl.month_starts
    month_cal = np.array([d.month for d in month_dates])
    month_year = np.array([d.year for d in month_dates])

    absent = np.zeros(len(tl.emp_idx), dtype=bool)
    atype = np.zeros(len(tl.emp_idx), dtype=np.int8)
    events: list[tuple[int, str, int, int]] = []  # employee, type, first row, last row

    def add(e: int, name: str, a: int, occ: np.ndarray, typ: np.ndarray, block: tuple[int, int] | None) -> None:
        if block is None:
            return
        occ[block[0] : block[1]] = True
        typ[block[0] : block[1]] = CODE[name]
        events.append((e, name, a + block[0], a + block[1] - 1))

    for e in range(len(tl.emp_ids)):
        a, b = int(tl.offsets[e]), int(tl.offsets[e + 1])
        n = b - a
        if n == 0:
            continue
        occ, typ = absent[a:b], atype[a:b]  # views: writes go straight into the global arrays
        months, first = np.unique(tl.month[a:b], return_index=True)
        ends = np.append(first[1:], n)
        dept = tl.dept[a:b][first]
        k_cal = month_cal[months]
        prev_overtime = np.where(months > 0, ot_matrix[dept, np.maximum(months - 1, 0)], 1.0)
        boost = 1 + effect * np.clip(prev_overtime - 1, 0, 2)
        ages = np.array([(month_dates[m] - birth[e]).days / 365.25 for m in months])

        counts = {
            "PARENTAL_LEAVE": rng.poisson(
                p["parental"]["monthly_event_rate"]
                * ((ages >= p["parental"]["age_range"][0]) & (ages <= p["parental"]["age_range"][1]))
            ),
            "UNPAID_LEAVE": rng.poisson(np.full(len(months), p["unpaid"]["monthly_event_rate"])),
            "SPECIAL_LEAVE": rng.poisson(np.full(len(months), p["special"]["monthly_event_rate"])),
            "UNEXCUSED": rng.poisson(np.full(len(months), p["unexcused"]["monthly_event_rate"])),
            "SICK_LEAVE": rng.poisson(
                p["sick"]["monthly_event_rate"]
                * sick_factor[dept]
                * np.array([s01.get(int(m), 1.0) for m in k_cal])
                * boost
            ),
        }
        for name, key in (
            ("PARENTAL_LEAVE", "parental"),
            ("UNPAID_LEAVE", "unpaid"),
            ("SPECIAL_LEAVE", "special"),
            ("UNEXCUSED", "unexcused"),
            ("SICK_LEAVE", "sick"),
        ):
            for k in np.nonzero(counts[name])[0]:
                for _ in range(int(counts[name][k])):
                    if name == "SICK_LEAVE":
                        length = _weighted_int(rng, p["sick"]["durations"])
                    else:
                        lo, hi = p[key]["days"]
                        length = int(rng.integers(lo, hi + 1))
                    add(e, name, a, occ, typ, _place(rng, occ, int(first[k]), int(ends[k]), length))

        # annual leave: yearly quota in blocks, placed into free days with the seasonal weights of S02
        al = p["annual_leave"]
        years = month_year[months]
        for year in np.unique(years):
            ks = np.nonzero(years == year)[0]
            employed = int((ends[ks] - first[ks]).sum())
            tenure = (date(int(year), 12, 31) - hire[e]).days / 365.25
            entitlement = al["entitlement_days_after_10_years"] if tenure >= 10 else al["entitlement_days"]
            remaining = int(round(entitlement * employed / working_days_in_year[int(year)] * al["usage_share"]))
            weights = np.array(
                [s02.get(int(month_cal[months[k]]), 1.0) * (ends[k] - first[k]) for k in ks], dtype=float
            )
            while remaining > 0:
                length = min(_weighted_int(rng, [[x[0], x[0], x[1]] for x in al["block_lengths"]]), remaining)
                k = int(ks[rng.choice(len(ks), p=weights / weights.sum())])
                add(e, "ANNUAL_LEAVE", a, occ, typ, _place(rng, occ, int(first[k]), int(ends[k]), length, tries=3))
                remaining -= length

    ev = pd.DataFrame(events, columns=["emp", "absence_type", "row_from", "row_to"]).sort_values(["emp", "row_from"])
    start_dates = tl.wd[tl.day_idx[ev["row_from"].to_numpy()]].astype(object)
    end_dates = tl.wd[tl.day_idx[ev["row_to"].to_numpy()]].astype(object)
    absences = pd.DataFrame(
        {
            "absence_id": [f"A{i:06d}" for i in range(1, len(ev) + 1)],
            "employee_id": tl.emp_ids[ev["emp"].to_numpy()],
            "absence_type": ev["absence_type"].to_numpy(),
            "start_date": start_dates,
            "end_date": end_dates,
            "modified_at": end_dates,
        }
    ).reset_index(drop=True)
    return absences, absent, atype


# ---------------------------------------------------------------------------------------- attendance
def generate_attendance(
    cfg: Config, tl: Timeline, absent: np.ndarray, ot_matrix: np.ndarray
) -> tuple[pd.DataFrame, np.ndarray]:
    """One row per employee and worked day; returns the table and overtime hours for every grid row."""
    rng = stream(cfg, "attendance")
    o = cfg.params["overtime"]
    sigma = o["employee_factor_sigma"]
    employee_factor = rng.lognormal(-sigma * sigma / 2, sigma, len(tl.emp_ids))  # mean 1
    dept_factor = np.array(
        [next(d for d in cfg.organization["departments"] if d["code"] == c)["overtime_factor"] for c in tl.dept_codes]
    )
    present = ~absent
    probability = (
        o["daily_probability"] * dept_factor[tl.dept] * ot_matrix[tl.dept, tl.month] * employee_factor[tl.emp_idx]
    )
    probability = np.where(tl.fte == 1.0, np.clip(probability, 0.0, 0.9), 0.0)  # overtime only for full-time staff
    hours_values = np.array(sorted(int(h) for h in o["hours"]))
    hours_probs = np.array([o["hours"][int(h)] for h in hours_values], dtype=float)
    overtime = np.where(
        present & (rng.random(len(probability)) < probability),
        rng.choice(hours_values, size=len(probability), p=hours_probs / hours_probs.sum()),
        0,
    ).astype(float)
    std_hours = cfg.params["payroll"]["standard_daily_hours"]
    attendance = pd.DataFrame(
        {
            "employee_id": tl.emp_ids[tl.emp_idx[present]],
            "work_date": tl.wd[tl.day_idx[present]].astype(object),
            "regular_hours": std_hours * tl.fte[present],
            "overtime_hours": overtime[present],
        }
    )
    return attendance, overtime
