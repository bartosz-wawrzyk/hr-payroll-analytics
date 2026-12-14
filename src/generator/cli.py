"""Generator command line.

    python -m src.generator.cli --profile ci

Exports the generated source datasets and prints a verification report. Implemented so far: reference data
(2.2), the workforce (2.3) and payroll, attendance, absences and budget (2.4). Controlled defects follow in 2.5.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

import pandas as pd

from src.generator.checks import minimum_wage_pressure, run_config_checks, zus_cap_headroom
from src.generator.config import Config, ConfigError, load_config
from src.generator.io import write_csv
from src.generator.payroll_checks import check_payroll, payroll_summary
from src.generator.pipeline import Generated, generate_all
from src.generator.scenario_log import build_scenario_log
from src.generator.workforce_checks import check_workforce, workforce_summary

DEFAULT_OUT = Path("data/raw")


def build_datasets(cfg: Config) -> dict[str, pd.DataFrame]:
    return generate_all(cfg).tables


def export(datasets: dict[str, pd.DataFrame], out_dir: Path) -> dict[str, str]:
    return {name: write_csv(df, out_dir / f"{name}.csv") for name, df in datasets.items()}


def _line(ok: bool, text: str) -> str:
    return f"  [{'OK' if ok else 'FAIL'}] {text}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="HR & Payroll synthetic data generator")
    parser.add_argument("--profile", default="full", help="full | ci (see config/parameters.yml)")
    parser.add_argument("--out", type=Path, default=None, help=f"output directory (default {DEFAULT_OUT}/<profile>)")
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
    print(f"  [info] tightest ZUS-cap margin: {tight['headroom_pct']}% ({tight['position_id']}, {int(tight['year'])})")
    pressured = minimum_wage_pressure(cfg, cfg.cutoff_date.year)
    print(f"  [info] positions lifted to minimum wage in {cfg.cutoff_date.year}: {', '.join(pressured) or 'none'}")

    print("\n2. Datasets")
    generated: Generated = generate_all(cfg)
    datasets = generated.tables
    hashes = export(datasets, out_dir)
    hashes["latent_performance"] = write_csv(generated.latent, out_dir / "ground_truth" / "latent_performance.csv")
    scenario_log = build_scenario_log(cfg)
    hashes["scenario_log"] = write_csv(scenario_log, out_dir / "ground_truth" / "scenario_log.csv")
    with tempfile.TemporaryDirectory() as tmp:  # same input must give byte-identical files
        second = generate_all(cfg)
        rehash = export(second.tables, Path(tmp))
        rehash["latent_performance"] = write_csv(second.latent, Path(tmp) / "ground_truth" / "latent_performance.csv")
        rehash["scenario_log"] = write_csv(build_scenario_log(cfg), Path(tmp) / "ground_truth" / "scenario_log.csv")
    for name, df in {**datasets, "latent_performance": generated.latent, "scenario_log": scenario_log}.items():
        print(f"  {name + '.csv':<22}{len(df):>8,} rows   sha256 {hashes[name][:12]}")
    deterministic = hashes == rehash
    print(_line(deterministic, "deterministic: second build is byte-identical"))
    failures += not deterministic

    print("\n3. Calendar: working days per year")
    cal = datasets["calendar"]
    per_year = cal[cal["is_working_day"]].groupby("year").size()
    print("  " + "   ".join(f"{year}: {days}" for year, days in per_year.items()))

    print("\n4. Workforce")
    for check in check_workforce(cfg, datasets):
        print(_line(check.ok, f"{check.name}" + (f" ({check.detail})" if check.detail else "")))
        failures += not check.ok
    print()
    print("  " + workforce_summary(cfg, datasets).to_string(index=False).replace("\n", "\n  "))
    print("\n5. Payroll, attendance, absences, budget")
    for check in check_payroll(cfg, datasets, generated.max_zus_usage):
        print(_line(check.ok, f"{check.name}" + (f" ({check.detail})" if check.detail else "")))
        failures += not check.ok
    print()
    print("  " + payroll_summary(cfg, datasets).to_string(index=False).replace("\n", "\n  "))
    print(f"\n  output directory: {out_dir.resolve()}")

    print(f"\nResult: {'PASSED' if failures == 0 else f'{failures} FAILED'}")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
