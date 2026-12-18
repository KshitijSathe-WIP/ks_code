# Plan: extend the ZCOP semantic model with OIR and forecast data, loaded as deltas

Existing model: `ref_docs\zcop powerbi.pbix` (read with a PBIX parser; not opened in Power BI Desktop).
Batch program: `delta_loader\delta_loader.py` (see `README.md`).

## 1. What the existing model contains

| Item | Finding |
|---|---|
| Tables | `DATA_combined` (54,210 rows x 219 columns, 27 load dates, **10 Apr to 21 May 2026**), `RU-RD_combined` (411 rows, 1 Apr to 20 May), `DateDim` (42 dates), plus two hidden auto date tables |
| Source | Local CSV paths: `...\AI cases\ZCop PowerBI\DATA_combined.csv` and `RU-RD_combined.csv`, loaded in full on every refresh |
| Relationships | **None.** Measures work around this with `KEEPFILTERS` and `TREATAS` on `DateDim` |
| Measures | 24: `Total HC` (distinct `EMP_CODE`), `Billable HC` (sum `NET_BILLED`), Onsite/Offshore HC, "(Latest Overall)" variants, `RU Count`, `RD Count`, `Net Movement`, `Unique Movers`, "(Latest)" variants and helpers |
| Calculated columns | On `RU-RD_combined`: `LoadDate`, `MovementType` (Ramp Up / Ramp Down), `IsRU`, `IsRD`, `RU_FTE`, `RD_FTE`, `CountNum` |
| Publishing | Linked to a cloud dataset (`Connections` holds a dataset ID) |

## 2. Problems this plan fixes

1. **Full reload.** Each refresh re-reads the whole CSV. The current combined file is 315 MB and grows daily.
2. **Local file paths.** The service cannot read `C:\...` without a gateway.
3. **No relationships.** Adding OIR and forecast tables to the same pattern would multiply the workarounds.
4. **Gap in history.** The model stops at 21 May; the current files start on 1 July. 22 May to 30 June is **out of scope by decision** (old data). Trend visuals will show a break there. If those days ever turn up, drop them into the input folders and the loader will pick them up.

## 3. Target model

Keep every existing table, column and measure name so current reports do not break. Add:

| Table | Source | Grain / key |
|---|---|---|
| `DATA_combined` (changed source) | `model_feed/staffing/*.csv` | Employee x project x `LOAD_DATE` |
| `RU-RD_combined` (changed source) | `model_feed/movement/*.csv` | Employee x project x movement x `LOAD_DATE` |
| `OIR` (new) | `model_feed/oir/*.csv` | One open role per `LoadDate`; key `DemandKey` = `LoadDate|SR_ID_2` |
| `Forecast` (new) | `model_feed/forecast/forecast_current.csv` | SOW x project x month x revenue type (Confirmed / AtRisk / Upside) |
| `DateDim` (rebuilt) | calculated, covers all load dates | `Date` |
| `Dim_Month` (new) | calculated | First day of month, for forecast months |
| `Dim_Project` (new) | distinct `PROJECT_CODE` from staffing, movement and OIR | `ProjectCode` |
| `Dim_SOW` (new) | distinct `SOW_NO` + `PROJECT_CODE` from staffing | `SOW` |

Relationships (all one-to-many, single direction):

| One side | Many side |
|---|---|
| `DateDim[Date]` | `DATA_combined[LOAD_DATE]`, `RU-RD_combined[LoadDate]`, `OIR[LoadDate]` |
| `Dim_Month[Month]` | `Forecast[MonthStart]` |
| `Dim_Project[ProjectCode]` | `DATA_combined[PROJECT_CODE]`, `RU-RD_combined[PROJECT_CODE]`, `OIR[ProjectCode]`, `Dim_SOW[ProjectCode]` |
| `Dim_SOW[SOW]` | `Forecast[SOW]` |

New measures (names follow the existing "(Latest)" pattern):
`Open Roles`, `Open Roles (Latest)`, `Aged Roles (>30 days)`, `Deleted Roles`, `Forecast Revenue`, `Forecast Confirmed`, `Forecast At Risk`, `Forecast Upside`, `Forecast by Month`, `HC to Open Role Gap` (open roles against ramp-down).

Once the date relationships exist, the `TREATAS` workaround measures can be simplified; keep the old ones until the new ones are validated against them.

## 4. Delta architecture

```
new file arrives  ->  run_delta.bat  ->  model_feed/<source>/<source>_<date>.csv
                                          (only new or restated days written)
                  ->  OneDrive/SharePoint sync (library PI_Feed on TDBank-Ops)
                  ->  Power BI dataset refresh (incremental)
```

* Folder queries replace the single-file queries. Each query keeps only the files whose date falls inside the refresh window, then reads those files.
* Incremental refresh policy (Power BI Desktop > table > Incremental refresh): store 24 months, refresh the last 3 days. Three days covers a restated day. Parameters `RangeStart` and `RangeEnd` (Date/Time) are required.
* Starting point for the staffing query (**not tested in Desktop**; adjust the library URL and folder path):

```m
let
  Source  = SharePoint.Files("https://wipro365.sharepoint.com/sites/TDBank-Ops", [ApiVersion = 15]),
  Feed    = Table.SelectRows(Source, each Text.Contains([Folder Path], "/PI_Feed/staffing/") and Text.EndsWith([Name], ".csv")),
  WithDt  = Table.AddColumn(Feed, "PartDate", each Date.FromText(Text.Middle([Name], 9, 10)), type date),
  InRange = Table.SelectRows(WithDt, each [PartDate] >= Date.From(RangeStart) and [PartDate] < Date.From(RangeEnd)),
  Parsed  = Table.AddColumn(InRange, "Data", each Table.PromoteHeaders(Csv.Document([Content], [Delimiter = ",", Encoding = 65001, QuoteStyle = QuoteStyle.Csv]), [PromoteAllScalars = true])),
  Combined = if Table.RowCount(Parsed) = 0 then #table({"LOAD_DATE"}, {}) else Table.Combine(Parsed[Data]),
  Typed   = Table.TransformColumnTypes(Combined, {{"LOAD_DATE", type date}, {"NET_BILLED", type number}}),
  Filtered = Table.SelectRows(Typed, each [LOAD_DATE] >= Date.From(RangeStart) and [LOAD_DATE] < Date.From(RangeEnd))
in Filtered
```

Because the loader writes `LOAD_DATE` as `yyyy-mm-dd`, the existing `en-GB` date parsing step can be dropped. For `RU-RD_combined` the `LOAD_DATE` column is also ISO now; the existing calculated column `LoadDate` (`DATEVALUE(LEFT(...,10))`) still works.

## 5. Migration steps

1. **Baseline.** Run `delta_loader.py` once (about a minute). It writes one file per day from 10 Apr to 24 Nov, from the history file and the current file.
2. Create library `PI_Feed` on `TDBank-Ops`; sync it to the machine; point `output_dir` in `config.json` at the synced folder.
3. In Desktop: open `zcop powerbi.pbix`, replace the two source steps with the folder queries (section 4), add the `OIR` and `Forecast` queries, add `Dim_*` tables, `RangeStart` and `RangeEnd`.
4. Add the relationships and measures (section 3). Compare `Total HC`, `Billable HC` and `Net Movement` for 10 Apr to 21 May with the old numbers: they must be identical.
5. Set the incremental refresh policy; publish over the existing dataset; set the refresh schedule and credentials.
6. **Keep the .pbix under version control.** After a model with incremental refresh is published, the file cannot be downloaded from the service again.
7. Schedule `run_delta.bat` for working mornings.

## 6. What the loader does (tested on the sample files)

| Run | Result |
|---|---|
| First run on all sample files | 184,281 staffing rows into 92 daily files; 997 movement rows into 92 files; 2 OIR files; 9 forecast workbooks into 143 current rows. 53 seconds. |
| Immediate rerun | Nothing written. 0.7 seconds. |
| New day 25 Nov added, one row on 23 Nov changed, new OIR file 26 Nov | Wrote 1 new day, replaced 1 restated day, skipped the rest; OIR 24 and 25 Nov recognised as unchanged. 24 seconds. |
| Row counts | Staffing partitions total 186,209 = 184,281 + 1,928 new-day rows. |
| With the history files added | 120 staffing partitions (28 history + 92 current), earliest 10 Apr. |

## 7. Findings in the data

* **Opportunity link exists.** All 14 distinct `OPP_ID`s in the OIR file also appear in `DATA_combined[OPPORTUNITY_ID]` (which holds 32 distinct IDs). The real values for the opportunity list's `ExternalOpportunityID` can come from there, replacing the placeholders.
* **Forecast links to SOW.** 26 of the 27 forecast SOWs match `DATA_combined[SOW_NO]` (`28171211` is unmatched). 12 forecast rows have no SOW (for example the Ganesh DAAI file); they need a project-name mapping.
* **Forecast files overlap.** `Q3 ICD Projection.xlsx` repeats the Shriram C M sheet (9 rows), and one row of the Hardik Sanghavi file repeats another file's. The loader keeps the newest and lists dropped rows in `reports/forecast_overlaps.csv`. Confirm the intended owner of the unnamed file.
* **Forecast totals do not always tie.** For Hardik Aurora, the parsed Main sheet is 2,921,951 for October against a control total of 2,754,558 (the sheet's own total row omits two lines). Amol Mulay's October is 40,000 above its control (an "Invoicing upside" line). The loader warns on every such difference.
* **Duplicates in staffing.** One employee-and-project pair repeats on each recent date; kept as-is and reported.
* Forecast workbooks differ in layout (extra columns, no SOW column in one); the parser handles all 9 sample files, including `M1/M2/M3` headings.

## 8. Decisions and risks

1. **Decided:** 22 May to 30 June is not backfilled (old data).
2. **Confirmed:** the newest saved forecast workbook per owner is the current one.
3. **Decided and applied:** staffing is trimmed to 15 columns via `sources.staffing.keep_columns` in `config.json`: `LOAD_DATE, EMP_CODE, PROJECT_CODE, NET_BILLED, ONS_OFF_FLAG, CAREER_BAND, CIO, LOB, HOME_COUNTRY, PM_NAME, TM_NAME, SERVICE_LINE, SLDU, SOW_NO, OPPORTUNITY_ID`. Tested on 92 days: feed 303 MB to 50 MB; rows, distinct employees, NET_BILLED and ODR counts identical; rerun writes nothing. Schema drift is still checked against all source columns. Changing the list changes the partition hashes, so the next run rewrites every day (or use `--rebuild staffing`). Add a column to the list if a new visual needs it.
4. **Owner action:** incremental refresh needs the right Power BI licence and workspace capacity; the user is confirming with the Power BI admin.
5. The folder-query M code and relationships are designed, not yet built or tested in Desktop.
