"""Programmatic generator for the LiquidityObservatory Power BI Project (PBIP / TMDL / PBIR).

Generates an openable, source-control-friendly Power BI Project inside:
    powerbi/LiquidityObservatory/
using:
  - TMDL (Tabular Model Definition Language) for LiquidityObservatory.SemanticModel
  - PBIR (Power BI Enhanced Report Format) for LiquidityObservatory.Report
  - Cloud-ready Power Query parameter `DataSourceBaseUrl` supporting both local
    filesystem paths and zero-gateway GitHub raw URLs in Power BI Service (Entra ID).
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PBIP_ROOT = PROJECT_ROOT / "powerbi" / "LiquidityObservatory"
MODEL_ROOT = PBIP_ROOT / "LiquidityObservatory.SemanticModel"
REPORT_ROOT = PBIP_ROOT / "LiquidityObservatory.Report"

# Deterministic UUID namespace so regenerated TMDL/PBIR files produce minimal Git diffs.
UUID_NS = uuid.UUID("a4b8c320-1e45-4c9b-8f12-7c9d2b4e6a11")


def _det_uuid(key: str) -> str:
    """Return a deterministic UUID string for stable lineageTags and logicalIds."""
    return str(uuid.uuid5(UUID_NS, key))


def _write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content.replace("\r\n", "\n"), encoding="utf-8", newline="\n")


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8", newline="\n")


# =============================================================================
# 1. PBIP ROOT & PLATFORM METADATA
# =============================================================================


def build_pbip_manifest() -> None:
    """Generate LiquidityObservatory.pbip and Fabric Git Integration .platform files."""
    _write_json(
        PBIP_ROOT / "LiquidityObservatory.pbip",
        {
            "$schema": "https://developer.microsoft.com/json-schemas/fabric/pbip/pbipProperties/1.0.0/schema.json",
            "version": "1.0",
            "artifacts": [
                {
                    "report": {
                        "path": "LiquidityObservatory.Report",
                    }
                }
            ],
            "settings": {
                "enableAutoRecovery": True,
            },
        },
    )

    _write_json(
        MODEL_ROOT / ".platform",
        {
            "$schema": "https://developer.microsoft.com/json-schemas/fabric/gitIntegration/platformProperties/2.0.0/schema.json",
            "metadata": {
                "type": "SemanticModel",
                "displayName": "LiquidityObservatory",
            },
            "config": {
                "version": "2.0",
                "logicalId": _det_uuid("platform:SemanticModel:LiquidityObservatory"),
            },
        },
    )

    _write_json(
        REPORT_ROOT / ".platform",
        {
            "$schema": "https://developer.microsoft.com/json-schemas/fabric/gitIntegration/platformProperties/2.0.0/schema.json",
            "metadata": {
                "type": "Report",
                "displayName": "LiquidityObservatory",
            },
            "config": {
                "version": "2.0",
                "logicalId": _det_uuid("platform:Report:LiquidityObservatory"),
            },
        },
    )


# =============================================================================
# 2. TMDL SEMANTIC MODEL
# =============================================================================


def _format_tmdl_column(col: dict[str, Any], table_name: str) -> str:
    name = col["name"]
    col_ref = f"'{name}'" if " " in name else name
    if col.get("expression"):
        # Official TMDL syntax puts calculated column DAX directly on `column <name> =`.
        lines = [f"\tcolumn {col_ref} ="]
        for expr_line in col["expression"].splitlines():
            lines.append(f"\t\t\t{expr_line}")
    else:
        lines = [f"\tcolumn {col_ref}"]
    lines.append(f"\t\tdataType: {col['dataType']}")
    if col.get("isKey"):
        lines.append("\t\tisKey")
    if col.get("isHidden"):
        lines.append("\t\tisHidden")
    if col.get("formatString"):
        lines.append(f"\t\tformatString: {col['formatString']}")
    lines.append(f"\t\tlineageTag: {_det_uuid(f'col:{table_name}.{name}')}")
    lines.append(f"\t\tsummarizeBy: {col.get('summarizeBy', 'none')}")
    if col.get("sortByColumn"):
        lines.append(f"\t\tsortByColumn: {col['sortByColumn']}")
    if not col.get("expression"):
        lines.append(f"\t\tsourceColumn: {col.get('sourceColumn', name)}")
    lines.append("")
    lines.append("\t\tannotation SummarizationSetBy = Automatic")
    return "\n".join(lines)


def _format_m_table_partition(
    table_name: str,
    csv_filename: str,
    m_type_pairs: list[tuple[str, str]],
) -> str:
    type_list = ", ".join(f'{{"{c}", {t}}}' for c, t in m_type_pairs)
    # Inline self-contained M steps referencing only the scalar DataSourceBaseUrl parameter.
    # Avoids shared-function evaluation cycles and prevents variable shadowing of global/library names.
    return "\n".join(
        [
            f"\tpartition {table_name} = m",
            "\t\tmode: import",
            "\t\tsource =",
            "\t\t\tlet",
            "\t\t\t\tRawBaseUrl = Text.Trim(DataSourceBaseUrl),",
            '\t\t\t\tCleanBaseUrl = Text.TrimEnd(RawBaseUrl, {"/", "\\"}),',
            '\t\t\t\tIsHttpUrl = Text.StartsWith(Text.Lower(CleanBaseUrl), "http://") or Text.StartsWith(Text.Lower(CleanBaseUrl), "https://"),',
            "\t\t\t\tRawBinary =",
            "\t\t\t\t\tif IsHttpUrl then",
            f'\t\t\t\t\t\tWeb.Contents(CleanBaseUrl, [RelativePath = "{csv_filename}"])',
            "\t\t\t\t\telse",
            f'\t\t\t\t\t\tFile.Contents(CleanBaseUrl & "\\" & "{csv_filename}"),',
            '\t\t\t\tParsedCsv = Csv.Document(RawBinary, [Delimiter = ",", Encoding = 65001, QuoteStyle = QuoteStyle.Csv]),',
            "\t\t\t\tPromotedHeaders = Table.PromoteHeaders(ParsedCsv, [PromoteAllScalars = true]),",
            f"\t\t\t\tTypedTable = Table.TransformColumnTypes(PromotedHeaders, {{{type_list}}})",
            "\t\t\tin",
            "\t\t\t\tTypedTable",
        ]
    )


def _format_tmdl_measure(
    name: str,
    dax: str,
    display_folder: str,
    format_string: str | None = None,
    description: str | None = None,
) -> str:
    """Format a TMDL measure using standard 3-tab indentation (no backtick fences)."""
    lines: list[str] = []
    if description:
        lines.append(f"\t/// {description}")
    lines.append(f"\tmeasure '{name}' =")
    for dax_line in dax.strip().splitlines():
        # Indent DAX one tab deeper than measure properties (\t\tformatString:).
        lines.append(f"\t\t\t{dax_line}" if dax_line.strip() else "")
    if format_string:
        lines.append(f"\t\tformatString: {format_string}")
    lines.append(f"\t\tdisplayFolder: {display_folder}")
    lines.append(f"\t\tlineageTag: {_det_uuid(f'measure:{name}')}")
    return "\n".join(lines)


def build_semantic_model_tmdl() -> None:
    """Generate definition.pbism and all TMDL semantic model files."""
    def_dir = MODEL_ROOT / "definition"
    tables_dir = def_dir / "tables"

    _write_json(
        MODEL_ROOT / "definition.pbism",
        {
            "$schema": "https://developer.microsoft.com/json-schemas/fabric/item/semanticModel/definitionProperties/1.0.0/schema.json",
            "version": "4.2",
            "settings": {
                "qnaEnabled": False,
            },
        },
    )

    _write_text(
        def_dir / "database.tmdl",
        "database\n\tcompatibilityLevel: 1601\n",
    )

    _write_text(
        def_dir / "cultures" / "en-US.tmdl",
        "cultureInfo en-US\n",
    )

    _write_text(
        def_dir / "model.tmdl",
        "\n".join(
            [
                "model Model",
                "\tculture: en-US",
                "\tdefaultPowerBIDataSourceVersion: powerBI_V3",
                "\tsourceQueryCulture: en-US",
                "\tdataAccessOptions",
                "\t\tlegacyRedirects",
                "\t\treturnErrorValuesAsNull",
                "",
                'annotation PBI_QueryOrder = ["DataSourceBaseUrl","dim_date","dim_region","dim_liquidity_tier","dim_sector","fact_liquidity","fact_capital_allocation","fact_cantillon_attribution","_Measures","Currency Toggle"]',
                "annotation __PBI_TimeIntelligenceEnabled = 1",
                "",
                "ref table dim_date",
                "ref table dim_region",
                "ref table dim_liquidity_tier",
                "ref table dim_sector",
                "ref table fact_liquidity",
                "ref table fact_capital_allocation",
                "ref table fact_cantillon_attribution",
                "ref table _Measures",
                "ref table 'Currency Toggle'",
                "",
                "ref cultureInfo en-US",
                "",
            ]
        ),
    )

    # Cloud-ready Power Query scalar parameter defaulting to an absolute Windows path
    # (File.Contents requires an absolute path on Windows) with documented raw GitHub HTTPS toggle.
    local_gold_path = r"C:\Projects\global-capital-atlas\data\gold"
    expressions_tmdl = "\n".join(
        [
            "/// Base folder path (local development, must be an absolute path for File.Contents) or raw GitHub HTTPS URL (zero-gateway Entra ID refresh).",
            '/// Cloud toggle example: "https://raw.githubusercontent.com/<user>/<repo>/main/data/gold"',
            f'expression DataSourceBaseUrl = "{local_gold_path}" meta [IsParameterQuery=true, Type="Text", IsParameterQueryRequired=true]',
            f"\tlineageTag: {_det_uuid('expr:DataSourceBaseUrl')}",
            "",
            "\tannotation PBI_ResultType = Text",
            "",
        ]
    )
    _write_text(def_dir / "expressions.tmdl", expressions_tmdl)

    # Relationships: strictly 1-to-many single direction Star Schema.
    relationships = [
        ("fact_liquidity.date_key", "dim_date.date_key", True),
        ("fact_liquidity.region_code", "dim_region.region_code", True),
        ("fact_liquidity.tier_code", "dim_liquidity_tier.tier_code", True),
        ("fact_capital_allocation.date_key", "dim_date.date_key", True),
        ("fact_capital_allocation.region_code", "dim_region.region_code", True),
        ("fact_capital_allocation.sector_id", "dim_sector.sector_id", True),
        ("fact_cantillon_attribution.region_code", "dim_region.region_code", True),
        ("fact_cantillon_attribution.end_date_key", "dim_date.date_key", True),
    ]
    rel_blocks: list[str] = []
    for from_col, to_col, is_active in relationships:
        rel_id = _det_uuid(f"rel:{from_col}->{to_col}")
        block = [
            f"relationship {rel_id}",
            f"\tfromColumn: {from_col}",
            f"\ttoColumn: {to_col}",
        ]
        if not is_active:
            block.append("\tisActive: false")
        rel_blocks.append("\n".join(block))
    _write_text(def_dir / "relationships.tmdl", "\n\n".join(rel_blocks) + "\n")

    # 7 Gold Star Schema table definitions.
    table_specs: list[dict[str, Any]] = [
        {
            "name": "dim_date",
            "csv": "dim_date.csv",
            "dataCategory": "Time",
            "columns": [
                {"name": "date_key", "dataType": "int64", "formatString": "0"},
                {"name": "date", "dataType": "dateTime", "isKey": True, "formatString": "yyyy-mm-dd"},
                {"name": "year", "dataType": "int64", "formatString": "0"},
                {"name": "decade", "dataType": "int64", "formatString": "0"},
                {"name": "quarter", "dataType": "string"},
                {"name": "month", "dataType": "int64", "formatString": "0"},
                {"name": "regime_name", "dataType": "string"},
                {"name": "regime_type", "dataType": "string"},
            ],
            "m_types": [
                ("date_key", "Int64.Type"),
                ("date", "type date"),
                ("year", "Int64.Type"),
                ("decade", "Int64.Type"),
                ("quarter", "type text"),
                ("month", "Int64.Type"),
                ("regime_name", "type text"),
                ("regime_type", "type text"),
            ],
        },
        {
            "name": "dim_region",
            "csv": "dim_region.csv",
            "columns": [
                {"name": "region_code", "dataType": "string"},
                {"name": "region_name", "dataType": "string"},
                {"name": "currency_code", "dataType": "string"},
                {"name": "economic_bloc", "dataType": "string"},
            ],
            "m_types": [
                ("region_code", "type text"),
                ("region_name", "type text"),
                ("currency_code", "type text"),
                ("economic_bloc", "type text"),
            ],
        },
        {
            "name": "dim_liquidity_tier",
            "csv": "dim_liquidity_tier.csv",
            "columns": [
                {"name": "tier_code", "dataType": "string", "sortByColumn": "sort_order"},
                {"name": "tier_name", "dataType": "string", "sortByColumn": "sort_order"},
                {"name": "sort_order", "dataType": "int64", "formatString": "0"},
                {"name": "description", "dataType": "string"},
            ],
            "m_types": [
                ("tier_code", "type text"),
                ("tier_name", "type text"),
                ("sort_order", "Int64.Type"),
                ("description", "type text"),
            ],
        },
        {
            "name": "dim_sector",
            "csv": "dim_sector.csv",
            "columns": [
                {"name": "sector_id", "dataType": "string"},
                {"name": "raw_industry_code", "dataType": "string"},
                {"name": "raw_industry_name", "dataType": "string"},
                {"name": "macro_sector", "dataType": "string", "sortByColumn": "macro_sector_sort"},
                {"name": "is_buffett_anchor", "dataType": "boolean"},
                {"name": "emergence_era", "dataType": "string"},
                {
                    "name": "macro_sector_sort",
                    "dataType": "int64",
                    "isHidden": True,
                    "formatString": "0",
                },
            ],
            "m_types": [
                ("sector_id", "type text"),
                ("raw_industry_code", "type text"),
                ("raw_industry_name", "type text"),
                ("macro_sector", "type text"),
                ("is_buffett_anchor", "type logical"),
                ("emergence_era", "type text"),
                ("macro_sector_sort", "Int64.Type"),
            ],
        },
        {
            "name": "fact_liquidity",
            "csv": "fact_liquidity.csv",
            "columns": [
                {"name": "date_key", "dataType": "int64", "formatString": "0"},
                {"name": "region_code", "dataType": "string"},
                {"name": "tier_code", "dataType": "string"},
                {"name": "amount_local_bn", "dataType": "double", "summarizeBy": "sum"},
                {"name": "amount_usd_bn", "dataType": "double", "summarizeBy": "sum"},
                {"name": "yoy_growth_pct", "dataType": "double", "summarizeBy": "average"},
                {"name": "share_of_global_tier_pct", "dataType": "double", "summarizeBy": "sum"},
                {"name": "is_definition_break", "dataType": "boolean"},
                {"name": "break_note", "dataType": "string"},
                {"name": "is_carried_forward", "dataType": "boolean"},
                {"name": "source_series_id", "dataType": "string"},
            ],
            "m_types": [
                ("date_key", "Int64.Type"),
                ("region_code", "type text"),
                ("tier_code", "type text"),
                ("amount_local_bn", "type number"),
                ("amount_usd_bn", "type number"),
                ("yoy_growth_pct", "type number"),
                ("share_of_global_tier_pct", "type number"),
                ("is_definition_break", "type logical"),
                ("break_note", "type text"),
                ("is_carried_forward", "type logical"),
                ("source_series_id", "type text"),
            ],
        },
        {
            "name": "fact_capital_allocation",
            "csv": "fact_capital_allocation.csv",
            "columns": [
                {"name": "date_key", "dataType": "int64", "formatString": "0"},
                {"name": "region_code", "dataType": "string"},
                {"name": "sector_id", "dataType": "string"},
                {"name": "market_cap_usd_bn", "dataType": "double", "summarizeBy": "sum"},
                {"name": "share_of_pie_pct", "dataType": "double", "summarizeBy": "sum"},
                {"name": "m2_deflated_index", "dataType": "double", "summarizeBy": "average"},
                {"name": "real_cpi_deflated_index", "dataType": "double", "summarizeBy": "average"},
                {"name": "is_carried_forward", "dataType": "boolean"},
                {"name": "source_type", "dataType": "string"},
            ],
            "m_types": [
                ("date_key", "Int64.Type"),
                ("region_code", "type text"),
                ("sector_id", "type text"),
                ("market_cap_usd_bn", "type number"),
                ("share_of_pie_pct", "type number"),
                ("m2_deflated_index", "type number"),
                ("real_cpi_deflated_index", "type number"),
                ("is_carried_forward", "type logical"),
                ("source_type", "type text"),
            ],
        },
        {
            "name": "fact_cantillon_attribution",
            "csv": "fact_cantillon_attribution.csv",
            "columns": [
                {"name": "regime_name", "dataType": "string"},
                {"name": "regime_type", "dataType": "string"},
                {"name": "start_date_key", "dataType": "int64", "formatString": "0"},
                {"name": "end_date_key", "dataType": "int64", "formatString": "0"},
                {"name": "region_code", "dataType": "string"},
                {"name": "macro_sector", "dataType": "string"},
                {"name": "start_share_pct", "dataType": "double", "summarizeBy": "average"},
                {"name": "end_share_pct", "dataType": "double", "summarizeBy": "average"},
                {"name": "delta_share_bps", "dataType": "double", "summarizeBy": "sum"},
                {"name": "sector_cap_growth_pct", "dataType": "double", "summarizeBy": "average"},
                {"name": "regional_m2_growth_pct", "dataType": "double", "summarizeBy": "average"},
                {"name": "excess_over_m2_pct", "dataType": "double", "summarizeBy": "average"},
                {"name": "rolling_liquidity_beta", "dataType": "double", "summarizeBy": "average"},
            ],
            "m_types": [
                ("regime_name", "type text"),
                ("regime_type", "type text"),
                ("start_date_key", "Int64.Type"),
                ("end_date_key", "Int64.Type"),
                ("region_code", "type text"),
                ("macro_sector", "type text"),
                ("start_share_pct", "type number"),
                ("end_share_pct", "type number"),
                ("delta_share_bps", "type number"),
                ("sector_cap_growth_pct", "type number"),
                ("regional_m2_growth_pct", "type number"),
                ("excess_over_m2_pct", "type number"),
                ("rolling_liquidity_beta", "type number"),
            ],
        },
    ]

    for spec in table_specs:
        tname = spec["name"]
        lines = [
            f"table {tname}",
            f"\tlineageTag: {_det_uuid(f'table:{tname}')}",
        ]
        if spec.get("dataCategory"):
            lines.append(f"\tdataCategory: {spec['dataCategory']}")
        lines.append("")
        for col in spec["columns"]:
            lines.append(_format_tmdl_column(col, tname))
            lines.append("")
        lines.append(_format_m_table_partition(tname, spec["csv"], spec["m_types"]))
        lines.append("")
        lines.append("\tannotation PBI_ResultType = Table")
        lines.append("")
        _write_text(tables_dir / f"{tname}.tmdl", "\n".join(lines))

    # Disconnected Currency Toggle table for Page 1 USD vs. Local switching.
    currency_toggle_tmdl = "\n".join(
        [
            "table 'Currency Toggle'",
            f"\tlineageTag: {_det_uuid('table:Currency Toggle')}",
            "",
            "\tcolumn 'Currency Mode'",
            "\t\tdataType: string",
            f"\t\tlineageTag: {_det_uuid('col:Currency Toggle.Currency Mode')}",
            "\t\tsummarizeBy: none",
            "\t\tsourceColumn: Currency Mode",
            "",
            "\t\tannotation SummarizationSetBy = Automatic",
            "",
            "\tpartition 'Currency Toggle' = m",
            "\t\tmode: import",
            "\t\tsource =",
            "\t\t\tlet",
            '\t\t\t\tCurrencyModes = #table(type table [#"Currency Mode" = text], {{"USD"}, {"Local"}})',
            "\t\t\tin",
            "\t\t\t\tCurrencyModes",
            "",
            "\tannotation PBI_ResultType = Table",
            "",
        ]
    )
    _write_text(tables_dir / "Currency Toggle.tmdl", currency_toggle_tmdl)

    # Dedicated _Measures table with all DAX measures grouped into Display Folders.
    # All trillion-scale USD measures use "$#,##0,.0\"T\"" (comma immediately before decimal point
    # divides Billions by 1,000 cleanly -> "$105.5T") and evaluate on a common AsOfDateKey via SUMX.
    measures = [
        # 01_Liquidity
        (
            "Global M2 Liquidity (USD Bn)",
            """
VAR AsOfDateKey =
    CALCULATE (
        MAX ( fact_liquidity[date_key] ),
        REMOVEFILTERS ( dim_region ),
        dim_liquidity_tier[tier_code] IN { "M2", "M3" }
    )
RETURN
    IF (
        NOT ISBLANK ( AsOfDateKey ),
        SUMX (
            VALUES ( dim_region[region_code] ),
            VAR RegCode = dim_region[region_code]
            VAR TargetTier = IF ( RegCode = "US", "M2", "M3" )
            RETURN
                CALCULATE (
                    SUM ( fact_liquidity[amount_usd_bn] ),
                    dim_liquidity_tier[tier_code] = TargetTier,
                    fact_liquidity[date_key] = AsOfDateKey
                )
        )
    )
""",
            "01_Liquidity",
            '$#,##0,.0"T"',
            "Global M2 / Broad Liquidity in USD Trillions (US M2 + non-US M3 on common AsOfDate).",
        ),
        (
            "Broad Money M3 (USD Bn)",
            """
VAR AsOfDateKey =
    CALCULATE (
        MAX ( fact_liquidity[date_key] ),
        REMOVEFILTERS ( dim_region ),
        dim_liquidity_tier[tier_code] = "M3"
    )
RETURN
    IF (
        NOT ISBLANK ( AsOfDateKey ),
        SUMX (
            VALUES ( dim_region[region_code] ),
            CALCULATE (
                SUM ( fact_liquidity[amount_usd_bn] ),
                dim_liquidity_tier[tier_code] = "M3",
                fact_liquidity[date_key] = AsOfDateKey
            )
        )
    )
""",
            "01_Liquidity",
            '$#,##0,.0"T"',
            "Broad Money (M3) in USD Trillions evaluated on a common AsOfDate (no tier double-counting).",
        ),
        (
            "Total Liquidity (USD Bn)",
            """
VAR AsOfDateKey =
    CALCULATE (
        MAX ( fact_liquidity[date_key] ),
        REMOVEFILTERS ( dim_region )
    )
RETURN
    IF (
        NOT ISBLANK ( AsOfDateKey ),
        SUMX (
            VALUES ( dim_region[region_code] ),
            CALCULATE (
                SUM ( fact_liquidity[amount_usd_bn] ),
                fact_liquidity[date_key] = AsOfDateKey
            )
        )
    )
""",
            "01_Liquidity",
            '$#,##0,.0"T"',
            "Semi-additive latest-date liquidity stock in USD Trillions evaluated on a common AsOfDate.",
        ),
        (
            "Total Liquidity (Local Bn)",
            """
VAR AsOfDateKey =
    CALCULATE ( MAX ( fact_liquidity[date_key] ) )
VAR DistinctCurrencies =
    DISTINCTCOUNT ( dim_region[currency_code] )
RETURN
    IF (
        DistinctCurrencies = 1 && NOT ISBLANK ( AsOfDateKey ),
        CALCULATE (
            SUM ( fact_liquidity[amount_local_bn] ),
            fact_liquidity[date_key] = AsOfDateKey
        ),
        BLANK ()
    )
""",
            "01_Liquidity",
            '#,##0,.0"T"',
            "Semi-additive latest-date liquidity in local currency Trillions (single-region context only).",
        ),
        (
            "Selected Liquidity (USD / Local)",
            """
VAR Mode =
    SELECTEDVALUE ( 'Currency Toggle'[Currency Mode], "USD" )
RETURN
    SWITCH (
        Mode,
        "Local", [Total Liquidity (Local Bn)],
        [Total Liquidity (USD Bn)]
    )
""",
            "01_Liquidity",
            '#,##0,.0"T"',
            "Switches dynamically between USD and Local Currency Trillions via Currency Toggle.",
        ),
        (
            "Global Liquidity Share %",
            """
VAR AsOfDateKey =
    CALCULATE (
        MAX ( fact_liquidity[date_key] ),
        REMOVEFILTERS ( dim_region )
    )
VAR RegionLiquidity =
    SUMX (
        VALUES ( dim_region[region_code] ),
        CALCULATE (
            SUM ( fact_liquidity[amount_usd_bn] ),
            fact_liquidity[date_key] = AsOfDateKey
        )
    )
VAR GlobalTierLiquidity =
    CALCULATE (
        SUM ( fact_liquidity[amount_usd_bn] ),
        REMOVEFILTERS ( dim_region ),
        fact_liquidity[date_key] = AsOfDateKey
    )
RETURN
    DIVIDE ( RegionLiquidity, GlobalTierLiquidity )
""",
            "01_Liquidity",
            "0.0%",
            "Region's percentage share of global liquidity on the common AsOfDate (sums to exact 100%).",
        ),
        (
            "Global Broad Money Share %",
            """
VAR AsOfDateKey =
    CALCULATE (
        MAX ( fact_liquidity[date_key] ),
        REMOVEFILTERS ( dim_region ),
        dim_liquidity_tier[tier_code] = "M3"
    )
VAR RegionM3 =
    SUMX (
        VALUES ( dim_region[region_code] ),
        CALCULATE (
            SUM ( fact_liquidity[amount_usd_bn] ),
            dim_liquidity_tier[tier_code] = "M3",
            fact_liquidity[date_key] = AsOfDateKey
        )
    )
VAR GlobalM3 =
    CALCULATE (
        SUM ( fact_liquidity[amount_usd_bn] ),
        REMOVEFILTERS ( dim_region ),
        dim_liquidity_tier[tier_code] = "M3",
        fact_liquidity[date_key] = AsOfDateKey
    )
RETURN
    DIVIDE ( RegionM3, GlobalM3 )
""",
            "01_Liquidity",
            "0.0%",
            "Region's exact percentage share of global M3 Broad Money on the common AsOfDate.",
        ),
        (
            "YoY Liquidity Impulse % (USD)",
            """
VAR SelectedTier =
    SELECTEDVALUE ( dim_liquidity_tier[tier_code], "M3" )
VAR AsOfDateKey =
    CALCULATE (
        MAX ( fact_liquidity[date_key] ),
        REMOVEFILTERS ( dim_region ),
        dim_liquidity_tier[tier_code] = SelectedTier
    )
VAR CurrentDate =
    CALCULATE ( MAX ( dim_date[date] ), dim_date[date_key] = AsOfDateKey )
VAR PriorYearDate =
    EOMONTH ( CurrentDate, -12 )
VAR CurrentVal =
    SUMX (
        VALUES ( dim_region[region_code] ),
        CALCULATE (
            SUM ( fact_liquidity[amount_usd_bn] ),
            dim_liquidity_tier[tier_code] = SelectedTier,
            fact_liquidity[date_key] = AsOfDateKey
        )
    )
VAR PriorVal =
    SUMX (
        VALUES ( dim_region[region_code] ),
        CALCULATE (
            SUM ( fact_liquidity[amount_usd_bn] ),
            REMOVEFILTERS ( dim_date ),
            dim_date[date] = PriorYearDate,
            dim_liquidity_tier[tier_code] = SelectedTier
        )
    )
RETURN
    DIVIDE ( CurrentVal - PriorVal, PriorVal )
""",
            "01_Liquidity",
            "+0.0%;-0.0%;0.0%",
            "Year-over-year USD liquidity impulse on common AsOfDate (defaults to M3 Broad Money to avoid tier overlap).",
        ),
        (
            "YoY Liquidity Impulse % (Local)",
            """
VAR MaxDateKey =
    CALCULATE ( MAX ( fact_liquidity[date_key] ) )
RETURN
    CALCULATE (
        AVERAGE ( fact_liquidity[yoy_growth_pct] ) / 100.0,
        fact_liquidity[date_key] = MaxDateKey
    )
""",
            "01_Liquidity",
            "+0.0%;-0.0%;0.0%",
            "Domestic local-currency YoY monetary growth.",
        ),
        (
            "YoY Liquidity Impulse % (Clean / Excl. Breaks)",
            """
VAR HasBreakInWindow =
    CALCULATE (
        COUNTROWS ( fact_liquidity ),
        fact_liquidity[is_definition_break] = TRUE ()
    ) > 0
RETURN
    IF ( HasBreakInWindow, BLANK (), [YoY Liquidity Impulse % (Local)] )
""",
            "01_Liquidity",
            "+0.0%;-0.0%;0.0%",
            "YoY monetary impulse excluding structural definition breaks (e.g. May 2020 US M1).",
        ),
        (
            "Money Multiplier (M2 / M0)",
            """
VAR M2Val =
    CALCULATE ( [Total Liquidity (USD Bn)], dim_liquidity_tier[tier_code] = "M2" )
VAR M0Val =
    CALCULATE ( [Total Liquidity (USD Bn)], dim_liquidity_tier[tier_code] = "M0_CB" )
RETURN
    DIVIDE ( M2Val, M0Val )
""",
            "01_Liquidity",
            '0.00"x"',
            "Ratio of M2 money stock to Monetary Base (M0_CB).",
        ),
        (
            "Broad Money Multiplier (M3 / M1)",
            """
VAR M3Val =
    CALCULATE ( [Total Liquidity (USD Bn)], dim_liquidity_tier[tier_code] = "M3" )
VAR M1Val =
    CALCULATE ( [Total Liquidity (USD Bn)], dim_liquidity_tier[tier_code] = "M1" )
RETURN
    DIVIDE ( M3Val, M1Val )
""",
            "01_Liquidity",
            '0.00"x"',
            "Ratio of Broad Money (M3) to Narrow Money (M1).",
        ),
        (
            "Definition Break Note",
            """
CALCULATE (
    FIRSTNONBLANK ( fact_liquidity[break_note], 1 ),
    fact_liquidity[is_definition_break] = TRUE ()
)
""",
            "01_Liquidity",
            None,
            "Returns annotation text when a structural definition break is in scope.",
        ),
        # 02_Capital_Allocation
        (
            "Sector Market Cap (USD Bn)",
            """
VAR MaxDateKey =
    CALCULATE (
        MAX ( fact_capital_allocation[date_key] ),
        fact_capital_allocation[source_type] = "ken_french_live"
    )
RETURN
    IF (
        NOT ISBLANK ( MaxDateKey ),
        CALCULATE (
            SUM ( fact_capital_allocation[market_cap_usd_bn] ),
            fact_capital_allocation[source_type] = "ken_french_live",
            fact_capital_allocation[date_key] = MaxDateKey
        )
    )
""",
            "02_Capital_Allocation",
            '$#,##0,.0"T"',
            "Latest-date US equity market cap in USD Trillions (1926-Present Ken French).",
        ),
        (
            "Sector Share of Pie %",
            """
VAR MaxDateKey =
    CALCULATE (
        MAX ( fact_capital_allocation[date_key] ),
        fact_capital_allocation[source_type] IN { "historical_benchmark", "ken_french_live" }
    )
RETURN
    IF (
        NOT ISBLANK ( MaxDateKey ),
        CALCULATE (
            SUM ( fact_capital_allocation[share_of_pie_pct] ) / 100.0,
            fact_capital_allocation[source_type] IN { "historical_benchmark", "ken_french_live" },
            fact_capital_allocation[date_key] = MaxDateKey
        )
    )
""",
            "02_Capital_Allocation",
            "0.0%",
            "Unified 1800-Present sector Share of the Pie %.",
        ),
        (
            "Buffett Anchor (Consumer Staples) Share %",
            """
CALCULATE (
    [Sector Share of Pie %],
    dim_sector[is_buffett_anchor] = TRUE ()
)
""",
            "02_Capital_Allocation",
            "0.0%",
            "Consumer Staples equity market share (Buffett Anchor baseline).",
        ),
        (
            "Market Cap / M2 Ratio",
            """
VAR MaxDateKey =
    CALCULATE (
        MAX ( fact_capital_allocation[date_key] ),
        fact_capital_allocation[source_type] = "ken_french_live"
    )
VAR SectorCap =
    CALCULATE (
        SUM ( fact_capital_allocation[market_cap_usd_bn] ),
        fact_capital_allocation[source_type] = "ken_french_live",
        fact_capital_allocation[date_key] = MaxDateKey
    )
VAR USM2 =
    CALCULATE (
        SUM ( fact_liquidity[amount_usd_bn] ),
        REMOVEFILTERS ( dim_sector ),
        dim_region[region_code] = "US",
        dim_liquidity_tier[tier_code] = "M2",
        fact_liquidity[date_key] = MaxDateKey
    )
RETURN
    DIVIDE ( SectorCap, USM2 )
""",
            "02_Capital_Allocation",
            '0.00"x"',
            "Liquidity-adjusted valuation ratio (Equity Market Cap / US M2).",
        ),
        (
            "M2-Deflated Growth Index (Base 100)",
            """
VAR BaseDateKey =
    CALCULATE (
        MIN ( fact_capital_allocation[date_key] ),
        ALLSELECTED ( dim_date ),
        fact_capital_allocation[source_type] = "ken_french_live",
        fact_capital_allocation[m2_deflated_index] > 0
    )
VAR CurrentRatio = [Market Cap / M2 Ratio]
VAR BaseRatio =
    CALCULATE (
        [Market Cap / M2 Ratio],
        REMOVEFILTERS ( dim_date ),
        dim_date[date_key] = BaseDateKey
    )
RETURN
    DIVIDE ( CurrentRatio, BaseRatio ) * 100.0
""",
            "02_Capital_Allocation",
            "#,##0.0",
            "Sector Market Cap / US M2 rebased to 100 at the start of the active slicer range.",
        ),
        (
            "Real CPI-Deflated Index (Base 100)",
            """
VAR MaxDateKey =
    CALCULATE (
        MAX ( fact_capital_allocation[date_key] ),
        fact_capital_allocation[source_type] = "ken_french_live"
    )
RETURN
    CALCULATE (
        AVERAGE ( fact_capital_allocation[real_cpi_deflated_index] ),
        fact_capital_allocation[source_type] = "ken_french_live",
        fact_capital_allocation[date_key] = MaxDateKey
    )
""",
            "02_Capital_Allocation",
            "#,##0.0",
            "CPI-deflated real equity market capitalization index.",
        ),
        (
            "Excess Growth Over M2 % (YoY)",
            """
VAR MaxDateKey =
    CALCULATE (
        MAX ( fact_capital_allocation[date_key] ),
        fact_capital_allocation[source_type] = "ken_french_live"
    )
VAR CurrentDate =
    CALCULATE ( MAX ( dim_date[date] ), dim_date[date_key] = MaxDateKey )
VAR PriorYearDate =
    EOMONTH ( CurrentDate, -12 )
VAR CurrCap = [Sector Market Cap (USD Bn)]
VAR PrevCap =
    CALCULATE (
        SUM ( fact_capital_allocation[market_cap_usd_bn] ),
        REMOVEFILTERS ( dim_date ),
        dim_date[date] = PriorYearDate,
        fact_capital_allocation[source_type] = "ken_french_live"
    )
VAR CapGrowth = DIVIDE ( CurrCap - PrevCap, PrevCap )
VAR M2Growth =
    CALCULATE (
        [YoY Liquidity Impulse % (Local)],
        REMOVEFILTERS ( dim_sector ),
        dim_region[region_code] = "US",
        dim_liquidity_tier[tier_code] = "M2"
    )
RETURN
    IF ( NOT ISBLANK ( CapGrowth ) && NOT ISBLANK ( M2Growth ), CapGrowth - M2Growth )
""",
            "02_Capital_Allocation",
            "+0.0%;-0.0%;0.0%",
            "YoY sector market-cap growth minus YoY US M2 expansion.",
        ),
        (
            "Staples Anchor Stability (10Y Rolling StdDev)",
            """
VAR AnchorDate = MAX ( dim_date[date] )
VAR Rolling10Y =
    DATESINPERIOD ( dim_date[date], AnchorDate, -10, YEAR )
VAR MonthlyShares =
    ADDCOLUMNS (
        SUMMARIZE (
            CALCULATETABLE (
                fact_capital_allocation,
                Rolling10Y,
                fact_capital_allocation[source_type] = "ken_french_live",
                dim_sector[is_buffett_anchor] = TRUE ()
            ),
            dim_date[date_key]
        ),
        "@StaplesShare",
            CALCULATE (
                SUM ( fact_capital_allocation[share_of_pie_pct] ) / 100.0,
                fact_capital_allocation[source_type] = "ken_french_live",
                dim_sector[is_buffett_anchor] = TRUE ()
            )
    )
RETURN
    IF ( COUNTROWS ( MonthlyShares ) >= 24, STDEVX.P ( MonthlyShares, [@StaplesShare] ), BLANK () )
""",
            "02_Capital_Allocation",
            "0.00%",
            "Rolling 10-year standard deviation of Consumer Staples market share.",
        ),
        (
            "Regional Equity Market Cap (USD Bn)",
            """
VAR AsOfDateKey =
    CALCULATE (
        MAX ( fact_capital_allocation[date_key] ),
        REMOVEFILTERS ( dim_region ),
        fact_capital_allocation[source_type] IN { "worldbank_regional_mcap", "worldbank_ez_member_sum" }
    )
RETURN
    IF (
        NOT ISBLANK ( AsOfDateKey ),
        SUMX (
            VALUES ( dim_region[region_code] ),
            CALCULATE (
                SUM ( fact_capital_allocation[market_cap_usd_bn] ),
                fact_capital_allocation[source_type] IN { "worldbank_regional_mcap", "worldbank_ez_member_sum" },
                fact_capital_allocation[date_key] = AsOfDateKey
            )
        )
    )
""",
            "02_Capital_Allocation",
            '$#,##0,.0"T"',
            "World Bank regional domestic equity market capitalization in USD Trillions on common AsOfDate.",
        ),
        (
            "Share of Global Equity Capital %",
            """
VAR AsOfDateKey =
    CALCULATE (
        MAX ( fact_capital_allocation[date_key] ),
        REMOVEFILTERS ( dim_region ),
        fact_capital_allocation[source_type] IN { "worldbank_regional_mcap", "worldbank_ez_member_sum" }
    )
VAR RegionMcap =
    SUMX (
        VALUES ( dim_region[region_code] ),
        CALCULATE (
            SUM ( fact_capital_allocation[market_cap_usd_bn] ),
            fact_capital_allocation[source_type] IN { "worldbank_regional_mcap", "worldbank_ez_member_sum" },
            fact_capital_allocation[date_key] = AsOfDateKey
        )
    )
VAR GlobalMcap =
    CALCULATE (
        SUM ( fact_capital_allocation[market_cap_usd_bn] ),
        REMOVEFILTERS ( dim_region ),
        fact_capital_allocation[source_type] IN { "worldbank_regional_mcap", "worldbank_ez_member_sum" },
        fact_capital_allocation[date_key] = AsOfDateKey
    )
RETURN
    DIVIDE ( RegionMcap, GlobalMcap )
""",
            "02_Capital_Allocation",
            "0.0%",
            "Region's percentage share of global tracked equity market capitalization on common AsOfDate.",
        ),
        (
            "Equity vs Liquidity Share Gap (bps)",
            """
VAR EqShare = [Share of Global Equity Capital %]
VAR LiqShare = [Global Broad Money Share %]
RETURN
    IF ( NOT ISBLANK ( EqShare ) && NOT ISBLANK ( LiqShare ), ( EqShare - LiqShare ) * 10000 )
""",
            "02_Capital_Allocation",
            '+#,##0" bps";-#,##0" bps";0" bps"',
            "Global Equity Share minus Global M3 Liquidity Share in basis points.",
        ),
        # 03_Cantillon_Analytics
        (
            "Dynamic Regime Start Share %",
            """
VAR StartDateKey =
    CALCULATE (
        MIN ( fact_capital_allocation[date_key] ),
        ALLSELECTED ( dim_date ),
        fact_capital_allocation[source_type] IN { "historical_benchmark", "ken_french_live" }
    )
RETURN
    CALCULATE (
        SUM ( fact_capital_allocation[share_of_pie_pct] ) / 100.0,
        REMOVEFILTERS ( dim_date ),
        dim_date[date_key] = StartDateKey,
        fact_capital_allocation[source_type] IN { "historical_benchmark", "ken_french_live" }
    )
""",
            "03_Cantillon_Analytics",
            "0.00%",
            "Sector Share of Pie % at the start of the active slicer date range.",
        ),
        (
            "Dynamic Regime End Share %",
            """
VAR EndDateKey =
    CALCULATE (
        MAX ( fact_capital_allocation[date_key] ),
        ALLSELECTED ( dim_date ),
        fact_capital_allocation[source_type] IN { "historical_benchmark", "ken_french_live" }
    )
RETURN
    CALCULATE (
        SUM ( fact_capital_allocation[share_of_pie_pct] ) / 100.0,
        REMOVEFILTERS ( dim_date ),
        dim_date[date_key] = EndDateKey,
        fact_capital_allocation[source_type] IN { "historical_benchmark", "ken_french_live" }
    )
""",
            "03_Cantillon_Analytics",
            "0.00%",
            "Sector Share of Pie % at the end of the active slicer date range.",
        ),
        (
            "Dynamic Regime Delta (bps)",
            """
VAR StartShare = [Dynamic Regime Start Share %]
VAR EndShare = [Dynamic Regime End Share %]
RETURN
    IF (
        NOT ISBLANK ( StartShare ) && NOT ISBLANK ( EndShare ),
        ( EndShare - StartShare ) * 10000
    )
""",
            "03_Cantillon_Analytics",
            '+#,##0" bps";-#,##0" bps";0" bps"',
            "Change in Share of Pie (bps) across any user-selected date range or regime.",
        ),
        (
            "Cantillon Start Share %",
            "AVERAGE ( fact_cantillon_attribution[start_share_pct] ) / 100.0",
            "03_Cantillon_Analytics",
            "0.0%",
            "Macro sector Share of Pie % at the start of the selected regime.",
        ),
        (
            "Cantillon End Share %",
            "AVERAGE ( fact_cantillon_attribution[end_share_pct] ) / 100.0",
            "03_Cantillon_Analytics",
            "0.0%",
            "Macro sector Share of Pie % at the end of the selected regime.",
        ),
        (
            "Cantillon Share Delta (bps)",
            "SUM ( fact_cantillon_attribution[delta_share_bps] )",
            "03_Cantillon_Analytics",
            '+#,##0" bps";-#,##0" bps";0" bps"',
            "Pre-aggregated regime Share of Pie delta in basis points.",
        ),
        (
            "Cantillon Bar Color",
            'IF ( [Cantillon Share Delta (bps)] >= 0, "#059669", "#DC2626" )',
            "03_Cantillon_Analytics",
            None,
            "Conditional hex color: emerald (#059669) for positive share gains, coral (#DC2626) for share losses.",
        ),
        (
            "Cantillon Sector Growth %",
            "AVERAGE ( fact_cantillon_attribution[sector_cap_growth_pct] ) / 100.0",
            "03_Cantillon_Analytics",
            "+0.0%;-0.0%;0.0%",
            "Cumulative sector market-cap growth during the selected regime.",
        ),
        (
            "Cantillon M2 Growth %",
            "AVERAGE ( fact_cantillon_attribution[regional_m2_growth_pct] ) / 100.0",
            "03_Cantillon_Analytics",
            "+0.0%;-0.0%;0.0%",
            "Cumulative regional M2 expansion during the selected regime.",
        ),
        (
            "Cantillon Excess Over M2 %",
            "AVERAGE ( fact_cantillon_attribution[excess_over_m2_pct] ) / 100.0",
            "03_Cantillon_Analytics",
            "+0.0%;-0.0%;0.0%",
            "Sector market-cap growth minus M2 expansion during the selected regime.",
        ),
        (
            "Rolling Liquidity Beta (36M)",
            "AVERAGE ( fact_cantillon_attribution[rolling_liquidity_beta] )",
            "03_Cantillon_Analytics",
            '0.00"x"',
            "36-month rolling OLS liquidity sensitivity of sector YoY growth to M2 YoY growth.",
        ),
    ]

    measure_lines = [
        "table _Measures",
        f"\tlineageTag: {_det_uuid('table:_Measures')}",
        "",
    ]
    for m_name, m_dax, m_folder, m_fmt, m_desc in measures:
        measure_lines.append(_format_tmdl_measure(m_name, m_dax, m_folder, m_fmt, m_desc))
        measure_lines.append("")

    # Hidden placeholder column + empty M partition makes Power BI render _Measures as a Measure Group icon.
    measure_lines.extend(
        [
            "\tcolumn Placeholder",
            "\t\tdataType: string",
            "\t\tisHidden",
            f"\t\tlineageTag: {_det_uuid('col:_Measures.Placeholder')}",
            "\t\tsummarizeBy: none",
            "\t\tsourceColumn: Placeholder",
            "",
            "\tpartition _Measures = m",
            "\t\tmode: import",
            "\t\tsource =",
            "\t\t\tlet",
            '\t\t\t\tEmptyMeasureTable = #table(type table [Placeholder = text], {})',
            "\t\t\tin",
            "\t\t\t\tEmptyMeasureTable",
            "",
            "\tannotation PBI_ResultType = Table",
            "",
        ]
    )
    _write_text(tables_dir / "_Measures.tmdl", "\n".join(measure_lines))


# =============================================================================
# 3. PBIR REPORT, CUSTOM THEME & 4 CODED PAGES
# =============================================================================

SCHEMA_VISUAL = "https://developer.microsoft.com/json-schemas/fabric/item/report/definition/visualContainer/2.0.0/schema.json"
SCHEMA_PAGE = "https://developer.microsoft.com/json-schemas/fabric/item/report/definition/page/2.0.0/schema.json"
SCHEMA_PAGES = "https://developer.microsoft.com/json-schemas/fabric/item/report/definition/pagesMetadata/1.0.0/schema.json"
SCHEMA_REPORT = "https://developer.microsoft.com/json-schemas/fabric/item/report/definition/report/2.0.0/schema.json"
SCHEMA_VERSION = "https://developer.microsoft.com/json-schemas/fabric/item/report/definition/versionMetadata/1.0.0/schema.json"
SCHEMA_BOOKMARKS = "https://developer.microsoft.com/json-schemas/fabric/item/report/definition/bookmarksMetadata/1.0.0/schema.json"
SCHEMA_BOOKMARK = "https://developer.microsoft.com/json-schemas/fabric/item/report/definition/bookmark/1.4.0/schema.json"


def _col_field(
    entity: str,
    prop: str,
    display_name: str | None = None,
) -> dict[str, Any]:
    proj: dict[str, Any] = {
        "field": {
            "Column": {
                "Expression": {"SourceRef": {"Entity": entity}},
                "Property": prop,
            }
        },
        "queryRef": f"{entity}.{prop}",
        "nativeQueryRef": display_name or prop,
        "active": True,
    }
    if display_name:
        proj["displayName"] = display_name
    return proj


def _agg_col_field(entity: str, prop: str, agg_fn: int = 1) -> dict[str, Any]:
    """Aggregation wrapper (0=Sum, 1=Average, 3=Min, 4=Max)."""
    return {
        "field": {
            "Aggregation": {
                "Expression": {
                    "Column": {
                        "Expression": {"SourceRef": {"Entity": entity}},
                        "Property": prop,
                    }
                },
                "Function": agg_fn,
            }
        },
        "queryRef": f"Avg({entity}.{prop})" if agg_fn == 1 else f"Sum({entity}.{prop})",
    }


def _meas_field(
    prop: str,
    entity: str = "_Measures",
    display_name: str | None = None,
    active: bool = False,
) -> dict[str, Any]:
    proj: dict[str, Any] = {
        "field": {
            "Measure": {
                "Expression": {"SourceRef": {"Entity": entity}},
                "Property": prop,
            }
        },
        "queryRef": f"{entity}.{prop}",
        "nativeQueryRef": display_name or prop,
    }
    if display_name:
        proj["displayName"] = display_name
    if active:
        proj["active"] = True
    return proj


def _literal_color(hex_code: str) -> dict[str, Any]:
    return {"solid": {"color": {"expr": {"Literal": {"Value": f"'{hex_code}'"}}}}}


def _sector_data_point_colors() -> list[dict[str, Any]]:
    """Lock Deep Emerald (#059669) to Consumer Staples and Electric Blue (#2563EB) to Technology."""
    sector_palette = {
        "Consumer Staples": "#059669",
        "Technology & Software": "#2563EB",
        "Healthcare": "#475569",
        "Utilities & Telecom": "#64748B",
        "Energy & Materials": "#94A3B8",
        "Industrials & Transport": "#334155",
        "Financials": "#CBD5E1",
        "Consumer Discretionary & Other": "#1E293B",
    }
    return [
        {
            "properties": {"fill": _literal_color(color)},
            "selector": {"data": [{"scopeId": {"Comparison": {
                "ComparisonKind": 0,
                "Left": {"Column": {"Expression": {"SourceRef": {"Entity": "dim_sector"}}, "Property": "macro_sector"}},
                "Right": {"Literal": {"Value": f"'{sector}'"}},
            }}}]},
        }
        for sector, color in sector_palette.items()
    ]


def _make_visual(
    name: str,
    visual_type: str,
    x: int,
    y: int,
    width: int,
    height: int,
    z: int,
    query_state: dict[str, Any] | None = None,
    title: str | None = None,
    objects: dict[str, Any] | None = None,
    filters: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    visual_obj: dict[str, Any] = {"visualType": visual_type}
    if query_state is not None:
        visual_obj["query"] = {"queryState": query_state}
    if objects:
        visual_obj["objects"] = objects
    if title:
        visual_obj["visualContainerObjects"] = {
            "title": [
                {
                    "properties": {
                        "show": {"expr": {"Literal": {"Value": "true"}}},
                        "text": {"expr": {"Literal": {"Value": f"'{title}'"}}},
                        "fontColor": _literal_color("#0F172A"),
                        "fontSize": {"expr": {"Literal": {"Value": "11D"}}},
                    }
                }
            ],
            "background": [
                {
                    "properties": {
                        "show": {"expr": {"Literal": {"Value": "true"}}},
                        "color": _literal_color("#FFFFFF"),
                    }
                }
            ],
            "border": [
                {
                    "properties": {
                        "show": {"expr": {"Literal": {"Value": "true"}}},
                        "color": _literal_color("#E2E8F0"),
                        "radius": {"expr": {"Literal": {"Value": "6D"}}},
                    }
                }
            ],
        }

    container: dict[str, Any] = {
        "$schema": SCHEMA_VISUAL,
        "name": name,
        "position": {
            "x": x,
            "y": y,
            "z": z,
            "height": height,
            "width": width,
            "tabOrder": z,
        },
        "visual": visual_obj,
    }
    if filters:
        container["filterConfig"] = {"filters": filters}
    return container


def _make_kpi_card(
    name: str,
    x: int,
    y: int,
    width: int,
    height: int,
    z: int,
    title: str,
    measure_name: str,
) -> dict[str, Any]:
    """Create a KPI card with labelDisplayUnits=None (1D) and hidden categoryLabels to prevent clipping."""
    return _make_visual(
        name=name,
        visual_type="card",
        x=x,
        y=y,
        width=width,
        height=height,
        z=z,
        title=title,
        query_state={"Values": {"projections": [_meas_field(measure_name)]}},
        objects={
            "labels": [
                {
                    "properties": {
                        "labelDisplayUnits": {"expr": {"Literal": {"Value": "1D"}}},
                    }
                }
            ],
            "categoryLabels": [
                {
                    "properties": {
                        "show": {"expr": {"Literal": {"Value": "false"}}},
                    }
                }
            ],
        },
    )


def _make_header_textbox(name: str, heading: str, subtitle: str) -> dict[str, Any]:
    return {
        "$schema": SCHEMA_VISUAL,
        "name": name,
        "position": {"x": 16, "y": 8, "z": 1, "height": 74, "width": 660, "tabOrder": 1},
        "visual": {
            "visualType": "textbox",
            "objects": {
                "general": [
                    {
                        "properties": {
                            "paragraphs": [
                                {
                                    "textRuns": [
                                        {
                                            "value": heading,
                                            "textStyle": {
                                                "fontFamily": "Segoe UI Semibold",
                                                "fontSize": "15pt",
                                                "color": "#0F172A",
                                            },
                                        }
                                    ]
                                },
                                {
                                    "textRuns": [
                                        {
                                            "value": subtitle,
                                            "textStyle": {
                                                "fontFamily": "Segoe UI",
                                                "fontSize": "9pt",
                                                "color": "#475569",
                                            },
                                        }
                                    ]
                                },
                            ]
                        }
                    }
                ]
            },
        },
    }


def _make_in_filter(
    filter_name: str,
    entity: str,
    prop: str,
    values: list[str],
) -> dict[str, Any]:
    return {
        "name": filter_name,
        "field": {
            "Column": {
                "Expression": {"SourceRef": {"Entity": entity}},
                "Property": prop,
            }
        },
        "type": "Categorical",
        "filter": {
            "Version": 2,
            "From": [{"Name": "t", "Entity": entity, "Type": 0}],
            "Where": [
                {
                    "Condition": {
                        "In": {
                            "Expressions": [
                                {"Column": {"Expression": {"SourceRef": {"Source": "t"}}, "Property": prop}}
                            ],
                            "Values": [[{"Literal": {"Value": f"'{v}'"}}] for v in values],
                        }
                    }
                }
            ],
        },
    }


def build_observatory_theme() -> None:
    """Create the institutional financial Power BI theme JSON."""
    theme = {
        "name": "Observatory Institutional Theme",
        "dataColors": [
            "#059669",  # 1: Deep Emerald — Consumer Staples (Buffett Anchor)
            "#2563EB",  # 2: Electric Blue — Technology & Software
            "#334155",  # 3: Slate 700 — Industrials & Transport
            "#475569",  # 4: Slate 600 — Healthcare
            "#64748B",  # 5: Slate 500 — Utilities & Telecom
            "#94A3B8",  # 6: Slate 400 — Energy & Materials
            "#CBD5E1",  # 7: Slate 300 — Financials
            "#1E293B",  # 8: Slate 800 — Consumer Discretionary & Other
        ],
        "background": "#F8FAFC",
        "foreground": "#0F172A",
        "foregroundNeutralSecondary": "#475569",
        "foregroundNeutralTertiary": "#94A3B8",
        "backgroundLight": "#FFFFFF",
        "backgroundNeutral": "#E2E8F0",
        "tableAccent": "#2563EB",
        "good": "#059669",
        "neutral": "#64748B",
        "bad": "#DC2626",
        "maximum": "#2563EB",
        "center": "#94A3B8",
        "minimum": "#DC2626",
        "textClasses": {
            "title": {
                "fontFace": "Segoe UI Semibold",
                "fontSize": 12,
                "color": "#0F172A",
            },
            "callout": {
                "fontFace": "Segoe UI Bold",
                "fontSize": 22,
                "color": "#0F172A",
            },
            "header": {
                "fontFace": "Segoe UI Semibold",
                "fontSize": 11,
                "color": "#0F172A",
            },
            "label": {
                "fontFace": "Segoe UI",
                "fontSize": 10,
                "color": "#475569",
            },
        },
        "visualStyles": {
            "*": {
                "*": {
                    "background": [{"color": {"solid": {"color": "#FFFFFF"}}, "transparency": 0}],
                    "border": [
                        {
                            "show": True,
                            "color": {"solid": {"color": "#E2E8F0"}},
                            "radius": 6,
                        }
                    ],
                    "visualHeader": [{"show": True}],
                }
            },
            "page": {
                "*": {
                    "background": [{"color": {"solid": {"color": "#F8FAFC"}}, "transparency": 0}],
                    "outspace": [{"color": {"solid": {"color": "#F1F5F9"}}}],
                }
            },
            "card": {
                "*": {
                    "labels": [
                        {
                            "color": {"solid": {"color": "#0F172A"}},
                            "fontSize": 22,
                            "labelDisplayUnits": 1,
                        }
                    ],
                    "categoryLabels": [{"show": False}],
                }
            },
            "lineChart": {
                "*": {
                    "valueAxis": [{"labelDisplayUnits": 1}],
                }
            },
            "areaChart": {
                "*": {
                    "valueAxis": [{"labelDisplayUnits": 1}],
                }
            },
            "clusteredBarChart": {
                "*": {
                    "valueAxis": [{"labelDisplayUnits": 1}],
                }
            },
            "scatterChart": {
                "*": {
                    "valueAxis": [{"labelDisplayUnits": 1}],
                    "categoryAxis": [{"labelDisplayUnits": 1}],
                }
            },
            "slicer": {
                "*": {
                    "header": [{"fontColor": {"solid": {"color": "#0F172A"}}, "textSize": 9}],
                    "items": [{"fontColor": {"solid": {"color": "#0F172A"}}, "background": {"solid": {"color": "#F8FAFC"}}}],
                }
            },
        },
    }
    _write_json(
        REPORT_ROOT / "StaticResources" / "SharedResources" / "BaseThemes" / "ObservatoryTheme.json",
        theme,
    )


def _write_page(
    page_id: str,
    display_name: str,
    visuals: list[dict[str, Any]],
    page_filters: list[dict[str, Any]] | None = None,
) -> None:
    page_dir = REPORT_ROOT / "definition" / "pages" / page_id
    page_json: dict[str, Any] = {
        "$schema": SCHEMA_PAGE,
        "name": page_id,
        "displayName": display_name,
        "displayOption": "FitToPage",
        "height": 720,
        "width": 1280,
    }
    if page_filters:
        page_json["filterConfig"] = {"filters": page_filters}
    _write_json(page_dir / "page.json", page_json)

    for visual in visuals:
        v_dir = page_dir / "visuals" / visual["name"]
        _write_json(v_dir / "visual.json", visual)


def build_report_pbir() -> None:
    """Generate definition.pbir, report.json, version.json, bookmarks, and 4 PBIR pages."""
    def_dir = REPORT_ROOT / "definition"

    _write_json(
        REPORT_ROOT / "definition.pbir",
        {
            "$schema": "https://developer.microsoft.com/json-schemas/fabric/item/report/definitionProperties/2.0.0/schema.json",
            "version": "4.0",
            "datasetReference": {
                "byPath": {
                    "path": "../LiquidityObservatory.SemanticModel",
                }
            },
        },
    )

    _write_json(
        def_dir / "version.json",
        {
            "$schema": SCHEMA_VERSION,
            "version": "2.0.0",
        },
    )

    _write_json(
        def_dir / "report.json",
        {
            "$schema": SCHEMA_REPORT,
            "themeCollection": {
                "baseTheme": {
                    "name": "ObservatoryTheme",
                    # report/2.0.0/schema.json requires reportVersionAtImport to be a string (not an object).
                    "reportVersionAtImport": "5.59",
                    "type": "SharedResources",
                }
            },
            "resourcePackages": [
                {
                    "name": "SharedResources",
                    "type": "SharedResources",
                    "items": [
                        {
                            "name": "ObservatoryTheme",
                            "path": "BaseThemes/ObservatoryTheme.json",
                            "type": "BaseTheme",
                        }
                    ],
                }
            ],
            "settings": {
                "useStylableVisualContainerHeader": True,
                "exportDataMode": "AllowSummarized",
                "defaultDrillFilterOtherVisuals": True,
            },
        },
    )

    # Bookmarks for Page 1 USD vs. Local Currency toggle.
    bookmarks_dir = def_dir / "bookmarks"
    _write_json(
        bookmarks_dir / "bookmarks.json",
        {
            "$schema": SCHEMA_BOOKMARKS,
            "items": [
                {"name": "bm_usd_currency"},
                {"name": "bm_local_currency"},
            ],
        },
    )
    for bm_id, bm_label, mode_val in [
        ("bm_usd_currency", "View in USD", "USD"),
        ("bm_local_currency", "View in Local Currency", "Local"),
    ]:
        _write_json(
            bookmarks_dir / f"{bm_id}.bookmark.json",
            {
                "$schema": SCHEMA_BOOKMARK,
                "displayName": bm_label,
                "name": bm_id,
                "options": {
                    "targetVisualNames": ["p1_slicer_currency"],
                    "suppressDisplay": True,
                },
                "explorationState": {
                    "version": "1.3",
                    "activeSection": "page1_liquidity",
                    "sections": {
                        "page1_liquidity": {
                            "visualContainers": {
                                "p1_slicer_currency": {
                                    "singleVisual": {
                                        "visualType": "slicer",
                                        "objects": {
                                            # bookmark/1.4.0/schema.json wraps object updates in "merge".
                                            "merge": {
                                                "general": [
                                                    {
                                                        "properties": {
                                                            "filter": {
                                                                "filter": {
                                                                    "Version": 2,
                                                                    "From": [{"Name": "c", "Entity": "Currency Toggle", "Type": 0}],
                                                                    "Where": [
                                                                        {
                                                                            "Condition": {
                                                                                "In": {
                                                                                    "Expressions": [
                                                                                        {
                                                                                            "Column": {
                                                                                                "Expression": {"SourceRef": {"Source": "c"}},
                                                                                                "Property": "Currency Mode",
                                                                                            }
                                                                                        }
                                                                                    ],
                                                                                    "Values": [[{"Literal": {"Value": f"'{mode_val}'"}}]],
                                                                                }
                                                                            }
                                                                        }
                                                                    ],
                                                                }
                                                            }
                                                        }
                                                    }
                                                ]
                                            }
                                        },
                                    }
                                }
                            }
                        }
                    },
                },
            },
        )

    page_ids = [
        "page1_liquidity",
        "page2_capital_rotation",
        "page3_cantillon_shocks",
        "page4_regional_deepdive",
    ]
    _write_json(
        def_dir / "pages" / "pages.json",
        {
            "$schema": SCHEMA_PAGES,
            "pageOrder": page_ids,
            "activePageName": "page1_liquidity",
        },
    )

    # -------------------------------------------------------------------------
    # PAGE 1: Global Liquidity Observatory (1280 x 720)
    # Top bar: y=8..82 (Header h=74 + Dropdown Slicers: Region, Currency, Year Range)
    # KPI row: y=92..172 (3 KPI cards with displayUnits=None & categoryLabels=off)
    # Charts:  y=184..706 (Left Multi-Line Monetary Tiers w=820, Right Multiplier Line w=412)
    # -------------------------------------------------------------------------
    page1_visuals = [
        _make_header_textbox(
            "p1_header",
            "Global Liquidity Observatory",
            "Multi-tier monetary aggregates (M0/CB, M1, M2, M3) across 6 core economies (USD & Local)",
        ),
        _make_visual(
            name="p1_slicer_region",
            visual_type="slicer",
            x=692,
            y=8,
            width=210,
            height=74,
            z=2,
            title="Region",
            query_state={"Values": {"projections": [_col_field("dim_region", "region_name")]}},
            objects={"data": [{"properties": {"mode": {"expr": {"Literal": {"Value": "'Dropdown'"}}}}}]},
        ),
        _make_visual(
            name="p1_slicer_currency",
            visual_type="slicer",
            x=914,
            y=8,
            width=165,
            height=74,
            z=3,
            title="Currency",
            query_state={"Values": {"projections": [_col_field("Currency Toggle", "Currency Mode")]}},
            objects={"data": [{"properties": {"mode": {"expr": {"Literal": {"Value": "'Dropdown'"}}}}}]},
        ),
        _make_visual(
            name="p1_slicer_year",
            visual_type="slicer",
            x=1091,
            y=8,
            width=173,
            height=74,
            z=4,
            title="Year Range",
            query_state={"Values": {"projections": [_col_field("dim_date", "year")]}},
            objects={"data": [{"properties": {"mode": {"expr": {"Literal": {"Value": "'Dropdown'"}}}}}]},
        ),
        _make_kpi_card(
            name="p1_kpi_global_m2",
            x=16,
            y=92,
            width=404,
            height=80,
            z=5,
            title="Total Global M2 / Broad Liquidity (USD)",
            measure_name="Global M2 Liquidity (USD Bn)",
        ),
        _make_kpi_card(
            name="p1_kpi_yoy_impulse",
            x=438,
            y=92,
            width=404,
            height=80,
            z=6,
            title="YoY Liquidity Impulse (M3 USD)",
            measure_name="YoY Liquidity Impulse % (USD)",
        ),
        _make_kpi_card(
            name="p1_kpi_multiplier",
            x=860,
            y=92,
            width=404,
            height=80,
            z=7,
            title="US Money Multiplier (M2 / M0)",
            measure_name="Money Multiplier (M2 / M0)",
        ),
        _make_visual(
            name="p1_chart_liquidity_tiers",
            visual_type="lineChart",
            x=16,
            y=184,
            width=820,
            height=522,
            z=8,
            title="Available Liquidity by Monetary Tier (Non-Stacked Multi-Line, USD / Local)",
            query_state={
                "Category": {"projections": [_col_field("dim_date", "date")]},
                "Series": {"projections": [_col_field("dim_liquidity_tier", "tier_name")]},
                "Y": {"projections": [_meas_field("Selected Liquidity (USD / Local)")]},
                "Tooltips": {"projections": [_meas_field("Definition Break Note")]},
            },
            objects={
                "valueAxis": [
                    {
                        "properties": {
                            "labelDisplayUnits": {"expr": {"Literal": {"Value": "1D"}}},
                        }
                    }
                ]
            },
        ),
        _make_visual(
            name="p1_chart_money_multiplier",
            visual_type="lineChart",
            x=852,
            y=184,
            width=412,
            height=522,
            z=9,
            title="Money Multiplier Dynamics (M2/M0 & M3/M1)",
            query_state={
                "Category": {"projections": [_col_field("dim_date", "date")]},
                "Y": {
                    "projections": [
                        _meas_field("Money Multiplier (M2 / M0)"),
                        _meas_field("Broad Money Multiplier (M3 / M1)"),
                    ]
                },
            },
            objects={
                "valueAxis": [
                    {
                        "properties": {
                            "labelDisplayUnits": {"expr": {"Literal": {"Value": "1D"}}},
                        }
                    }
                ]
            },
        ),
    ]
    _write_page("page1_liquidity", "1. Global Liquidity Observatory", page1_visuals)

    # -------------------------------------------------------------------------
    # PAGE 2: 200-Year Capital Rotation & The Buffett Anchor (1280 x 720)
    # Top bar: y=8..82 (Header h=74 + Dropdown Slicers: Data Horizon, Year Range)
    # KPI row: y=92..164 (3 KPI cards)
    # Charts:  y=176..706 (Left 100% Stacked Area w=730, Right M2-Deflated Line w=502)
    # -------------------------------------------------------------------------
    page2_visuals = [
        _make_header_textbox(
            "p2_header",
            "200-Year Capital Rotation & The Buffett Anchor",
            "1800–Present Share of the Pie (Consumer Staples locked at baseline in emerald) vs. M2-Deflated Growth",
        ),
        _make_visual(
            name="p2_slicer_horizon",
            visual_type="slicer",
            x=692,
            y=8,
            width=310,
            height=74,
            z=2,
            title="Data Horizon",
            query_state={"Values": {"projections": [_col_field("fact_capital_allocation", "source_type")]}},
            filters=[
                _make_in_filter(
                    "f_p2_horizon_allowed",
                    "fact_capital_allocation",
                    "source_type",
                    ["historical_benchmark", "ken_french_live"],
                )
            ],
            objects={"data": [{"properties": {"mode": {"expr": {"Literal": {"Value": "'Dropdown'"}}}}}]},
        ),
        _make_visual(
            name="p2_slicer_year",
            visual_type="slicer",
            x=1014,
            y=8,
            width=250,
            height=74,
            z=3,
            title="Year Range (1800–Present)",
            query_state={"Values": {"projections": [_col_field("dim_date", "year")]}},
            objects={"data": [{"properties": {"mode": {"expr": {"Literal": {"Value": "'Dropdown'"}}}}}]},
        ),
        _make_kpi_card(
            name="p2_kpi_staples_share",
            x=16,
            y=92,
            width=404,
            height=72,
            z=4,
            title="Buffett Anchor (Consumer Staples) Share %",
            measure_name="Buffett Anchor (Consumer Staples) Share %",
        ),
        _make_kpi_card(
            name="p2_kpi_staples_stability",
            x=438,
            y=92,
            width=404,
            height=72,
            z=5,
            title="Staples 10Y Share Stability (StdDev)",
            measure_name="Staples Anchor Stability (10Y Rolling StdDev)",
        ),
        _make_kpi_card(
            name="p2_kpi_mcap_m2",
            x=860,
            y=92,
            width=404,
            height=72,
            z=6,
            title="US Market Cap / M2 Ratio",
            measure_name="Market Cap / M2 Ratio",
        ),
        _make_visual(
            name="p2_chart_share_of_pie",
            visual_type="hundredPercentStackedAreaChart",
            x=16,
            y=176,
            width=730,
            height=530,
            z=7,
            title="Equity Share of the Pie % by Macro Sector (Consumer Staples Baseline)",
            query_state={
                "Category": {"projections": [_col_field("dim_date", "date")]},
                "Series": {"projections": [_col_field("dim_sector", "macro_sector")]},
                "Y": {"projections": [_meas_field("Sector Share of Pie %")]},
            },
            objects={"dataPoint": _sector_data_point_colors()},
            filters=[
                _make_in_filter(
                    "f_p2_region_us",
                    "dim_region",
                    "region_code",
                    ["US"],
                ),
                _make_in_filter(
                    "f_p2_sources",
                    "fact_capital_allocation",
                    "source_type",
                    ["historical_benchmark", "ken_french_live"],
                ),
            ],
        ),
        _make_visual(
            name="p2_chart_m2_deflated",
            visual_type="lineChart",
            x=762,
            y=176,
            width=502,
            height=530,
            z=8,
            title="M2-Deflated Capital Growth Index (Base 100, 1959–Present)",
            query_state={
                "Category": {"projections": [_col_field("dim_date", "date")]},
                "Series": {"projections": [_col_field("dim_sector", "macro_sector")]},
                "Y": {"projections": [_meas_field("M2-Deflated Growth Index (Base 100)")]},
            },
            objects={
                "dataPoint": _sector_data_point_colors(),
                "valueAxis": [
                    {
                        "properties": {
                            "labelDisplayUnits": {"expr": {"Literal": {"Value": "1D"}}},
                        }
                    }
                ],
            },
            filters=[
                _make_in_filter(
                    "f_p2_m2_sources",
                    "fact_capital_allocation",
                    "source_type",
                    ["ken_french_live"],
                )
            ],
        ),
    ]
    _write_page("page2_capital_rotation", "2. 200-Year Capital Rotation", page2_visuals)

    # -------------------------------------------------------------------------
    # PAGE 3: Liquidity Shocks & Cantillon Attribution (1280 x 720)
    # Default regime filter: COVID-19 Liquidity Shock (2020-2021)
    # Top bar: y=8..82 (Header h=74 + Regime Dropdown Slicer)
    # KPI row: y=92..164 (3 KPI cards)
    # Charts:  y=176..506 (Left Conditional Diverging Bar w=616, Right Beta vs Growth Scatter w=616)
    # Table:   y=518..706 (Full-width 7-column Attribution Detail Table)
    # -------------------------------------------------------------------------
    covid_regime_filter = _make_in_filter(
        "f_p3_default_covid",
        "fact_cantillon_attribution",
        "regime_name",
        ["COVID-19 Liquidity Shock (2020-2021)"],
    )
    page3_visuals = [
        _make_header_textbox(
            "p3_header",
            "Liquidity Shocks & Cantillon Attribution",
            "Where newly created liquidity flows during macro regimes vs. low-beta Buffett Anchor durability",
        ),
        _make_visual(
            name="p3_slicer_regime",
            visual_type="slicer",
            x=692,
            y=8,
            width=572,
            height=74,
            z=2,
            title="Macro / Liquidity Regime (Default: COVID-19 Liquidity Shock 2020–2021)",
            query_state={"Values": {"projections": [_col_field("fact_cantillon_attribution", "regime_name")]}},
            objects={"data": [{"properties": {"mode": {"expr": {"Literal": {"Value": "'Dropdown'"}}}}}]},
        ),
        _make_kpi_card(
            name="p3_kpi_m2_growth",
            x=16,
            y=92,
            width=404,
            height=72,
            z=3,
            title="Regime Regional M2 Expansion %",
            measure_name="Cantillon M2 Growth %",
        ),
        _make_kpi_card(
            name="p3_kpi_excess_m2",
            x=438,
            y=92,
            width=404,
            height=72,
            z=4,
            title="Avg Sector Excess Growth Over M2 %",
            measure_name="Cantillon Excess Over M2 %",
        ),
        _make_kpi_card(
            name="p3_kpi_liq_beta",
            x=860,
            y=92,
            width=404,
            height=72,
            z=5,
            title="Avg Rolling Liquidity Beta (36M)",
            measure_name="Rolling Liquidity Beta (36M)",
        ),
        _make_visual(
            name="p3_chart_diverging_bps",
            visual_type="clusteredBarChart",
            x=16,
            y=176,
            width=616,
            height=330,
            z=6,
            title="Share of Pie Gained / Lost (delta_share_bps) by Macro Sector",
            query_state={
                "Category": {"projections": [_col_field("fact_cantillon_attribution", "macro_sector")]},
                "Y": {"projections": [_meas_field("Cantillon Share Delta (bps)")]},
            },
            objects={
                "dataPoint": [
                    {
                        "properties": {
                            "fill": {
                                "solid": {
                                    "color": {
                                        "expr": {
                                            "Measure": {
                                                "Expression": {"SourceRef": {"Entity": "_Measures"}},
                                                "Property": "Cantillon Bar Color",
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }
                ],
                "valueAxis": [
                    {
                        "properties": {
                            "labelDisplayUnits": {"expr": {"Literal": {"Value": "1D"}}},
                        }
                    }
                ],
            },
        ),
        _make_visual(
            name="p3_chart_cantillon_scatter",
            visual_type="scatterChart",
            x=648,
            y=176,
            width=616,
            height=330,
            z=7,
            title="Liquidity Beta (36M) vs. Sector Market-Cap Growth %",
            query_state={
                "Category": {"projections": [_col_field("fact_cantillon_attribution", "macro_sector")]},
                "X": {"projections": [_meas_field("Rolling Liquidity Beta (36M)")]},
                "Y": {"projections": [_meas_field("Cantillon Sector Growth %")]},
                "Size": {"projections": [_meas_field("Cantillon End Share %")]},
            },
            objects={
                "valueAxis": [
                    {
                        "properties": {
                            "labelDisplayUnits": {"expr": {"Literal": {"Value": "1D"}}},
                        }
                    }
                ],
                "categoryAxis": [
                    {
                        "properties": {
                            "labelDisplayUnits": {"expr": {"Literal": {"Value": "1D"}}},
                        }
                    }
                ],
            },
        ),
        _make_visual(
            name="p3_table_attribution",
            visual_type="tableEx",
            x=16,
            y=518,
            width=1248,
            height=188,
            z=8,
            title="Regime Cantillon Flow Attribution Detail",
            query_state={
                "Values": {
                    "projections": [
                        _col_field("fact_cantillon_attribution", "macro_sector", display_name="Macro Sector"),
                        _meas_field("Cantillon Start Share %", display_name="Start Share %", active=True),
                        _meas_field("Cantillon End Share %", display_name="End Share %", active=True),
                        _meas_field("Cantillon Share Delta (bps)", display_name="Delta Share (bps)", active=True),
                        _meas_field("Cantillon Sector Growth %", display_name="Sector Cap Growth %", active=True),
                        _meas_field("Cantillon Excess Over M2 %", display_name="Excess Over M2 %", active=True),
                        _meas_field("Rolling Liquidity Beta (36M)", display_name="Rolling Liquidity Beta (36M)", active=True),
                    ]
                }
            },
        ),
    ]
    _write_page(
        "page3_cantillon_shocks",
        "3. Liquidity Shocks & Cantillon",
        page3_visuals,
        page_filters=[covid_regime_filter],
    )

    # -------------------------------------------------------------------------
    # PAGE 4: Regional Deep-Dive (1280 x 720)
    # Top bar: y=8..82 (Header h=74 + Dropdown Slicers: Economic Bloc, Year Range)
    # Top visual: y=92..440 (2x3 Small Multiples Line Chart — all 6 regions visible)
    # Bottom visual: y=452..706 (Regional Broad Money M3 vs. Equity Capital Matrix)
    # -------------------------------------------------------------------------
    page4_visuals = [
        _make_header_textbox(
            "p4_header",
            "Regional Deep-Dive: Global Liquidity vs. Equity Capital",
            "Comparing each economy's % of Global Broad Money (M3) against its % of Global Equity Market Cap (1975–Present)",
        ),
        _make_visual(
            name="p4_slicer_bloc",
            visual_type="slicer",
            x=692,
            y=8,
            width=260,
            height=74,
            z=2,
            title="Economic Bloc (DM / EM)",
            query_state={"Values": {"projections": [_col_field("dim_region", "economic_bloc")]}},
            objects={"data": [{"properties": {"mode": {"expr": {"Literal": {"Value": "'Dropdown'"}}}}}]},
        ),
        _make_visual(
            name="p4_slicer_year",
            visual_type="slicer",
            x=964,
            y=8,
            width=300,
            height=74,
            z=3,
            title="Year Range (1975–2025)",
            query_state={"Values": {"projections": [_col_field("dim_date", "year")]}},
            objects={"data": [{"properties": {"mode": {"expr": {"Literal": {"Value": "'Dropdown'"}}}}}]},
        ),
        _make_visual(
            name="p4_chart_small_multiples",
            visual_type="lineChart",
            x=16,
            y=92,
            width=1248,
            height=348,
            z=4,
            title="% of Global Broad Money (M3) vs. % of Global Equity Market Cap by Region",
            query_state={
                "Category": {"projections": [_col_field("dim_date", "year")]},
                "Rows": {"projections": [_col_field("dim_region", "region_name")]},
                "Y": {
                    "projections": [
                        _meas_field("Global Broad Money Share %"),
                        _meas_field("Share of Global Equity Capital %"),
                    ]
                },
            },
            objects={
                "layout": [
                    {
                        "properties": {
                            "rowCount": {"expr": {"Literal": {"Value": "2L"}}},
                            "columnCount": {"expr": {"Literal": {"Value": "3L"}}},
                        }
                    }
                ],
                "valueAxis": [
                    {
                        "properties": {
                            "labelDisplayUnits": {"expr": {"Literal": {"Value": "1D"}}},
                        }
                    }
                ],
            },
        ),
        _make_visual(
            name="p4_matrix_regional",
            visual_type="pivotTable",
            x=16,
            y=452,
            width=1248,
            height=254,
            z=5,
            title="Regional Broad Money (M3) vs. Equity Capital Matrix (Common Latest Date)",
            query_state={
                "Rows": {"projections": [_col_field("dim_region", "region_name", display_name="Region")]},
                "Values": {
                    "projections": [
                        _meas_field("Broad Money M3 (USD Bn)", display_name="Broad Money M3 (USD Trn)"),
                        _meas_field("Global Broad Money Share %", display_name="Global Broad Money Share %"),
                        _meas_field("Regional Equity Market Cap (USD Bn)", display_name="Regional Equity Market Cap (USD Trn)"),
                        _meas_field("Share of Global Equity Capital %", display_name="Share of Global Equity Capital %"),
                        _meas_field("Equity vs Liquidity Share Gap (bps)", display_name="Equity vs Liquidity Share Gap (bps)"),
                    ]
                },
            },
        ),
    ]
    _write_page("page4_regional_deepdive", "4. Regional Deep-Dive", page4_visuals)


def build_all() -> None:
    """Generate the entire Power BI Project (PBIP + TMDL + PBIR + Theme)."""
    build_pbip_manifest()
    build_semantic_model_tmdl()
    build_observatory_theme()
    build_report_pbir()
    print(f"Generated Power BI Project at: {PBIP_ROOT}")


if __name__ == "__main__":
    build_all()
