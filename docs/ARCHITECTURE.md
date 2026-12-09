# Project Architecture

## Overview
The **Global Liquidity & Historical Capital Allocation Observatory** is a reproducible Python + DuckDB analytical pipeline feeding a Power BI Star Schema. It tracks multi-tier global money supply (`M0_CB`, `M1`, `M2`, `M3`) across 6 major economies (`US`, `EZ`, `JP`, `CN`, `UK`, `IN`), 200+ years of equity sector capital rotation (1800–Present), and regime-level Cantillon liquidity flow attribution.

## Tech Stack & Dependencies
- **Language / Runtime:** Python 3.11+ (tested on Python 3.12)
- **Database / Storage:** DuckDB (`data/observatory.duckdb`) + Power BI Gold Parquet & CSV exports (`data/gold/`)
- **Key Libraries:** `duckdb`, `pandas`, `numpy`, `pyarrow`, `requests`, `PyYAML`, `python-dotenv`, `pytest`
- **BI Layer:** Power BI Desktop Star Schema + DAX measure library (`powerbi/dax_measures.dax`)

## Directory Layout
- `config/` — Single-source-of-truth registries (`series_registry.yaml`, `regimes.yaml`)
- `data/seed/` — Curated 1800–1925 decadal historical equity weight benchmarks (Dimson-Marsh-Staunton / Sylla-Wright)
- `data/raw/` — Gitignored local Parquet/ZIP cache of FRED, World Bank, and Kenneth French downloads
- `data/gold/` — Exported Power BI Star Schema tables (`.parquet` and `.csv`)
- `src/extract/` — Resilient programmatic extractors with retry/backoff and local caching
- `src/transform/` — FX normalization, M2/CPI deflation, Cantillon attribution, and DuckDB Star Schema compilation
- `src/validate/` — Automated `pytest` domain assertions (`data_checks.py`)
- `powerbi/` — DAX measure definitions and 4-page dashboard blueprint
- `main.py` — Unified CLI orchestrator (`--refresh`, `--export`, `--validate`, `--validate-only`)

## Key Conventions & Decisions
1. **Explicit FX Quote Direction:** Every non-US currency declares `quote_direction` (`usd_per_foreign` vs. `foreign_per_usd`) in `config/series_registry.yaml` and is guarded by automated FX-range sanity tests in `src/validate/data_checks.py`.
2. **No Discontinued IMF `MYAGM*` Series:** International narrow/broad money relies on OECD FRED series (`MANMM101*`, `MABMM301*`) extended via ratio-linked World Bank Broad Money (`FM.LBL.BMNY.CN`) so there are no discontinued series or artificial splice jumps.
3. **May 2020 US M1 Break Flagging:** The Fed's Regulation D savings-deposit reclassification (`2020-05-31`) is explicitly flagged (`is_definition_break = True`, `break_note`) in `fact_liquidity`.
4. **Source-Tagged Allocation Horizons:** `fact_capital_allocation` separates `historical_benchmark` (1800–1925), `ken_french_live` (1926–Present US 49-industry), and `worldbank_regional_mcap` (1975–Present 6-region totals) via `source_type` to prevent cross-grain double-counting.
5. **Semi-Additive DAX Measures:** Monetary stocks and market capitalizations are evaluated at the latest `date_key` within the filter context rather than summed over time.
