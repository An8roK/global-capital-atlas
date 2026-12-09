"""Programmatic FRED extractor for liquidity tiers, central bank assets, CPI, and FX rates.

Supports official FRED JSON API when FRED_API_KEY is configured, and gracefully
falls back to FRED's public CSV download endpoint (fredgraph.csv) otherwise.
All downloaded series are cached locally in data/raw/fred/ as Parquet files.
"""

from __future__ import annotations

import io
import logging
from pathlib import Path
from typing import Any

import pandas as pd

from src.config_loader import (
    RAW_DIR,
    build_retry_session,
    ensure_directories,
    get_fred_api_key,
    load_series_registry,
)

LOGGER = logging.getLogger(__name__)

FRED_API_URL = "https://api.stlouisfed.org/fred/series/observations"
FRED_CSV_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv"
FRED_CACHE_DIR = RAW_DIR / "fred"


def _download_via_api(series_id: str, api_key: str) -> pd.DataFrame:
    """Fetch observations from the official FRED JSON API."""
    session = build_retry_session()
    resp = session.get(
        FRED_API_URL,
        params={
            "series_id": series_id,
            "api_key": api_key,
            "file_type": "json",
        },
        timeout=30,
    )
    resp.raise_for_status()
    payload = resp.json()
    observations = payload.get("observations", [])
    df = pd.DataFrame(observations)
    if df.empty:
        return pd.DataFrame(columns=["date", "value", "series_id"])
    df = df[["date", "value"]].copy()
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df["value"] = pd.to_numeric(df["value"], errors="coerce")
    df["series_id"] = series_id
    return df.dropna(subset=["date", "value"]).sort_values("date").reset_index(drop=True)


def _download_via_public_csv(series_id: str) -> pd.DataFrame:
    """Fetch observations from FRED's public direct CSV endpoint (no API key needed)."""
    session = build_retry_session()
    resp = session.get(FRED_CSV_URL, params={"id": series_id}, timeout=30)
    resp.raise_for_status()
    raw_df = pd.read_csv(io.StringIO(resp.text))
    if raw_df.shape[1] < 2:
        raise ValueError(f"Unexpected FRED CSV format for {series_id}: {raw_df.columns.tolist()}")
    # FRED changed its CSV date header from DATE to observation_date in late 2024;
    # selecting by column position keeps the parser resilient to header renames.
    date_col = raw_df.columns[0]
    val_col = raw_df.columns[1]
    df = pd.DataFrame(
        {
            "date": pd.to_datetime(raw_df[date_col], errors="coerce"),
            "value": pd.to_numeric(raw_df[val_col], errors="coerce"),
            "series_id": series_id,
        }
    )
    return df.dropna(subset=["date", "value"]).sort_values("date").reset_index(drop=True)


def fetch_fred_series(series_id: str, refresh: bool = False) -> pd.DataFrame:
    """Fetch a single FRED series with local Parquet disk caching."""
    ensure_directories()
    FRED_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_path = FRED_CACHE_DIR / f"{series_id}.parquet"

    if cache_path.exists() and not refresh:
        LOGGER.debug("Loaded FRED series %s from cache (%s)", series_id, cache_path)
        return pd.read_parquet(cache_path)

    api_key = get_fred_api_key()
    if api_key:
        LOGGER.info("Fetching FRED series %s via official JSON API", series_id)
        try:
            df = _download_via_api(series_id, api_key)
        except Exception as exc:
            LOGGER.warning(
                "FRED JSON API failed for %s (%s); falling back to public CSV endpoint",
                series_id,
                exc,
            )
            df = _download_via_public_csv(series_id)
    else:
        LOGGER.info("Fetching FRED series %s via public fredgraph.csv endpoint", series_id)
        df = _download_via_public_csv(series_id)

    df.to_parquet(cache_path, index=False)
    LOGGER.info(
        "Cached FRED %s: %d rows (%s to %s)",
        series_id,
        len(df),
        df["date"].min().strftime("%Y-%m-%d") if not df.empty else "N/A",
        df["date"].max().strftime("%Y-%m-%d") if not df.empty else "N/A",
    )
    return df


def extract_all_fred(refresh: bool = False) -> dict[str, pd.DataFrame]:
    """Extract all liquidity, macro, and FX series defined in config/series_registry.yaml."""
    registry = load_series_registry()
    results: dict[str, pd.DataFrame] = {}

    series_ids: list[str] = []
    for item in registry["fred_liquidity_series"]:
        series_ids.append(item["series_id"])
    for item in registry["fred_macro_series"]:
        series_ids.append(item["series_id"])
    for region_cfg in registry["regions"].values():
        fx_id = region_cfg["fx"].get("series_id")
        if fx_id:
            series_ids.append(fx_id)

    # Deduplicate while preserving registry order.
    unique_ids = list(dict.fromkeys(series_ids))
    failures: dict[str, str] = {}

    for series_id in unique_ids:
        try:
            results[series_id] = fetch_fred_series(series_id, refresh=refresh)
        except Exception as exc:
            LOGGER.error("Failed to fetch FRED series %s: %s", series_id, exc)
            failures[series_id] = str(exc)

    if failures:
        LOGGER.warning("FRED extraction completed with %d failures: %s", len(failures), failures)
    else:
        LOGGER.info("FRED extraction succeeded for all %d registered series.", len(results))

    return results


def summarize_fred_cache() -> pd.DataFrame:
    """Return a diagnostic summary table of all cached FRED series."""
    rows: list[dict[str, Any]] = []
    if not FRED_CACHE_DIR.exists():
        return pd.DataFrame()
    for path in sorted(FRED_CACHE_DIR.glob("*.parquet")):
        df = pd.read_parquet(path)
        rows.append(
            {
                "series_id": path.stem,
                "rows": len(df),
                "min_date": df["date"].min() if not df.empty else pd.NaT,
                "max_date": df["date"].max() if not df.empty else pd.NaT,
                "latest_value": float(df["value"].iloc[-1]) if not df.empty else None,
            }
        )
    return pd.DataFrame(rows)


if __name__ == "__main__":
    from src.config_loader import configure_logging

    configure_logging()
    extract_all_fred(refresh=False)
    print(summarize_fred_cache().to_string(index=False))
