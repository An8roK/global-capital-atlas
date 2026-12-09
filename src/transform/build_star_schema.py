"""Compile the complete Power BI Star Schema in DuckDB and export Gold Parquet + CSV tables.

Persists all 7 Star Schema tables into data/observatory.duckdb:
  Dimensions: dim_date, dim_region, dim_liquidity_tier, dim_sector
  Facts:      fact_liquidity, fact_capital_allocation, fact_cantillon_attribution
and exports clean Power BI-ready Parquet and CSV files to data/gold/.
"""

from __future__ import annotations

import logging
from typing import Any

import duckdb
import pandas as pd

from src.config_loader import (
    DUCKDB_PATH,
    GOLD_DIR,
    ensure_directories,
    load_regimes,
    load_series_registry,
)
from src.transform.build_allocation import build_allocation_tables
from src.transform.build_cantillon import build_fact_cantillon
from src.transform.build_liquidity import build_fact_liquidity

LOGGER = logging.getLogger(__name__)


def build_dim_region() -> pd.DataFrame:
    """Build dim_region from config/series_registry.yaml."""
    registry = load_series_registry()
    rows = [
        {
            "region_code": code,
            "region_name": cfg["region_name"],
            "currency_code": cfg["currency_code"],
            "economic_bloc": cfg["economic_bloc"],
        }
        for code, cfg in registry["regions"].items()
    ]
    return pd.DataFrame(rows)


def build_dim_liquidity_tier() -> pd.DataFrame:
    """Build dim_liquidity_tier ordered from narrowest (M0_CB) to broadest (M3)."""
    registry = load_series_registry()
    rows = [
        {
            "tier_code": code,
            "tier_name": cfg["tier_name"],
            "sort_order": int(cfg["sort_order"]),
            "description": cfg["description"],
        }
        for code, cfg in registry["liquidity_tiers"].items()
    ]
    return pd.DataFrame(rows).sort_values("sort_order").reset_index(drop=True)


def build_dim_date(all_date_keys: set[int]) -> pd.DataFrame:
    """Build a unified dim_date spine spanning 1800-Present annotated with macro regimes."""
    regimes = load_regimes()

    # Include every date_key appearing in facts PLUS an unbroken monthly spine from 1926-01 to max fact date.
    parsed_dates = [pd.Timestamp(str(k)) for k in all_date_keys]
    max_date = max(parsed_dates) if parsed_dates else pd.Timestamp("2026-12-31")
    modern_monthly = list(pd.date_range("1926-01-31", max_date, freq="ME"))
    unified_dates = sorted(set(parsed_dates + modern_monthly))

    df = pd.DataFrame({"date": pd.to_datetime(unified_dates)})
    df["date_key"] = df["date"].dt.strftime("%Y%m%d").astype(int)
    df["year"] = df["date"].dt.year
    df["decade"] = (df["year"] // 10) * 10
    df["quarter"] = "Q" + df["date"].dt.quarter.astype(str)
    df["month"] = df["date"].dt.month

    df["regime_name"] = "Unclassified"
    df["regime_type"] = "Neutral"
    for reg in regimes:
        start_dt = pd.Timestamp(reg["start_date"])
        end_dt = pd.Timestamp(reg["end_date"])
        mask = (df["date"] >= start_dt) & (df["date"] <= end_dt)
        df.loc[mask, "regime_name"] = reg["regime_name"]
        df.loc[mask, "regime_type"] = reg["regime_type"]

    # Format date as ISO YYYY-MM-DD date objects for clean DuckDB DATE typing & Power BI import.
    df["date"] = df["date"].dt.date
    cols = [
        "date_key",
        "date",
        "year",
        "decade",
        "quarter",
        "month",
        "regime_name",
        "regime_type",
    ]
    return df[cols].sort_values("date_key").reset_index(drop=True)


def compile_and_export_star_schema(export_gold: bool = True) -> dict[str, int]:
    """Compile all Star Schema tables into DuckDB and optionally export Parquet + CSV to data/gold/."""
    ensure_directories()

    dim_region = build_dim_region()
    dim_liquidity_tier = build_dim_liquidity_tier()
    fact_liquidity = build_fact_liquidity()
    dim_sector, fact_capital_allocation = build_allocation_tables()
    fact_cantillon_attribution = build_fact_cantillon(
        fact_liquidity=fact_liquidity,
        fact_allocation=fact_capital_allocation,
        dim_sector=dim_sector,
    )

    all_date_keys: set[int] = set(fact_liquidity["date_key"].tolist()) | set(
        fact_capital_allocation["date_key"].tolist()
    )
    if not fact_cantillon_attribution.empty:
        all_date_keys |= set(fact_cantillon_attribution["start_date_key"].tolist())
        all_date_keys |= set(fact_cantillon_attribution["end_date_key"].tolist())

    dim_date = build_dim_date(all_date_keys)

    tables: dict[str, pd.DataFrame] = {
        "dim_date": dim_date,
        "dim_region": dim_region,
        "dim_liquidity_tier": dim_liquidity_tier,
        "dim_sector": dim_sector,
        "fact_liquidity": fact_liquidity,
        "fact_capital_allocation": fact_capital_allocation,
        "fact_cantillon_attribution": fact_cantillon_attribution,
    }

    row_counts: dict[str, int] = {}
    with duckdb.connect(str(DUCKDB_PATH)) as con:
        for table_name, df in tables.items():
            con.register(f"_df_{table_name}", df)
            con.execute(f"CREATE OR REPLACE TABLE {table_name} AS SELECT * FROM _df_{table_name}")
            con.unregister(f"_df_{table_name}")
            count = con.execute(f"SELECT COUNT(*) FROM {table_name}").fetchone()[0]
            row_counts[table_name] = int(count)
            LOGGER.info("Persisted DuckDB table %-28s (%d rows)", table_name, count)

            if export_gold:
                pq_path = (GOLD_DIR / f"{table_name}.parquet").as_posix()
                csv_path = (GOLD_DIR / f"{table_name}.csv").as_posix()
                con.execute(f"COPY {table_name} TO '{pq_path}' (FORMAT PARQUET, COMPRESSION ZSTD)")
                con.execute(f"COPY {table_name} TO '{csv_path}' (FORMAT CSV, HEADER TRUE)")

    if export_gold:
        LOGGER.info("Exported all %d Star Schema tables (Parquet + CSV) to %s", len(tables), GOLD_DIR)

    return row_counts


if __name__ == "__main__":
    from src.config_loader import configure_logging

    configure_logging()
    summary = compile_and_export_star_schema(export_gold=True)
    for tbl, cnt in summary.items():
        print(f"  {tbl:28s}: {cnt:,} rows")
