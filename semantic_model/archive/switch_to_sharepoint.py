"""One-time change script: points the six feed queries of the SAVED ZCOP_Model project at the SharePoint library
https://wipro365.sharepoint.com/sites/TDBank-Ops/PI_Feed (folders staffing, movement, oir, forecast, org) instead of the local model_feed folder.

  python switch_to_sharepoint.py <path to semantic_model folder>      (Power BI Desktop must be CLOSED, nothing unsaved)

Adds the parameter FeedSite. FeedFolder is kept (unused) so you can switch back for local tests. Idempotent.
"""
import os, re, sys
ROOT = os.path.abspath(sys.argv[1]); SM = os.path.join(ROOT, "ZCOP_Model.SemanticModel", "definition")
SITE = "https://wipro365.sharepoint.com/sites/TDBank-Ops"
ex = os.path.join(SM, "expressions.tmdl"); t = open(ex, encoding="utf-8").read()
if "expression FeedSite" in t: raise SystemExit("already applied")
t += f'\nexpression FeedSite = "{SITE}" meta [IsParameterQuery = true, IsParameterQueryRequired = true, Type = "Text"]\n\tlineageTag: 6c1f6b0e-2f0a-4f5e-9d51-0a1b2c3d4e02\n'
open(ex, "w", encoding="utf-8", newline="\n").write(t)
mp = os.path.join(SM, "model.tmdl"); m = open(mp, encoding="utf-8").read()
m = m.replace('"FeedFolder"]', '"FeedFolder","FeedSite"]', 1).replace("ref expression FeedFolder", "ref expression FeedFolder\nref expression FeedSite", 1)
open(mp, "w", encoding="utf-8", newline="\n").write(m)
n = 0
BS = chr(92)
SP = "SharePoint.Files(FeedSite, [ApiVersion = 15])"
TABLES = {"DATA_combined": ("staffing", None), "RU-RD_combined": ("movement", None), "OIR": ("oir", None),
          "Forecast": ("forecast", "forecast_current.csv"), "OrgMap": ("org", "org_current.csv")}
for tname, (folder, one) in TABLES.items():
    p = os.path.join(SM, "tables", tname + ".tmdl"); s = open(p, encoding="utf-8").read(); o = s
    if one is None:
        a = 'Table.SelectRows(Folder.Files(FeedFolder & "' + BS + folder + '"), each [Extension] = ".csv"'
        b = f'Table.SelectRows({SP}, each Text.Contains([Folder Path], "/PI_Feed/{folder}/") and [Extension] = ".csv"'
    else:
        a = 'Csv.Document(File.Contents(FeedFolder & "' + BS + folder + BS + one + '")'
        b = f'Csv.Document(Table.SelectRows({SP}, each Text.Contains([Folder Path], "/PI_Feed/{folder}/") and [Name] = "{one}"){{0}}[Content]'
    if a not in s: raise SystemExit(f"{tname}: expected source text not found")
    open(p, "w", encoding="utf-8", newline=chr(10)).write(s.replace(a, b)); n += 1; print("updated", tname)
print("tables updated:", n)
