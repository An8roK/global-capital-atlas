"""Transform Kenneth French 49-Industry data, 1800-1925 historical seed, and World Bank
regional market cap into dim_sector and fact_capital_allocation.

Every source horizon is strictly tagged via `source_type` so Power BI visuals can
cleanly display 1800-Present, zoom into 1926-Present US monthly sectors, or compare
global regional equity shares (1975-Present) without cross-grain double counting:
  - 'historical_benchmark'     : Decadal US/UK sector weights (1800-1925)
  - 'ken_french_live'          : Monthly US 49-industry market caps & shares (1926-Present)
  - 'worldbank_regional_mcap'  : Annual 6-region equity market caps & global shares (1975-Present)
"""

from __future__ import annotations

import logging
from typing import Any

import numpy as np
import pandas as pd

from src.config_loader import SEED_DIR, load_series_registry
from src.extract.ken_french_extractor import KF_CACHE_DIR
from src.extract.regional_equity import REGIONAL_EQUITY_CACHE
from src.transform.build_liquidity import load_us_macro_controls

LOGGER = logging.getLogger(__name__)

# Deterministic display order anchoring Consumer Staples (Buffett Anchor) at the
# bottom baseline (1) of 100% stacked area charts and Technology at the top (8).
MACRO_SECTOR_SORT_ORDER: dict[str, int] = {
    "Consumer Staples": 1,
    "Healthcare": 2,
    "Utilities & Telecom": 3,
    "Energy & Materials": 4,
    "Industrials & Transport": 5,
    "Financials": 6,
    "Consumer Discretionary & Other": 7,
    "Technology & Software": 8,
    "Total Regional Equity": 9,
}


def build_dim_sector() -> pd.DataFrame:
    """Build dim_sector mapping all 49 Ken French industries, historical seeds, and regional total."""
    registry = load_series_registry()
    macro_cfg = registry["ken_french"]["macro_sectors"]

    rows: list[dict[str, Any]] = []

    # 1. All 49 Kenneth French industries mapped to the 8 timeless macro sectors.
    for macro_name, cfg in macro_cfg.items():
        is_anchor = bool(cfg["is_buffett_anchor"])
        era = cfg["emergence_era"]
        for raw_code, raw_name in cfg["industries"].items():
            rows.append(
                {
                    "sector_id": f"KF49_{raw_code.upper()}",
                    "raw_industry_code": raw_code,
                    "raw_industry_name": raw_name,
                    "macro_sector": macro_name,
                    "is_buffett_anchor": is_anchor,
                    "emergence_era": era,
                }
            )

    # 2. Historical 1800-1925 benchmark buckets from seed CSV.
    seed_path = SEED_DIR / "historical_sector_weights_1800_1925.csv"
    seed_df = pd.read_csv(seed_path)
    hist_unique = (
        seed_df[["raw_industry_code", "raw_industry_name", "macro_sector"]]
        .drop_duplicates(subset=["raw_industry_code", "macro_sector"])
        .sort_values(["raw_industry_code", "macro_sector"])
    )
    for _, r in hist_unique.iterrows():
        macro_name = r["macro_sector"]
        m_cfg = macro_cfg[macro_name]
        rows.append(
            {
                "sector_id": f"HIST_{r['raw_industry_code'].replace('HIST_', '')}",
                "raw_industry_code": r["raw_industry_code"],
                "raw_industry_name": r["raw_industry_name"],
                "macro_sector": macro_name,
                "is_buffett_anchor": bool(m_cfg["is_buffett_anchor"]),
                "emergence_era": "Pre-1926 Historical Benchmark",
            }
        )

    # 3. Dedicated total-market member for World Bank regional equity market cap (1975-Present).
    rows.append(
        {
            "sector_id": "REGIONAL_TOTAL",
            "raw_industry_code": "TOTAL_MKT",
            "raw_industry_name": "All Listed Domestic Equities",
            "macro_sector": "Total Regional Equity",
            "is_buffett_anchor": False,
            "emergence_era": "1975-Present Regional Aggregate",
        }
    )

    dim_sector = pd.DataFrame(rows).drop_duplicates(subset=["sector_id"]).reset_index(drop=True)
    # Materialize sort key upstream so Power BI sortByColumn avoids DAX circular dependencies.
    dim_sector["macro_sector_sort"] = (
        dim_sector["macro_sector"].map(MACRO_SECTOR_SORT_ORDER).fillna(99).astype("int64")
    )
    LOGGER.info("Built dim_sector: %d sector definitions", len(dim_sector))
    return dim_sector


def _build_historical_allocation(dim_sector: pd.DataFrame) -> pd.DataFrame:
    """Load 1800-1925 historical decadal sector weights into Star Schema fact format."""
    seed_path = SEED_DIR / "historical_sector_weights_1800_1925.csv"
    seed_df = pd.read_csv(seed_path)

    hist_map = dim_sector[dim_sector["sector_id"].str.startswith("HIST_")][
        ["raw_industry_code", "macro_sector", "sector_id"]
    ]
    merged = seed_df.merge(hist_map, on=["raw_industry_code", "macro_sector"], how="left")
    if merged["sector_id"].isna().any():
        missing = merged[merged["sector_id"].isna()][["raw_industry_code", "macro_sector"]]
        raise ValueError(f"Unmapped historical seed sectors:\n{missing}")

    merged["date"] = pd.to_datetime(merged["year"].astype(str) + "-12-31")
    merged["date_key"] = merged["date"].dt.strftime("%Y%m%d").astype(int)
    merged["market_cap_usd_bn"] = np.nan
    merged["m2_deflated_index"] = np.nan
    merged["real_cpi_deflated_index"] = np.nan
    merged["is_carried_forward"] = False
    merged["source_type"] = "historical_benchmark"

    return merged[
        [
            "date_key",
            "region_code",
            "sector_id",
            "market_cap_usd_bn",
            "share_of_pie_pct",
            "m2_deflated_index",
            "real_cpi_deflated_index",
            "is_carried_forward",
            "source_type",
        ]
    ]


def _compute_base100_index(series: pd.Series) -> pd.Series:
    """Rebase a positive ratio series to 100 at its earliest valid positive observation."""
    valid = series.dropna()
    valid = valid[valid > 0]
    if valid.empty:
        return pd.Series(np.nan, index=series.index)
    base_val = float(valid.iloc[0])
    return np.where(series > 0, (series / base_val) * 100.0, np.nan)


def _build_ken_french_allocation(dim_sector: pd.DataFrame) -> pd.DataFrame:
    """Build monthly US 49-industry capital allocation with M2 and CPI deflated indices."""
    kf_path = KF_CACHE_DIR / "ken_french_49_industry.parquet"
    kf = pd.read_parquet(kf_path)

    kf_map = dim_sector[dim_sector["sector_id"].str.startswith("KF49_")][
        ["raw_industry_code", "sector_id"]
    ]
    df = kf.merge(kf_map, on="raw_industry_code", how="left")
    if df["sector_id"].isna().any():
        unmapped = sorted(df.loc[df["sector_id"].isna(), "raw_industry_code"].unique().tolist())
        raise ValueError(f"Unmapped Kenneth French industry codes in series_registry.yaml: {unmapped}")

    df["date"] = pd.to_datetime(df["date"])
    df["date_key"] = df["date"].dt.strftime("%Y%m%d").astype(int)
    df["region_code"] = "US"

    # Compute exact monthly Share of the Pie % summing to 100.0% per date_key.
    month_total = df.groupby("date_key")["market_cap_usd_bn"].transform("sum")
    df["share_of_pie_pct"] = np.where(
        month_total > 0,
        (df["market_cap_usd_bn"] / month_total) * 100.0,
        0.0,
    )

    # Merge US M2 and CPI to compute Liquidity-Adjusted (M2-deflated) and Real (CPI-deflated) indices.
    macro = load_us_macro_controls()
    df = df.merge(macro[["date_key", "us_m2_usd_bn", "us_cpi"]], on="date_key", how="left")
    df = df.sort_values(["sector_id", "date_key"]).reset_index(drop=True)

    df["_m2_ratio"] = np.where(
        (df["market_cap_usd_bn"] > 0) & (df["us_m2_usd_bn"] > 0),
        df["market_cap_usd_bn"] / df["us_m2_usd_bn"],
        np.nan,
    )
    df["_cpi_ratio"] = np.where(
        (df["market_cap_usd_bn"] > 0) & (df["us_cpi"] > 0),
        df["market_cap_usd_bn"] / df["us_cpi"],
        np.nan,
    )

    df["m2_deflated_index"] = df.groupby("sector_id")["_m2_ratio"].transform(_compute_base100_index)
    df["real_cpi_deflated_index"] = df.groupby("sector_id")["_cpi_ratio"].transform(_compute_base100_index)
    df["is_carried_forward"] = False
    df["source_type"] = "ken_french_live"

    return df[
        [
            "date_key",
            "region_code",
            "sector_id",
            "market_cap_usd_bn",
            "share_of_pie_pct",
            "m2_deflated_index",
            "real_cpi_deflated_index",
            "is_carried_forward",
            "source_type",
        ]
    ]


def _build_regional_equity_allocation() -> pd.DataFrame:
    """Format World Bank annual regional equity market cap into fact_capital_allocation.

    Carries forward lagging regions (e.g. Euro Area after 2018, UK after 2022) up to
    the common latest World Bank equity year so all 6 economies populate on Page 4
    with global equity shares summing cleanly to 100.0%.
    """
    reg = pd.read_parquet(REGIONAL_EQUITY_CACHE)
    if reg.empty:
        return pd.DataFrame(
            columns=[
                "date_key",
                "region_code",
                "sector_id",
                "market_cap_usd_bn",
                "share_of_pie_pct",
                "m2_deflated_index",
                "real_cpi_deflated_index",
                "is_carried_forward",
                "source_type",
            ]
        )

    reg = reg.copy()
    reg["is_carried_forward"] = False
    latest_year = int(reg["year"].max())

    carry_rows: list[dict[str, Any]] = []
    for region_code, grp in reg.groupby("region_code", sort=False):
        g = grp.sort_values("year")
        last_yr = int(g["year"].iloc[-1])
        if last_yr < latest_year:
            last_mcap = float(g["market_cap_usd_bn"].iloc[-1])
            for yr in range(last_yr + 1, latest_year + 1):
                carry_rows.append(
                    {
                        "date": pd.Timestamp(f"{yr}-12-31"),
                        "year": yr,
                        "region_code": region_code,
                        "market_cap_usd_bn": last_mcap,
                        "source_type": "worldbank_regional_mcap",
                        "is_carried_forward": True,
                    }
                )

    if carry_rows:
        LOGGER.info(
            "Carried forward %d lagging regional equity market cap rows through %d",
            len(carry_rows),
            latest_year,
        )
        reg = pd.concat([reg, pd.DataFrame(carry_rows)], ignore_index=True)

    reg["date"] = pd.to_datetime(reg["date"])
    reg["date_key"] = reg["date"].dt.strftime("%Y%m%d").astype(int)
    reg["sector_id"] = "REGIONAL_TOTAL"
    # Recompute each region's share of total tracked equity capital per year after carry-forward.
    year_totals = reg.groupby("date_key")["market_cap_usd_bn"].transform("sum")
    reg["share_of_pie_pct"] = (reg["market_cap_usd_bn"] / year_totals) * 100.0
    reg["m2_deflated_index"] = np.nan
    reg["real_cpi_deflated_index"] = np.nan

    return reg[
        [
            "date_key",
            "region_code",
            "sector_id",
            "market_cap_usd_bn",
            "share_of_pie_pct",
            "m2_deflated_index",
            "real_cpi_deflated_index",
            "is_carried_forward",
            "source_type",
        ]
    ]


def build_allocation_tables() -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build both dim_sector and fact_capital_allocation."""
    dim_sector = build_dim_sector()
    hist_df = _build_historical_allocation(dim_sector)
    kf_df = _build_ken_french_allocation(dim_sector)
    reg_df = _build_regional_equity_allocation()

    fact_alloc = pd.concat([hist_df, kf_df, reg_df], ignore_index=True)
    fact_alloc = fact_alloc.sort_values(
        ["source_type", "date_key", "region_code", "sector_id"]
    ).reset_index(drop=True)

    LOGGER.info(
        "Built fact_capital_allocation: %d total rows (historical=%d, ken_french=%d, regional=%d)",
        len(fact_alloc),
        len(hist_df),
        len(kf_df),
        len(reg_df),
    )
    return dim_sector, fact_alloc
