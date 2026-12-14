"""Orchestration of all generator modules into one set of source tables."""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from src.generator.budget import generate_budget
from src.generator.config import Config
from src.generator.dates import build_calendar
from src.generator.payroll import assert_below_zus_cap, generate_payroll
from src.generator.reference import build_departments, build_locations, build_positions
from src.generator.timekeeping import (
    build_timeline,
    generate_absences,
    generate_attendance,
    overtime_matrix,
)
from src.generator.versions import apply_corrections
from src.generator.workforce import WorkforceSimulator


@dataclass
class Generated:
    tables: dict[str, pd.DataFrame]
    latent: pd.DataFrame  # ground truth: hidden performance
    facts: pd.DataFrame  # employee-month facts for checks (not exported)
    max_zus_usage: float
    history: dict[str, pd.DataFrame]  # older row versions (closed rows, retroactive corrections)
    corrections: pd.DataFrame  # ground truth of the retroactive corrections


def generate_all(cfg: Config) -> Generated:
    tables = {
        "locations": build_locations(cfg),
        "departments": build_departments(cfg),
        "positions": build_positions(cfg),
        "calendar": build_calendar(cfg),
    }
    workforce, latent = WorkforceSimulator(cfg).run_with_latent()
    tables.update(workforce)

    tl = build_timeline(cfg, tables)
    ot_matrix = overtime_matrix(cfg, tl)
    absences, absent, atype = generate_absences(cfg, tl, tables, ot_matrix)
    attendance, overtime = generate_attendance(cfg, tl, absent, ot_matrix)
    payroll, facts = generate_payroll(cfg, tables, latent, tl, absent, atype, overtime)
    usage = assert_below_zus_cap(cfg, payroll)
    tables.update(absences=absences, attendance=attendance, payroll=payroll)
    tables["budget"] = generate_budget(cfg, tables, facts)
    tables, history, corrections = apply_corrections(cfg, tables)
    return Generated(tables, latent, facts, usage, history, corrections)
