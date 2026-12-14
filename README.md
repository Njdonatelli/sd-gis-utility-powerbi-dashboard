# San Diego Municipal GIS & Utility Operations — SLA Backlog Diagnosis (Power BI `.pbip` + TMDL)

**Author:** Nick Donatelli (`Njdonatelli`) · **Data:** City of San Diego Open Data Portal (*Get It Done 311*, 2025–2026) · **Live Web Preview:** [GitHub Pages Interactive Demo](https://njdonatelli.github.io/sd-gis-utility-powerbi-dashboard/)

An operational Power BI Star Schema analysis of **118,957** real municipal GIS and utility infrastructure service requests across all **9 San Diego Council Districts** (`2025-01-01` through `2026-12-04`, full population — zero downsampling).

---

## Executive Diagnosis: Where Field Operations Are Bottlenecking

San Diego resolves routine traffic-signal and roadway issues in **3–4 days**, but **Electrical & Street Lighting repairs are trapped in a 97-day median queue** that drags overall citywide average resolution to **36.9 days** (7.4× higher than the 5.0-day median).

- **True Municipal Closure Rate:** **71.6%** (`85,184` closed by City crews) — cleanly separating **8,986 external agency referrals (`Referred`, 7.6%)** so punted tickets (e.g., SDG&E / Caltrans) do not artificially inflate City SLA performance.
- **Active Open Backlog:** **24,787** open infrastructure tickets (**288.4 days** average open age).
- **Year-over-Year & Rolling 30-Day Trend (Live VertiPaq DAX):** **56,126** requests in 2026 YTD vs. **58,374** in the matched 2025 calendar window (**-3.9% YoY**), with **5,522** requests in the latest 30-day rolling window ending `2026-12-04`.
- **30-Day Operational Benchmark:** **77.2%** of true municipal closures finish within 30 calendar days *(30 days is an internal operational benchmark, not a statutory City SLA)*.
- **Category Disparity (Closed Municipal Tickets):**
  - **Electrical & Street Lighting:** `16,648` total · `7,100` closed · **97.0d median** (`147.0d` mean) · **28.9%** within 30 days.
  - **Stormwater & Drainage:** `10,629` total · `8,027` closed · **13.0d median** (`57.4d` mean) · **63.0%** within 30 days.
  - **Roadway & ROW Infrastructure:** `64,416` total · `45,099` closed · **4.0d median** (`24.6d` mean) · **82.4%** within 30 days.
  - **Traffic Signals & Controls:** `27,264` total · `24,958` closed · **3.0d median** (`20.9d` mean) · **86.2%** within 30 days.

> **Verification Status:** Opened live in **Microsoft Power BI Desktop `2.160.1151.0`** (`SanDiego_GIS_Operations`), refreshed all **118,957 rows** with **0 errors** in `msmdsrv.log`, and verified all **19 DAX measures** via `Microsoft.PowerBI.AdomdClient.dll`. Live Desktop canvas screenshots belong in `docs/screenshots/` once captured on an active desktop session. No HTML-mocked screenshots are committed to this repository.

---

## Data Model & Architecture (Star Schema in TMDL)

```mermaid
erDiagram
    DimDate ||--o{ FactServiceRequests : "DateRequestedKey (Active 1:*)"
    DimDate ||..o{ FactServiceRequests : "DateClosedKey (Inactive 1:* - USERELATIONSHIP)"
    DimDistrict ||--o{ FactServiceRequests : "DistrictKey (1:* + Dynamic RLS)"
    DimServiceType ||--o{ FactServiceRequests : "ServiceTypeKey (1:*)"
    FactServiceRequests {
        string ServiceRequestID
        int DateRequestedKey
        int DateClosedKey
        int RequestHour
        int DistrictKey
        int ServiceTypeKey
        double Latitude
        double Longitude
        double CaseAgeDays
        int IsClosed
        int IsReferred
        int IsWithinSLA30
    }
```

### Engineering & Semantic Model Decisions

- **Full-Population Real Data (`118,957` rows):** Zero downsampling; only **2** genuine negative-calendar-date anomalies (`date_closed < date_requested` date) were dropped, while all legitimate same-day closures (`0` calendar days, where `date_closed` is date-only in `datasd.org`) are preserved.
- **Canonical TMDL & Power Query Hygiene:** Verified against `Microsoft.AnalysisServices.Tabular.TmdlSerializer` (single `isKey` column per dimension table, `DataFolderPath` parameter isolated in `definition/expressions.tmdl`, `QuoteStyle=QuoteStyle.Csv` on all 4 partitions, explicit `""` → `null` replacement on `DateClosedKey` and `ZipCode` prior to `Int64.Type` casting, and zero `returnErrorValuesAsNull` error masking).
- **Role-Playing & Partial-Year Time Intelligence:** `DimDate` (`dataCategory: Time`, Auto date/time disabled, `HasFactData`, and `IsCompleteMonth` flags) powers an active `DateRequestedKey` link and an inactive `DateClosedKey` link activated via `USERELATIONSHIP()`. Prior-year and rolling-30-day measures cap cleanly to `[Latest Fact Date]` (`2026-12-04`) to prevent partial-year YoY bias, and the monthly trend visual filters `IsCompleteMonth = 1` to avoid partial-month cliff drops.
- **Native Power BI Mobile Layouts + 1:1 GitHub Pages Web Preview:** All 11 visuals across all 3 pages carry native `324px` Power BI Mobile portrait layouts (`layoutOptimization: 1`, `id: 1` with explicit `z`, `tabOrder`, and gutters) alongside intact desktop layouts (`id: 0`). Because Microsoft *Publish to web* excludes mobile layouts and requires an Entra ID work tenant, `scripts/build_web_demo.py` also generates a hardened static GitHub Pages companion (`docs/index.html`) directly from the same Star Schema CSVs with 1:1 metric parity, CSP/SRI security headers, Esri ArcGIS dark/light interactive maps, and zero-JS progressive fallback.
- **Automated Weekly Data Refresh (Zero Git Bloat):** `.github/workflows/refresh-data.yml` runs every Monday at `06:00 UTC` (plus manual trigger), pulling fresh `datasd.org` 311 CSVs (`--refresh`), rebuilding `docs/index.html`, enforcing the full `unittest` suite, deploying `docs/` via `actions/deploy-pages`, and uploading fresh Star Schema CSVs to the rolling `latest-data` GitHub Release instead of bloating Git commit history with 11 MB CSV diffs.
- **Geospatial & Security Metadata:** `Latitude`, `Longitude`, and `ZipCode` carry native geographic `dataCategory` tags; `DimDistrict` includes a Dynamic RLS `DistrictManager` role (`[ManagerEmail] == USERPRINCIPALNAME()`) using RFC 2606 `@example.com` demo identifiers (note: production deployments should pair RLS with Entra ID security groups and Object-Level Security where needed).

---

## Complete DAX Measures Dictionary (All 19 Explicit Measures)

Defined in [FactServiceRequests.tmdl](powerbi/SanDiego_GIS_Operations.SemanticModel/definition/tables/FactServiceRequests.tmdl):

- **01 Core KPIs:** `Total Requests` · `Closed Requests` · `Referred Requests` · `Open Backlog` · `Closure Rate %`
- **02 SLA & Resolution:** `Requests Within 30D SLA` · `30-Day SLA Compliance %` · `Avg Resolution Days` · `Median Resolution Days` · `Avg Open Backlog Age (Days)`
- **03 Time Intelligence:** `Latest Fact Date` · `Requests YTD` · `Requests Prior Year` (capped at `Latest Fact Date`) · `Requests YoY %` · `Rolling 30-Day Requests` (anchored to `MIN(MAX(DimDate[Date]), [Latest Fact Date])`)
- **04 Role-Playing & Share:** `Closures by Close Date` (`USERELATIONSHIP`) · `Net Backlog Delta` · `% of Selected Category` (`ALLSELECTED(DimServiceType[AssetCategory])`) · `% of All Selected Requests` (`ALLSELECTED(FactServiceRequests)`)

---

## Repository Structure

```text
sd-gis-utility-powerbi-dashboard/
├── .github/workflows/
│   └── refresh-data.yml                       # Weekly datasd.org ETL + tests + GitHub Pages + latest-data Release
├── data/                                      # Baseline full-population Star Schema CSVs (118,957 rows) + dataset_summary.json
├── docs/
│   └── index.html                             # Hardened interactive GitHub Pages companion (1:1 VertiPaq parity)
├── powerbi/
│   ├── SanDiego_GIS_Operations.pbip           # Open directly in Power BI Desktop
│   ├── SanDiego_GIS_Operations.SemanticModel/ # Verified TMDL (model, expressions, relationships, roles, 4 tables)
│   └── SanDiego_GIS_Operations.Report/        # PBIR v1.0 report with 3 pages (Desktop id=0 + Mobile 324px id=1 layouts)
├── scripts/
│   ├── build_star_schema.py                   # Zero-dependency Python 3.10+ ETL (--refresh, CWE-1236 sanitization)
│   └── build_web_demo.py                      # Generates docs/index.html dynamically from Star Schema CSVs
└── tests/
    └── test_pipeline_and_model.py             # Full-population FK, TMDL, PBIR, XSS, and parity test suite
```

---

## How to Run, Verify, and Open in Power BI Desktop

1. **Rebuild Star Schema & Web Preview from Live City of San Diego Open Data (Python 3.10+):**
   ```bash
   python scripts/build_star_schema.py --refresh
   python scripts/build_web_demo.py
   ```
2. **Run Automated Unit & Model Integrity Tests:**
   ```bash
   python -m unittest discover -s tests -v
   ```
3. **Open in Microsoft Power BI Desktop:**
   - Open `powerbi/SanDiego_GIS_Operations.pbip`.
   - Go to **Home → Transform data → Edit parameters** and set `DataFolderPath` to your local `data/` directory path.
   - Click **Close & Apply** and **Refresh** to load all 118,957 rows across the 3 native report pages (`Executive Operations`, `GIS Spatial Hotspots`, `SLA & Time Intelligence`).

## Data Attribution

- Public municipal open data published by the **City of San Diego** (*Get It Done 311 Service Requests*, 2025–2026): `https://seshat.datasd.org/get_it_done_reports/`
