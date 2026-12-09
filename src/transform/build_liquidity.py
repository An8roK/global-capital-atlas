"""Transform raw FRED and World Bank caches into the Star Schema fact_liquidity table.

Key domain safeguards implemented here:
  1. Explicit FX quote-direction normalization (usd_per_foreign vs. foreign_per_usd)
     driven by config/series_registry.yaml to prevent FX inversion bugs.
  2. Ratio-linked World Bank Broad Money (FM.LBL.BMNY.CN) extension for M3 beyond
     OECD FRED cutoffs so non-US regions remain continuous without artificial level jumps.
  3. Structural definition break flagging (specifically the May 2020 US M1 Reg D break).
"""

from __future__ import annotations

import logging
from typing import Any

import numpy as np
import pandas as pd

from src.config_loader import load_series_registry
from src.extract.fred_extractor import FRED_CACHE_DIR
from src.extract.worldbank_extractor import WB_CACHE_DIR

LOGGER = logging.getLogger(__name__)


def _to_month_end_series(df: pd.DataFrame) -> pd.DataFrame:
    """Align daily, weekly, or start-of-month observations to month-end (taking last obs)."""
    if df.empty:
        return pd.DataFrame(columns=["date", "value"])
    out = df[["date", "value"]].copy()
    out["date"] = pd.to_datetime(out["date"])
    out = out.sort_values("date")
    out["month_end"] = out["date"] + pd.offsets.MonthEnd(0)
    monthly = (
        out.groupby("month_end", as_index=False)["value"]
        .last()
        .rename(columns={"month_end": "date"})
    )
    return monthly


def _build_monthly_fx_table(registry: dict[str, Any]) -> pd.DataFrame:
    """Build a unified monthly FX table converting each region's currency to USD.

    Outputs `usd_per_local` (the exact multiplier such that amount_usd = amount_local * usd_per_local)
    using FRED monthly FX as primary and World Bank PA.NUS.FCRF (annual LCU per USD) as
    historical backfill prior to FRED coverage.
    """
    wb_fx_path = WB_CACHE_DIR / "PA_NUS_FCRF.parquet"
    wb_fx = pd.read_parquet(wb_fx_path) if wb_fx_path.exists() else pd.DataFrame()

    frames: list[pd.DataFrame] = []
    for region_code, rcfg in registry["regions"].items():
        fx_cfg = rcfg["fx"]
        direction = fx_cfg["quote_direction"]
        series_id = fx_cfg.get("series_id")

        if direction == "identity":
            # US Dollar: 1 USD = 1 USD across entire modern date range.
            dates = pd.date_range("1950-01-31", "2027-12-31", freq="ME")
            frames.append(
                pd.DataFrame(
                    {
                        "date": dates,
                        "region_code": region_code,
                        "usd_per_local": 1.0,
                        "fx_source": "identity_usd",
                    }
                )
            )
            continue

        # 1. Primary FRED monthly FX.
        fred_path = FRED_CACHE_DIR / f"{series_id}.parquet"
        fred_monthly = pd.DataFrame(columns=["date", "usd_per_local", "fx_source"])
        if fred_path.exists():
            raw_fx = _to_month_end_series(pd.read_parquet(fred_path))
            if direction == "usd_per_foreign":
                raw_fx["usd_per_local"] = raw_fx["value"]
            elif direction == "foreign_per_usd":
                raw_fx["usd_per_local"] = 1.0 / raw_fx["value"]
            else:
                raise ValueError(f"Unsupported FX quote_direction '{direction}' for {region_code}")
            raw_fx["fx_source"] = f"FRED:{series_id}"
            fred_monthly = raw_fx[["date", "usd_per_local", "fx_source"]]

        # 2. World Bank annual LCU/USD fallback (always foreign_per_usd) for pre-FRED dates.
        iso3 = rcfg["worldbank_iso3"]
        wb_monthly = pd.DataFrame(columns=["date", "usd_per_local", "fx_source"])
        if not wb_fx.empty:
            sub_wb = wb_fx[wb_fx["iso3"] == iso3].copy()
            if not sub_wb.empty:
                sub_wb["date"] = pd.to_datetime(sub_wb["year"].astype(str) + "-12-31")
                sub_wb = sub_wb[sub_wb["value"] > 0].sort_values("date")
                sub_wb["usd_per_local"] = 1.0 / sub_wb["value"]
                full_idx = pd.date_range(sub_wb["date"].min(), sub_wb["date"].max(), freq="ME")
                interp = (
                    sub_wb.set_index("date")["usd_per_local"]
                    .reindex(full_idx)
                    .interpolate(method="linear")
                    .reset_index()
                    .rename(columns={"index": "date"})
                )
                interp["fx_source"] = "WB:PA.NUS.FCRF"
                wb_monthly = interp[["date", "usd_per_local", "fx_source"]]

        # Combine: prefer FRED wherever available, backfill older dates from World Bank.
        if not fred_monthly.empty and not wb_monthly.empty:
            wb_only = wb_monthly[~wb_monthly["date"].isin(fred_monthly["date"])]
            combined = pd.concat([fred_monthly, wb_only], ignore_index=True)
        elif not fred_monthly.empty:
            combined = fred_monthly
        else:
            combined = wb_monthly

        combined["region_code"] = region_code
        frames.append(combined[["date", "region_code", "usd_per_local", "fx_source"]])

    fx_df = pd.concat(frames, ignore_index=True)
    return fx_df.dropna(subset=["usd_per_local"]).sort_values(["region_code", "date"]).reset_index(drop=True)


def _extend_m3_with_worldbank(
    fred_m3: pd.DataFrame,
    wb_bm: pd.DataFrame,
    region_code: str,
    iso3: str,
    wb_scale: float,
) -> pd.DataFrame:
    """Extend a region's OECD M3 series forward/backward using World Bank FM.LBL.BMNY.CN.

    Uses ratio-linked growth chaining at the boundary overlap year so differing
    statistical definitions (e.g. IMF Broad Money vs. OECD M3) do not introduce
    artificial level jumps in Power BI time series.
    """
    sub_wb = wb_bm[wb_bm["iso3"] == iso3].copy()
    if sub_wb.empty:
        return fred_m3

    sub_wb["date"] = pd.to_datetime(sub_wb["year"].astype(str) + "-12-31")
    sub_wb["wb_local_bn"] = sub_wb["value"] * wb_scale
    sub_wb = sub_wb.sort_values("date").drop_duplicates("date")

    # Interpolate annual World Bank year-end values to monthly for smooth regional shares.
    wb_idx = pd.date_range(sub_wb["date"].min(), sub_wb["date"].max(), freq="ME")
    wb_monthly = (
        sub_wb.set_index("date")["wb_local_bn"]
        .reindex(wb_idx)
        .interpolate(method="linear")
        .reset_index()
        .rename(columns={"index": "date"})
    )

    if fred_m3.empty:
        wb_monthly["amount_local_bn"] = wb_monthly["wb_local_bn"]
        wb_monthly["region_code"] = region_code
        wb_monthly["tier_code"] = "M3"
        wb_monthly["source_series_id"] = "WB:FM.LBL.BMNY.CN"
        return wb_monthly[["date", "region_code", "tier_code", "amount_local_bn", "source_series_id"]]

    fred_sorted = fred_m3.sort_values("date").copy()
    fred_min = fred_sorted["date"].min()
    fred_max = fred_sorted["date"].max()

    pieces = [fred_sorted]

    # Forward extension beyond last FRED OECD month using ratio chaining.
    wb_after = wb_monthly[wb_monthly["date"] > fred_max].copy()
    if not wb_after.empty:
        # Match anchor level at or immediately before fred_max.
        wb_anchor_candidates = wb_monthly[wb_monthly["date"] <= fred_max]
        if not wb_anchor_candidates.empty:
            wb_anchor = float(wb_anchor_candidates["wb_local_bn"].iloc[-1])
            fred_anchor = float(fred_sorted["amount_local_bn"].iloc[-1])
            ratio = fred_anchor / wb_anchor if wb_anchor > 0 else 1.0
            wb_after["amount_local_bn"] = wb_after["wb_local_bn"] * ratio
            wb_after["region_code"] = region_code
            wb_after["tier_code"] = "M3"
            wb_after["source_series_id"] = "WB_CHAINED:FM.LBL.BMNY.CN"
            pieces.append(
                wb_after[["date", "region_code", "tier_code", "amount_local_bn", "source_series_id"]]
            )

    # Backward extension prior to first FRED OECD month using ratio chaining.
    wb_before = wb_monthly[wb_monthly["date"] < fred_min].copy()
    if not wb_before.empty:
        wb_start_candidates = wb_monthly[wb_monthly["date"] >= fred_min]
        if not wb_start_candidates.empty:
            wb_anchor = float(wb_start_candidates["wb_local_bn"].iloc[0])
            fred_anchor = float(fred_sorted["amount_local_bn"].iloc[0])
            ratio = fred_anchor / wb_anchor if wb_anchor > 0 else 1.0
            wb_before["amount_local_bn"] = wb_before["wb_local_bn"] * ratio
            wb_before["region_code"] = region_code
            wb_before["tier_code"] = "M3"
            wb_before["source_series_id"] = "WB_CHAINED:FM.LBL.BMNY.CN"
            pieces.append(
                wb_before[["date", "region_code", "tier_code", "amount_local_bn", "source_series_id"]]
            )

    return pd.concat(pieces, ignore_index=True).sort_values("date").reset_index(drop=True)


def build_fact_liquidity() -> pd.DataFrame:
    """Build the Gold fact_liquidity table across all 6 regions and 4 monetary tiers."""
    registry = load_series_registry()
    wb_bm_path = WB_CACHE_DIR / "FM_LBL_BMNY_CN.parquet"
    wb_bm = pd.read_parquet(wb_bm_path) if wb_bm_path.exists() else pd.DataFrame()
    wb_scale = float(registry["worldbank"]["indicators"]["broad_money_lcu"]["unit_to_billions"])

    # 1. Load primary FRED liquidity series and scale to Billions of Local Currency.
    series_frames: list[pd.DataFrame] = []
    for cfg in registry["fred_liquidity_series"]:
        if cfg.get("role", "primary") != "primary":
            continue
        series_id = cfg["series_id"]
        path = FRED_CACHE_DIR / f"{series_id}.parquet"
        if not path.exists():
            LOGGER.warning("Missing cached FRED series %s; skipping", series_id)
            continue
        raw = pd.read_parquet(path)
        monthly = _to_month_end_series(raw)
        monthly["amount_local_bn"] = monthly["value"] * float(cfg["unit_to_billions"])
        monthly["region_code"] = cfg["region_code"]
        monthly["tier_code"] = cfg["tier_code"]
        monthly["source_series_id"] = series_id
        series_frames.append(
            monthly[["date", "region_code", "tier_code", "amount_local_bn", "source_series_id"]]
        )

    base_df = pd.concat(series_frames, ignore_index=True)

    # 2. Supplement M3 (Broad Money) with World Bank FM.LBL.BMNY.CN per region.
    non_m3 = base_df[base_df["tier_code"] != "M3"].copy()
    m3_parts: list[pd.DataFrame] = []
    for region_code, rcfg in registry["regions"].items():
        fred_m3 = base_df[
            (base_df["region_code"] == region_code) & (base_df["tier_code"] == "M3")
        ].copy()
        extended = _extend_m3_with_worldbank(
            fred_m3=fred_m3,
            wb_bm=wb_bm,
            region_code=region_code,
            iso3=rcfg["worldbank_iso3"],
            wb_scale=wb_scale,
        )
        if not extended.empty:
            m3_parts.append(extended)

    liq_df = pd.concat([non_m3] + m3_parts, ignore_index=True)
    liq_df = liq_df[liq_df["amount_local_bn"] > 0].copy()
    liq_df["is_carried_forward"] = False

    # 2b. Carry forward each region's latest reported value per tier up to the common
    # global latest month (capped by live FX coverage) so asymmetric international reporting
    # lags do not create artificial cliff drops in global totals or >100% regional shares.
    fx_df = _build_monthly_fx_table(registry)
    latest_fx_common = fx_df.groupby("region_code")["date"].max().min()
    global_latest_month = min(liq_df["date"].max(), latest_fx_common)

    carry_frames: list[pd.DataFrame] = []
    for (region_code, tier_code), grp in liq_df.groupby(["region_code", "tier_code"], sort=False):
        g = grp.sort_values("date")
        last_dt = g["date"].iloc[-1]
        if last_dt < global_latest_month:
            future_months = pd.date_range(
                last_dt + pd.offsets.MonthEnd(1),
                global_latest_month,
                freq="ME",
            )
            if len(future_months) > 0:
                last_local = float(g["amount_local_bn"].iloc[-1])
                last_src = str(g["source_series_id"].iloc[-1])
                carry_frames.append(
                    pd.DataFrame(
                        {
                            "date": future_months,
                            "region_code": region_code,
                            "tier_code": tier_code,
                            "amount_local_bn": last_local,
                            "source_series_id": f"CARRY_FWD:{last_src}",
                            "is_carried_forward": True,
                        }
                    )
                )

    if carry_frames:
        carried = pd.concat(carry_frames, ignore_index=True)
        LOGGER.info(
            "Carried forward %d trailing lagging observations through %s",
            len(carried),
            global_latest_month.strftime("%Y-%m-%d"),
        )
        liq_df = pd.concat([liq_df, carried], ignore_index=True)

    # 3. Merge monthly FX and compute amount_usd_bn.
    liq_df = liq_df.merge(fx_df[["date", "region_code", "usd_per_local"]], on=["date", "region_code"], how="left")
    # Drop rows where no valid FX exists (e.g. pre-1999 Euro Area before synthetic EUR FX).
    missing_fx = liq_df["usd_per_local"].isna().sum()
    if missing_fx:
        LOGGER.info("Dropped %d pre-FX historical observations without valid FX rates", missing_fx)
    liq_df = liq_df.dropna(subset=["usd_per_local"]).copy()
    liq_df["amount_usd_bn"] = liq_df["amount_local_bn"] * liq_df["usd_per_local"]

    # 4. Sort and compute YoY growth % (local currency basis to isolate monetary impulse from FX noise).
    liq_df = liq_df.sort_values(["region_code", "tier_code", "date"]).reset_index(drop=True)
    liq_df["lag_12m_date"] = liq_df["date"] - pd.DateOffset(months=12) + pd.offsets.MonthEnd(0)
    lag_lookup = liq_df[["region_code", "tier_code", "date", "amount_local_bn"]].rename(
        columns={"date": "lag_12m_date", "amount_local_bn": "prev_year_local_bn"}
    )
    liq_df = liq_df.merge(
        lag_lookup,
        on=["region_code", "tier_code", "lag_12m_date"],
        how="left",
    )
    liq_df["yoy_growth_pct"] = np.where(
        liq_df["prev_year_local_bn"] > 0,
        ((liq_df["amount_local_bn"] / liq_df["prev_year_local_bn"]) - 1.0) * 100.0,
        np.nan,
    )

    # 5. Global tier share % across all reporting regions in each (date, tier_code).
    tier_totals = liq_df.groupby(["date", "tier_code"])["amount_usd_bn"].transform("sum")
    liq_df["share_of_global_tier_pct"] = (liq_df["amount_usd_bn"] / tier_totals) * 100.0

    # 6. Flag structural definition breaks (e.g. May 2020 US M1 Reg D break).
    liq_df["is_definition_break"] = False
    liq_df["break_note"] = ""
    for brk in registry.get("definition_breaks", []):
        start_dt = pd.Timestamp(brk["start_date"])
        end_dt = pd.Timestamp(brk["end_date"])
        mask = (
            (liq_df["region_code"] == brk["region_code"])
            & (liq_df["tier_code"] == brk["tier_code"])
            & (liq_df["date"] >= start_dt)
            & (liq_df["date"] <= end_dt)
        )
        liq_df.loc[mask, "is_definition_break"] = True
        liq_df.loc[mask, "break_note"] = brk["note"]

    # 7. Finalize date_key and exact Star Schema column order.
    liq_df["date_key"] = liq_df["date"].dt.strftime("%Y%m%d").astype(int)
    final_cols = [
        "date_key",
        "region_code",
        "tier_code",
        "amount_local_bn",
        "amount_usd_bn",
        "yoy_growth_pct",
        "share_of_global_tier_pct",
        "is_definition_break",
        "break_note",
        "is_carried_forward",
        "source_series_id",
    ]
    result = liq_df[final_cols].sort_values(["date_key", "region_code", "tier_code"]).reset_index(drop=True)
    LOGGER.info(
        "Built fact_liquidity: %d rows across %d regions and %d tiers",
        len(result),
        result["region_code"].nunique(),
        result["tier_code"].nunique(),
    )
    return result


def load_us_macro_controls() -> pd.DataFrame:
    """Load monthly US M2, CPIAUCSL, and FEDFUNDS aligned to month-end for deflators."""
    parts: dict[str, pd.DataFrame] = {}
    for sid, col_name in [
        ("M2SL", "us_m2_usd_bn"),
        ("CPIAUCSL", "us_cpi"),
        ("FEDFUNDS", "us_fedfunds_pct"),
    ]:
        path = FRED_CACHE_DIR / f"{sid}.parquet"
        if path.exists():
            df = _to_month_end_series(pd.read_parquet(path))
            parts[col_name] = df.rename(columns={"value": col_name})

    merged: pd.DataFrame | None = None
    for frame in parts.values():
        if merged is None:
            merged = frame
        else:
            merged = merged.merge(frame, on="date", how="outer")

    if merged is None:
        return pd.DataFrame(columns=["date", "date_key", "us_m2_usd_bn", "us_cpi", "us_fedfunds_pct"])

    merged = merged.sort_values("date").reset_index(drop=True)
    merged["date_key"] = merged["date"].dt.strftime("%Y%m%d").astype(int)
    return merged
