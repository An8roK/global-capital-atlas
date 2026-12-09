"""CLI orchestrator for the Global Liquidity & Historical Capital Allocation Observatory.

Usage:
  python main.py                  # Run cached extract -> transform -> DuckDB -> export Gold
  python main.py --refresh        # Force fresh API downloads before building Star Schema
  python main.py --validate       # Run pytest data integrity checks after build
  python main.py --export         # Export Parquet + CSV Gold tables to data/gold/
  python main.py --refresh --export --validate
"""

from __future__ import annotations

import argparse
import logging
import subprocess
import sys

from src.config_loader import configure_logging, ensure_directories
from src.extract.fred_extractor import extract_all_fred
from src.extract.ken_french_extractor import extract_ken_french
from src.extract.regional_equity import extract_regional_equity
from src.extract.worldbank_extractor import extract_all_worldbank
from src.transform.build_star_schema import compile_and_export_star_schema

LOGGER = logging.getLogger("observatory.cli")


def run_extractors(refresh: bool = False) -> None:
    """Execute all data extractors (FRED, World Bank, Kenneth French, Regional Equity)."""
    LOGGER.info("=== Stage 1: Extracting raw datasets (refresh=%s) ===", refresh)
    extract_all_fred(refresh=refresh)
    extract_all_worldbank(refresh=refresh)
    extract_ken_french(refresh=refresh)
    extract_regional_equity(refresh=refresh)


def run_transforms(export_gold: bool = True) -> dict[str, int]:
    """Execute DuckDB Star Schema build and Gold Parquet/CSV exports."""
    LOGGER.info("=== Stage 2: Compiling DuckDB Star Schema (export_gold=%s) ===", export_gold)
    return compile_and_export_star_schema(export_gold=export_gold)


def run_validation() -> int:
    """Run automated pytest validation suite against Gold tables and DuckDB warehouse."""
    LOGGER.info("=== Stage 3: Running pytest validation checks ===")
    cmd = [sys.executable, "-m", "pytest", "src/validate/data_checks.py", "-v"]
    completed = subprocess.run(cmd, check=False)
    return completed.returncode


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Global Liquidity & Historical Capital Allocation Observatory ETL"
    )
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="Re-download all external API/zip sources instead of reading from data/raw/ cache.",
    )
    parser.add_argument(
        "--export",
        action="store_true",
        help="Export Gold Star Schema Parquet and CSV files to data/gold/ (enabled by default on full runs).",
    )
    parser.add_argument(
        "--no-export",
        action="store_true",
        help="Compile DuckDB tables without rewriting data/gold/ files.",
    )
    parser.add_argument(
        "--validate",
        action="store_true",
        help="Run pytest data quality & domain integrity checks after building.",
    )
    parser.add_argument(
        "--validate-only",
        action="store_true",
        help="Skip extraction and transformation; run only pytest validation checks.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    configure_logging()
    ensure_directories()
    args = parse_args(argv)

    if args.validate_only:
        return run_validation()

    run_extractors(refresh=args.refresh)
    should_export = not args.no_export or args.export
    counts = run_transforms(export_gold=should_export)

    LOGGER.info("Star Schema compilation complete:")
    for table_name, count in counts.items():
        LOGGER.info("  %-28s : %s rows", table_name, f"{count:>8,}")

    if args.validate:
        return run_validation()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
