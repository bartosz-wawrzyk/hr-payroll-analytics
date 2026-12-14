"""Reference datasets exported by the HRIS: locations, departments, positions."""

from __future__ import annotations

from datetime import timedelta

import pandas as pd

from src.generator.config import Config


def build_locations(cfg: Config) -> pd.DataFrame:
    rows = [
        {
            "location_id": loc["id"],
            "city": loc["city"],
            "is_headquarters": bool(loc["is_headquarters"]),
        }
        for loc in cfg.organization["locations"]
    ]
    return pd.DataFrame(rows)


def build_departments(cfg: Config) -> pd.DataFrame:
    """Departments that exist at some point of the period 
    (departments closed before it are skipped).

    modified_at is the date of the last change of the record: creation, 
    or the closing update the day after `valid_to`. 
    This is what the incremental load uses to detect changed rows.
    """
    rows = []
    for dep in cfg.organization["departments"]:
        valid_from = dep.get("valid_from", cfg.start_date)
        valid_to = dep.get("valid_to")
        if valid_to is not None and valid_to < cfg.start_date:
            continue
        modified_at = valid_to + timedelta(days=1) if valid_to else valid_from
        rows.append(
            {
                "department_id": dep["id"],
                "department_code": dep["code"],
                "department_name": dep["name"],
                "valid_from": valid_from,
                "valid_to": valid_to,
                "modified_at": max(modified_at, valid_from),
            }
        )
    return pd.DataFrame(rows)


def build_positions(cfg: Config) -> pd.DataFrame:
    rows = [
        {
            "position_id": pos["id"],
            "position_name": pos["name"],
            "grade": pos["grade"],
            "band_min": pos["band"][0],
            "band_max": pos["band"][1],
            "modified_at": cfg.start_date,
        }
        for pos in cfg.organization["positions"]
    ]
    return pd.DataFrame(rows)
