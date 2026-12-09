"""Build fact_cantillon_attribution measuring regime liquidity shocks and sector rotation.

For every macroeconomic/liquidity regime in config/regimes.yaml, computes per
(regime_name, region_code, macro_sector):
  - start_share_pct & end_share_pct (% of equity pie at regime start vs. end)
  - delta_share_bps (share gained/lost in basis points)
  - sector_cap_growth_pct (cumulative market-cap expansion during the regime)
  - regional_m2_growth_pct (cumulative M2 / broad money expansion during the regime)
  - excess_over_m2_pct (sector growth minus monetary expansion)
  - rolling_liquidity_beta (36-month rolling OLS sensitivity of sector YoY cap growth to M2 YoY growth)
"""

from __future__ import annotations

import logging
from typing import Any

import numpy as np
import pandas as pd

from src.config_loader import load_regimes

LOGGER = logging.getLogger(__name__)


def _rolling_ols_beta(y: pd.Series, x: pd.Series, window: int = 36, min_periods: int = 12) -> pd.Series:
    """Compute trailing rolling OLS beta = Cov(y, x) / Var(x)."""
    cov = y.rolling(window=window, min_periods=min_periods).cov(x)
    var = x.rolling(window=window, min_periods=min_periods).var()
    return np.where(var > 1e-8, cov / var, np.nan)


def build_fact_cantillon(
    fact_liquidity: pd.DataFrame,
    fact_allocation: pd.DataFrame,
    dim_sector: pd.DataFrame,
) -> pd.DataFrame:
    """Compute regime-level Cantillon flow attribution across macro sectors."""
    regimes = load_regimes()

    # 1. Aggregate granular monthly US equity sectors into the 8 canonical macro sectors.
    kf = fact_allocation[fact_allocation["source_type"] == "ken_french_live"].copy()
    kf = kf.merge(dim_sector[["sector_id", "macro_sector"]], on="sector_id", how="left")
    kf["date"] = pd.to_datetime(kf["date_key"].astype(str), format="%Y%m%d")

    macro_monthly = (
        kf.groupby(["date", "date_key", "region_code", "macro_sector"], as_index=False)
        .agg(
            market_cap_usd_bn=("market_cap_usd_bn", "sum"),
            share_of_pie_pct=("share_of_pie_pct", "sum"),
        )
        .sort_values(["region_code", "macro_sector", "date"])
        .reset_index(drop=True)
    )

    # 2. Extract US M2 series for monthly liquidity matching (fallback to M3 if non-US).
    us_m2 = fact_liquidity[
        (fact_liquidity["region_code"] == "US") & (fact_liquidity["tier_code"] == "M2")
    ][["date_key", "amount_usd_bn", "yoy_growth_pct"]].rename(
        columns={"amount_usd_bn": "m2_usd_bn", "yoy_growth_pct": "m2_yoy_pct"}
    )

    macro_monthly = macro_monthly.merge(us_m2, on="date_key", how="left")
    macro_monthly["sector_cap_yoy_pct"] = (
        macro_monthly.groupby(["region_code", "macro_sector"])["market_cap_usd_bn"]
        .pct_change(periods=12)
        * 100.0
    )

    # 3. Compute trailing 36-month rolling liquidity beta per macro sector.
    beta_frames: list[pd.DataFrame] = []
    for (_, _), grp in macro_monthly.groupby(["region_code", "macro_sector"], sort=False):
        g = grp.sort_values("date").copy()
        g["rolling_liquidity_beta"] = _rolling_ols_beta(
            g["sector_cap_yoy_pct"],
            g["m2_yoy_pct"],
            window=36,
            min_periods=12,
        )
        beta_frames.append(g)

    enriched = pd.concat(beta_frames, ignore_index=True)

    # 4. Aggregate regime start/end metrics per (regime_name, region_code, macro_sector).
    records: list[dict[str, Any]] = []
    for reg in regimes:
        regime_name = reg["regime_name"]
        regime_type = reg["regime_type"]
        start_dt = pd.Timestamp(reg["start_date"])
        end_dt = pd.Timestamp(reg["end_date"])

        in_window = enriched[(enriched["date"] >= start_dt) & (enriched["date"] <= end_dt)]
        if in_window.empty:
            continue

        for (region_code, macro_sector), grp in in_window.groupby(["region_code", "macro_sector"]):
            g = grp.sort_values("date")
            if len(g) < 2:
                continue

            first_row = g.iloc[0]
            last_row = g.iloc[-1]

            start_share = float(first_row["share_of_pie_pct"])
            end_share = float(last_row["share_of_pie_pct"])
            delta_bps = (end_share - start_share) * 100.0

            start_cap = float(first_row["market_cap_usd_bn"])
            end_cap = float(last_row["market_cap_usd_bn"])
            sector_growth = (
                ((end_cap / start_cap) - 1.0) * 100.0 if start_cap > 0 else np.nan
            )

            start_m2 = first_row["m2_usd_bn"]
            end_m2 = last_row["m2_usd_bn"]
            if pd.notna(start_m2) and pd.notna(end_m2) and float(start_m2) > 0:
                m2_growth = ((float(end_m2) / float(start_m2)) - 1.0) * 100.0
            else:
                m2_growth = np.nan

            excess_over_m2 = (
                sector_growth - m2_growth
                if pd.notna(sector_growth) and pd.notna(m2_growth)
                else np.nan
            )

            valid_betas = g["rolling_liquidity_beta"].dropna()
            # Use end-of-regime trailing 36M rolling liquidity beta (or regime mean if end is NaN).
            beta_val = float(valid_betas.iloc[-1]) if not valid_betas.empty else np.nan

            records.append(
                {
                    "regime_name": regime_name,
                    "regime_type": regime_type,
                    "start_date_key": int(first_row["date_key"]),
                    "end_date_key": int(last_row["date_key"]),
                    "region_code": region_code,
                    "macro_sector": macro_sector,
                    "start_share_pct": round(start_share, 4),
                    "end_share_pct": round(end_share, 4),
                    "delta_share_bps": round(delta_bps, 2),
                    "sector_cap_growth_pct": round(sector_growth, 4) if pd.notna(sector_growth) else np.nan,
                    "regional_m2_growth_pct": round(m2_growth, 4) if pd.notna(m2_growth) else np.nan,
                    "excess_over_m2_pct": round(excess_over_m2, 4) if pd.notna(excess_over_m2) else np.nan,
                    "rolling_liquidity_beta": round(beta_val, 4) if pd.notna(beta_val) else np.nan,
                }
            )

    result = pd.DataFrame(records)
    LOGGER.info(
        "Built fact_cantillon_attribution: %d rows across %d regimes",
        len(result),
        result["regime_name"].nunique() if not result.empty else 0,
    )
    return result
