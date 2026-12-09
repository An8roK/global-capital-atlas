"""Programmatic World Bank REST API extractor for regional broad money, FX, and equity market cap.

Supplements OECD/FRED series so every tracked region has continuous Broad Money
and Equity Market Capitalization coverage through the latest available period,
without relying on discontinued IMF MYAGM* series.
"""

from __future__ import annotations

import logging
from typing import Any

import pandas as pd

from src.config_loader import (
    RAW_DIR,
    build_retry_session,
    ensure_directories,
    load_series_registry,
)

LOGGER = logging.getLogger(__name__)
WB_CACHE_DIR = RAW_DIR / "worldbank"


def fetch_worldbank_indicator(
    indicator_code: str,
    iso3_codes: list[str],
    start_year: int = 1960,
    end_year: int = 2030,
    refresh: bool = False,
) -> pd.DataFrame:
    """Fetch a World Bank indicator across multiple countries with pagination and local caching."""
    ensure_directories()
    WB_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    safe_name = indicator_code.replace(".", "_")
    cache_path = WB_CACHE_DIR / f"{safe_name}.parquet"

    if cache_path.exists() and not refresh:
        LOGGER.debug("Loaded World Bank indicator %s from cache", indicator_code)
        return pd.read_parquet(cache_path)

    registry = load_series_registry()
    base_url = registry["worldbank"]["base_url"].rstrip("/")
    countries = ";".join(sorted(set(iso3_codes)))
    url = f"{base_url}/country/{countries}/indicator/{indicator_code}"

    session = build_retry_session()
    records: list[dict[str, Any]] = []
    page = 1
    total_pages = 1

    LOGGER.info("Fetching World Bank indicator %s for %d economies", indicator_code, len(set(iso3_codes)))
    while page <= total_pages:
        resp = session.get(
            url,
            params={
                "format": "json",
                "per_page": 20000,
                "date": f"{start_year}:{end_year}",
                "page": page,
            },
            timeout=45,
        )
        resp.raise_for_status()
        payload = resp.json()
        if not isinstance(payload, list) or len(payload) < 2 or payload[1] is None:
            break
        meta = payload[0]
        total_pages = int(meta.get("pages", 1))
        for item in payload[1]:
            if item.get("value") is None:
                continue
            records.append(
                {
                    "iso3": item.get("countryiso3code") or item.get("country", {}).get("id"),
                    "country_name": item.get("country", {}).get("value"),
                    "indicator_code": indicator_code,
                    "year": int(item["date"]),
                    "value": float(item["value"]),
                }
            )
        page += 1

    df = pd.DataFrame(records)
    if df.empty:
        df = pd.DataFrame(columns=["iso3", "country_name", "indicator_code", "year", "value"])
    else:
        df = df.sort_values(["iso3", "year"]).reset_index(drop=True)

    df.to_parquet(cache_path, index=False)
    LOGGER.info(
        "Cached World Bank %s: %d rows (%s to %s)",
        indicator_code,
        len(df),
        int(df["year"].min()) if not df.empty else "N/A",
        int(df["year"].max()) if not df.empty else "N/A",
    )
    return df


def extract_all_worldbank(refresh: bool = False) -> dict[str, pd.DataFrame]:
    """Fetch all registered World Bank indicators for our 6 core regions + Eurozone members."""
    registry = load_series_registry()
    core_iso3 = [cfg["worldbank_iso3"] for cfg in registry["regions"].values()]
    ez_members = registry["worldbank"].get("eurozone_member_iso3", [])
    all_iso3 = list(dict.fromkeys(core_iso3 + ez_members))

    results: dict[str, pd.DataFrame] = {}
    for key, ind_cfg in registry["worldbank"]["indicators"].items():
        code = ind_cfg["code"]
        results[key] = fetch_worldbank_indicator(code, all_iso3, refresh=refresh)

    return results


if __name__ == "__main__":
    from src.config_loader import configure_logging

    configure_logging()
    data = extract_all_worldbank(refresh=False)
    for key, df in data.items():
        print(f"{key}: {len(df)} rows | economies={sorted(df['iso3'].unique().tolist())}")
