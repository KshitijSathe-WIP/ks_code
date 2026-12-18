# delta_loader

Turns newly arrived source files into **delta partition files** for the Power BI semantic model.
Unchanged files and unchanged days are skipped, so a daily run touches only what is new.

| Source | Input (in `input_dirs` / `forecast_dir`) | Output (`model_feed/`) |
|---|---|---|
| staffing | `TD BANK ZCOP <date>.xlsx`, sheet `DATA` (one day per file); older history from `DATA_combined*.csv` | `staffing/staffing_<YYYY-MM-DD>.csv`, one per `LOAD_DATE`, trimmed to the 15 columns in `sources.staffing.keep_columns` (source has 219; schema drift is still checked on all of them), `LOAD_DATE` as ISO date |
| movement | `TD BANK ZCOP <date>.xlsx`, sheet `RU-RD` (header on row 2, cumulative from 1 Oct); older history from `RU-RD_combined*.csv` | `movement/movement_<YYYY-MM-DD>.csv`, same 19 columns |
| oir | `TD Bank OIR <d mon yyyy>.xlsx`, sheet `OIR <date>` | `oir/oir_<YYYY-MM-DD>.csv`, 59 columns incl. `DemandID` (= SR_ID_2), `DemandKey`, `OppID`, `IsActiveDemand` |
| forecast | `Q<n> <portfolio> Projection - <owner>.xlsx`, sheet `Main` | `forecast/forecast_<portfolio>-<owner>_Q<n>_<ver>.csv` per file version, plus `forecast_current.csv` (latest version per owner, duplicates across files removed) |

## Run
```
pip install -r requirements.txt
python delta_loader.py --config config.json --dry-run     # preview
python delta_loader.py --config config.json               # real run (or run_delta.bat)
```
Options: `--source oir,forecast`, `--since 2026-11-01`, `--rebuild staffing`, `--allow-schema-drift`, `-v`.
Exit code 0 = ok, 1 = finished with warnings, 2 = a source failed.

## Daily routine
1. Drop the new file(s) into the input folder (a new `DATA_combined` / `RU-RD_combined` file, a new `TD Bank OIR <date>.xlsx`, a new or revised forecast workbook).
2. Run `run_delta.bat` (or schedule it).
3. Let OneDrive/SharePoint sync `model_feed/`; the dataset refresh picks up the new partitions.

## How a change is detected
* **File level:** size + modified time, then SHA-1. Same file = skipped (a no-change run takes about 1 second).
* **Day level (staffing, movement):** each `LOAD_DATE` gets a row count and an order-independent content hash. New date = `NEW`; same date with different content (a restated day) = `REPLACED`; same content = skipped.
* **OIR:** one partition per file date. A re-issued file for the same date replaces it only if the content differs.
* **Forecast:** each distinct file content is a new version. `forecast_current.csv` is rebuilt from the latest version per portfolio/owner/quarter.
* Files are written to a temp name and renamed, so a refresh never reads a half-written file. State: `state/delta_state.json`. Audit: `model_feed/_manifest.csv`, `logs/`, `reports/run_*.json`, `reports/forecast_overlaps.csv`.

## Checks and warnings (never silent)
* Staffing/movement: columns missing against `schema_staffing.txt` / `schema_movement.txt` stop the load (override with `--allow-schema-drift`); new columns are warned about; duplicate `EMP_CODE+PROJECT_CODE` per day, unreadable dates and wrong column counts are reported.
* OIR: missing expected columns, duplicate `SR_ID_2`. Deleted demand (status `22.`, "delete" in comments, or listed on `Sheet2`) gets `IsActiveDemand = FALSE`.
* Forecast: month columns recognised from `Oct/Nov/Dec` or `M1/M2/M3` using the quarter in the file name (Q1 = Apr-Jun ... Q3 = Oct-Dec); parsed monthly totals are compared with the sheet's own control row; rows duplicated by a newer file are dropped from `forecast_current.csv` and listed in `reports/forecast_overlaps.csv`.

## ZCOP workbook as the staffing and movement source (from 03-Dec-2026)
Staffing and movement now come from the original `TD BANK ZCOP <date>.xlsx` (sheets `DATA` and `RU-RD`); the combined CSV patterns stay in `config.json` only for history. Settings per source: `sheet`, `header_row`, and for staffing `xlsx_schema_check: false` (the workbook's column set varies, e.g. the `LR(<date>)` column; only the 15 `keep_columns` must exist). The content hash now uses the ISO date, so a day loaded from CSV and the same day from the workbook compare as equal (hashes of the 250 existing partitions were migrated once; backup `state\delta_state.json.before_hash_migration`). `RU-RD` is cumulative, so each new workbook only adds the new days; an edited past day is `REPLACED`. Keep one workbook per day in the input folder.

## Data quality file
Every real run writes the warnings and failures of that run, in structured form, to `<output_dir>\_quality\data_quality_latest.csv` (replaced each run, header only when there are none) and appends them to `_quality\data_quality.csv` (history). Columns: RunId, RunTime, Source, File, Owner (forecast owner from the file name), IssueType, Severity, Detail. Issue types: ControlTotalMismatch, ExcelError (a `#N/A`-type value in a forecast month cell, counted as blank), InvalidCell, DuplicateKey, MissingColumn, NewColumn, OverlapDropped, FileLocked (file open in Excel or still syncing: skipped, not a failure of the whole source), LoadFailure. Details never include revenue amounts beyond what the loader log already shows; a notification flow should send file, owner and issue type only.

## Validation rules (staffing, movement)
Set per source in `config.json`; they run when a source file is read (new or changed), not on every unchanged day.
* **Blocks (the day is not loaded, nothing is written or recorded for it; fix the file and run again):** `LOAD_DATE` in the future or before `min_load_date`; workbook whose `LOAD_DATE` does not match the date in its file name (`file_date_rule`: `single` = staffing, `max` = movement, where days after the file date are blocked); a day with fewer than 50% of the previous day's rows (`row_swing.block`, staffing). An older workbook for the same day is used if the newest one is blocked. `--override-blocks` loads blocked days anyway.
* **Blank and report:** a non-numeric cell in a `column_types` number column (`NET_BILLED`; movement also `Count`) is blanked in the feed and listed.
* **Warn only:** a value outside `allowed_values` (`ONS_OFF_FLAG`), a day more than 10% away from the previous day's row count (`row_swing.warn`), a repeated column name (only the first is used), duplicate keys.
* Issues appear in `_quality\data_quality_latest.csv` as BlockedPartition, InvalidCell, InvalidValue, RowCountSwing, DuplicateColumn.
* Tested 18-Dec-2026: a full rebuild into a sandbox reproduced all 132 staffing and 147 movement day files byte for byte; synthetic bad files (mismatched date, future date, partial day, text in `NET_BILLED`, unknown flag) behaved as listed above. Backups of the loader and config before this change: `backups\`.

## Limits
* A changed large `DATA_combined` file is scanned in full (about 10 s for 300 MB); an unchanged one is skipped.
* Forecast workbooks must have a `Main` sheet with a SOW or Project Name header; otherwise the file is reported and skipped.
* Partition files are CSV (UTF-8 with BOM). The model must read them from a folder or SharePoint library.

## Snapshot sources (opportunity, org)
`org` (CIO VP AVP Mapping, sheet Master Data) writes `model_feed\org\org_current.csv` (employee id, TM, PM, project, CIO, VP, AVP, TD manager, LOB, SLDU; no names, emails or rates). `opportunity` is **disabled** (`enabled: false` in `config.json`): opportunities stay in the SharePoint list. Re-enable it only if opportunities are to be loaded into the model; it uses `opportunity_id_map.csv` for the external IDs.
