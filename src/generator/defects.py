"""Controlled defects D01-D14 (docs/04_source_data_spec.md, section 5).

Rows are chosen by a stable hash of (seed, code, file, record key), not by a running random stream. The same record
therefore receives the same defect in every extract, which is what an incremental load test needs. Every
injection is written to the defect log (ground truth for the ETL tests).
A row receives at most one in-place defect, so every defect can be attributed to exactly one rule.
"""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pandas as pd

from src.generator.config import Config
from src.generator.versions import KEYS, PAYROLL_PARTS

LOG_COLUMNS = ["defect_code", "file", "record_key", "field", "original_value", "injected_value"]
BAD_DATES = ["2024-02-30", "31/12/2024", "not a date", "2024-13-01"]
REQUIRED = {
    "employees": ["birth_date", "hire_date"],
    "employment": ["department_id", "position_id", "location_id", "contract_type"],
    "payroll": ["base_salary", "gross_total"],
}


def _keystr(df: pd.DataFrame, name: str) -> pd.Series:
    cols = KEYS[name]
    out = df[cols[0]].astype(str)
    for col in cols[1:]:
        out = out + "|" + df[col].astype(str)
    return out


class _Injector:
    def __init__(self, cfg: Config, tables: dict[str, pd.DataFrame], through: date):
        self.cfg, self.through = cfg, through
        self.rate = float(cfg.params["defects"]["rate"])
        self.clean = {k: v.reset_index(drop=True) for k, v in tables.items()}
        self.t = {k: v.copy() for k, v in self.clean.items()}
        self.keys = {k: _keystr(v, k) for k, v in self.clean.items() if k in KEYS}
        self.touched: dict[str, set[int]] = {k: set() for k in self.t}
        self.added: dict[str, list[pd.DataFrame]] = {k: [] for k in self.t}
        self.log: list[tuple] = []

    # ---------------------------------------------------------------------------------------- helpers
    def pick(self, code: str, name: str, candidates: np.ndarray | None = None) -> np.ndarray:
        """Positions chosen for `code`: hash < rate among untouched candidates, at least one if any exist."""
        keys = self.keys[name]
        salted = (f"{self.cfg.seed}|{code}|{name}|" + keys).to_numpy(dtype=object)
        u = pd.util.hash_array(salted).astype(np.float64) / 2.0**64
        allowed = np.ones(len(keys), dtype=bool) if candidates is None else candidates.copy()
        for pos in self.touched[name]:
            allowed[pos] = False
        if not allowed.any():
            return np.array([], dtype=int)
        u = np.where(allowed, u, np.inf)
        chosen = np.flatnonzero(u < self.rate)
        return chosen if len(chosen) else np.array([int(np.argmin(u))])

    def set(self, code: str, name: str, pos: np.ndarray, field: str, values: list, touch: bool = True) -> None:
        df = self.t[name]
        if df[field].dtype != object and any(isinstance(v, str) for v in values):
            df[field] = df[field].astype(object)
        for p, value in zip(pos, values, strict=True):
            original = self.clean[name].at[p, field]
            self.log.append((code, name, self.keys[name][p], field, _fmt(original), _fmt(value)))
            df.at[p, field] = value
            if touch:
                self.touched[name].add(int(p))

    def append(self, code: str, name: str, rows: pd.DataFrame, keys: list[str], field: str, injected: str) -> None:
        for key in keys:
            self.log.append((code, name, key, field, "", injected))
        self.added[name].append(rows)

    def mark(self, name: str, pos: np.ndarray) -> None:
        self.touched[name].update(int(p) for p in pos)

    # --------------------------------------------------------------------------------------- defects
    def run(self) -> None:
        c, t = self.clean, self.t
        # D03 missing required value
        for name, fields in REQUIRED.items():
            pos = self.pick("D03", name)
            for field in fields:
                part = pos[np.arange(len(pos)) % len(fields) == fields.index(field)]
                self.set("D03", name, part, field, [None] * len(part))
        # D04 termination before hire
        pos = self.pick("D04", "terminations")
        hire = c["employees"].set_index("employee_id")["hire_date"]
        self.set(
            "D04",
            "terminations",
            pos,
            "termination_date",
            [hire[c["terminations"].at[p, "employee_id"]] - timedelta(days=1 + i % 30) for i, p in enumerate(pos)],
        )
        # D05 impossible / unparseable dates
        for name, field in (("employees", "birth_date"), ("absences", "start_date")):
            pos = self.pick("D05", name)
            self.set("D05", name, pos, field, [BAD_DATES[i % len(BAD_DATES)] for i in range(len(pos))])
        # D06 negative amount / hours
        pos = self.pick("D06", "payroll")
        old_ot = c["payroll"].loc[pos, "overtime_pay"].to_numpy()
        self.set("D06", "payroll", pos, "overtime_pay", [-100.0] * len(pos))
        self.set(
            "D06",
            "payroll",
            pos,
            "gross_total",
            [round(g - o - 100.0, 2) for g, o in zip(c["payroll"].loc[pos, "gross_total"], old_ot, strict=True)],
            touch=False,
        )
        pos = self.pick("D06", "attendance")
        self.set("D06", "attendance", pos, "overtime_hours", [-1.0] * len(pos))
        # D07 orphan foreign keys
        pos = self.pick("D07", "employment")
        self.set("D07", "employment", pos, "department_id", ["DEP99"] * len(pos))
        for name in ("payroll", "absences"):
            pos = self.pick("D07", name)
            self.set("D07", name, pos, "employee_id", [f"E9{p:05d}" for p in pos])
        # D08 overlapping employment periods (only rows that have a successor)
        em = c["employment"]
        nxt = em.groupby("employee_id")["valid_from"].shift(-1)
        pos = self.pick("D08", "employment", nxt.notna().to_numpy())
        self.set("D08", "employment", pos, "valid_to", [nxt[p] + timedelta(days=15) for p in pos])
        # D09 gross != sum of components
        pos = self.pick("D09", "payroll")
        self.set(
            "D09",
            "payroll",
            pos,
            "gross_total",
            [round(g * 1.10 + 50, 2) for g in c["payroll"].loc[pos, "gross_total"]],
        )
        # D10 hours outside the time model
        pos = self.pick("D10", "attendance")
        even, odd = pos[::2], pos[1::2]
        self.set("D10", "attendance", even, "overtime_hours", [6.0] * len(even))
        self.set("D10", "attendance", odd, "regular_hours", [10.0] * len(odd))
        # D12 absence end before start
        ab = c["absences"]
        pos = self.pick("D12", "absences")
        self.set("D12", "absences", pos, "end_date", [ab.at[p, "start_date"] - timedelta(days=2) for p in pos])
        # D14 invalid FTE
        pos = self.pick("D14", "employment")
        self.set("D14", "employment", pos, "fte", [0.0 if i % 2 == 0 else 1.5 for i in range(len(pos))])
        # appended rows: D01 exact duplicate, D02 conflicting duplicate key, D11, D13
        for name in ("employees", "payroll", "absences"):
            pos = self.pick("D01", name)
            self.append("D01", name, c[name].iloc[pos], [self.keys[name][p] for p in pos], "row", "duplicate")
            self.mark(name, pos)
        pos = self.pick("D02", "payroll")
        dup = c["payroll"].iloc[pos].copy()
        dup["base_salary"] = (dup["base_salary"] * 1.10).round(2)
        dup["gross_total"] = dup[PAYROLL_PARTS].sum(axis=1).round(2)
        self.append(
            "D02", "payroll", dup, [self.keys["payroll"][p] for p in pos], "base_salary", "conflicting duplicate"
        )
        self.mark("payroll", pos)
        self._attendance_on_absence()
        self._payroll_after_termination()
        for name, frames in self.added.items():
            if frames:
                t[name] = pd.concat([t[name], *frames], ignore_index=True)

    def _attendance_on_absence(self) -> None:
        ab, att = self.clean["absences"], self.clean["attendance"]
        existing = set(zip(att["employee_id"], att["work_date"], strict=True))
        free = np.array([(e, d) not in existing for e, d in zip(ab["employee_id"], ab["start_date"], strict=True)])
        pos = self.pick("D11", "absences", free)
        rows = pd.DataFrame(
            {
                "employee_id": ab.loc[pos, "employee_id"].to_numpy(),
                "work_date": ab.loc[pos, "start_date"].to_numpy(),
                "regular_hours": 8.0,
                "overtime_hours": 0.0,
            }
        )
        keys = [f"{e}|{d}" for e, d in zip(rows["employee_id"], rows["work_date"], strict=True)]
        for key in keys:
            self.log.append(("D11", "attendance", key, "row", "", "attendance on an absence day"))
        self.added["attendance"].append(rows)

    def _payroll_after_termination(self) -> None:
        term, pay = self.clean["terminations"], self.clean["payroll"]
        last = pay.sort_values("pay_month").groupby("employee_id").tail(1).set_index("employee_id")
        after = []
        for emp, day in zip(term["employee_id"], term["termination_date"], strict=True):
            month = (pd.Timestamp(day).replace(day=1) + pd.DateOffset(months=1)).date()
            ok = emp in last.index and month + timedelta(days=34) <= self.through
            after.append(month if ok else None)
        valid = np.array([m is not None for m in after])
        pos = self.pick("D13", "terminations", valid)
        rows = last.loc[term.loc[pos, "employee_id"]].reset_index()
        rows["pay_month"] = [after[p] for p in pos]
        rows["modified_at"] = [after[p] + timedelta(days=34) for p in pos]
        for emp, p in zip(rows["employee_id"], pos, strict=True):
            self.log.append(("D13", "payroll", f"{emp}|{after[p]}", "row", "", "payroll after termination"))
        self.added["payroll"].append(rows[self.clean["payroll"].columns])


def _fmt(value: object) -> str:
    return "" if value is None or (isinstance(value, float) and np.isnan(value)) else str(value)


def inject_defects(
    cfg: Config, tables: dict[str, pd.DataFrame], through: date | None = None
) -> tuple[dict[str, pd.DataFrame], pd.DataFrame]:
    """Returns (tables with defects, defect log). Input tables are not modified."""
    inj = _Injector(cfg, tables, through or cfg.cutoff_date)
    inj.run()
    log = pd.DataFrame(inj.log, columns=LOG_COLUMNS).sort_values(LOG_COLUMNS[:4], kind="stable").reset_index(drop=True)
    return inj.t, log


def check_defects(tables: dict[str, pd.DataFrame], log: pd.DataFrame) -> list[tuple[str, bool, str]]:
    """Independent detection on the exported tables: what a validator can find must equal what was logged."""
    n = log.groupby("defect_code")["record_key"].nunique()
    res: list[tuple[str, bool, str]] = []

    def add(code: str, found: int, text: str) -> None:
        res.append((f"{code}: {text} (found {found}, logged {n.get(code, 0)})", found == n.get(code, 0), ""))

    pay, em, ab = tables["payroll"], tables["employment"], tables["absences"]
    exact = sum(int(tables[k].duplicated(keep="first").sum()) for k in ("employees", "payroll", "absences"))
    add("D01", exact, "exact duplicate rows")
    key = pay.duplicated(KEYS["payroll"], keep=False) & ~pay.duplicated(keep=False)
    add("D02", int(key.sum() // 2), "conflicting duplicates of a payroll key")
    parts = pay[PAYROLL_PARTS + ["gross_total"]].dropna()
    add(
        "D09",
        int(((parts[PAYROLL_PARTS].sum(axis=1) - parts["gross_total"]).abs() > 0.011).sum()),
        "gross != components",
    )
    term = tables["terminations"].merge(tables["employees"][["employee_id", "hire_date"]], on="employee_id")
    add("D04", int((term["termination_date"] < term["hire_date"]).sum()), "termination before hire")
    ok = ab["start_date"].map(lambda v: isinstance(v, date)) & ab["end_date"].map(lambda v: isinstance(v, date))
    add("D12", int((ab.loc[ok, "end_date"] < ab.loc[ok, "start_date"]).sum()), "absence end before start")
    add("D14", int((~em["fte"].isin([1.0, 0.75, 0.5])).sum()), "invalid FTE")
    add(
        "D07",
        int(
            (em["department_id"].notna() & ~em["department_id"].isin(tables["departments"]["department_id"])).sum()
            + (~pay["employee_id"].isin(tables["employees"]["employee_id"])).sum()
            + (~ab["employee_id"].isin(tables["employees"]["employee_id"])).sum()
        ),
        "orphan foreign keys",
    )
    return res
