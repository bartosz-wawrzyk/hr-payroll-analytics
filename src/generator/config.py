"""Loading and merging of the YAML configuration used by the generator.

A *profile* (full / ci) overrides sections of parameters.yml. 
All other files are profile independent.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import yaml

CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"


class ConfigError(ValueError):
    """Raised when configuration files are missing, malformed or inconsistent."""


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Return `base` with `override` merged in recursively (override wins). 
        Inputs are not mutated."""
    result = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise ConfigError(f"Missing configuration file: {path}")
    with path.open(encoding="utf-8") as handle:
        data = yaml.safe_load(handle)
    if not isinstance(data, dict):
        raise ConfigError(f"{path.name} must contain a YAML mapping at top level")
    return data


@dataclass(frozen=True)
class Config:
    """Immutable bundle of all configuration sections for one profile."""

    profile: str
    params: dict[str, Any]
    organization: dict[str, Any]
    statutory: dict[str, Any]
    scenarios: dict[str, Any]

    @property
    def seed(self) -> int:
        return int(self.params["project"]["seed"])

    @property
    def start_date(self) -> date:
        return self.params["period"]["start_date"]

    @property
    def cutoff_date(self) -> date:
        return self.params["period"]["cutoff_date"]

    @property
    def calendar_end(self) -> date:
        """Calendar covers whole years so that full-year budget 
            and forecast have dates to attach to."""
        return date(self.cutoff_date.year, 12, 31)

    @property
    def years(self) -> list[int]:
        return list(range(self.start_date.year, self.cutoff_date.year + 1))


def load_config(profile: str = "full", config_dir: Path | None = None) -> Config:
    """Load all YAML files and apply the selected profile."""
    base_dir = config_dir or CONFIG_DIR
    params = _read_yaml(base_dir / "parameters.yml")
    profiles = params.pop("profiles", {})
    if profile not in profiles:
        raise ConfigError(f"Unknown profile '{profile}'. Available: {', '.join(sorted(profiles))}")
    params = _deep_merge(params, profiles[profile])

    for section, keys in {"period": ("start_date", "cutoff_date")}.items():
        for key in keys:
            if not isinstance(params.get(section, {}).get(key), date):
                raise ConfigError(f"parameters.yml: {section}.{key} must be a date (YYYY-MM-DD)")

    return Config(
        profile=profile,
        params=params,
        organization=_read_yaml(base_dir / "organization.yml"),
        statutory=_read_yaml(base_dir / "statutory.yml"),
        scenarios=_read_yaml(base_dir / "scenarios.yml"),
    )
