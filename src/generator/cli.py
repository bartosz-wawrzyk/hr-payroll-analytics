"""Generator command line.

    python -m src.generator.cli --profile ci

Stage 2.2 exports the reference datasets (locations, departments, positions, calendar) 
and prints a verification
report. Later stages extend `build_datasets` with employees, payroll, attendance, etc.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

import pandas as pd

from src.generator.checks import minimum_wage_pressure, run_config_checks, zus_cap_headroom
from src.generator.config import Config, ConfigError, load_config
from src.generator.dates import build_calendar
from src.generator.io import write_csv
from src.generator.reference import build_departments, build_locations, build_positions

DEFAULT_OUT = Path("data/raw")


def build_datasets(cfg: Config) -> dict[str, pd.DataFrame]:
    return {
        "locations": build_locations(cfg),
        "departments": build_departments(cfg),
        "positions": build_positions(cfg),
        "calendar": build_calendar(cfg),
    }


def export(datasets: dict[str, pd.DataFrame], out_dir: Path) -> dict[str, str]:
    return {name: write_csv(df, out_dir / f"{name}.csv") for name, df in datasets.items()}


def _line(ok: bool, text: str) -> str:
    return f"  [{'OK' if ok else 'FAIL'}] {text}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="HR & Payroll synthetic data generator")
    parser.add_argument("--profile", default="full", help="full | ci (see config/parameters.yml)")
    parser.add_argument(
        "--out", type=Path, default=None, help=f"output directory (default {DEFAULT_OUT}/<profile>)"
    )
    args = parser.parse_args(argv)

    try:
        cfg = load_config(args.profile)
    except ConfigError as err:
        print(f"Configuration error: {err}", file=sys.stderr)
        return 2

    out_dir = args.out or DEFAULT_OUT / cfg.profile
    failures = 0
    print(f"HR & Payroll generator | profile={cfg.profile} | seed={cfg.seed}")
    print(f"Period: {cfg.start_date} -> {cfg.cutoff_date}\n")

    print("1. Configuration checks")
    for check in run_config_checks(cfg):
        print(_line(check.ok, f"{check.name}" + (f" ({check.detail})" if check.detail else "")))
        failures += not check.ok

    headroom = zus_cap_headroom(cfg)
    tight = headroom.loc[headroom["headroom_pct"].idxmin()]
    print(
        f"  [info] tightest ZUS-cap margin: "
        f"{tight['headroom_pct']}% ({tight['position_id']}, {int(tight['year'])})"
    )
    pressured = minimum_wage_pressure(cfg, cfg.cutoff_date.year)
    print(
        f"  [info] positions lifted to minimum wage in "
        f"{cfg.cutoff_date.year}: {', '.join(pressured) or 'none'}"
    )

    print("\n2. Reference datasets")
    datasets = build_datasets(cfg)
    hashes = export(datasets, out_dir)
    with tempfile.TemporaryDirectory() as tmp:  # same input must give byte-identical files
        rehash = export(build_datasets(cfg), Path(tmp))
    for name, df in datasets.items():
        print(f"  {name + '.csv':<17}{len(df):>7,} rows   sha256 {hashes[name][:12]}")
    deterministic = hashes == rehash
    print(_line(deterministic, "deterministic: second build is byte-identical"))
    failures += not deterministic

    print("\n3. Calendar: working days per year")
    cal = datasets["calendar"]
    per_year = cal[cal["is_working_day"]].groupby("year").size()
    print("  " + "   ".join(f"{year}: {days}" for year, days in per_year.items()))
    print(f"  output directory: {out_dir.resolve()}")

    print(f"\nResult: {'PASSED' if failures == 0 else f'{failures} FAILED'}")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
