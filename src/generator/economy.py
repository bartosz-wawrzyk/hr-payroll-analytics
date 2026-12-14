"""Statutory and market values derived from configuration (minimum wage, ZUS cap, market index)."""

from __future__ import annotations

from datetime import date

from src.generator.config import Config, ConfigError


def minimum_wage_on(cfg: Config, day: date) -> float:
    """Full-time monthly minimum wage in force on `day`."""
    steps = sorted(cfg.statutory["minimum_wage"], key=lambda s: s["from"])
    applicable = [s["amount"] for s in steps if s["from"] <= day]
    if not applicable:
        raise ConfigError(f"No minimum wage defined for {day}")
    return float(applicable[-1])


def zus_annual_cap(cfg: Config, year: int) -> float:
    try:
        return float(cfg.statutory["zus_annual_cap"][year])
    except KeyError:
        raise ConfigError(f"No ZUS annual cap defined for {year}") from None


def market_raise(cfg: Config, year: int) -> float:
    """Market raise of `year` (scenario S03)."""
    return float(cfg.scenarios["scenarios"]["S03"]["raise_by_year"][year])


def band_price_year(cfg: Config) -> int:
    """Year whose price level the position bands in organization.yml are expressed in."""
    return int(cfg.params["compensation"]["band_price_year"])


def market_index(cfg: Config, year: int) -> float:
    """Price level for new hires in `year`, relative to the band price level.

    Hires in the band price year are at band level (index 1.0); 
    every later year compounds its market raise.
    """
    index = 1.0
    for y in range(band_price_year(cfg) + 1, year + 1):
        index *= 1.0 + market_raise(cfg, y)
    return index
