"""Automated pytest data quality & domain integrity suite for the Gold Star Schema.

Run directly via:
    pytest src/validate/data_checks.py -v
or through the CLI:
    python main.py --validate-only
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
import pytest
from jsonschema import Draft7Validator
from referencing import Registry, Resource

from src.config_loader import DUCKDB_PATH, GOLD_DIR, PROJECT_ROOT

STAR_SCHEMA_TABLES = [
    "dim_date",
    "dim_region",
    "dim_liquidity_tier",
    "dim_sector",
    "fact_liquidity",
    "fact_capital_allocation",
    "fact_cantillon_attribution",
]


@pytest.fixture(scope="module")
def con() -> duckdb.DuckDBPyConnection:
    assert DUCKDB_PATH.exists(), f"DuckDB warehouse missing at {DUCKDB_PATH}; run `python main.py` first."
    conn = duckdb.connect(str(DUCKDB_PATH), read_only=True)
    yield conn
    conn.close()


def test_gold_files_and_duckdb_parity(con: duckdb.DuckDBPyConnection) -> None:
    """Every Star Schema table must exist in DuckDB, Parquet, and CSV with identical row counts."""
    for table in STAR_SCHEMA_TABLES:
        pq_path = GOLD_DIR / f"{table}.parquet"
        csv_path = GOLD_DIR / f"{table}.csv"
        assert pq_path.exists(), f"Missing Parquet export: {pq_path}"
        assert csv_path.exists(), f"Missing CSV export: {csv_path}"

        db_count = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        pq_count = len(pd.read_parquet(pq_path))
        csv_count = len(pd.read_csv(csv_path, keep_default_na=False))
        assert db_count > 0, f"Table {table} is empty"
        assert db_count == pq_count == csv_count, (
            f"Row count mismatch for {table}: duckdb={db_count}, parquet={pq_count}, csv={csv_count}"
        )


def test_dimension_primary_keys_unique(con: duckdb.DuckDBPyConnection) -> None:
    """Dimension keys must be strictly unique and non-null for 1-to-many Power BI relationships."""
    pk_checks = [
        ("dim_date", "date_key"),
        ("dim_region", "region_code"),
        ("dim_liquidity_tier", "tier_code"),
        ("dim_sector", "sector_id"),
    ]
    for table, key in pk_checks:
        total, distinct, nulls = con.execute(
            f"SELECT COUNT(*), COUNT(DISTINCT {key}), SUM(CASE WHEN {key} IS NULL THEN 1 ELSE 0 END) FROM {table}"
        ).fetchone()
        assert nulls == 0, f"{table}.{key} contains NULLs"
        assert total == distinct, f"{table}.{key} has duplicate keys ({total} vs {distinct})"


def test_fact_grain_uniqueness(con: duckdb.DuckDBPyConnection) -> None:
    """Fact tables must have zero duplicate rows at their declared analytical grain."""
    liq_dupes = con.execute(
        """
        SELECT COUNT(*) FROM (
            SELECT date_key, region_code, tier_code, COUNT(*) AS c
            FROM fact_liquidity
            GROUP BY 1, 2, 3
            HAVING c > 1
        )
        """
    ).fetchone()[0]
    assert liq_dupes == 0, f"Found {liq_dupes} duplicate keys in fact_liquidity"

    alloc_dupes = con.execute(
        """
        SELECT COUNT(*) FROM (
            SELECT date_key, region_code, sector_id, source_type, COUNT(*) AS c
            FROM fact_capital_allocation
            GROUP BY 1, 2, 3, 4
            HAVING c > 1
        )
        """
    ).fetchone()[0]
    assert alloc_dupes == 0, f"Found {alloc_dupes} duplicate keys in fact_capital_allocation"


def test_referential_integrity_and_date_spine(con: duckdb.DuckDBPyConnection) -> None:
    """All foreign keys in fact tables must resolve cleanly in dimension tables."""
    fk_queries = {
        "fact_liquidity -> dim_date": (
            "SELECT COUNT(*) FROM fact_liquidity f LEFT JOIN dim_date d ON f.date_key = d.date_key WHERE d.date_key IS NULL"
        ),
        "fact_liquidity -> dim_region": (
            "SELECT COUNT(*) FROM fact_liquidity f LEFT JOIN dim_region r ON f.region_code = r.region_code WHERE r.region_code IS NULL"
        ),
        "fact_liquidity -> dim_liquidity_tier": (
            "SELECT COUNT(*) FROM fact_liquidity f LEFT JOIN dim_liquidity_tier t ON f.tier_code = t.tier_code WHERE t.tier_code IS NULL"
        ),
        "fact_capital_allocation -> dim_date": (
            "SELECT COUNT(*) FROM fact_capital_allocation f LEFT JOIN dim_date d ON f.date_key = d.date_key WHERE d.date_key IS NULL"
        ),
        "fact_capital_allocation -> dim_region": (
            "SELECT COUNT(*) FROM fact_capital_allocation f LEFT JOIN dim_region r ON f.region_code = r.region_code WHERE r.region_code IS NULL"
        ),
        "fact_capital_allocation -> dim_sector": (
            "SELECT COUNT(*) FROM fact_capital_allocation f LEFT JOIN dim_sector s ON f.sector_id = s.sector_id WHERE s.sector_id IS NULL"
        ),
        "fact_cantillon_attribution -> dim_region": (
            "SELECT COUNT(*) FROM fact_cantillon_attribution f LEFT JOIN dim_region r ON f.region_code = r.region_code WHERE r.region_code IS NULL"
        ),
        "fact_cantillon_attribution.start_date_key -> dim_date": (
            "SELECT COUNT(*) FROM fact_cantillon_attribution f LEFT JOIN dim_date d ON f.start_date_key = d.date_key WHERE d.date_key IS NULL"
        ),
        "fact_cantillon_attribution.end_date_key -> dim_date": (
            "SELECT COUNT(*) FROM fact_cantillon_attribution f LEFT JOIN dim_date d ON f.end_date_key = d.date_key WHERE d.date_key IS NULL"
        ),
    }
    for label, sql in fk_queries.items():
        orphans = con.execute(sql).fetchone()[0]
        assert orphans == 0, f"Referential integrity violation ({label}): {orphans} orphan rows"


def test_sector_shares_sum_to_100_percent(con: duckdb.DuckDBPyConnection) -> None:
    """Share of the Pie % must sum to 100.0% within every source horizon and period."""
    # Historical benchmark & Ken French live: per (source_type, date_key, region_code).
    bad_sector_slices = con.execute(
        """
        SELECT source_type, date_key, region_code, ROUND(SUM(share_of_pie_pct), 4) AS total_pct
        FROM fact_capital_allocation
        WHERE source_type IN ('historical_benchmark', 'ken_french_live')
        GROUP BY 1, 2, 3
        HAVING ABS(SUM(share_of_pie_pct) - 100.0) > 0.01
        """
    ).df()
    assert bad_sector_slices.empty, f"Sector shares did not sum to 100%:\n{bad_sector_slices.head()}"

    # World Bank regional equity: across reporting regions per date_key.
    bad_regional_slices = con.execute(
        """
        SELECT date_key, ROUND(SUM(share_of_pie_pct), 4) AS total_pct
        FROM fact_capital_allocation
        WHERE source_type LIKE 'worldbank_%'
        GROUP BY 1
        HAVING ABS(SUM(share_of_pie_pct) - 100.0) > 0.01
        """
    ).df()
    assert bad_regional_slices.empty, f"Regional equity shares did not sum to 100%:\n{bad_regional_slices.head()}"


def test_global_liquidity_tier_shares_sum_to_100_percent(con: duckdb.DuckDBPyConnection) -> None:
    """Global tier share % must sum to 100.0% for every (date_key, tier_code)."""
    bad_tiers = con.execute(
        """
        SELECT date_key, tier_code, ROUND(SUM(share_of_global_tier_pct), 4) AS total_pct
        FROM fact_liquidity
        GROUP BY 1, 2
        HAVING ABS(SUM(share_of_global_tier_pct) - 100.0) > 0.01
        """
    ).df()
    assert bad_tiers.empty, f"Liquidity tier shares did not sum to 100%:\n{bad_tiers.head()}"


def test_fx_conversion_sanity_no_inversion_bugs(con: duckdb.DuckDBPyConnection) -> None:
    """Verify implied USD/Local FX ratios stay within realistic economic bounds per currency."""
    bounds = {
        "US": (0.9999, 1.0001),
        "EZ": (0.75, 1.65),
        "UK": (1.00, 2.85),
        "JP": (0.0025, 0.015),  # ~67 to 400 JPY per USD
        "CN": (0.08, 0.70),     # ~1.4 to 12.5 CNY per USD
        "IN": (0.008, 0.25),    # ~4 to 125 INR per USD
    }
    fx_stats = con.execute(
        """
        SELECT
            region_code,
            MIN(amount_usd_bn / amount_local_bn) AS min_fx,
            MAX(amount_usd_bn / amount_local_bn) AS max_fx
        FROM fact_liquidity
        GROUP BY 1
        """
    ).df()

    assert set(fx_stats["region_code"]) == set(bounds.keys()), "Missing expected regions in fact_liquidity"
    for _, row in fx_stats.iterrows():
        rc = row["region_code"]
        lo, hi = bounds[rc]
        assert row["min_fx"] >= lo and row["max_fx"] <= hi, (
            f"Potential FX inversion bug for {rc}: implied usd_per_local range "
            f"[{row['min_fx']:.6f}, {row['max_fx']:.6f}] outside expected [{lo}, {hi}]"
        )


def test_liquidity_scale_magnitudes_realistic(con: duckdb.DuckDBPyConnection) -> None:
    """Verify latest USD liquidity levels are in realistic trillion-dollar ranges (catches unit bugs)."""
    latest = con.execute(
        """
        SELECT region_code, tier_code, ARG_MAX(amount_usd_bn, date_key) AS latest_usd_bn
        FROM fact_liquidity
        GROUP BY 1, 2
        """
    ).df()
    lookup = {(r["region_code"], r["tier_code"]): r["latest_usd_bn"] for _, r in latest.iterrows()}

    # US M2 (~$20T-$28T), US M0 (~$4T-$8T), EZ CB Assets (~$5T-$11T), JP CB Assets (~$3T-$8T)
    assert 18_000 <= lookup[("US", "M2")] <= 30_000, f"US M2 scale suspect: {lookup[('US', 'M2')]}"
    assert 4_000 <= lookup[("US", "M0_CB")] <= 9_000, f"US M0 scale suspect: {lookup[('US', 'M0_CB')]}"
    assert 4_000 <= lookup[("EZ", "M0_CB")] <= 12_000, f"EZ CB assets scale suspect: {lookup[('EZ', 'M0_CB')]}"
    assert 2_500 <= lookup[("JP", "M0_CB")] <= 9_000, f"JP CB assets scale suspect: {lookup[('JP', 'M0_CB')]}"
    assert 20_000 <= lookup[("CN", "M3")] <= 60_000, f"CN Broad Money scale suspect: {lookup[('CN', 'M3')]}"


def test_may_2020_us_m1_break_flagged_and_no_discontinued_myagm(con: duckdb.DuckDBPyConnection) -> None:
    """May 2020 US M1 structural break must be flagged and no discontinued MYAGM* series used."""
    row = con.execute(
        """
        SELECT is_definition_break, break_note
        FROM fact_liquidity
        WHERE region_code = 'US' AND tier_code = 'M1' AND date_key = 20200531
        """
    ).fetchone()
    assert row is not None, "Missing 2020-05-31 observation for US M1"
    assert row[0] is True, "May 2020 US M1 break is_definition_break must be True"
    assert "savings deposits" in row[1].lower(), "break_note should explain Reg D savings reclassification"

    myagm_count = con.execute(
        "SELECT COUNT(*) FROM fact_liquidity WHERE source_series_id LIKE 'MYAGM%'"
    ).fetchone()[0]
    assert myagm_count == 0, "Discontinued IMF MYAGM* FRED series must not be used"


def test_buffett_anchor_and_cantillon_zero_sum_deltas(con: duckdb.DuckDBPyConnection) -> None:
    """Consumer Staples must be the unique Buffett Anchor and Cantillon bps deltas must net to 0 per regime."""
    anchors = con.execute(
        "SELECT DISTINCT macro_sector FROM dim_sector WHERE is_buffett_anchor = TRUE"
    ).fetchall()
    assert [a[0] for a in anchors] == ["Consumer Staples"], f"Unexpected Buffett anchor sectors: {anchors}"

    kf49_count = con.execute(
        "SELECT COUNT(*) FROM dim_sector WHERE sector_id LIKE 'KF49_%'"
    ).fetchone()[0]
    assert kf49_count == 49, f"Expected all 49 Ken French industries in dim_sector, found {kf49_count}"

    # Within each regime, total share gained across all 8 macro sectors must equal share lost (sum ~ 0 bps).
    regime_sums = con.execute(
        """
        SELECT regime_name, region_code, ROUND(SUM(delta_share_bps), 2) AS net_bps
        FROM fact_cantillon_attribution
        GROUP BY 1, 2
        HAVING ABS(SUM(delta_share_bps)) > 1.0
        """
    ).df()
    assert regime_sums.empty, f"Cantillon regime share deltas do not sum to zero:\n{regime_sums}"

    covid_rows = con.execute(
        "SELECT COUNT(*) FROM fact_cantillon_attribution WHERE regime_name LIKE 'COVID-19%'"
    ).fetchone()[0]
    assert covid_rows == 8, f"Expected 8 macro sectors in COVID-19 regime attribution, found {covid_rows}"


# =============================================================================
# Power BI Project (PBIP / TMDL / PBIR) Structural & Semantic Integrity Tests
# =============================================================================

PBIP_ROOT = PROJECT_ROOT / "powerbi" / "LiquidityObservatory"
MODEL_ROOT = PBIP_ROOT / "LiquidityObservatory.SemanticModel"
REPORT_ROOT = PBIP_ROOT / "LiquidityObservatory.Report"


def _parse_tmdl_symbols() -> tuple[dict[str, set[str]], set[str]]:
    """Extract table columns and measure names defined in TMDL files for cross-checking PBIR bindings."""
    tables_dir = MODEL_ROOT / "definition" / "tables"
    table_cols: dict[str, set[str]] = {}
    measures: set[str] = set()

    for tmdl_path in tables_dir.glob("*.tmdl"):
        text = tmdl_path.read_text(encoding="utf-8")
        m_tbl = re.search(r"^table\s+(?:'([^']+)'|(\S+))", text, re.MULTILINE)
        assert m_tbl, f"Missing table header in {tmdl_path}"
        tname = m_tbl.group(1) or m_tbl.group(2)
        cols = set()
        for m_col in re.finditer(r"^\tcolumn\s+(?:'([^']+)'|([^\s=]+))", text, re.MULTILINE):
            cols.add(m_col.group(1) or m_col.group(2))
        table_cols[tname] = cols
        if tname == "_Measures":
            for m_meas in re.finditer(r"^\tmeasure\s+'([^']+)'\s*=", text, re.MULTILINE):
                measures.add(m_meas.group(1))
    return table_cols, measures


def test_pbip_required_files_and_valid_json() -> None:
    """All core PBIP, TMDL, PBIR, theme, and workflow artifacts must exist and parse cleanly."""
    required_files = [
        PBIP_ROOT / "LiquidityObservatory.pbip",
        MODEL_ROOT / ".platform",
        MODEL_ROOT / "definition.pbism",
        MODEL_ROOT / "definition" / "database.tmdl",
        MODEL_ROOT / "definition" / "model.tmdl",
        MODEL_ROOT / "definition" / "expressions.tmdl",
        MODEL_ROOT / "definition" / "relationships.tmdl",
        MODEL_ROOT / "definition" / "tables" / "_Measures.tmdl",
        REPORT_ROOT / ".platform",
        REPORT_ROOT / "definition.pbir",
        REPORT_ROOT / "definition" / "report.json",
        REPORT_ROOT / "definition" / "version.json",
        REPORT_ROOT / "definition" / "pages" / "pages.json",
        REPORT_ROOT / "StaticResources" / "SharedResources" / "BaseThemes" / "ObservatoryTheme.json",
        PROJECT_ROOT / ".github" / "workflows" / "refresh_data.yml",
        PROJECT_ROOT / "docs" / "entra_deployment.md",
    ]
    for path in required_files:
        assert path.exists(), f"Missing required PBIP/deployment artifact: {path}"

    # Verify every JSON/PBIP/PBIR/PBISM file under PBIP_ROOT parses as valid JSON.
    for path in PBIP_ROOT.rglob("*"):
        if path.is_file() and path.suffix.lower() in {".json", ".pbip", ".pbir", ".pbism"} or path.name == ".platform":
            parsed = json.loads(path.read_text(encoding="utf-8"))
            assert isinstance(parsed, dict), f"Invalid JSON object in {path}"

    # Verify cloud-ready static GitHub raw URL in expressions.tmdl (no File.Contents or custom loader function).
    expr_text = (MODEL_ROOT / "definition" / "expressions.tmdl").read_text(encoding="utf-8")
    assert "expression DataSourceBaseUrl =" in expr_text
    assert "https://raw.githubusercontent.com/An8roK/global-capital-atlas/main/data/gold" in expr_text
    assert "File.Contents" not in expr_text
    assert "fnLoadGoldCsv" not in expr_text
    assert "=>" not in expr_text

    # Verify all 7 Gold table partitions call static Web.Contents directly with literal base URL + RelativePath.
    for table in STAR_SCHEMA_TABLES:
        tmdl_text = (MODEL_ROOT / "definition" / "tables" / f"{table}.tmdl").read_text(encoding="utf-8")
        expected_call = (
            'Web.Contents("https://raw.githubusercontent.com/An8roK/global-capital-atlas/main/data/gold", '
            f'[RelativePath = "{table}.csv"])'
        )
        assert expected_call in tmdl_text, f"{table}.tmdl must call static Web.Contents with literal RelativePath"
        assert "File.Contents" not in tmdl_text, f"{table}.tmdl must not contain File.Contents"
        assert "fnLoadGoldCsv" not in tmdl_text, f"{table}.tmdl must not invoke custom loader function fnLoadGoldCsv"


def test_observatory_theme_institutional_palette() -> None:
    """Verify ObservatoryTheme.json sets off-white canvas, charcoal text, emerald Staples, and blue Tech."""
    theme_path = REPORT_ROOT / "StaticResources" / "SharedResources" / "BaseThemes" / "ObservatoryTheme.json"
    theme = json.loads(theme_path.read_text(encoding="utf-8"))
    assert theme["background"].upper() == "#F8FAFC"
    assert theme["foreground"].upper() == "#0F172A"
    assert theme["dataColors"][0].upper() == "#059669"  # Deep Emerald — Consumer Staples
    assert theme["dataColors"][1].upper() == "#2563EB"  # Electric Blue — Technology & Software


def test_pbir_pages_bindings_and_canvas_layout() -> None:
    """Every PBIR visual must bind to existing TMDL columns/measures and stay inside 1280x720 without overlaps."""
    table_cols, measures = _parse_tmdl_symbols()
    pages_meta = json.loads((REPORT_ROOT / "definition" / "pages" / "pages.json").read_text(encoding="utf-8"))
    expected_pages = [
        "page1_liquidity",
        "page2_capital_rotation",
        "page3_cantillon_shocks",
        "page4_regional_deepdive",
    ]
    assert pages_meta["pageOrder"] == expected_pages

    for page_id in expected_pages:
        page_dir = REPORT_ROOT / "definition" / "pages" / page_id
        page_cfg = json.loads((page_dir / "page.json").read_text(encoding="utf-8"))
        assert page_cfg["width"] == 1280 and page_cfg["height"] == 720

        visual_files = list((page_dir / "visuals").glob("*/visual.json"))
        assert len(visual_files) >= 5, f"Expected full visual set on {page_id}"

        boxes: list[tuple[str, int, int, int, int]] = []
        for vf in visual_files:
            v = json.loads(vf.read_text(encoding="utf-8"))
            pos = v["position"]
            x1, y1 = pos["x"], pos["y"]
            x2, y2 = x1 + pos["width"], y1 + pos["height"]
            assert 0 <= x1 < x2 <= 1280, f"Visual {v['name']} exceeds horizontal canvas on {page_id}"
            assert 0 <= y1 < y2 <= 720, f"Visual {v['name']} exceeds vertical canvas on {page_id}"
            boxes.append((v["name"], x1, y1, x2, y2))

            # Validate every Column / Measure projection resolves in the TMDL semantic model.
            qstate = v.get("visual", {}).get("query", {}).get("queryState", {})
            for role_cfg in qstate.values():
                for proj in role_cfg.get("projections", []):
                    fld = proj.get("field", {})
                    if "Column" in fld:
                        ent = fld["Column"]["Expression"]["SourceRef"]["Entity"]
                        prop = fld["Column"]["Property"]
                        assert ent in table_cols, f"Unknown entity '{ent}' in {page_id}/{v['name']}"
                        assert prop in table_cols[ent], f"Unknown column '{ent}.{prop}' in {page_id}/{v['name']}"
                    elif "Aggregation" in fld:
                        col = fld["Aggregation"]["Expression"]["Column"]
                        ent = col["Expression"]["SourceRef"]["Entity"]
                        prop = col["Property"]
                        assert ent in table_cols and prop in table_cols[ent], (
                            f"Unknown aggregated column '{ent}.{prop}' in {page_id}/{v['name']}"
                        )
                    elif "Measure" in fld:
                        ent = fld["Measure"]["Expression"]["SourceRef"]["Entity"]
                        prop = fld["Measure"]["Property"]
                        assert ent == "_Measures" and prop in measures, (
                            f"Unknown measure '{ent}.{prop}' in {page_id}/{v['name']}"
                        )

        # Ensure zero overlapping visual containers on the 1280x720 grid.
        for i in range(len(boxes)):
            n1, ax1, ay1, ax2, ay2 = boxes[i]
            for j in range(i + 1, len(boxes)):
                n2, bx1, by1, bx2, by2 = boxes[j]
                overlaps = ax1 < bx2 and ax2 > bx1 and ay1 < by2 and ay2 > by1
                assert not overlaps, f"Visual overlap on {page_id}: {n1} overlaps {n2}"


def test_pbir_schema_versions_supported_and_no_3_0_0() -> None:
    """All PBIR definition JSON files must use supported <=2.0.0 schemas and never reference 3.0.0."""
    allowed_definition_schemas = {
        "https://developer.microsoft.com/json-schemas/fabric/item/report/definition/report/2.0.0/schema.json",
        "https://developer.microsoft.com/json-schemas/fabric/item/report/definition/page/2.0.0/schema.json",
        "https://developer.microsoft.com/json-schemas/fabric/item/report/definition/visualContainer/2.0.0/schema.json",
        "https://developer.microsoft.com/json-schemas/fabric/item/report/definition/pagesMetadata/1.0.0/schema.json",
        "https://developer.microsoft.com/json-schemas/fabric/item/report/definition/versionMetadata/1.0.0/schema.json",
        "https://developer.microsoft.com/json-schemas/fabric/item/report/definition/bookmarksMetadata/1.0.0/schema.json",
        "https://developer.microsoft.com/json-schemas/fabric/item/report/definition/bookmark/1.4.0/schema.json",
    }

    # Ensure zero 3.0.0 schema strings exist anywhere in the PBIP project.
    for path in PBIP_ROOT.rglob("*.json"):
        raw = path.read_text(encoding="utf-8")
        assert "/3.0.0/schema.json" not in raw, f"Unsupported 3.0.0 schema reference found in {path}"
        assert '"3.0.0"' not in raw, f"Unsupported 3.0.0 version string found in {path}"

    # Verify every JSON file under LiquidityObservatory.Report/definition/ declares an allowed schema.
    def_dir = REPORT_ROOT / "definition"
    def_json_files = list(def_dir.rglob("*.json"))
    assert def_json_files, "No PBIR definition JSON files found"
    for path in def_json_files:
        payload = json.loads(path.read_text(encoding="utf-8"))
        schema_url = payload.get("$schema")
        assert schema_url in allowed_definition_schemas, (
            f"Unexpected PBIR schema in {path}: {schema_url}"
        )

    # report/2.0.0/schema.json requires themeCollection.baseTheme.reportVersionAtImport to be a string.
    report_json = json.loads((def_dir / "report.json").read_text(encoding="utf-8"))
    assert isinstance(report_json["themeCollection"]["baseTheme"]["reportVersionAtImport"], str)


def test_tmdl_no_circular_sort_by_calculated_columns() -> None:
    """Audit every TMDL table so no sortByColumn target is a DAX calculated column (prevents circular dependency)."""
    tables_dir = MODEL_ROOT / "definition" / "tables"
    tmdl_files = list(tables_dir.glob("*.tmdl"))
    assert tmdl_files, "No TMDL table files found"

    sort_by_pairs_checked = 0
    for tmdl_path in tmdl_files:
        text = tmdl_path.read_text(encoding="utf-8")
        # Exclude partition/table annotations so only column definitions are inspected.
        col_section = re.split(r"^\tpartition\s+", text, maxsplit=1, flags=re.MULTILINE)[0]
        col_blocks = re.split(r"(?=^\tcolumn\s+)", col_section, flags=re.MULTILINE)
        columns: dict[str, dict[str, object]] = {}

        for block in col_blocks:
            m_hdr = re.match(r"^\tcolumn\s+(?:'([^']+)'|([^\s=]+))(\s*=)?", block)
            if not m_hdr:
                continue
            col_name = m_hdr.group(1) or m_hdr.group(2)
            is_calc_col = bool(m_hdr.group(3)) or bool(re.search(r"^\t\texpression\s*=", block, re.MULTILINE))
            has_source_col = bool(re.search(r"^\t\tsourceColumn:\s+\S+", block, re.MULTILINE))
            m_sort = re.search(r"^\t\tsortByColumn:\s+(?:'([^']+)'|(\S+))", block, re.MULTILINE)
            sort_target = (m_sort.group(1) or m_sort.group(2)) if m_sort else None
            columns[col_name] = {
                "is_calc": is_calc_col,
                "has_source": has_source_col,
                "sort_by": sort_target,
                "raw": block,
            }

        for col_name, meta in columns.items():
            target = meta["sort_by"]
            if not target:
                continue
            sort_by_pairs_checked += 1
            assert target in columns, f"{tmdl_path.name}: sortByColumn target '{target}' missing for '{col_name}'"
            target_meta = columns[str(target)]
            assert not target_meta["is_calc"], (
                f"{tmdl_path.name}: '{col_name}' sorts by DAX calculated column '{target}' "
                f"(causes VertiPaq circular dependency)"
            )
            assert target_meta["has_source"], (
                f"{tmdl_path.name}: sortByColumn target '{target}' must be backed by a sourceColumn"
            )
            assert target_meta["sort_by"] != col_name, (
                f"{tmdl_path.name}: mutual sortByColumn cycle between '{col_name}' and '{target}'"
            )
            assert f"[{col_name}]" not in str(target_meta["raw"]), (
                f"{tmdl_path.name}: sortByColumn target '{target}' references '[{col_name}]'"
            )

    assert sort_by_pairs_checked >= 3, (
        f"Expected at least 3 sortByColumn rules audited (dim_liquidity_tier + dim_sector), found {sort_by_pairs_checked}"
    )

    # Confirm macro_sector_sort is materialized in Gold dim_sector exports with Staples=1 and Tech=8.
    dim_sector_df = pd.read_parquet(GOLD_DIR / "dim_sector.parquet")
    assert "macro_sector_sort" in dim_sector_df.columns
    staples_sort = dim_sector_df.loc[dim_sector_df["macro_sector"] == "Consumer Staples", "macro_sector_sort"].unique()
    tech_sort = dim_sector_df.loc[dim_sector_df["macro_sector"] == "Technology & Software", "macro_sector_sort"].unique()
    assert list(staples_sort) == [1], f"Expected Consumer Staples sort=1, got {staples_sort}"
    assert list(tech_sort) == [8], f"Expected Technology & Software sort=8, got {tech_sort}"


def test_pbir_strict_official_json_schema_validation() -> None:
    """Validate every PBIP/PBIR JSON file against Microsoft's official cached JSON schemas (offline)."""
    schemas_dir = PROJECT_ROOT / "powerbi" / "schemas"
    manifest_path = schemas_dir / "manifest.json"
    assert manifest_path.exists(), f"Missing cached PBIR schema manifest at {manifest_path}"

    manifest: dict[str, str] = json.loads(manifest_path.read_text(encoding="utf-8"))
    url_to_schema: dict[str, dict] = {}
    resources: list[tuple[str, Resource]] = []

    for uri, fname in manifest.items():
        schema_obj = json.loads((schemas_dir / fname).read_text(encoding="utf-8"))
        url_to_schema[uri] = schema_obj
        resources.append((uri, Resource.from_contents(schema_obj)))

    registry = Registry().with_resources(resources)

    checked = 0
    failures: list[str] = []
    for path in sorted(PBIP_ROOT.rglob("*")):
        if not path.is_file():
            continue
        if path.suffix.lower() not in {".json", ".pbip", ".pbir", ".pbism"} and path.name != ".platform":
            continue
        if "BaseThemes" in path.parts or ".pbi" in path.parts or path.name == "diagramLayout.json":
            continue

        payload = json.loads(path.read_text(encoding="utf-8"))
        schema_uri = payload.get("$schema")
        assert schema_uri in url_to_schema, f"No cached official schema for {path}: {schema_uri}"

        validator = Draft7Validator(url_to_schema[schema_uri], registry=registry)
        for err in validator.iter_errors(payload):
            loc = "/" + "/".join(str(p) for p in err.absolute_path)
            failures.append(f"{path.relative_to(PBIP_ROOT)} at {loc}: {err.message}")
        checked += 1

    assert checked >= 40, f"Expected >= 40 PBIP/PBIR JSON files validated, found {checked}"
    assert not failures, "Official PBIR JSON Schema validation failed:\n" + "\n".join(failures)


def _strip_m_strings_and_comments(m_code: str) -> str:
    """Remove M string literals and // comments so identifier scanning never matches string contents."""
    no_comments = re.sub(r"//[^\n]*", "", m_code)
    # Power Query M escapes double quotes inside strings as "".
    return re.sub(r'"(?:[^"]|"")*"', '""', no_comments)


def _extract_m_identifiers(expr: str) -> set[str]:
    """Return standalone M identifiers (not dotted library calls like Csv.Document or record keys)."""
    cleaned = _strip_m_strings_and_comments(expr)
    # Match word tokens not preceded or followed by a dot (so Text.Trim, Csv.Document stay excluded).
    return set(re.findall(r"(?<![A-Za-z0-9_.])([A-Za-z_][A-Za-z0-9_]*)(?![A-Za-z0-9_.])", cleaned))


def _assert_acyclic_graph(graph: dict[str, set[str]], context_label: str) -> None:
    """Assert a directed dependency graph has zero cycles using 3-color DFS."""
    # 0=unvisited, 1=visiting, 2=visited
    state: dict[str, int] = {node: 0 for node in graph}

    def dfs(node: str, trail: list[str]) -> None:
        state[node] = 1
        for dep in graph.get(node, set()):
            if dep not in state:
                continue
            if state[dep] == 1:
                cycle = " -> ".join(trail + [dep])
                raise AssertionError(f"Cyclic M dependency detected in {context_label}: {cycle}")
            if state[dep] == 0:
                dfs(dep, trail + [dep])
        state[node] = 2

    for node in graph:
        if state[node] == 0:
            dfs(node, [node])


def test_tmdl_m_expressions_acyclic_and_no_shadowing() -> None:
    """Verify all TMDL Power Query M expressions & partitions are acyclic, unshadowed, and use absolute local path."""
    def_dir = MODEL_ROOT / "definition"
    expr_path = def_dir / "expressions.tmdl"
    tables_dir = def_dir / "tables"

    # 1. Verify DataSourceBaseUrl is a pure static HTTPS GitHub raw scalar parameter (no File.Contents or loader fn).
    expr_text = expr_path.read_text(encoding="utf-8")
    m_param = re.search(
        r'^expression\s+DataSourceBaseUrl\s*=\s*"([^"]+)"\s+meta\s+\[([^\]]+)\]',
        expr_text,
        re.MULTILINE,
    )
    assert m_param, "DataSourceBaseUrl must be a scalar text parameter with meta [IsParameterQuery=true, ...]"
    default_url, meta_body = m_param.group(1), m_param.group(2)
    assert default_url.startswith("https://raw.githubusercontent.com/"), (
        f"DataSourceBaseUrl must be a static GitHub raw HTTPS URL for zero-gateway refresh, got: {default_url}"
    )
    assert "IsParameterQuery=true" in meta_body
    assert "File.Contents" not in expr_text
    assert "fnLoadGoldCsv" not in expr_text
    assert "=>" not in expr_text

    # 2. Collect every global M query/expression body across expressions.tmdl and tables/*.tmdl.
    global_queries: dict[str, str] = {}
    for block in re.split(r"(?=^expression\s+)", expr_text, flags=re.MULTILINE):
        m_expr = re.match(r"^expression\s+(?:'([^']+)'|(\S+))\s*=\s*(.*)", block, re.DOTALL)
        if not m_expr:
            continue
        qname = m_expr.group(1) or m_expr.group(2)
        body = re.split(r"^\t(?:lineageTag|annotation)\b", m_expr.group(3), maxsplit=1, flags=re.MULTILINE)[0]
        global_queries[qname] = body.strip()

    for tmdl_path in sorted(tables_dir.glob("*.tmdl")):
        text = tmdl_path.read_text(encoding="utf-8")
        m_part = re.search(
            r"^\tpartition\s+(?:'([^']+)'|(\S+))\s*=\s*m\s*\n.*?\t\tsource\s*=\s*\n(.*?)(?:\n\tannotation|\Z)",
            text,
            re.MULTILINE | re.DOTALL,
        )
        if not m_part:
            continue
        qname = m_part.group(1) or m_part.group(2)
        global_queries[qname] = m_part.group(3).strip()

    assert "DataSourceBaseUrl" in global_queries
    assert "dim_liquidity_tier" in global_queries

    # Verify PBI_QueryOrder in model.tmdl stays in exact sync with global_queries.
    model_text = (def_dir / "model.tmdl").read_text(encoding="utf-8")
    m_order = re.search(r"annotation PBI_QueryOrder\s*=\s*(\[[^\]]+\])", model_text)
    assert m_order, "Missing PBI_QueryOrder annotation in model.tmdl"
    query_order = set(json.loads(m_order.group(1)))
    assert query_order == set(global_queries.keys()), (
        f"PBI_QueryOrder mismatch: model.tmdl={sorted(query_order)} vs TMDL={sorted(global_queries.keys())}"
    )

    # 3. Check each query's let..in block for step shadowing, self-reference, and intra-query cycles.
    reserved_m_prefixes = {"Csv", "Table", "Web", "File", "Text", "List", "Record", "Date", "Number"}
    global_names = set(global_queries.keys())
    cross_query_graph: dict[str, set[str]] = {}

    for qname, body in global_queries.items():
        # Cross-query dependency edges (excluding local let step names).
        let_match = re.search(r"\blet\b(.*)\bin\b\s*([A-Za-z_][A-Za-z0-9_]*)\s*$", body, re.DOTALL)
        if not let_match:
            refs = _extract_m_identifiers(body) & global_names
            assert qname not in refs, f"Global M expression '{qname}' references itself"
            cross_query_graph[qname] = refs
            continue

        let_body, in_var = let_match.group(1), let_match.group(2)
        # Split top-level step assignments `StepName = ...` at consistent indentation.
        lines = let_body.splitlines()
        step_lines: list[tuple[str, str]] = []
        current_step: str | None = None
        current_rhs: list[str] = []

        for line in lines:
            m_step = re.match(r"^\t{4}([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$", line)
            if m_step:
                if current_step is not None:
                    step_lines.append((current_step, "\n".join(current_rhs)))
                current_step = m_step.group(1)
                current_rhs = [m_step.group(2)]
            elif current_step is not None:
                current_rhs.append(line)
        if current_step is not None:
            step_lines.append((current_step, "\n".join(current_rhs)))

        assert step_lines, f"Could not parse let steps for query '{qname}'"
        step_names = [s for s, _ in step_lines]
        assert len(step_names) == len(set(step_names)), f"Duplicate let step names in '{qname}': {step_names}"
        assert in_var in step_names, f"Query '{qname}' `in {in_var}` does not match any local let step"

        step_graph: dict[str, set[str]] = {}
        query_global_refs: set[str] = set()
        seen_so_far: set[str] = set()

        for step_name, rhs in step_lines:
            assert step_name not in global_names, (
                f"Query '{qname}' local let variable '{step_name}' shadows global query/parameter"
            )
            assert step_name not in reserved_m_prefixes, (
                f"Query '{qname}' local let variable '{step_name}' shadows M library namespace"
            )
            rhs_ids = _extract_m_identifiers(rhs)
            assert step_name not in rhs_ids, (
                f"Query '{qname}' step '{step_name}' references itself (cyclic reference)"
            )
            local_deps = rhs_ids & set(step_names)
            forward_deps = local_deps - seen_so_far
            assert not forward_deps, (
                f"Query '{qname}' step '{step_name}' references later step(s) {forward_deps}"
            )
            step_graph[step_name] = local_deps
            query_global_refs |= rhs_ids & global_names
            seen_so_far.add(step_name)

        _assert_acyclic_graph(step_graph, context_label=f"query '{qname}'")
        assert qname not in query_global_refs, f"Query '{qname}' references itself globally"
        cross_query_graph[qname] = query_global_refs

    # 4. Assert the entire cross-query M dependency graph is strictly acyclic.
    _assert_acyclic_graph(cross_query_graph, context_label="cross-query semantic model")


def test_tmdl_measures_no_backticks_and_page1_topbar_polish() -> None:
    """Assert zero backticks/fence bugs across all TMDL files and verify Page 1 top-bar layout."""
    def_dir = MODEL_ROOT / "definition"
    tmdl_files = list(def_dir.rglob("*.tmdl"))
    assert tmdl_files, "No TMDL files found"

    for path in tmdl_files:
        text = path.read_text(encoding="utf-8")
        assert "```" not in text, f"Found triple backtick fence in {path}; use standard TMDL indentation"
        assert "`" not in text, f"Found stray backtick character in {path}"
        assert not re.search(r"```\s*(?:dax|m)\b", text, re.IGNORECASE), (
            f"Found fenced code language tag in {path}"
        )

    # Verify every measure in _Measures.tmdl has valid indented DAX lines (3 tabs) and properties (2 tabs).
    measures_text = (def_dir / "tables" / "_Measures.tmdl").read_text(encoding="utf-8")
    measure_blocks = re.split(r"(?=^\tmeasure\s+')", measures_text, flags=re.MULTILINE)
    checked_measures = 0
    for block in measure_blocks:
        if not block.startswith("\tmeasure '"):
            continue
        checked_measures += 1
        lines = block.splitlines()
        assert lines[0].rstrip().endswith("="), f"Measure header should end cleanly with '=': {lines[0]}"
        assert len(lines) >= 2 and lines[1].startswith("\t\t\t"), (
            f"Measure DAX body must be indented 3 tabs (deeper than formatString/displayFolder): {lines[:2]}"
        )
        assert not lines[1].lstrip().startswith("`"), f"Backtick leaked into DAX line 1: {lines[1]}"
    assert checked_measures >= 25, f"Expected >= 25 measures in _Measures.tmdl, found {checked_measures}"

    # Verify Page 1 header height prevents subtitle clipping and all 3 top slicers use Dropdown mode.
    p1_visuals = REPORT_ROOT / "definition" / "pages" / "page1_liquidity" / "visuals"
    header = json.loads((p1_visuals / "p1_header" / "visual.json").read_text(encoding="utf-8"))
    assert header["position"]["height"] >= 64, "Page 1 header textbox height too small for title + subtitle"

    for slicer_name in ("p1_slicer_region", "p1_slicer_currency", "p1_slicer_year"):
        slicer = json.loads((p1_visuals / slicer_name / "visual.json").read_text(encoding="utf-8"))
        mode_val = slicer["visual"]["objects"]["data"][0]["properties"]["mode"]["expr"]["Literal"]["Value"]
        assert mode_val == "'Dropdown'", f"Expected {slicer_name} mode to be 'Dropdown', got {mode_val}"


def test_latest_global_m3_complete_and_no_cliff_drop(con: duckdb.DuckDBPyConnection) -> None:
    """Latest global M3 date must include all 6 regions, sum to 100.0% (+/-0.5%), and avoid >25% MoM cliff drops."""
    latest_m3_dt = con.execute(
        "SELECT MAX(date_key) FROM fact_liquidity WHERE tier_code = 'M3'"
    ).fetchone()[0]
    m3_latest = con.execute(
        """
        SELECT region_code, share_of_global_tier_pct, amount_usd_bn, is_carried_forward
        FROM fact_liquidity
        WHERE tier_code = 'M3' AND date_key = ?
        """,
        [latest_m3_dt],
    ).df()
    assert len(m3_latest) == 6, f"Expected all 6 regions on latest M3 date {latest_m3_dt}, found {len(m3_latest)}"
    total_share = float(m3_latest["share_of_global_tier_pct"].sum())
    assert abs(total_share - 100.0) <= 0.5, f"Latest M3 share sum {total_share:.4f}% != 100%"
    assert (m3_latest["share_of_global_tier_pct"] <= 100.0).all(), "Single region exceeded 100% M3 share"

    # Verify global M3 USD total has no artificial >25% single-month cliff drop since 2020.
    monthly_m3 = con.execute(
        """
        SELECT date_key, SUM(amount_usd_bn) AS global_m3_usd_bn
        FROM fact_liquidity
        WHERE tier_code = 'M3' AND date_key >= 20200131
        GROUP BY 1
        ORDER BY 1
        """
    ).df()
    mom_pct = monthly_m3["global_m3_usd_bn"].pct_change().dropna() * 100.0
    assert (mom_pct > -25.0).all(), f"Detected cliff drop in global M3 USD total: min MoM = {mom_pct.min():.2f}%"


def test_pbir_analytical_fixes_and_visual_polish() -> None:
    """Verify Page 1 lineChart, Page 3 scatter/table/bar colors, Page 4 2x3 grid & M3 matrix, and no KB units."""
    # Page 1: Monetary tiers visual must be non-stacked lineChart (not areaChart).
    p1_tier_chart = json.loads(
        (REPORT_ROOT / "definition" / "pages" / "page1_liquidity" / "visuals" / "p1_chart_liquidity_tiers" / "visual.json")
        .read_text(encoding="utf-8")
    )
    assert p1_tier_chart["visual"]["visualType"] == "lineChart"

    # Page 3: Scatter X-axis must be Rolling Liquidity Beta (36M), detail table must bind >= 6 fields,
    # and diverging bar must bind conditional color measure.
    p3_dir = REPORT_ROOT / "definition" / "pages" / "page3_cantillon_shocks" / "visuals"
    p3_scatter = json.loads((p3_dir / "p3_chart_cantillon_scatter" / "visual.json").read_text(encoding="utf-8"))
    x_proj = p3_scatter["visual"]["query"]["queryState"]["X"]["projections"][0]
    assert x_proj["field"]["Measure"]["Property"] == "Rolling Liquidity Beta (36M)"

    p3_table = json.loads((p3_dir / "p3_table_attribution" / "visual.json").read_text(encoding="utf-8"))
    table_fields = p3_table["visual"]["query"]["queryState"]["Values"]["projections"]
    assert len(table_fields) == 7, f"Expected all 7 bound fields in Page 3 detail table, found {len(table_fields)}"
    assert all(f.get("active") is True for f in table_fields), "All 7 tableEx Values projections must have active=True"

    p3_bar = json.loads((p3_dir / "p3_chart_diverging_bps" / "visual.json").read_text(encoding="utf-8"))
    bar_color_expr = p3_bar["visual"]["objects"]["dataPoint"][0]["properties"]["fill"]["solid"]["color"]["expr"]
    assert bar_color_expr["Measure"]["Property"] == "Cantillon Bar Color"

    # Page 4: Small multiples must use 2x3 grid and matrix must use Broad Money M3 with (USD Trn) display names.
    p4_dir = REPORT_ROOT / "definition" / "pages" / "page4_regional_deepdive" / "visuals"
    p4_sm = json.loads((p4_dir / "p4_chart_small_multiples" / "visual.json").read_text(encoding="utf-8"))
    layout_props = p4_sm["visual"]["objects"]["layout"][0]["properties"]
    assert layout_props["rowCount"]["expr"]["Literal"]["Value"] == "2L"
    assert layout_props["columnCount"]["expr"]["Literal"]["Value"] == "3L"

    p4_matrix = json.loads((p4_dir / "p4_matrix_regional" / "visual.json").read_text(encoding="utf-8"))
    matrix_projs = p4_matrix["visual"]["query"]["queryState"]["Values"]["projections"]
    matrix_measures = [p["field"]["Measure"]["Property"] for p in matrix_projs]
    matrix_headers = [p.get("displayName", "") for p in matrix_projs]
    assert "Broad Money M3 (USD Bn)" in matrix_measures
    assert "Total Liquidity (USD Bn)" not in matrix_measures
    assert "Broad Money M3 (USD Trn)" in matrix_headers
    assert "Regional Equity Market Cap (USD Trn)" in matrix_headers

    # All KPI cards across all pages must set labelDisplayUnits=1D (None) and categoryLabels show=false.
    kpi_count = 0
    for vf in (REPORT_ROOT / "definition" / "pages").rglob("visual.json"):
        v = json.loads(vf.read_text(encoding="utf-8"))
        if v["visual"]["visualType"] == "card":
            kpi_count += 1
            objs = v["visual"]["objects"]
            assert objs["labels"][0]["properties"]["labelDisplayUnits"]["expr"]["Literal"]["Value"] == "1D"
            assert objs["categoryLabels"][0]["properties"]["show"]["expr"]["Literal"]["Value"] == "false"
    assert kpi_count == 9, f"Expected 9 KPI cards across Pages 1-3, checked {kpi_count}"

    # Verify trillion format strings put scaling comma BEFORE decimal point ($#,##0,.0"T").
    measures_tmdl = (MODEL_ROOT / "definition" / "tables" / "_Measures.tmdl").read_text(encoding="utf-8")
    assert '$#,##0.0"B"' not in measures_tmdl
    assert '$#,##0.0,"T"' not in measures_tmdl
    assert '#,##0.0,"T"' not in measures_tmdl
    assert '$#,##0,.0"T"' in measures_tmdl


def test_latest_regional_equity_all_six_economies(con: duckdb.DuckDBPyConnection) -> None:
    """Latest World Bank regional equity year must populate all 6 regions (with EZ/UK carry-forward) summing to 100%."""
    latest_eq_dt = con.execute(
        "SELECT MAX(date_key) FROM fact_capital_allocation WHERE source_type LIKE 'worldbank_%'"
    ).fetchone()[0]
    eq_latest = con.execute(
        """
        SELECT region_code, market_cap_usd_bn, share_of_pie_pct, is_carried_forward
        FROM fact_capital_allocation
        WHERE source_type LIKE 'worldbank_%' AND date_key = ?
        """,
        [latest_eq_dt],
    ).df()
    assert set(eq_latest["region_code"]) == {"US", "EZ", "JP", "CN", "UK", "IN"}, (
        f"Expected all 6 economies on latest equity date {latest_eq_dt}, found {sorted(eq_latest['region_code'].tolist())}"
    )
    total_eq_share = float(eq_latest["share_of_pie_pct"].sum())
    assert abs(total_eq_share - 100.0) <= 0.5, f"Latest equity share sum {total_eq_share:.4f}% != 100%"
