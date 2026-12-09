# Entra ID (Power BI Service) Hosting & Automated Deployment Guide

This guide explains how to open the **Power BI Project (PBIP)** locally, publish it to a Microsoft Entra ID / Power BI Service workspace, wire up **Fabric Git Integration**, and enable **zero-gateway monthly refreshes** via GitHub Actions.

---

## 1. Opening `LiquidityObservatory.pbip` in Power BI Desktop

### Prerequisites
- **Power BI Desktop** (March 2025 or newer recommended for full TMDL + PBIR support).
- Verify Power BI Project features are enabled under **File → Options and settings → Options → Preview features**:
  - **Power BI Project (.pbip) save option** — enabled
  - **Store semantic model using TMDL format** — enabled
  - **Store reports using enhanced metadata format (PBIR)** — enabled
  - Restart Power BI Desktop if you enabled any of these options for the first time.

### Local Open & Verify
1. Ensure Gold files exist locally by running:
   ```powershell
   python main.py --export --validate
   ```
2. Double-click `powerbi/LiquidityObservatory/LiquidityObservatory.pbip` (or open it via **File → Open report**).
3. If your repository is cloned at a path other than `C:\Projects\global-capital-atlas`, open **Home → Transform data → Edit parameters** and set `DataSourceBaseUrl` to your local `data\gold` folder path, then click **Apply changes**.
4. Verify all 4 pages render with live data:
   - `1. Global Liquidity Observatory`
   - `2. 200-Year Capital Rotation`
   - `3. Liquidity Shocks & Cantillon`
   - `4. Regional Deep-Dive`

### Publishing to an Entra ID Workspace
1. Sign in to Power BI Desktop using your **Microsoft Entra ID** organizational account.
2. Before publishing for cloud refresh, update `DataSourceBaseUrl` to your repository's raw GitHub Gold URL:
   ```text
   https://raw.githubusercontent.com/<github-user>/<repo-name>/main/data/gold
   ```
3. Click **Home → Publish** and select your target Entra ID workspace (Pro, PPU, or Fabric capacity).
4. In the Power BI Service workspace, open **LiquidityObservatory (Semantic Model) → Settings**:
   - Under **Parameters**, confirm `DataSourceBaseUrl` points to `https://raw.githubusercontent.com/<github-user>/<repo-name>/main/data/gold`.
   - Under **Data source credentials**, select **Anonymous** authentication (for public repos) or an **HTTP Basic / PAT** credential if private, with privacy level **Public**.
   - Under **Refresh**, enable **Scheduled refresh** (e.g., Monthly on the 6th, one day after the GitHub Actions run).

> **Zero-Gateway Tip for Power BI Service:** Power BI Service's static analyzer inspects Power Query M expressions for any reference to `File.Contents`. Because the Gold table partitions include a local `File.Contents` fallback branch for Desktop development alongside `Web.Contents(CleanBaseUrl, [RelativePath = "..."])`, Power BI Service may show a gateway warning during scheduled refresh. To run **100% gateway-free** in the cloud, replace the `if IsHttpUrl ... else File.Contents(...)` branch in each Gold table partition with the direct `Web.Contents(CleanBaseUrl, [RelativePath = "<table_name>.csv"])` call before publishing. Because `[RelativePath = ...]` keeps the host URL static, Power BI Service refreshes directly over HTTPS with **no On-Premises Data Gateway required**.

---

## 2. Microsoft Fabric Git Integration (Optional Auto-Sync)

If your Entra ID workspace is backed by a **Microsoft Fabric capacity** (F2+ or Trial):

1. Open your Fabric workspace → **Workspace settings → Git integration**.
2. Choose **GitHub**, authenticate with a GitHub account/PAT having repository read/write access, and configure:
   - **Repository**: `<github-user>/<repo-name>`
   - **Branch**: `main`
   - **Git folder**: `powerbi/LiquidityObservatory`
3. Click **Connect and sync**. Fabric automatically reads `.platform`, `LiquidityObservatory.SemanticModel/` (TMDL), and `LiquidityObservatory.Report/` (PBIR) and provisions both artifacts in the workspace.
4. Every pull request merged into `main` that updates DAX measures, TMDL columns, themes, or PBIR visuals surfaces directly in the workspace's **Source control** panel for one-click sync (or automated deployment via Fabric Deployment Pipelines).

---

## 3. Automated Monthly Data Refresh (GitHub Actions)

The repository includes [.github/workflows/refresh_data.yml](../.github/workflows/refresh_data.yml) to keep `data/gold/` continuously up to date without running anything locally:

1. In GitHub, open **Settings → Secrets and variables → Actions → New repository secret**:
   - **Name**: `FRED_API_KEY`
   - **Value**: Your free St. Louis Fed FRED API key.
2. Under **Settings → Actions → General → Workflow permissions**, ensure **Read and write permissions** is enabled so the workflow can push updated `data/gold/` exports.
3. Test immediately via **Actions → Monthly Observatory Data Refresh → Run workflow**.
4. Workflow lifecycle on the **5th of each month (06:00 UTC)**:
   - Pulls fresh FRED, World Bank, and Kenneth French data (`python main.py --refresh --export --validate`).
   - Runs the full `pytest` integrity suite (blocking commits if any share sum, FX direction, or schema check fails).
   - Commits updated Parquet & CSV files to `data/gold/` on `main`, which Power BI Service picks up automatically on its next scheduled refresh.
