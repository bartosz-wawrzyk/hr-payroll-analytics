"""Row versions and incremental extracts.

The generator produces the *current* state of every table. Source systems also keep history, which an incremental
load must be able to handle:
- rows closed later (employment.valid_to, departments.valid_to) were once exported as open rows,
- ~0.3 % of payroll and ~0.5 % of employment rows were corrected retroactively: an older, wrong version exists with
  an earlier `modified_at`.
`make_extract` returns, for a date D, the latest version of every row with modified_at <= D (what the source system
would have exported on D).
"""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pandas as pd

from src.generator.config import Config
from src.generator.rng import stream

KEYS: dict[str, list[str]] = {
    "locations": ["location_id"],
    "departments": ["department_id"],
    "positions": ["position_id"],
    "calendar": ["date"],
    "employees": ["employee_id"],
    "employment": ["employee_id", "valid_from"],
    "salary_history": ["employee_id", "effective_date"],
    "terminations": ["employee_id"],
    "payroll": ["employee_id", "pay_month"],
    "attendance": ["employee_id", "work_date"],
    "absences": ["absence_id"],
    "budget": ["department_id", "location_id", "budget_month"],
}
PAYROLL_PARTS = ["base_salary", "bonus", "allowances", "overtime_pay"]


def _open_versions(df: pd.DataFrame) -> pd.DataFrame:
    """Earlier exports of rows that were closed later: same row, valid_to empty, modified_at = valid_from."""
    closed = df[df["valid_to"].notna() & (df["modified_at"] > df["valid_from"])].copy()
    closed["valid_to"] = None
    closed["modified_at"] = closed["valid_from"]
    return closed


def apply_corrections(
    cfg: Config, tables: dict[str, pd.DataFrame]
) -> tuple[dict[str, pd.DataFrame], dict[str, pd.DataFrame], pd.DataFrame]:
    """Returns (current tables with corrected rows re-dated, older versions per table, corrections log)."""
    rng = stream(cfg, "defects")
    shares = cfg.params["defects"]["corrections"]
    cutoff = cfg.cutoff_date
    out = {name: df for name, df in tables.items()}
    older: dict[str, pd.DataFrame] = {}
    log: list[tuple] = []

    # payroll: the first export understated the base salary; the corrected row follows 25-35 days later
    pay = tables["payroll"].reset_index(drop=True).copy()
    eligible = np.flatnonzero([m + timedelta(days=35) <= cutoff for m in pay["modified_at"]])
    n = min(len(eligible), max(1, round(shares["payroll_share"] * len(pay))))
    pick = np.sort(rng.choice(eligible, n, replace=False))
    wrong = pay.iloc[pick].copy()
    wrong["base_salary"] = (wrong["base_salary"] * rng.uniform(0.90, 0.97, n)).round(2)
    wrong["gross_total"] = wrong[PAYROLL_PARTS].sum(axis=1).round(2)
    delays = rng.integers(25, 36, n)
    new_dates = [m + timedelta(days=int(d)) for m, d in zip(wrong["modified_at"], delays, strict=True)]
    for row, new_date, (_, old) in zip(pick, new_dates, wrong.iterrows(), strict=True):
        log.append(
            (
                "payroll",
                f"{old['employee_id']}|{old['pay_month']}",
                "base_salary",
                old["base_salary"],
                pay.at[row, "base_salary"],
                old["modified_at"],
                new_date,
            )
        )
        pay.at[row, "modified_at"] = new_date
    older["payroll"], out["payroll"] = wrong, pay

    # employment: an open permanent contract was first entered as fixed-term
    em = tables["employment"].reset_index(drop=True).copy()
    mask = (
        em["valid_to"].isna()
        & (em["contract_type"] == "PERMANENT")
        & np.array([d + timedelta(days=35) <= cutoff for d in em["valid_from"]])
    )
    eligible = np.flatnonzero(mask.to_numpy())
    n = min(len(eligible), max(1, round(shares["employment_share"] * len(em))))
    pick = np.sort(rng.choice(eligible, n, replace=False))
    wrong = em.iloc[pick].copy()
    wrong["contract_type"] = "FIXED_TERM"
    delays = rng.integers(25, 36, n)
    for row, delay, (_, old) in zip(pick, delays, wrong.iterrows(), strict=True):
        new_date = old["modified_at"] + timedelta(days=int(delay))
        log.append(
            (
                "employment",
                f"{old['employee_id']}|{old['valid_from']}",
                "contract_type",
                "FIXED_TERM",
                "PERMANENT",
                old["modified_at"],
                new_date,
            )
        )
        em.at[row, "modified_at"] = new_date
    older["employment"], out["employment"] = wrong, em

    # rows closed later were exported open first (appended to the corrected versions of the same table)
    older["employment"] = pd.concat([older["employment"], _open_versions(out["employment"])], ignore_index=True)
    older["departments"] = _open_versions(out["departments"])
    corrections = pd.DataFrame(
        log,
        columns=[
            "file",
            "record_key",
            "field",
            "first_value",
            "corrected_value",
            "first_modified_at",
            "corrected_modified_at",
        ],
    )
    return out, older, corrections


def make_extract(
    cfg: Config, tables: dict[str, pd.DataFrame], older: dict[str, pd.DataFrame], through: date | None
) -> dict[str, pd.DataFrame]:
    """What the source systems export on `through`: latest version of each row with modified_at <= through."""
    if through is None or through >= cfg.cutoff_date:
        return tables
    out: dict[str, pd.DataFrame] = {}
    for name, df in tables.items():
        if name == "attendance":  # immutable facts, no modified_at
            out[name] = df[df["work_date"] <= through].reset_index(drop=True)
        elif "modified_at" not in df.columns:
            out[name] = df
        else:
            allv = pd.concat([older[name], df], ignore_index=True) if name in older else df
            allv = allv[allv["modified_at"] <= through]
            allv = allv.sort_values("modified_at", kind="stable").drop_duplicates(KEYS[name], keep="last")
            out[name] = allv.sort_values(KEYS[name], kind="stable").reset_index(drop=True)
    return out
