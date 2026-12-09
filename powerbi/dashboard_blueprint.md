# Power BI Dashboard Blueprint: Global Liquidity & Historical Capital Allocation Observatory

## 1. Star Schema Data Model & Relationships

Load all 7 Gold tables from `data/gold/*.parquet` (recommended for typed columns and compression) or `data/gold/*.csv`.

### Table Relationships (All 1-to-Many, Single Cross-Filter Direction)

| From (Many Side / Fact) | Column | To (One Side / Dimension) | Column | Cardinality | Direction | Active |
|---|---|---|---|---|---|---|
| `fact_liquidity` | `date_key` | `dim_date` | `date_key` | Many-to-One (`*:1`) | Single | Yes |
| `fact_liquidity` | `region_code` | `dim_region` | `region_code` | Many-to-One (`*:1`) | Single | Yes |
| `fact_liquidity` | `tier_code` | `dim_liquidity_tier` | `tier_code` | Many-to-One (`*:1`) | Single | Yes |
| `fact_capital_allocation` | `date_key` | `dim_date` | `date_key` | Many-to-One (`*:1`) | Single | Yes |
| `fact_capital_allocation` | `region_code` | `dim_region` | `region_code` | Many-to-One (`*:1`) | Single | Yes |
| `fact_capital_allocation` | `sector_id` | `dim_sector` | `sector_id` | Many-to-One (`*:1`) | Single | Yes |
| `fact_cantillon_attribution` | `region_code` | `dim_region` | `region_code` | Many-to-One (`*:1`) | Single | Yes |
| `fact_cantillon_attribution` | `end_date_key` | `dim_date` | `date_key` | Many-to-One (`*:1`) | Single | Yes |

> **Modeling Note on `fact_cantillon_attribution` & `macro_sector`**:
> `fact_cantillon_attribution` is pre-aggregated at the `macro_sector` grain (not `sector_id`). To filter Page 3 visuals cleanly without a many-to-many join, use `fact_cantillon_attribution[regime_name]` and `fact_cantillon_attribution[macro_sector]` directly on Page 3, or link via a small distinct `dim_macro_sector` bridge table (`1:*` to both `dim_sector[macro_sector]` and `fact_cantillon_attribution[macro_sector]`).

### Required Sort-By Columns & Helper Parameters

1. **Mark `dim_date` as Date Table**: Select `dim_date` → **Table tools → Mark as date table** → choose `dim_date[date]`.
2. **Sort-By Columns**:
   - `dim_liquidity_tier[tier_name]` → Sort by `dim_liquidity_tier[sort_order]` (`M0_CB=1, M1=2, M2=3, M3=4`).
   - `dim_liquidity_tier[tier_code]` → Sort by `dim_liquidity_tier[sort_order]`.
   - `dim_date[quarter]` → Sort by month/quarter number.
   - **Recommended Custom Sort for Page 2 Baseline Anchor**: Create a calculated column on `dim_sector`:
     ```dax
     macro_sector_sort =
     SWITCH (
         dim_sector[macro_sector],
         "Consumer Staples", 1,               -- Anchored at bottom of 100% stacked area!
         "Healthcare", 2,
         "Utilities & Telecom", 3,
         "Energy & Materials", 4,
         "Industrials & Transport", 5,
         "Financials", 6,
         "Consumer Discretionary & Other", 7,
         "Technology & Software", 8,          -- Bubbles expand visibly at top of stack!
         9
     )
     ```
     Then sort `dim_sector[macro_sector]` by `dim_sector[macro_sector_sort]`.
3. **Disconnected Slicer Tables** (create via **Modeling → New Table**):
   - `Currency Toggle`:
     ```dax
     Currency Toggle = DATATABLE ( "Currency Mode", STRING, { { "USD" }, { "Local" } } )
     ```
   - `Page 2 Metric Toggle` (Field Parameter):
     - Add Field Parameter switching between `[Sector Share of Pie %]` and `[M2-Deflated Growth Index (Base 100)]`.

---

## 2. Visual Theme & Color Palette

| Semantic Element | Hex Code | Usage |
|---|---|---|
| Canvas Background | `#0F172A` (Slate 900) | High-contrast analytical observatory look (or `#F8FAFC` light theme) |
| Card Surface | `#1E293B` (Slate 800) | Visual containers with subtle `1px #334155` border |
| Consumer Staples (Buffett Anchor) | `#10B981` (Emerald 500) | Distinct bottom baseline band on Page 2 & Cantillon charts |
| Technology & Software | `#3B82F6` (Blue 500) | Primary growth / liquidity-absorber highlight |
| Financials | `#F59E0B` (Amber 500) | Credit & banking sector |
| Industrials & Transport | `#64748B` (Slate 500) | Railroads / manufacturing / capex |
| Energy & Materials | `#EF4444` (Red 500) | Commodity & inflation hedges |
| Healthcare | `#06B6D4` (Cyan 500) | Defensive growth |
| Utilities & Telecom | `#8B5CF6` (Violet 500) | Yield-sensitive infrastructure |
| Consumer Discretionary & Other | `#EC4899` (Pink 500) | Cyclical retail & media |
| Definition Break Marker | `#FACC15` (Yellow 400) | Callout reference line for May 2020 US M1 break |

---

## 3. Page-by-Page Wireframe Specifications (16:9 — 1280×720)

### Page 1: Global Liquidity Observatory
**Goal**: Track global money creation across monetary tiers (`M0_CB`, `M1`, `M2`, `M3`) and 6 regions in USD or local currency, highlighting policy impulses and money multipliers.

```text
+---------------------------------------------------------------------------------+
| GLOBAL LIQUIDITY OBSERVATORY   [Tier Slicer: M0|M1|M2|M3] [Region] [USD|Local]  |
+-------------------+-------------------+-------------------+---------------------+
| KPI 1: Global     | KPI 2: YoY        | KPI 3: US Money   | KPI 4: Broad Money  |
| Liquidity ($T)    | Impulse % (Clean) | Multiplier M2/M0  | Multiplier M3/M1    |
+-------------------+-------------------+-------------------+---------------------+
|                                                   |                             |
|  VISUAL A: Stacked Area Chart (8 cols)            | VISUAL B: Line Chart (4 col)|
|  Global Liquidity by Region (1960-Present)        | Money Multiplier Trend      |
|  X: dim_date[date]                                | X: dim_date[date]           |
|  Y: [Selected Liquidity (USD / Local)]            | Y: [Money Multiplier M2/M0] |
|  Legend: dim_region[region_name]                  |    [Broad Mult M3/M1]       |
|  * Vertical Ref Line at 2020-05-31 if M1 selected |                             |
|    (Tooltip: [Definition Break Note])             |                             |
+---------------------------------------------------+-----------------------------+
|  VISUAL C: Clustered Bar / Ribbon (6 cols)        | VISUAL D: Line Chart (6 col)|
|  Global Tier Share % by Region (Latest)           | YoY Liquidity Impulse %     |
|  Axis: dim_region[region_name]                    | X: dim_date[date]           |
|  Values: [Global Liquidity Share %]               | Y: [YoY Liquidity Impulse]  |
|                                                   | Legend: dim_region[region]  |
+---------------------------------------------------+-----------------------------+
```

**Filter / Annotation Rules**:
- Default `Tier Slicer` to `M3` (Broad Money) on initial open so all 6 regions appear in the stacked area.
- Add a dynamic subtitle banner bound to `[Definition Break Note]` that illuminates in amber whenever `M1` + `US` + May 2020 is in view, explaining the Reg D savings deposit reclassification.

---

### Page 2: 200-Year Capital Rotation & The Buffett Anchor
**Goal**: Show how sectors rise and fall across 200+ years (1800–Present), anchoring **Consumer Staples** at the bottom baseline to expose its low-volatility durability alongside bubbles like Railroads (1880s), Energy (1980), Dot-Com (2000), and AI/Tech (2020s).

```text
+---------------------------------------------------------------------------------+
| 200-YEAR CAPITAL ROTATION & THE BUFFETT ANCHOR                                  |
| [Horizon: 1800-Present | 1926-Present] [Metric: Share of Pie % | M2-Deflated]   |
+-------------------+-------------------+-------------------+---------------------+
| KPI 1: Tech &     | KPI 2: Buffett    | KPI 3: Staples    | KPI 4: Total US     |
| Software Share %  | Anchor Staples %  | 10Y Stability SD  | Mkt Cap / M2 Ratio  |
+-------------------+-------------------+-------------------+---------------------+
|                                                                                 |
|  VISUAL A: 100% Stacked Area Chart (Full Width, 65% Height)                     |
|  X: dim_date[date]                                                              |
|  Y: [Sector Share of Pie %]  (or switches to Line Chart w/ Log Y-axis when      |
|     user selects `M2-Deflated Growth Index (Base 100)` via Bookmark/Field Param)|
|  Legend: dim_sector[macro_sector] (sorted with Consumer Staples = 1 at bottom!) |
|  Tooltip: [Sector Share of Pie %], [Sector Market Cap (USD Bn)],                |
|           [Market Cap / M2 Ratio], dim_date[regime_name]                        |
|                                                                                 |
+----------------------------------------+----------------------------------------+
| VISUAL B: Line Chart (6 cols)          | VISUAL C: Drill-Down Matrix (6 cols)   |
| Staples Anchor Share % + 10Y StdDev    | Macro Sector -> 49 Ken French Inds     |
| X: dim_date[date] (1926-Present)       | Rows: macro_sector / raw_industry_name |
| Y1: [Buffett Anchor Share %]           | Cols: Share %, M2-Deflated Idx,        |
| Y2: [Staples Anchor Stability 10Y SD]  |       Real CPI Idx, Excess Over M2 YoY |
+----------------------------------------+----------------------------------------+
```

**Interaction Tip**:
- Add two clean **Power BI Bookmarks** (`Share of Pie 100%` vs. `M2-Deflated Log Growth`) wired to a pill button bar so toggling switches seamlessly between a 100% Stacked Area Chart and a Logarithmic Line Chart comparing `M2-Deflated Growth Index (Base 100)` across sectors.

---

### Page 3: Liquidity Shocks & Cantillon Attribution
**Goal**: Diagnose exactly where newly printed liquidity flows during macro shocks (e.g., `COVID-19 Liquidity Shock (2020-2021)`, `Post-GFC QE Era (2009-2014)`, `Dot-Com Bubble (1995-2000)`, `2022-2023 Global QT`).

```text
+---------------------------------------------------------------------------------+
| LIQUIDITY SHOCKS & CANTILLON ATTRIBUTION                                        |
| [Regime Slicer: COVID-19 Liquidity Shock (2020-2021) v] [Custom Date Range]     |
+-------------------+-------------------+-------------------+---------------------+
| KPI 1: Regime US  | KPI 2: Top Share  | KPI 3: Biggest    | KPI 4: Staples      |
| M2 Expansion %    | Gainer (+bps)     | Share Loser (-bps)| Liquidity Beta (36M)|
+-------------------+-------------------+-------------------+---------------------+
|                                        |                                        |
|  VISUAL A: Diverging Clustered Bar     |  VISUAL B: Scatter Plot (Cantillon Map)|
|  Share of Pie Gained / Lost (bps)      |  X: [Rolling Liquidity Beta (36M)]     |
|  Y: fact_cantillon_attribution         |  Y: [Cantillon Excess Over M2 %]       |
|     [macro_sector]                     |  Size: end_share_pct                   |
|  X: [Cantillon Share Delta (bps)]      |  Legend: macro_sector                  |
|  Conditional Color:                    |  Quadrant lines: X=1.0, Y=0.0%         |
|    > 0 -> #3B82F6 (Liquidity Absorber) |  * Top-right = Liquidity-Fueled Winners|
|    < 0 -> #EF4444 (Share Donor)        |  * Near X=0  = Buffett Anchor Defense  |
|                                        |                                        |
+----------------------------------------+----------------------------------------+
|  VISUAL C: Attribution Detail Table (Full Width)                                |
|  Columns: macro_sector | start_share_pct | end_share_pct | delta_share_bps |    |
|           sector_cap_growth_pct | regional_m2_growth_pct | excess_over_m2_pct | |
|           rolling_liquidity_beta                                                |
|  * Also supports custom ad-hoc date windows via [Dynamic Regime Delta (bps)]    |
+---------------------------------------------------------------------------------+
```

---

### Page 4: Regional Deep-Dive (Liquidity Share vs. Equity Capital Share)
**Goal**: Compare each economy's **% of Global Broad Money (M3)** side-by-side against its **% of Global Equity Market Cap** (1975–Present) to spotlight capital-market depth vs. bank-centric liquidity creation (e.g., US capturing ~65–70% of tracked equity cap on ~23% of M3 vs. China holding ~40%+ of M3 on ~15% of equity cap).

```text
+---------------------------------------------------------------------------------+
| REGIONAL DEEP-DIVE: GLOBAL LIQUIDITY VS. EQUITY CAPITAL                         |
| [Year Range Slicer: 1975 - 2025] [Economic Bloc: All | DM | EM]                 |
+---------------------------------------------------------------------------------+
|                                                                                 |
|  VISUAL A: Small Multiples Line Chart (2x3 Grid — One Panel per Region)         |
|  Small Multiples: dim_region[region_name] (US, EZ, JP, CN, UK, IN)              |
|  X: dim_date[year]                                                              |
|  Y1 (Blue Solid):  [Share of Global Equity Capital %]                           |
|  Y2 (Amber Dash):  [Global Liquidity Share %] (filtered to tier_code = "M3")    |
|  * Instantly reveals US equity premium vs. China/Japan credit-heavy liquidity   |
|                                                                                 |
+----------------------------------------+----------------------------------------+
|  VISUAL B: Diverging Bar Chart (6 col) |  VISUAL C: Regional Comparison Matrix  |
|  Equity vs. Liquidity Share Gap (bps)  |  Rows: dim_region[region_name]         |
|  Y: dim_region[region_name]            |  Cols: M3 Liquidity ($B), Global M3 %, |
|  X: [Equity vs Liquidity Share Gap]    |        Equity Cap ($B), Global Eq %,   |
|                                        |        Gap (bps), Economic Bloc        |
+----------------------------------------+----------------------------------------+
```
