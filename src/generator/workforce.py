"""Workforce simulation: employees, employment history, salary history and terminations.

The simulation advances month by month. Changes of employment conditions take effect on the 1st of a month,
hires and terminations fall on working days (docs/04_source_data_spec.md, section 3).

Order inside one month:
  1. changes effective on the 1st: reorganizations, contract transitions, minimum wage, annual raise,
     promotion / transfer, FTE change   (committed as one employment row and one salary row per employee)
  2. terminations during the month
  3. hires during the month, sized by the headcount target and the scenarios
"""

from __future__ import annotations

import bisect
import calendar as std_calendar
import math
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

import numpy as np
import pandas as pd

from src.generator.config import Config
from src.generator.dates import build_calendar
from src.generator.economy import band_price_year, market_index, market_raise, minimum_wage_on
from src.generator.rng import stream

HEAD_POSITION = "P01"
# When several changes hit one employee on the same date, the first reason in the list is recorded.
EMPLOYMENT_REASON_PRIORITY = ["REORGANIZATION", "TRANSFER", "PROMOTION", "FTE_CHANGE", "CONTRACT_CHANGE"]
SALARY_REASON_PRIORITY = ["PROMOTION", "ANNUAL_RAISE", "ADJUSTMENT"]
VOLUNTARY, INVOLUNTARY = "VOLUNTARY", "INVOLUNTARY"


def add_months(day: date, months: int) -> date:
    year, month0 = divmod(day.year * 12 + day.month - 1 + months, 12)
    month = month0 + 1
    return date(year, month, min(day.day, std_calendar.monthrange(year, month)[1]))


def month_end(day: date) -> date:
    return date(day.year, day.month, std_calendar.monthrange(day.year, day.month)[1])


@dataclass
class Emp:
    emp_id: str
    birth_date: date
    hire_date: date
    dept: str  # department code
    position: str
    location: str
    contract: str
    fte: float
    rate: float  # monthly gross at FTE 1.0
    perf: float  # latent performance score, never exported
    contract_start: date
    fixed_end: date | None = None
    active: bool = True


class WorkforceSimulator:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.rng = stream(cfg, "workforce")
        self.wf = cfg.params["workforce"]
        self.comp = cfg.params["compensation"]
        self.sc = cfg.scenarios["scenarios"]
        self.start, self.cutoff = cfg.start_date, cfg.cutoff_date

        calendar = build_calendar(cfg)
        self.working_days: list[date] = calendar.loc[calendar["is_working_day"], "date"].tolist()

        org = cfg.organization
        self.dept = {d["code"]: d for d in org["departments"]}
        self.dept_id = {code: d["id"] for code, d in self.dept.items()}
        self.loc_share = {x["id"]: x["headcount_share"] for x in org["locations"]}
        self.pos = {p["id"]: p for p in org["positions"]}
        self.dept_specific: dict[str, list[tuple[str, float]]] = {}
        self.dept_generic: dict[str, list[tuple[str, float]]] = {}
        for code in self.dept:
            specific, generic = [], []
            for p in org["positions"]:
                if "per_department" in p:
                    continue
                if p["departments"] == "all":
                    generic.append((p["id"], p["weight"]))
                elif code in p["departments"]:
                    specific.append((p["id"], p["weight"]))
            self.dept_specific[code], self.dept_generic[code] = specific, generic
        self.dept_positions = {c: self.dept_specific[c] + self.dept_generic[c] for c in self.dept}

        self.n_months = self._month_index(self.cutoff) + 1
        self.opening = int(self.wf["opening_headcount"])
        self.final_target = int(self.wf["target_headcount_at_cutoff"])
        ref = self.sc["S06"]["reference_headcount"]
        scale = self.opening / ref
        self.move_counts = {c: max(1, round(n * scale)) for c, n in self.sc["S06"]["move_from"].items()}

        self.emps: list[Emp] = []
        self.employment: list[dict[str, Any]] = []
        self.salary: list[dict[str, Any]] = []
        self.terminations: list[dict[str, Any]] = []
        self._open_row: dict[str, dict[str, Any]] = {}
        self._last_rate: dict[str, float] = {}
        self._next_id = 1
        self._offsets: dict[str, float] = {}  # unplanned extra headcount per department (S13, S14)
        self._extra_carry: dict[tuple[str, str], float] = {}
        self._extra_total: dict[tuple[str, str], float] = {}
        self._freeze: dict[str, int] | None = None  # headcount frozen during the hiring slowdown (S12)
        self._slow_extra: dict[str, int] = {}
        self._level_cache: dict[int, float] = {}

    # ------------------------------------------------------------------ small helpers
    def _month_index(self, day: date) -> int:
        return (day.year - self.start.year) * 12 + day.month - self.start.month

    def _overlaps(self, sc: dict[str, Any], d0: date, d1: date) -> bool:
        return sc["start"] <= d1 and sc["end"] >= d0

    def _working_day_between(self, d_from: date, d_to: date) -> date:
        """Random working day in [d_from, d_to]; falls back to the nearest working day outside."""
        days = self._days_in(d_from, d_to)
        if not days:
            days = [d for d in self.working_days if d >= d_from][:1]
        return days[int(self.rng.integers(len(days)))]

    def _days_in(self, d_from: date, d_to: date) -> list[date]:
        lo = bisect.bisect_left(self.working_days, d_from)
        hi = bisect.bisect_right(self.working_days, d_to)
        return self.working_days[lo:hi]

    def _last_working_day_on_or_before(self, day: date, floor: date) -> date:
        days = self._days_in(floor, day)
        return days[-1] if days else day

    def _worst_level(self, year: int) -> float:
        """Upper bound of salary growth since the band price year (market raise x max performance multiplier)."""
        if year < band_price_year(self.cfg):
            return 1.0
        if year not in self._level_cache:
            mult = self.comp["raise_max_performance_multiplier"]
            self._level_cache[year] = self._worst_level(year - 1) * (1 + market_raise(self.cfg, year) * mult)
        return self._level_cache[year]

    def _salary_ceiling(self, position: str, d0: date) -> float:
        raise_month = self.sc["S03"]["month"]
        year = d0.year if d0.month >= raise_month else d0.year - 1
        return self.pos[position]["band"][1] * self._worst_level(year)

    def _dept_active(self, code: str, d0: date, d1: date) -> bool:
        dep = self.dept[code]
        valid_from = dep.get("valid_from", self.start)
        valid_to = dep.get("valid_to")
        return valid_from <= d1 and (valid_to is None or valid_to >= d0)

    def _target_total(self, month_idx: int) -> float:
        return self.opening + (self.final_target - self.opening) * (month_idx + 1) / self.n_months

    def _dept_shares(self, d0: date, d1: date) -> dict[str, float]:
        """Target share of headcount per active department, reflecting the reorganizations S05 and S06."""
        shares = {c: float(d["share"]) for c, d in self.dept.items()}
        s05, s06 = self.sc["S05"], self.sc["S06"]
        if d0 >= s05["date"]:
            shares[s05["move_to"]] += shares[s05["close_department"]]
            shares[s05["close_department"]] = 0.0
        if d0 >= s06["date"]:
            idx = self._month_index(max(s06["date"], self.start))
            fraction = sum(self.move_counts.values()) / self._target_total(idx)
            total_moved = sum(self.move_counts.values())
            shares[s06["create_department"]] = fraction
            for code, n in self.move_counts.items():
                shares[code] = max(0.0, shares[code] - fraction * n / total_moved)
        active = {c: v for c, v in shares.items() if v > 0 and self._dept_active(c, d0, d1)}
        total = sum(active.values())
        return {c: v / total for c, v in active.items()}

    @staticmethod
    def _largest_remainder(total: int, weights: dict[str, float]) -> dict[str, int]:
        norm = sum(weights.values())
        raw = {k: total * w / norm for k, w in weights.items()}
        out = {k: int(math.floor(v)) for k, v in raw.items()}
        for k in sorted(raw, key=lambda k: (raw[k] - out[k], k), reverse=True)[: total - sum(out.values())]:
            out[k] += 1
        return out

    def _choose(self, items: list[tuple[str, float]]) -> str:
        weights = np.array([w for _, w in items], dtype=float)
        return items[int(self.rng.choice(len(items), p=weights / weights.sum()))][0]

    def _choose_location(self, code: str) -> str:
        return self._choose([(loc, self.loc_share[loc]) for loc in self.dept[code]["locations"]])

    def _choose_fte(self, position: str) -> float:
        if self.pos[position]["grade"] >= 5:
            return 1.0
        values = list(self.wf["fte_values"].items())
        return float(values[int(self.rng.choice(len(values), p=[w for _, w in values]))][0])

    def _map_position(self, from_position: str, to_code: str) -> str:
        """Same position if valid in the target department, else the nearest grade (dept-specific first)."""
        valid = {p for p, _ in self.dept_positions[to_code]}
        if from_position in valid:
            return from_position
        pool = self.dept_specific[to_code] or self.dept_generic[to_code]
        grade = 8 if from_position == HEAD_POSITION else self.pos[from_position]["grade"]
        return min(pool, key=lambda c: (abs(self.pos[c[0]]["grade"] - grade), self.pos[c[0]]["grade"], c[0]))[0]

    def _start_salary(self, position: str, perf: float, price_year: int, day: date, tenure_years: float) -> float:
        lo, hi = self.pos[position]["band"]
        c = self.comp
        frac = float(
            np.clip(
                0.45 + c["hire_salary_performance_weight"] * perf + self.rng.normal(0, c["hire_salary_position_noise"]),
                0.0,
                1.0,
            )
        )
        level = market_index(self.cfg, price_year)
        premium = 1 + c["seniority_pay_premium_per_year"] * min(tenure_years, c["seniority_pay_premium_max_years"])
        rate = min((lo + frac * (hi - lo)) * premium, hi) * level
        return float(round(max(rate, minimum_wage_on(self.cfg, day))))

    # ------------------------------------------------------------------ records
    def _new_id(self) -> str:
        emp_id = f"E{self._next_id:05d}"
        self._next_id += 1
        return emp_id

    def _open_employment(self, e: Emp, valid_from: date, reason: str) -> None:
        row = {
            "employee_id": e.emp_id,
            "valid_from": valid_from,
            "valid_to": None,
            "department_id": self.dept_id[e.dept],
            "position_id": e.position,
            "location_id": e.location,
            "contract_type": e.contract,
            "fte": e.fte,
            "change_reason": reason,
        }
        self.employment.append(row)
        self._open_row[e.emp_id] = row

    def _add_salary(self, e: Emp, day: date, reason: str) -> None:
        self.salary.append(
            {"employee_id": e.emp_id, "effective_date": day, "monthly_rate_fte1": e.rate, "change_reason": reason}
        )
        self._last_rate[e.emp_id] = e.rate

    def _terminate(self, e: Emp, day: date, kind: str, reason: str) -> None:
        e.active = False
        self._open_row.pop(e.emp_id)["valid_to"] = day
        self.terminations.append(
            {"employee_id": e.emp_id, "termination_date": day, "termination_type": kind, "reason_code": reason}
        )

    # ------------------------------------------------------------------ population
    def _new_birth_date(self, hire: date, tenure_years: float) -> date:
        pop = self.wf["population"]
        age = float(np.clip(self.rng.normal(pop["hire_age_mean"], pop["hire_age_sd"]), 19, 58))
        age = min(age, 64 - tenure_years)  # nobody older than 64 at the start of the window
        return hire - timedelta(days=int(age * 365.25))

    def _create_opening(self) -> None:
        d0, d1 = self.start, month_end(self.start)
        shares = self._dept_shares(d0, d1)
        counts = self._largest_remainder(self.opening, shares)
        pop = self.wf["population"]
        for code in sorted(counts):
            for k in range(max(counts[code], 1)):
                position = HEAD_POSITION if k == 0 else self._choose(self.dept_positions[code])
                tenure = min(
                    float(self.rng.exponential(pop["opening_mean_tenure_years"])), pop["opening_max_tenure_years"]
                )
                if position == HEAD_POSITION:
                    tenure = max(tenure, 1.0)
                hire = self.start - timedelta(days=int(tenure * 365.25) + 15)
                perf = float(np.clip(self.rng.normal(), -2, 2))
                if add_months(hire, self.wf["probation_months"]) > self.start:
                    contract, fixed_end, c_start = "PROBATION", None, hire
                elif position != HEAD_POSITION and self.rng.random() < pop["opening_fixed_term_share"]:
                    contract, c_start = "FIXED_TERM", self.start
                    fixed_end = month_end(add_months(self.start, int(self.rng.integers(1, 13))))
                else:
                    contract, fixed_end, c_start = "PERMANENT", None, hire
                e = Emp(
                    emp_id=self._new_id(),
                    birth_date=self._new_birth_date(hire, tenure),
                    hire_date=hire,
                    dept=code,
                    position=position,
                    location=self._choose_location(code),
                    contract=contract,
                    fte=1.0 if position == HEAD_POSITION else self._choose_fte(position),
                    rate=self._start_salary(position, perf, band_price_year(self.cfg), self.start, tenure),
                    perf=perf,
                    contract_start=c_start,
                    fixed_end=fixed_end,
                )
                self.emps.append(e)
                self._open_employment(e, self.start, "OPENING")
                self._add_salary(e, self.start, "OPENING")

    # ------------------------------------------------------------------ monthly steps
    def _active(self) -> list[Emp]:
        return [e for e in self.emps if e.active]

    def _hire(self, code: str, d0: date, d1: date, *, head: bool) -> None:
        position = HEAD_POSITION if head else self._choose(self.dept_positions[code])
        day = self._working_day_between(d0, d1)
        pop = self.wf["population"]
        age = float(np.clip(self.rng.normal(pop["hire_age_mean"] + 1, pop["hire_age_sd"] + 1), 19, 58))
        perf = float(np.clip(self.rng.normal(), -2, 2))
        e = Emp(
            emp_id=self._new_id(),
            birth_date=day - timedelta(days=int(age * 365.25)),
            hire_date=day,
            dept=code,
            position=position,
            location=self._choose_location(code),
            contract="PROBATION",
            fte=1.0 if head else self._choose_fte(position),
            rate=self._start_salary(position, perf, day.year, day, 0.0),
            perf=perf,
            contract_start=day,
        )
        self.emps.append(e)
        self._open_employment(e, day, "HIRE")
        self._add_salary(e, day, "HIRE")

    def _apply_start_of_month_changes(self, d0: date, d1: date) -> None:
        cfg_c, cfg_k = self.wf["contracts"], self.wf["career"]
        emp_reasons: dict[str, set[str]] = {}
        sal_reasons: dict[str, set[str]] = {}
        active = self._active()

        def mark(e: Emp, reason: str) -> None:
            emp_reasons.setdefault(e.emp_id, set()).add(reason)

        # 1. reorganizations dated on the 1st of this month
        s05, s06 = self.sc["S05"], self.sc["S06"]
        if d0 == s05["date"]:
            for e in active:
                if e.dept == s05["close_department"]:
                    e.dept = s05["move_to"]
                    e.position = self._map_position(e.position, e.dept)
                    mark(e, "REORGANIZATION")
        if d0 == s06["date"]:
            create = s06["create_department"]
            for code, n in self.move_counts.items():
                pool = [
                    e
                    for e in active
                    if e.dept == code and e.position != HEAD_POSITION and e.location in self.dept[create]["locations"]
                ]
                pool.sort(key=lambda e: e.emp_id)
                picks = self.rng.choice(len(pool), size=min(n, len(pool)), replace=False) if pool else []
                for i in sorted(int(x) for x in picks):
                    e = pool[i]
                    e.dept = create
                    e.position = self._map_position(e.position, create)
                    mark(e, "REORGANIZATION")

        # 2. contract transitions
        for e in active:
            if e.contract == "PROBATION" and d0 >= add_months(e.hire_date, self.wf["probation_months"]):
                e.contract_start = d0
                if self.rng.random() < cfg_c["probation_to_permanent_share"]:
                    e.contract, e.fixed_end = "PERMANENT", None
                else:
                    e.contract = "FIXED_TERM"
                    e.fixed_end = month_end(add_months(d0, cfg_c["fixed_term_months"] - 1))
                mark(e, "CONTRACT_CHANGE")
            elif e.contract == "FIXED_TERM" and e.fixed_end is not None and d0 <= e.fixed_end <= d1:
                if self.rng.random() < cfg_c["fixed_term_conversion_share"]:
                    e.contract, e.fixed_end, e.contract_start = "PERMANENT", None, d0
                    mark(e, "CONTRACT_CHANGE")

        # 3. pay: statutory minimum, annual raise (S03), promotion
        s03 = self.sc["S03"]
        minimum = minimum_wage_on(self.cfg, d0)
        sens = self.comp["raise_performance_sensitivity"]
        for e in active:
            if e.rate < minimum:
                e.rate = minimum
                sal_reasons.setdefault(e.emp_id, set()).add("ADJUSTMENT")
            if d0.month == s03["month"] and e.hire_date < date(d0.year, 1, 1):
                factor = float(np.clip(1 + sens * e.perf, 0.5, 1.5))
                e.rate = float(round(e.rate * (1 + market_raise(self.cfg, d0.year) * factor)))
                sal_reasons.setdefault(e.emp_id, set()).add("ANNUAL_RAISE")

        # 4. promotion / transfer (one draw decides) and FTE change
        shares = self._dept_shares(d0, d1)
        p_prom, p_trans = cfg_k["promotion_annual"] / 12, cfg_k["transfer_annual"] / 12
        p_fte = cfg_k["fte_change_annual"] / 12
        for e in active:
            eligible = (
                e.position != HEAD_POSITION
                and e.contract != "PROBATION"
                and e.emp_id not in emp_reasons
                and (d0 - e.hire_date).days >= 365
            )
            if eligible:
                u = float(self.rng.random())
                prom_p = p_prom * float(np.clip(1 + 0.4 * e.perf, 0.2, 2.0))
                if u < prom_p:
                    self._promote(e, d0, emp_reasons, sal_reasons)
                elif u < prom_p + p_trans and len(shares) > 1:
                    others = [(c, s) for c, s in shares.items() if c != e.dept]
                    target = self._choose(others)
                    e.dept = target
                    e.position = self._map_position(e.position, target)
                    if e.location not in self.dept[target]["locations"]:
                        e.location = self._choose_location(target)
                    mark(e, "TRANSFER")
            if (
                e.position != HEAD_POSITION
                and self.pos[e.position]["grade"] < 5
                and self.rng.random() < p_fte
                and e.contract != "PROBATION"
            ):
                options = [float(v) for v in self.wf["fte_values"] if float(v) != e.fte]
                e.fte = options[int(self.rng.integers(len(options)))]
                mark(e, "FTE_CHANGE")

        # 5. commit: one employment row and one salary row per employee and date
        for e in active:
            if e.emp_id in emp_reasons:
                reason = next(r for r in EMPLOYMENT_REASON_PRIORITY if r in emp_reasons[e.emp_id])
                self._open_row[e.emp_id]["valid_to"] = d0 - timedelta(days=1)
                self._open_employment(e, d0, reason)
            if e.emp_id in sal_reasons and e.rate != self._last_rate[e.emp_id]:
                reason = next(r for r in SALARY_REASON_PRIORITY if r in sal_reasons[e.emp_id])
                self._add_salary(e, d0, reason)

    def _promote(self, e: Emp, d0: date, emp_reasons: dict, sal_reasons: dict) -> None:
        grade = self.pos[e.position]["grade"]
        higher = [(p, w) for p, w in self.dept_positions[e.dept] if self.pos[p]["grade"] > grade]
        if not higher:
            return
        next_grade = min(self.pos[p]["grade"] for p, _ in higher)
        new_pos = self._choose([(p, w) for p, w in higher if self.pos[p]["grade"] == next_grade])
        low, high = self.wf["career"]["promotion_raise_range"]
        floor = self.pos[new_pos]["band"][0] * market_index(self.cfg, d0.year)
        new_rate = max(e.rate * (1 + float(self.rng.uniform(low, high))), floor)
        e.rate = float(round(min(new_rate, self._salary_ceiling(new_pos, d0))))
        e.position = new_pos
        emp_reasons.setdefault(e.emp_id, set()).add("PROMOTION")
        sal_reasons.setdefault(e.emp_id, set()).add("PROMOTION")

    def _terminations(self, d0: date, d1: date) -> None:
        att = self.wf["attrition"]
        ret = att["retirement"]
        for e in self._active():
            age = (d1 - e.birth_date).days / 365.25
            # contract expiry and retirement are deterministic or age driven
            if e.contract == "FIXED_TERM" and e.fixed_end is not None and d0 <= e.fixed_end <= d1:
                day = self._last_working_day_on_or_before(e.fixed_end, max(d0, e.hire_date + timedelta(days=1)))
                self._terminate(e, day, INVOLUNTARY, "CONTRACT_EXPIRY")
                continue
            if age >= ret["mandatory_age"] or (age >= ret["from_age"] and self.rng.random() < ret["monthly_hazard"]):
                self._terminate(e, self._working_day_between(d0, d1), VOLUNTARY, "RETIREMENT")
                continue

            tenure = (d0 - e.hire_date).days / 365.25
            tenure_f = next(f for bound, f in att["tenure_factors"] if tenure < bound)
            grade_f = att["grade_factors"][self.pos[e.position]["grade"]]
            dept_f = self.dept[e.dept]["attrition_factor"]
            scenario_f = 1.0
            for sc in self.sc.values():
                if sc["type"] == "attrition_multiplier" and e.dept in sc["departments"] and self._overlaps(sc, d0, d1):
                    scenario_f *= sc["multiplier"]
            p_vol = att["voluntary_annual"] / 12 * tenure_f * grade_f * dept_f * scenario_f
            p_inv = att["involuntary_annual"] / 12 * math.exp(-att["performance_sensitivity"] * e.perf)
            u = float(self.rng.random())
            if u < p_vol:
                self._terminate(
                    e,
                    self._working_day_between(max(d0, e.hire_date + timedelta(days=1)), d1),
                    VOLUNTARY,
                    self._choose(list(att["voluntary_reasons"].items())),
                )
            elif u < p_vol + p_inv:
                self._terminate(
                    e,
                    self._working_day_between(max(d0, e.hire_date + timedelta(days=1)), d1),
                    INVOLUNTARY,
                    self._choose(list(att["involuntary_reasons"].items())),
                )

    def _extra_hires(self, d0: date, d1: date, hc: dict[str, int]) -> dict[str, int]:
        """Unplanned hires of the budget-overrun scenarios (S13, S14) raise the department's target.

        Returns this month's increments per department; they also stay in `_offsets` for the rest of the period.
        """
        added: dict[str, int] = {}
        for sid, sc in self.sc.items():
            if sc["type"] != "budget_overrun" or "extra_hires_share" not in sc or not self._overlaps(sc, d0, d1):
                continue
            months = (sc["end"].year - sc["start"].year) * 12 + sc["end"].month - sc["start"].month + 1
            months = min(months, sc.get("ramp_months", months))  # extra hires are spread over the first months
            if (d0.year - sc["start"].year) * 12 + d0.month - sc["start"].month >= months:
                continue
            for code in sc["departments"]:
                key = (sid, code)
                if key not in self._extra_total:
                    self._extra_total[key] = sc["extra_hires_share"] * max(hc.get(code, 0), 1)
                    self._extra_carry[key] = 0.0
                self._extra_carry[key] += self._extra_total[key] / months
                n = int(self._extra_carry[key])
                self._extra_carry[key] -= n
                self._offsets[code] = self._offsets.get(code, 0.0) + n
                added[code] = added.get(code, 0) + n
        return added

    def _hiring(self, d0: date, d1: date, month_idx: int, hc_start: dict[str, int]) -> None:
        active = self._active()
        hc: dict[str, int] = {}
        for e in active:
            hc[e.dept] = hc.get(e.dept, 0) + 1
        shares = self._dept_shares(d0, d1)

        added = self._extra_hires(d0, d1, hc_start)
        if self._overlaps(self.sc["S12"], d0, d1):
            if self._freeze is None:  # replacements only: hold the headcount of the month before
                self._freeze, self._slow_extra = dict(hc_start), {}
            for code, n in added.items():  # S14 hires above plan are still allowed during the slowdown
                self._slow_extra[code] = self._slow_extra.get(code, 0) + n
            target = {c: float(self._freeze.get(c, 0) + self._slow_extra.get(c, 0)) for c in shares}
        else:
            self._freeze = None
            total = self._target_total(month_idx)
            target = {c: total * s + self._offsets.get(c, 0.0) for c, s in shares.items()}

        n_active = len(active)
        needed = int(round(sum(target.values()) - n_active))
        needed = max(0, min(needed, math.ceil(self.wf["max_monthly_hires_share"] * n_active)))
        gaps = {c: max(0.0, target[c] - hc.get(c, 0)) for c in shares}
        weights = gaps if sum(gaps.values()) > 0 else shares
        plan = self._largest_remainder(needed, weights) if needed else dict.fromkeys(shares, 0)

        heads = {e.dept for e in active if e.position == HEAD_POSITION}
        for code in sorted(shares):
            vacant = code not in heads
            n = max(plan.get(code, 0), 1 if vacant else 0)
            for k in range(n):
                self._hire(code, d0, d1, head=vacant and k == 0)

    # ------------------------------------------------------------------ run
    def run(self) -> dict[str, pd.DataFrame]:
        self._create_opening()
        d0, month_idx = self.start, 0
        while d0 <= self.cutoff:
            d1 = month_end(d0)
            if d0 > self.start:  # the opening snapshot already describes the 1st of the first month
                self._apply_start_of_month_changes(d0, d1)
            hc_start: dict[str, int] = {}
            for e in self._active():
                hc_start[e.dept] = hc_start.get(e.dept, 0) + 1
            self._terminations(d0, d1)
            self._hiring(d0, d1, month_idx, hc_start)
            d0, month_idx = add_months(d0, 1), month_idx + 1
        return self._tables()

    def run_with_latent(self) -> tuple[dict[str, pd.DataFrame], pd.DataFrame]:
        """Tables plus the latent performance score of every employee (generator-internal, never exported)."""
        tables = self.run()
        latent = pd.DataFrame(
            {"employee_id": [e.emp_id for e in self.emps], "performance": [round(e.perf, 4) for e in self.emps]}
        )
        return tables, latent

    def _tables(self) -> dict[str, pd.DataFrame]:
        employees = pd.DataFrame(
            {
                "employee_id": [e.emp_id for e in self.emps],
                "birth_date": [e.birth_date for e in self.emps],
                "hire_date": [e.hire_date for e in self.emps],
                "modified_at": [max(e.hire_date, self.start) for e in self.emps],
            }
        )
        employment = pd.DataFrame(self.employment)
        employment["modified_at"] = [
            r["valid_to"] + timedelta(days=1) if r["valid_to"] is not None else r["valid_from"] for r in self.employment
        ]
        salary = pd.DataFrame(self.salary)
        salary["modified_at"] = salary["effective_date"]
        terminations = pd.DataFrame(self.terminations)
        terminations["modified_at"] = terminations["termination_date"]
        return {
            "employees": employees,
            "employment": employment.sort_values(["employee_id", "valid_from"]).reset_index(drop=True),
            "salary_history": salary.sort_values(["employee_id", "effective_date"]).reset_index(drop=True),
            "terminations": terminations.sort_values(["employee_id"]).reset_index(drop=True),
        }


def simulate_workforce(cfg: Config) -> dict[str, pd.DataFrame]:
    return WorkforceSimulator(cfg).run()
