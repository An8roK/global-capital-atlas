"""Regional equity market capitalization extractor and aggregator (1975–Present).

Uses World Bank CM.MKT.LCAP.CD (Market capitalization of listed domestic companies,
current US$) across the 6 core observatory regions (US, EZ, JP, CN, UK, IN).
When the Euro Area aggregate (EMU) is sparse in recent years, aggregates available
core Eurozone member states and explicitly tags the provenance in source_type.
"""

from __future__ import annotations

import logging

import pandas as pd

from src.config_loader import RAW_DIR, ensure_directories, load_series_registry
from src.extract.worldbank_extractor import fetch_worldbank_indicator

LOGGER = logging.getLogger(__name__)
REGIONAL_EQUITY_CACHE = RAW_DIR / "regional_equity_market_cap.parquet"


def extract_regional_equity(refresh: bool = False) -> pd.DataFrame:
    """Build a clean annual regional equity market cap table in USD Billions."""
    ensure_directories()
    if REGIONAL_EQUITY_CACHE.exists() and not refresh:
        LOGGER.debug("Loaded regional equity market cap from cache")
        return pd.read_parquet(REGIONAL_EQUITY_CACHE)

    registry = load_series_registry()
    wb_cfg = registry["worldbank"]
    ind_cfg = wb_cfg["indicators"]["equity_market_cap_usd"]
    code = ind_cfg["code"]
    scale = float(ind_cfg["unit_to_billions"])

    iso3_to_region = {
        cfg["worldbank_iso3"]: region_code
        for region_code, cfg in registry["regions"].items()
    }
    ez_members = wb_cfg.get("eurozone_member_iso3", [])
    all_iso3 = list(dict.fromkeys(list(iso3_to_region.keys()) + ez_members))

    wb_df = fetch_worldbank_indicator(
        indicator_code=code,
        iso3_codes=all_iso3,
        start_year=1975,
        end_year=2030,
        refresh=refresh,
    )

    if wb_df.empty:
        return pd.DataFrame(
            columns=[
                "date",
                "year",
                "region_code",
                "market_cap_usd_bn",
                "share_of_global_equity_pct",
                "source_type",
            ]
        )

    # 1. Direct regional observations from World Bank.
    direct = wb_df[wb_df["iso3"].isin(iso3_to_region.keys())].copy()
    direct["region_code"] = direct["iso3"].map(iso3_to_region)
    direct["market_cap_usd_bn"] = direct["value"] * scale
    direct["source_type"] = "worldbank_regional_mcap"

    # 2. Supplement Euro Area (EZ) in years where EMU aggregate is missing by summing
    # core Eurozone member exchanges (requiring at least 4 major members reporting).
    ez_direct_years = set(direct.loc[direct["region_code"] == "EZ", "year"].tolist())
    ez_member_df = wb_df[wb_df["iso3"].isin(ez_members)].copy()
    ez_agg = (
        ez_member_df.groupby("year", as_index=False)
        .agg(
            total_value=("value", "sum"),
            reporting_members=("iso3", "nunique"),
        )
    )
    ez_supplement = ez_agg[
        (~ez_agg["year"].isin(ez_direct_years)) & (ez_agg["reporting_members"] >= 4)
    ].copy()
    if not ez_supplement.empty:
        ez_supplement["region_code"] = "EZ"
        ez_supplement["market_cap_usd_bn"] = ez_supplement["total_value"] * scale
        ez_supplement["source_type"] = "worldbank_ez_member_sum"
        ez_supplement = ez_supplement[["year", "region_code", "market_cap_usd_bn", "source_type"]]
    else:
        ez_supplement = pd.DataFrame(
            columns=["year", "region_code", "market_cap_usd_bn", "source_type"]
        )

    combined = pd.concat(
        [
            direct[["year", "region_code", "market_cap_usd_bn", "source_type"]],
            ez_supplement,
        ],
        ignore_index=True,
    )
    combined = combined[combined["market_cap_usd_bn"] > 0].copy()
    combined["date"] = pd.to_datetime(combined["year"].astype(str) + "-12-31")

    # Compute each region's share of total 6-region tracked equity capital per year.
    year_totals = combined.groupby("year")["market_cap_usd_bn"].transform("sum")
    combined["share_of_global_equity_pct"] = (combined["market_cap_usd_bn"] / year_totals) * 100.0

    combined = combined[
        [
            "date",
            "year",
            "region_code",
            "market_cap_usd_bn",
            "share_of_global_equity_pct",
            "source_type",
        ]
    ].sort_values(["year", "region_code"]).reset_index(drop=True)

    combined.to_parquet(REGIONAL_EQUITY_CACHE, index=False)
    LOGGER.info(
        "Cached regional equity market cap: %d rows across %d regions (%d to %d)",
        len(combined),
        combined["region_code"].nunique(),
        int(combined["year"].min()),
        int(combined["year"].max()),
    )
    return combined


if __name__ == "__main__":
    from src.config_loader import configure_logging

    configure_logging()
    df = extract_regional_equity(refresh=False)
    latest_yr = int(df["year"].max())
    print(f"Latest regional equity year: {latest_yr}")
    print(df[df["year"] >= latest_yr - 2].to_string(index=False))
