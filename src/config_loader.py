"""Shared path management, YAML config loaders, and resilient HTTP helpers."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

import requests
import yaml
from dotenv import load_dotenv
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = PROJECT_ROOT / "config"
DATA_DIR = PROJECT_ROOT / "data"
SEED_DIR = DATA_DIR / "seed"
RAW_DIR = DATA_DIR / "raw"
GOLD_DIR = DATA_DIR / "gold"
DUCKDB_PATH = DATA_DIR / "observatory.duckdb"

# Load local .env if present without overwriting existing environment variables.
load_dotenv(PROJECT_ROOT / ".env", override=False)


def configure_logging(level: int = logging.INFO) -> None:
    """Configure consistent structured logging across CLI and modules."""
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def ensure_directories() -> None:
    """Ensure raw, seed, and gold data directories exist."""
    for directory in (SEED_DIR, RAW_DIR, GOLD_DIR):
        directory.mkdir(parents=True, exist_ok=True)


def load_series_registry() -> dict[str, Any]:
    """Load the single-source-of-truth series registry YAML."""
    with (CONFIG_DIR / "series_registry.yaml").open("r", encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def load_regimes() -> list[dict[str, Any]]:
    """Load historical liquidity and macroeconomic regime definitions."""
    with (CONFIG_DIR / "regimes.yaml").open("r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle)
    return data["regimes"]


def get_fred_api_key() -> str | None:
    """Return FRED_API_KEY from environment if configured (ignoring placeholder values)."""
    key = os.getenv("FRED_API_KEY", "").strip()
    if not key or key.lower().startswith("your_"):
        return None
    return key


def build_retry_session(
    total_retries: int = 4,
    backoff_factor: float = 1.0,
) -> requests.Session:
    """Build a requests Session with exponential backoff for transient API errors."""
    retry = Retry(
        total=total_retries,
        read=total_retries,
        connect=total_retries,
        status_forcelist=(429, 500, 502, 503, 504),
        backoff_factor=backoff_factor,
        allowed_methods=("GET",),
    )
    adapter = HTTPAdapter(max_retries=retry)
    session = requests.Session()
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers.update(
        {
            "User-Agent": "GlobalCapitalAtlas/1.0 (Analytical Research Pipeline)",
        }
    )
    return session
