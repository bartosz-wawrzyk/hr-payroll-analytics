"""Generator command line.

    python -m src.generator.cli --profile ci

Exports the generated source datasets and prints a verification report. Implemented so far: reference data
(2.2), the workforce (2.3) and payroll, attendance, absences and budget (2.4). Controlled defects follow in 2.5.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from datetime import date
from pathlib import Path

import pandas as pd

from src.generator.checks import minimum_wage_pressure, run_config_checks, zus_cap_headroom
from src.generator.config import Config, ConfigError, load_config
from src.generator.defects import check_defects, inject_defects
from src.generator.io import write_csv
from src.generator.payroll_checks import check_payroll, payroll_summary
from src.generator.pipeline import Generated, generate_all
from src.generator.scenario_log import build_scenario_log
from src.generator.versions import make_extract
from src.generator.workforce_checks import check_workforce, workforce_summary

DEFAULT_OUT = Path("data/raw")


def build_datasets(cfg: Config) -> dict[str, pd.DataFrame]:
    return generate_all(cfg).tables


def export(datasets: dict[str, pd.DataFrame], out_dir: Path) -> dict[str, str]:
    return {name: write_csv(df, out_dir / f"{name}.csv") for name, df in datasets.items()}


def _line(ok: bool, text: str) -> str:
    return f"  [{'OK' if ok else 'FAIL'}] {text}"


def produce(
    cfg: Config, through: date | None = None, clean: bool = False
) -> tuple[Generated, dict[str, pd.DataFrame], dict[str, pd.DataFrame]]:
    """Generate everything. Returns (clean generation, exported source tables, ground-truth tables)."""
    generated = generate_all(cfg)
    extract = make_extract(cfg, generated.tables, generated.history, through)
    ground = {
        "scenario_log": build_scenario_log(cfg),
        "latent_performance": generated.latent,
        "corrections_log": generated.corrections,
    }
    if clean:
        return generated, extract, ground
    exported, defect_log = inject_defects(cfg, extract, through)
    ground["defect_log"] = defect_log
    return generated, exported, ground


def _export_all(tables: dict[str, pd.DataFrame], ground: dict[str, pd.DataFrame], out_dir: Path) -> dict[str, str]:
    hashes = export(tables, out_dir)
    for name, df in ground.items():
        hashes[name] = write_csv(df, out_dir / "ground_truth" / f"{name}.csv")
    return hashes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="HR & Payroll synthetic data generator")
    parser.add_argument("--profile", default="full", help="full | ci (see config/parameters.yml)")
    parser.add_argument("--out", type=Path, default=None, help=f"output directory (default {DEFAULT_OUT}/<profile>)")
    parser.add_argument(
        "--extract-through",
        type=date.fromisoformat,
        default=None,
        metavar="YYYY-MM-DD",
        help="incremental extract: latest version of rows with modified_at <= date",
    )
    parser.add_argument("--clean", action="store_true", help="skip controlled defects (D01-D14)")
    args = parser.parse_args(argv)

    try:
        cfg = load_config(args.profile)
    except ConfigError as err:
        print(f"Configuration error: {err}", file=sys.stderr)
        return 2

    suffix = f"_through_{args.extract_through}" if args.extract_through else ""
    out_dir = args.out or DEFAULT_OUT / f"{cfg.profile}{suffix}"
    failures = 0
    print(f"HR & Payroll generator | profile={cfg.profile} | seed={cfg.seed}")
    print(f"Period: {cfg.start_date} -> {cfg.cutoff_date}")
    print(
        f"Mode: {'clean' if args.clean else 'with controlled defects'}"
        + (f", extract through {args.extract_through}" if args.extract_through else ", full export")
        + "\n"
    )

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
    generated, exported, ground = produce(cfg, args.extract_through, args.clean)
    hashes = _export_all(exported, ground, out_dir)
    with tempfile.TemporaryDirectory() as tmp:  # same input must give byte-identical files
        _, exported2, ground2 = produce(cfg, args.extract_through, args.clean)
        rehash = _export_all(exported2, ground2, Path(tmp))
    for name, df in {**exported, **ground}.items():
        print(f"  {name + '.csv':<22}{len(df):>8,} rows   sha256 {hashes[name][:12]}")
    deterministic = hashes == rehash
    print(_line(deterministic, "deterministic: second build is byte-identical"))
    failures += not deterministic

    print("\n3. Calendar: working days per year")
    cal = generated.tables["calendar"]
    per_year = cal[cal["is_working_day"]].groupby("year").size()
    print("  " + "   ".join(f"{year}: {days}" for year, days in per_year.items()))

    clean_tables = generated.tables  # model checks run on the clean generation, never on injected defects
    print("\n4. Workforce")
    for check in check_workforce(cfg, clean_tables):
        print(_line(check.ok, f"{check.name}" + (f" ({check.detail})" if check.detail else "")))
        failures += not check.ok
    print()
    print("  " + workforce_summary(cfg, clean_tables).to_string(index=False).replace("\n", "\n  "))

    print("\n5. Payroll, attendance, absences, budget")
    for check in check_payroll(cfg, clean_tables, generated.max_zus_usage):
        print(_line(check.ok, f"{check.name}" + (f" ({check.detail})" if check.detail else "")))
        failures += not check.ok
    print()
    print("  " + payroll_summary(cfg, clean_tables).to_string(index=False).replace("\n", "\n  "))

    print("\n6. Controlled defects and incremental versions")
    corr = ground["corrections_log"]
    print(f"  [info] retroactive corrections: {len(corr)} ({corr['file'].value_counts().to_dict()})")
    if args.clean:
        print("  [info] defects skipped (--clean)")
    else:
        log = ground["defect_log"]
        per_code = log.groupby("defect_code")["record_key"].nunique()
        print("  " + "   ".join(f"{code}: {count}" for code, count in per_code.items()))
        missing = sorted(set(f"D{i:02d}" for i in range(1, 15)) - set(per_code.index))
        print(_line(not missing, f"every defect code injected at least once (missing: {missing or 'none'})"))
        failures += bool(missing)
        for text, ok, _ in check_defects(exported, log):
            print(_line(ok, text))
            failures += not ok
    print(f"\n  output directory: {out_dir.resolve()}")

    print(f"\nResult: {'PASSED' if failures == 0 else f'{failures} FAILED'}")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
