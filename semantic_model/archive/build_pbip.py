"""DO NOT RUN: the saved ZCOP_Model project (edited and saved in Power BI Desktop on 02-Dec-2026) is now the master model.
Running this would overwrite your changes. Kept only as the record of how the first version was generated.
"""
raise SystemExit("Retired: edit the saved project instead (see README).")
"""Generates the ZCOP_Model Power BI project (PBIP + TMDL) from the files in model_feed/.

Run:  python build_pbip.py [path-to-model_feed]
Then: open semantic_model/ZCOP_Model.pbip in Power BI Desktop and click Refresh.
Column lists/types are read from the real feed files, so re-run this after the feed layout changes.
"""
import csv, glob, json, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
FEED = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "..", "model_feed"))
NAME = "ZCOP_Model"
SM = os.path.join(HERE, NAME + ".SemanticModel")
RP = os.path.join(HERE, NAME + ".Report")
csv.field_size_limit(10**9)

DATE_COLS = {"LOAD_DATE_staffing", "LoadDate_oir", "INDENT_CREATED_ON", "DEM_ST_DATE", "DEM_END_DATE",
             "CURRENT_STATUS_CHANGE_DATE", "Base EFD", "Current EFD", "Recruit_TDOJ", "Contract_TDOJ",
             "Load Date", "MonthStart"}
NUM_COLS = {"NET_BILLED", "Count", "OPEN POS", "Status Age", "Demand Age", "MonthIndex", "RevenueUSD"}
BOOL_COLS = {"IsActiveDemand"}


def header(pattern):
    f = sorted(glob.glob(os.path.join(FEED, pattern)))[-1]
    with open(f, encoding="utf-8-sig", newline="") as fh:
        return next(csv.reader(fh))


def ctype(table, col):
    if table == "DATA_combined" and col == "LOAD_DATE": return "date"
    if table == "OIR" and col == "LoadDate": return "date"
    if col in BOOL_COLS: return "bool"
    if col in NUM_COLS: return "number"
    if col in DATE_COLS and col not in ("LOAD_DATE_staffing", "LoadDate_oir"): return "date"
    return "text"


MT = {"date": "type date", "number": "type number", "bool": "type logical", "text": "type text"}
TT = {"date": "dateTime", "number": "double", "bool": "boolean", "text": "string"}


def q(n):  # TMDL object name quoting
    return "'" + n.replace("'", "''") + "'" if any(c in n for c in " -/()?>&.,%") else n


def w(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def block(expr, tabs):
    return "\n".join(("\t" * tabs + l) if l.strip() else "" for l in expr.strip("\n").splitlines())


def measure(name, expr, fmt=None, folder=None):
    expr = expr.strip("\n")
    s = f"\tmeasure {q(name)} ="
    s += (" " + expr.strip()) if "\n" not in expr.strip() else "\n" + block(expr, 3)
    s += "\n"
    if fmt: s += f"\t\tformatString: {fmt}\n"
    if folder: s += f"\t\tdisplayFolder: {folder}\n"
    return s + "\n"


def column(name, dt, sort=None, hidden=False, fmt=None):
    summ = "sum" if dt == "double" else "none"
    s = f"\tcolumn {q(name)}\n\t\tdataType: {dt}\n"
    if fmt: s += f"\t\tformatString: {fmt}\n"
    s += f"\t\tsummarizeBy: {summ}\n\t\tsourceColumn: {name}\n"
    if sort: s += f"\t\tsortByColumn: {sort}\n"
    return s + "\n"


def calc_col(name, dt, expr, fmt=None):
    s = f"\tcolumn {q(name)} =\n{block(expr, 3)}\n\t\tdataType: {dt}\n"
    if fmt: s += f"\t\tformatString: {fmt}\n"
    return s + f"\t\tsummarizeBy: none\n\n"


def m_source(folder, table, cols, post=""):
    types = ", ".join('{"%s", %s}' % (c, MT[ctype(table, c)]) for c in cols)
    return f'''let
    Files    = Table.SelectRows(Folder.Files(FeedFolder & "\\{folder}"), each [Extension] = ".csv" and not Text.StartsWith([Name], "_")),
    Parsed   = Table.AddColumn(Files, "Data", each Table.PromoteHeaders(Csv.Document([Content], [Delimiter = ",", Encoding = 65001, QuoteStyle = QuoteStyle.Csv]), [PromoteAllScalars = true])),
    Combined = Table.Combine(Parsed[Data]),
    Typed    = Table.TransformColumnTypes(Combined, {{{types}}}, "en-US")
in
    Typed'''


def table_file(name, cols, m, measures="", extra_cols="", calc=None):
    s = f"table {q(name)}\n\n" + measures + "".join(
        column(c, TT[ctype(name, c)]) for c in cols) + extra_cols
    if calc is None:
        s += f"\tpartition {q(name)} = m\n\t\tmode: import\n\t\tsource =\n{block(m, 4)}\n"
    else:
        s += f"\tpartition {q(name)} = calculated\n\t\tmode: import\n\t\tsource =\n{block(calc, 4)}\n"
    return s


# ---------------------------------------------------------------- columns from the real feed
stf = header("staffing/staffing_*.csv")
mov = header("movement/movement_*.csv")
oir = header("oir/oir_*.csv")
fct = header("forecast/forecast_current.csv")
for must in ("EMP_CODE", "PROJECT_CODE", "NET_BILLED", "ONS_OFF_FLAG", "SOW_NO"):
    assert must in stf, must

# ---------------------------------------------------------------- tables
LAT_DATA = "[Latest Snapshot Date DATA]"
latest_overall = lambda m: f"""VAR SelectedDt = SELECTEDVALUE ( DateDim[Date] )
VAR DtToUse    = COALESCE ( SelectedDt, {LAT_DATA} )
RETURN
CALCULATE (
    {m},
    KEEPFILTERS ( DateDim[Date] = DtToUse )
)"""

data_measures = (
    measure("Total HC", "DISTINCTCOUNT ( DATA_combined[EMP_CODE] )", "#,0", "Staffing")
    + measure("Billable HC", "SUM ( DATA_combined[NET_BILLED] )", "#,0.00", "Staffing")
    + measure("Offshore HC", 'CALCULATE ( [Total HC], DATA_combined[ONS_OFF_FLAG] = "OFFSHORE" )', "#,0", "Staffing")
    + measure("Onsite HC", 'CALCULATE ( [Total HC], DATA_combined[ONS_OFF_FLAG] = "ODR" )', "#,0", "Staffing")
    + measure("Latest Snapshot Date DATA", "CALCULATE ( MAX ( DATA_combined[LOAD_DATE] ), REMOVEFILTERS ( DateDim ) )", "dd-MMM-yyyy", "Staffing")
    + measure("Latest Overall LOAD_DATE", "[Latest Snapshot Date DATA]", "dd-MMM-yyyy", "Staffing")
    + measure("Total HC (Latest Overall)", latest_overall("[Total HC]"), "#,0", "Staffing")
    + measure("Billable HC (Latest Overall)", latest_overall("[Billable HC]"), "#,0.00", "Staffing")
    + measure("Onsite HC (Latest Overall)", latest_overall("[Onsite HC]"), "#,0", "Staffing")
    + measure("Offshore HC (Latest Overall)", latest_overall("[Offshore HC]"), "#,0", "Staffing")
)

latest_mv = lambda m: f"""VAR d = [Latest RU-RD Date]
RETURN
COALESCE (
    CALCULATE ( {m}, REMOVEFILTERS ( DateDim ), 'RU-RD_combined'[LoadDate] = d ),
    0
)"""

mov_measures = (
    measure("RU Count", "COALESCE ( SUM ( 'RU-RD_combined'[RU_FTE] ), 0 )", "#,0.00", "Movement")
    + measure("RD Count", "COALESCE ( SUM ( 'RU-RD_combined'[RD_FTE] ), 0 )", "#,0.00", "Movement")
    + measure("Net Movement", """COALESCE (
    CALCULATE (
        SUM ( 'RU-RD_combined'[Count] ),
        'RU-RD_combined'[MovementType] IN { "Ramp Up", "Ramp Down" }
    ),
    0
)""", "#,0.00", "Movement")
    + measure("Unique Movers", "DISTINCTCOUNT ( 'RU-RD_combined'[EMP_CODE] )", "#,0", "Movement")
    + measure("Latest RU-RD Date", "CALCULATE ( MAX ( 'RU-RD_combined'[LoadDate] ), REMOVEFILTERS ( DateDim ) )", "dd-MMM-yyyy", "Movement")
    + measure("Latest Snapshot Date", "[Latest RU-RD Date]", "dd-MMM-yyyy", "Movement")
    + measure("RU (Latest)", latest_mv("[RU Count]"), "#,0.00", "Movement")
    + measure("RD (Latest)", latest_mv("[RD Count]"), "#,0.00", "Movement")
    + measure("Net Movement (Latest)", latest_mv("[Net Movement]"), "#,0.00", "Movement")
    + measure("As Of", '"as of " & FORMAT ( [Latest Snapshot Date], "dd-MM-yyyy" )', None, "Movement")
    + measure("TM Contributes?", "IF ( ABS ( [Net Movement] ) > 0, 1, 0 )", "0", "Movement")
)

mov_calc = (
    calc_col("LoadDate", "dateTime", "DATEVALUE ( LEFT ( 'RU-RD_combined'[LOAD_DATE], 10 ) )", "yyyy-mm-dd")
    + calc_col("MovementType", "string", """VAR x = TRIM ( UPPER ( 'RU-RD_combined'[RU/RD] ) )
RETURN
SWITCH (
    TRUE (),
    x = "RU", "Ramp Up",
    x = "RD", "Ramp Down",
    CONTAINSSTRING ( x, "INCREASE" ), "Ramp Up",
    CONTAINSSTRING ( x, "DECREASE" ), "Ramp Down",
    "Other"
)""")
    + calc_col("IsRU", "int64", """IF ( 'RU-RD_combined'[MovementType] = "Ramp Up", 1, 0 )""")
    + calc_col("IsRD", "int64", """IF ( 'RU-RD_combined'[MovementType] = "Ramp Down", 1, 0 )""")
    + calc_col("CountNum", "double", "'RU-RD_combined'[Count]")
    + calc_col("RU_FTE", "double", """IF ( 'RU-RD_combined'[MovementType] = "Ramp Up", 'RU-RD_combined'[CountNum], BLANK () )""")
    + calc_col("RD_FTE", "double", """IF ( 'RU-RD_combined'[MovementType] = "Ramp Down", ABS ( 'RU-RD_combined'[CountNum] ), BLANK () )""")
)

oir_measures = (
    measure("Open Roles", "CALCULATE ( COUNTROWS ( OIR ), OIR[IsActiveDemand] = TRUE () )", "#,0", "OIR")
    + measure("Open Positions", "CALCULATE ( SUM ( OIR[OPEN POS] ), OIR[IsActiveDemand] = TRUE () )", "#,0", "OIR")
    + measure("Deleted Roles", "CALCULATE ( COUNTROWS ( OIR ), OIR[IsActiveDemand] = FALSE () )", "#,0", "OIR")
    + measure("Aged Roles (>30 days)", "CALCULATE ( [Open Roles], OIR[Demand Age] > 30 )", "#,0", "OIR")
    + measure("Latest OIR Date", "CALCULATE ( MAX ( OIR[LoadDate] ), REMOVEFILTERS ( DateDim ) )", "dd-MMM-yyyy", "OIR")
    + measure("Open Roles (Latest)", """VAR d = [Latest OIR Date]
RETURN
CALCULATE ( [Open Roles], REMOVEFILTERS ( DateDim ), OIR[LoadDate] = d )""", "#,0", "OIR")
    + measure("Open Roles vs Ramp-down (Latest)", "[Open Roles (Latest)] - [RD (Latest)]", "#,0.00", "OIR")
)

fc_measures = (
    measure("Forecast Revenue", "SUM ( Forecast[RevenueUSD] )", "#,0", "Forecast")
    + measure("Forecast Confirmed", 'CALCULATE ( [Forecast Revenue], Forecast[RevenueType] = "Confirmed" )', "#,0", "Forecast")
    + measure("Forecast At Risk", 'CALCULATE ( [Forecast Revenue], Forecast[RevenueType] = "AtRisk" )', "#,0", "Forecast")
    + measure("Forecast Upside", 'CALCULATE ( [Forecast Revenue], Forecast[RevenueType] = "Upside" )', "#,0", "Forecast")
    + measure("HC on Forecast SOWs (Latest)", """CALCULATE (
    [Total HC (Latest Overall)],
    TREATAS (
        FILTER ( VALUES ( Forecast[SOW] ), Forecast[SOW] <> "" ),
        DATA_combined[SOW_NO]
    )
)""", "#,0", "Forecast")
)

tables = {
    "DATA_combined": table_file("DATA_combined", stf, m_source("staffing", "DATA_combined", stf), data_measures),
    "RU-RD_combined": table_file("RU-RD_combined", mov, m_source("movement", "RU-RD_combined", mov), mov_measures, mov_calc),
    "OIR": table_file("OIR", oir, m_source("oir", "OIR", oir), oir_measures),
}
fc_types = ", ".join('{"%s", %s}' % (c, MT[ctype("Forecast", c)]) for c in fct)
fc_m = f'''let
    Raw   = Csv.Document(File.Contents(FeedFolder & "\\forecast\\forecast_current.csv"), [Delimiter = ",", Encoding = 65001, QuoteStyle = QuoteStyle.Csv]),
    Hdr   = Table.PromoteHeaders(Raw, [PromoteAllScalars = true]),
    Typed = Table.TransformColumnTypes(Hdr, {{{fc_types}}}, "en-US")
in
    Typed'''
tables["Forecast"] = table_file("Forecast", fct, fc_m, fc_measures)


def calc_table(name, cols, dax):
    s = f"table {q(name)}\n\n"
    for c, dt, srt in cols:
        s += f"\tcolumn {q(c)}\n\t\tdataType: {dt}\n\t\tisNameInferred\n\t\tsourceColumn: [{c}]\n\t\tsummarizeBy: none\n"
        if srt: s += f"\t\tsortByColumn: {srt}\n"
        s += "\n"
    s += f"\tpartition {q(name)} = calculated\n\t\tmode: import\n\t\tsource =\n{block(dax, 4)}\n"
    return s


tables["DateDim"] = calc_table("DateDim", [("Date", "dateTime", None), ("Year", "int64", None), ("MonthNo", "int64", None),
                                          ("Month", "string", "MonthNo"), ("Quarter", "string", None)],
"""ADDCOLUMNS (
    DISTINCT (
        UNION (
            SELECTCOLUMNS ( DATA_combined, "Date", DATA_combined[LOAD_DATE] ),
            SELECTCOLUMNS ( 'RU-RD_combined', "Date", 'RU-RD_combined'[LoadDate] ),
            SELECTCOLUMNS ( OIR, "Date", OIR[LoadDate] )
        )
    ),
    "Year", YEAR ( [Date] ),
    "MonthNo", MONTH ( [Date] ),
    "Month", FORMAT ( [Date], "MMMM" ),
    "Quarter", "Qtr " & INT ( ( MONTH ( [Date] ) + 2 ) / 3 )
)""")
tables["Dim_Month"] = calc_table("Dim_Month", [("Month", "dateTime", None), ("Label", "string", "Month")],
"""ADDCOLUMNS (
    DISTINCT ( SELECTCOLUMNS ( Forecast, "Month", Forecast[MonthStart] ) ),
    "Label", FORMAT ( [Month], "MMM yyyy" )
)""")
tables["Dim_Project"] = calc_table("Dim_Project", [("ProjectCode", "string", None)],
"""DISTINCT (
    UNION (
        SELECTCOLUMNS ( DATA_combined, "ProjectCode", DATA_combined[PROJECT_CODE] ),
        SELECTCOLUMNS ( 'RU-RD_combined', "ProjectCode", 'RU-RD_combined'[PROJECT_CODE] ),
        SELECTCOLUMNS ( OIR, "ProjectCode", OIR[ProjectCode] )
    )
)""")
tables["Dim_SOW"] = calc_table("Dim_SOW", [("SOW", "string", None)],
"""DISTINCT (
    UNION (
        SELECTCOLUMNS ( DATA_combined, "SOW", DATA_combined[SOW_NO] ),
        SELECTCOLUMNS ( Forecast, "SOW", Forecast[SOW] )
    )
)""")

for n, t in tables.items():
    w(os.path.join(SM, "definition", "tables", n + ".tmdl"), t)

rels = [
    ("DateDim_DATA", "DATA_combined.LOAD_DATE", "DateDim.Date"),
    ("DateDim_Movement", "'RU-RD_combined'.LoadDate", "DateDim.Date"),
    ("DateDim_OIR", "OIR.LoadDate", "DateDim.Date"),
    ("Project_DATA", "DATA_combined.PROJECT_CODE", "Dim_Project.ProjectCode"),
    ("Project_Movement", "'RU-RD_combined'.PROJECT_CODE", "Dim_Project.ProjectCode"),
    ("Project_OIR", "OIR.ProjectCode", "Dim_Project.ProjectCode"),
    ("SOW_DATA", "DATA_combined.SOW_NO", "Dim_SOW.SOW"),
    ("SOW_Forecast", "Forecast.SOW", "Dim_SOW.SOW"),
    ("Month_Forecast", "Forecast.MonthStart", "Dim_Month.Month"),
]
w(os.path.join(SM, "definition", "relationships.tmdl"),
  "\n".join(f"relationship {n}\n\tfromColumn: {f}\n\ttoColumn: {t}\n" for n, f, t in rels))

w(os.path.join(SM, "definition", "expressions.tmdl"),
  f'expression FeedFolder = "{FEED}" meta [IsParameterQuery = true, IsParameterQueryRequired = true, Type = "Text"]\n'
  '\tlineageTag: 6c1f6b0e-2f0a-4f5e-9d51-0a1b2c3d4e01\n')
order = ["DATA_combined", "RU-RD_combined", "OIR", "Forecast", "DateDim", "Dim_Month", "Dim_Project", "Dim_SOW"]
w(os.path.join(SM, "definition", "model.tmdl"),
  "model Model\n\tculture: en-US\n\tdefaultPowerBIDataSourceVersion: powerBI_V3\n\tdiscourageImplicitMeasures\n\n"
  + "\n".join(f"ref table {q(t)}" for t in order) + "\n\nref expression FeedFolder\n")
w(os.path.join(SM, "definition", "database.tmdl"), f"database {NAME}\n\tcompatibilityLevel: 1600\n")
w(os.path.join(SM, "definition.pbism"), json.dumps({"version": "4.0", "settings": {}}, indent=2))
w(os.path.join(SM, ".platform"), json.dumps({
    "$schema": "https://developer.microsoft.com/json-schemas/fabric/gitIntegration/platformProperties/2.0.0/schema.json",
    "metadata": {"type": "SemanticModel", "displayName": NAME},
    "config": {"version": "2.0", "logicalId": "00000000-0000-0000-0000-000000000000"}}, indent=2))

# minimal empty report bound to the model
w(os.path.join(RP, "definition.pbir"), json.dumps(
    {"version": "1.0", "datasetReference": {"byPath": {"path": f"../{NAME}.SemanticModel"}, "byConnection": None}}, indent=2))
w(os.path.join(RP, "report.json"), json.dumps({
    "config": json.dumps({"version": "5.59", "themeCollection": {"baseTheme": {"name": "CY24SU10"}}}),
    "layoutOptimization": 0, "resourcePackages": [],
    "sections": [{"config": "{}", "displayName": "Page 1", "displayOption": 1, "filters": "[]",
                  "height": 720, "name": "ReportSection1", "visualContainers": [], "width": 1280}]}, indent=2))
w(os.path.join(RP, ".platform"), json.dumps({
    "$schema": "https://developer.microsoft.com/json-schemas/fabric/gitIntegration/platformProperties/2.0.0/schema.json",
    "metadata": {"type": "Report", "displayName": NAME},
    "config": {"version": "2.0", "logicalId": "00000000-0000-0000-0000-000000000001"}}, indent=2))
w(os.path.join(HERE, NAME + ".pbip"), json.dumps(
    {"version": "1.0", "artifacts": [{"report": {"path": f"{NAME}.Report"}}], "settings": {"enableAutoRecovery": True}}, indent=2))
print("written:", HERE, "| feed:", FEED)
