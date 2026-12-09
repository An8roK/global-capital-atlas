# Global Liquidity & Historical Capital Allocation Observatory

[![Live Power BI Dashboard](https://img.shields.io/badge/Power%20BI-Live%20Interactive%20Dashboard-F2C811?logo=powerbi&logoColor=black)](https://app.powerbi.com/view?r=eyJrIjoiNDUxODY5YWMtOTZiMy00ZTJkLWIyMzItZTYyNzE5NWJjNjJmIiwidCI6ImE3Mzc4Zjk2LTExZjUtNDQwMC04NWI3LTg4MjAzNmEwN2E4NiJ9)

> **Explore the Live Interactive Report:** [Open Global Liquidity & Historical Capital Allocation Observatory in Power BI](https://app.powerbi.com/view?r=eyJrIjoiNDUxODY5YWMtOTZiMy00ZTJkLWIyMzItZTYyNzE5NWJjNjJmIiwidCI6ImE3Mzc4Zjk2LTExZjUtNDQwMC04NWI3LTg4MjAzNmEwN2E4NiJ9)

An end-to-end **Python + DuckDB + Power BI** analytical backend tracking:
1. **Global Liquidity History** across monetary tiers (`M0_CB`, `M1`, `M2`, `M3 / Broad Money`) and 6 core economies (**US, Euro Area, Japan, China, UK, India**) in both local currency and FX-normalized USD.
2. **200+ Years of Capital Allocation** uniting a curated **1800–1925** multi-century economic history benchmark with **1926–Present** monthly Kenneth French 49-Industry US market capitalizations and **1975–Present** World Bank regional equity market caps.
3. **Liquidity-Skew / Cantillon Analytics** quantifying where newly printed money flows during macro regimes (e.g., 2008 GFC / QE, 2020–2021 COVID stimulus, 2022–2023 QT) versus the enduring low-volatility stability of the **Buffett Anchor (`Consumer Staples`)**.

---

## Dashboard Preview

### 1. Global Liquidity Observatory
Tracks multi-tier global money supply (`M0/CB`, `M1`, `M2`, `M3`) across 6 economies (`$105.5T` global broad liquidity), YoY monetary impulse, and M2/M0 & M3/M1 money multiplier dynamics.

![Page 1: Global Liquidity Observatory](docs/screenshots/page1_global_liquidity.png)

### 2. 200-Year Capital Rotation & The Buffett Anchor
Maps 1800–Present equity Share of the Pie with **Consumer Staples** anchored along the emerald bottom baseline alongside M2-deflated capital growth indices (Base 100, 1959–Present).

![Page 2: 200-Year Capital Rotation & The Buffett Anchor](docs/screenshots/page2_capital_rotation.jpg)

### 3. Liquidity Shocks & Cantillon Attribution
Quantifies sector share gained/lost (`delta_share_bps`), 36-month rolling liquidity betas vs. sector market-cap growth, and full regime attribution details during liquidity shocks such as COVID-19 (2020–2021).

![Page 3: Liquidity Shocks & Cantillon Attribution](docs/screenshots/page3_cantillon_attribution.png)

### 4. Regional Deep-Dive: Global Liquidity vs. Equity Capital
Compares each economy's `% of Global Broad Money (M3)` side-by-side with its `% of Global Equity Market Cap` (`$105.2T` M3 vs. `$111.3T` equity across all 6 economies) and the resulting equity-vs-liquidity share gap in basis points.

![Page 4: Regional Deep-Dive](docs/screenshots/page4_regional_deepdive.png)

---

## Repository Structure

```text
├── config/
│   ├── series_registry.yaml       # Single source of truth for FRED, World Bank, Ken French & FX
│   └── regimes.yaml               # Historical liquidity/macro regimes (1800–Present)
├── data/
│   ├── seed/                      # Curated 1800–1925 historical benchmark CSV (flagged)
│   ├── raw/                       # Cached raw API/zip downloads (gitignored)
│   └── gold/                      # Power BI Star Schema tables (Parquet + CSV)
├── src/
│   ├── config_loader.py           # Paths, YAML loaders, .env handling, HTTP retry session
│   ├── extract/
│   │   ├── fred_extractor.py      # FRED liquidity tiers, CB assets, CPI, FEDFUNDS, FX
│   │   ├── worldbank_extractor.py # World Bank Broad Money, FX backfill, Equity Market Cap
│   │   ├── ken_french_extractor.py# 49-Industry & 12-Industry firm counts + avg firm size
│   │   └── regional_equity.py     # Regional equity market cap & global equity shares
│   ├── transform/
│   │   ├── build_liquidity.py     # FX normalization, ratio-linked WB M3 extension, break flags
│   │   ├── build_allocation.py    # 8-bucket macro rollup, Share of Pie %, M2/CPI deflators
│   │   ├── build_cantillon.py     # Regime flow attribution & 36M rolling liquidity betas
│   │   └── build_star_schema.py   # Compiles DuckDB warehouse + exports Gold Parquet/CSV
│   └── validate/
│       └── data_checks.py         # Pytest domain integrity suite
├── powerbi/
│   ├── LiquidityObservatory/      # Openable PBIP project (TMDL Semantic Model + PBIR Report)
│   ├── build_pbip.py              # Programmatic PBIP/TMDL/PBIR generator
│   ├── dax_measures.dax           # Production DAX measure library (3 display folders)
│   └── dashboard_blueprint.md     # Star Schema relationships & 4-page Power BI wireframes
├── .github/workflows/
│   └── refresh_data.yml           # Monthly FRED/WB/Ken French refresh & validation action
├── docs/
│   ├── ARCHITECTURE.md
│   ├── entra_deployment.md        # Entra ID publishing, Fabric Git sync & zero-gateway refresh
│   └── screenshots/               # Power BI 4-page dashboard preview images
├── main.py                        # CLI orchestrator (--refresh, --export, --validate)
├── requirements.txt
├── .env.example
└── README.md
```

---

## Quick Start

### 1. Environment Setup
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 2. Configure API Key (Optional but Recommended)
Copy `.env.example` to `.env` and add a free [FRED API key](https://fred.stlouisfed.org/docs/api/api_key.html):
```powershell
Copy-Item .env.example .env
# Edit .env and set FRED_API_KEY=...
```
> If `FRED_API_KEY` is omitted, `fred_extractor.py` automatically falls back to FRED's public `fredgraph.csv` endpoint. World Bank and Kenneth French require no API keys.

### 3. Run the ETL Pipeline & Validation Suite
```powershell
# Full refresh from live APIs, build DuckDB, export Gold Parquet+CSV, and run pytest checks
python main.py --refresh --export --validate

# Fast rebuild from local data/raw/ cache + validation
python main.py --export --validate

# Run data integrity tests only
python main.py --validate-only
```

---

## Gold Layer Star Schema (`data/gold/` & `data/observatory.duckdb`)

| Table | Role | Description |
|---|---|---|
| `dim_date` | Dimension | Unified 1800–Present date spine (`date_key` YYYYMMDD) annotated with `regime_name` & `regime_type` |
| `dim_region` | Dimension | 6 core economies (`US`, `EZ`, `JP`, `CN`, `UK`, `IN`) with currency codes and `DM`/`EM` bloc |
| `dim_liquidity_tier` | Dimension | Ordered monetary hierarchy (`M0_CB`, `M1`, `M2`, `M3`) with `sort_order` |
| `dim_sector` | Dimension | All 49 Ken French industries + historical anchors mapped to 8 timeless macro sectors (`is_buffett_anchor` on `Consumer Staples`) |
| `fact_liquidity` | Fact | Monthly liquidity in local & USD billions, YoY growth, global tier share %, and May 2020 US M1 break flags |
| `fact_capital_allocation` | Fact | Market cap, Share of Pie %, M2-deflated & CPI-deflated indices tagged by `source_type` (`historical_benchmark`, `ken_french_live`, `worldbank_regional_mcap`) |
| `fact_cantillon_attribution` | Fact | Pre-aggregated regime flow attribution (`delta_share_bps`, `excess_over_m2_pct`, `rolling_liquidity_beta`) |

---

## Opening & Deploying in Power BI (PBIP / Entra ID)

### Option A: Open the Ready-Made Power BI Project (Recommended)
1. Ensure **PBIP**, **TMDL**, and **PBIR** are enabled in Power BI Desktop (**Options → Preview features**).
2. Double-click [LiquidityObservatory.pbip](powerbi/LiquidityObservatory/LiquidityObservatory.pbip).
3. To switch from local development to **zero-gateway cloud refresh** in Entra ID / Power BI Service, change the `DataSourceBaseUrl` parameter to `https://raw.githubusercontent.com/<user>/<repo>/main/data/gold`.
4. See [docs/entra_deployment.md](docs/entra_deployment.md) for full Entra ID publishing, Microsoft Fabric Git integration, and monthly GitHub Actions automation instructions.

### Option B: Build from Scratch Using Gold Exports
1. Open **Power BI Desktop** → **Home → Get data → Parquet** (or **Text/CSV**) and load all 7 files in `data/gold/`.
2. Configure relationships, sort-by columns, and DAX measures using [powerbi/dax_measures.dax](powerbi/dax_measures.dax) and [powerbi/dashboard_blueprint.md](powerbi/dashboard_blueprint.md).

---

## Data Caveats & Methodology Notes
- **May 2020 US M1 Break:** The Federal Reserve amended Regulation D in May 2020, reclassifying savings deposits into M1 (`M1SL`). `fact_liquidity` flags `20200531` with `is_definition_break = TRUE` and `break_note` so Power BI can annotate or filter the jump.
- **OECD FRED Cutoffs & World Bank Broad Money Extension:** OECD MEI series on FRED (`MABMM301*`) stop around Nov 2023 (and Dec 2018 for CN/IN). Rather than using discontinued IMF `MYAGM*` series, `build_liquidity.py` extends `M3` using ratio-linked World Bank Broad Money (`FM.LBL.BMNY.CN`) so multi-region time series remain continuous without artificial splice jumps.
- **World Bank Regional Equity Reporting:** `CM.MKT.LCAP.CD` reports continuously through 2025 for US, China, Japan, and India, while WFE/World Bank reporting lags for UK (through 2022) and Euro Area aggregate (through 2018).
