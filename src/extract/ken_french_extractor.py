"""Programmatic Kenneth French Data Library extractor (49-Industry & 12-Industry Portfolios).

Downloads and parses the official CSV zip archives from Dartmouth's Kenneth French
Data Library, specifically extracting:
  - Number of Firms in Portfolios (monthly)
  - Average Firm Size (monthly, reported in Millions of USD)
and computing implied monthly sector market capitalization (num_firms * avg_firm_size).
"""

from __future__ import annotations

import io
import logging
import re
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd

from src.config_loader import (
    RAW_DIR,
    build_retry_session,
    ensure_directories,
    load_series_registry,
)

LOGGER = logging.getLogger(__name__)
KF_CACHE_DIR = RAW_DIR / "ken_french"
MONTHLY_DATE_RE = re.compile(r"^\s*(\d{6})\s*$")


def _download_zip(url: str, dest_path: Path, refresh: bool = False) -> Path:
    """Download a Ken French CSV zip file to local disk cache."""
    ensure_directories()
    KF_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    if dest_path.exists() and not refresh:
        LOGGER.debug("Using cached Ken French zip: %s", dest_path)
        return dest_path

    LOGGER.info("Downloading Ken French archive: %s", url)
    session = build_retry_session()
    resp = session.get(url, timeout=60)
    resp.raise_for_status()
    dest_path.write_bytes(resp.content)
    return dest_path


def _extract_named_monthly_section(lines: list[str], section_marker: str) -> pd.DataFrame:
    """Locate and parse a specific monthly table inside a multi-section Ken French CSV.

    Ken French industry portfolio CSVs stack multiple tables separated by free-text
    title lines (e.g., 'Number of Firms in Portfolios', 'Average Firm Size'). Each
    section has a header line followed by YYYYMM rows until the next blank or non-date line.
    """
    marker_lower = section_marker.lower()
    start_idx: int | None = None
    for idx, line in enumerate(lines):
        if marker_lower in line.lower():
            start_idx = idx
            break

    if start_idx is None:
        raise ValueError(f"Could not find section '{section_marker}' in Ken French CSV")

    # Find the header row (first non-empty row after the section title containing commas).
    header_idx: int | None = None
    for idx in range(start_idx + 1, min(start_idx + 10, len(lines))):
        candidate = lines[idx].strip()
        if candidate and "," in candidate:
            header_idx = idx
            break

    if header_idx is None:
        raise ValueError(f"Header row missing after section '{section_marker}'")

    raw_headers = [col.strip() for col in lines[header_idx].split(",")]
    # First column is the blank YYYYMM index column.
    columns = ["yyyymm"] + raw_headers[1:]

    data_rows: list[list[str]] = []
    for idx in range(header_idx + 1, len(lines)):
        line = lines[idx].strip()
        if not line:
            if data_rows:
                break
            continue
        parts = [p.strip() for p in line.split(",")]
        if not MONTHLY_DATE_RE.match(parts[0]):
            if data_rows:
                break
            continue
        data_rows.append(parts[: len(columns)])

    if not data_rows:
        raise ValueError(f"No monthly rows parsed for section '{section_marker}'")

    df = pd.DataFrame(data_rows, columns=columns)
    # Convert YYYYMM to month-end Timestamp to align with FRED monthly reporting.
    df["date"] = pd.to_datetime(df["yyyymm"], format="%Y%m") + pd.offsets.MonthEnd(0)
    df = df.drop(columns=["yyyymm"])

    industry_cols = [c for c in df.columns if c != "date"]
    for col in industry_cols:
        vals = pd.to_numeric(df[col], errors="coerce")
        # Ken French encodes missing observations as -99.99 or -999.
        vals = vals.where(vals > -90.0, np.nan)
        df[col] = vals

    return df[["date"] + industry_cols].sort_values("date").reset_index(drop=True)


def parse_industry_portfolio_zip(
    zip_path: Path,
    portfolio_set: str,
) -> pd.DataFrame:
    """Parse firm counts & average firm sizes from a Ken French zip into tidy long format."""
    with zipfile.ZipFile(zip_path, "r") as zf:
        csv_names = [n for n in zf.namelist() if n.lower().endswith(".csv")]
        if not csv_names:
            raise ValueError(f"No CSV file found inside {zip_path}")
        raw_text = zf.read(csv_names[0]).decode("latin-1")

    lines = raw_text.splitlines()
    num_firms_df = _extract_named_monthly_section(lines, "Number of Firms in Portfolios")
    avg_size_df = _extract_named_monthly_section(lines, "Average Firm Size")

    firms_long = num_firms_df.melt(
        id_vars=["date"],
        var_name="raw_industry_code",
        value_name="num_firms",
    )
    size_long = avg_size_df.melt(
        id_vars=["date"],
        var_name="raw_industry_code",
        value_name="avg_firm_size_usd_mn",
    )

    merged = firms_long.merge(size_long, on=["date", "raw_industry_code"], how="inner")
    # Negative or zero firm counts / sizes indicate empty portfolios in early decades (e.g. Softw in 1926).
    valid_mask = (merged["num_firms"] > 0) & (merged["avg_firm_size_usd_mn"] > 0)
    merged["market_cap_usd_mn"] = np.where(
        valid_mask,
        merged["num_firms"] * merged["avg_firm_size_usd_mn"],
        0.0,
    )
    merged["market_cap_usd_bn"] = merged["market_cap_usd_mn"] / 1000.0
    merged["portfolio_set"] = portfolio_set
    return merged.sort_values(["date", "raw_industry_code"]).reset_index(drop=True)


def extract_ken_french(refresh: bool = False) -> dict[str, pd.DataFrame]:
    """Download, parse, and cache both 49-Industry and 12-Industry Ken French datasets."""
    registry = load_series_registry()
    kf_cfg = registry["ken_french"]
    results: dict[str, pd.DataFrame] = {}

    targets = {
        "49_industry": (kf_cfg["portfolios_49_url"], "49_Industry_Portfolios_CSV.zip"),
        "12_industry": (kf_cfg["portfolios_12_url"], "12_Industry_Portfolios_CSV.zip"),
    }

    for key, (url, filename) in targets.items():
        parquet_path = KF_CACHE_DIR / f"ken_french_{key}.parquet"
        if parquet_path.exists() and not refresh:
            LOGGER.debug("Loaded parsed Ken French %s from cache", key)
            results[key] = pd.read_parquet(parquet_path)
            continue

        zip_path = _download_zip(url, KF_CACHE_DIR / filename, refresh=refresh)
        df = parse_industry_portfolio_zip(zip_path, portfolio_set=key)
        df.to_parquet(parquet_path, index=False)
        LOGGER.info(
            "Cached Ken French %s: %d rows, %d industries (%s to %s)",
            key,
            len(df),
            df["raw_industry_code"].nunique(),
            df["date"].min().strftime("%Y-%m-%d"),
            df["date"].max().strftime("%Y-%m-%d"),
        )
        results[key] = df

    return results


if __name__ == "__main__":
    from src.config_loader import configure_logging

    configure_logging()
    datasets = extract_ken_french(refresh=False)
    for name, df in datasets.items():
        latest = df["date"].max()
        latest_mcap = df.loc[df["date"] == latest, "market_cap_usd_bn"].sum()
        print(
            f"{name}: industries={sorted(df['raw_industry_code'].unique().tolist())}\n"
            f"  date_range={df['date'].min().date()}..{latest.date()}, latest_total_mcap=${latest_mcap:,.1f}B"
        )
