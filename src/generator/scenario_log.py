"""Ground-truth log of the planted scenarios (data/raw/<profile>/ground_truth/scenario_log.csv).

Analyses and tests compare what they find in the data with what was injected here.
"""

from __future__ import annotations

import json
from datetime import date
from typing import Any

import pandas as pd

from src.generator.config import Config

_NON_PARAMETER_KEYS = {"name", "type", "start", "end", "date", "departments"}


def _window(sc: dict[str, Any], cfg: Config) -> tuple[date, date]:
    if "start" in sc:
        return sc["start"], sc["end"]
    for key in ("date", "month"):  # S03 uses `month: 4` (recurring); S15 uses a date
        if isinstance(sc.get(key), date):
            return sc[key], sc[key]
    return cfg.start_date, cfg.cutoff_date  # recurring, seasonal or yearly scenarios span the whole period


def build_scenario_log(cfg: Config) -> pd.DataFrame:
    """Scenarios whose window intersects the profile period, with their parameters as JSON."""
    rows = []
    for sid, sc in cfg.scenarios["scenarios"].items():
        start, end = _window(sc, cfg)
        if end < cfg.start_date or start > cfg.cutoff_date:
            continue
        params = {
            k: v for k, v in sc.items() if k not in _NON_PARAMETER_KEYS and not (k == "month" and isinstance(v, date))
        }
        rows.append(
            {
                "scenario_id": sid,
                "name": sc["name"],
                "type": sc["type"],
                "start": max(start, cfg.start_date),
                "end": min(end, cfg.cutoff_date),
                "departments": ";".join(sc.get("departments", [])),
                "parameters": json.dumps(params, sort_keys=True, default=str),
            }
        )
    return pd.DataFrame(rows)
