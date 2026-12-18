"""One-time change script: adds the OrgMap table (employee -> CIO / VP / AVP / LOB), its relationship to staffing, and a "Leadership" report page
to the SAVED ZCOP_Model project.  (Opportunities are NOT in the model: they stay in the SharePoint list.)

  python add_org_hierarchy.py <path to semantic_model folder>      (Power BI Desktop must be CLOSED, nothing unsaved)

Idempotent: stops if OrgMap.tmdl already exists. Take a baseline zip first.
"""
import json, os, sys, uuid

ROOT = os.path.abspath(sys.argv[1])
SM = os.path.join(ROOT, "ZCOP_Model.SemanticModel", "definition")
RPT = os.path.join(ROOT, "ZCOP_Model.Report", "report.json")
TBL = os.path.join(SM, "tables")
if os.path.exists(os.path.join(TBL, "OrgMap.tmdl")): raise SystemExit("already applied")


def q(n): return "'" + n + "'" if any(c in n for c in " -/()?>&.,%<") else n


def block(expr, tabs): return "\n".join(("\t" * tabs + l) if l.strip() else "" for l in expr.strip("\n").splitlines())


def measure(name, expr, fmt=None, folder=None):
    e = expr.strip("\n")
    s = f"\tmeasure {q(name)} =" + ((" " + e.strip()) if "\n" not in e.strip() else "\n" + block(e, 3)) + "\n"
    if fmt: s += f"\t\tformatString: {fmt}\n"
    if folder: s += f"\t\tdisplayFolder: {folder}\n"
    return s + "\n"


def column(name, dt, fmt=None):
    s = f"\tcolumn {q(name)}\n\t\tdataType: {dt}\n"
    if fmt: s += f"\t\tformatString: {fmt}\n"
    return s + f"\t\tsummarizeBy: {'sum' if dt == 'double' else 'none'}\n\t\tsourceColumn: {name}\n\n"


MT = {"date": "type date", "number": "type number", "text": "type text"}
TT = {"date": "dateTime", "number": "double", "text": "string"}


def csv_table(name, folder, file, cols, measures=""):
    types = ", ".join('{"%s", %s}' % (c, MT[t]) for c, t, _ in cols)
    m = f'''let
    Raw   = Csv.Document(File.Contents(FeedFolder & "\\{folder}\\{file}"), [Delimiter = ",", Encoding = 65001, QuoteStyle = QuoteStyle.Csv]),
    Hdr   = Table.PromoteHeaders(Raw, [PromoteAllScalars = true]),
    Typed = Table.TransformColumnTypes(Hdr, {{{types}}}, "en-US")
in
    Typed'''
    s = f"table {q(name)}\n\n" + measures + "".join(column(c, TT[t], f) for c, t, f in cols)
    return s + f"\tpartition {q(name)} = m\n\t\tmode: import\n\t\tsource =\n{block(m, 4)}\n"


org_cols = [(c, "text", None) for c in ("EmpID", "TM", "PM", "ProjectName", "CIO", "VP", "AVP", "TDManager", "LOB", "SLDU")]

open(os.path.join(TBL, "OrgMap.tmdl"), "w", encoding="utf-8", newline="\n").write(
    csv_table("OrgMap", "org", "org_current.csv", org_cols))

with open(os.path.join(SM, "relationships.tmdl"), "a", encoding="utf-8", newline="\n") as f:
    f.write("""
relationship OrgMap_DATA
	fromColumn: DATA_combined.EMP_CODE
	toColumn: OrgMap.EmpID
""")

mp = os.path.join(SM, "model.tmdl"); m = open(mp, encoding="utf-8").read()
m = m.replace('"Forecast","FeedFolder"]', '"Forecast","OrgMap","FeedFolder"]')
m = m.replace("ref table Forecast\n", "ref table Forecast\nref table OrgMap\n", 1)
open(mp, "w", encoding="utf-8", newline="\n").write(m)

# ------------------------------------------------------------------ report page 4
LIT = lambda s: {"expr": {"Literal": {"Value": "'" + s + "'"}}}
TRUE = {"expr": {"Literal": {"Value": "true"}}}


class Q:
    def __init__(self): self.alias, self.sel = {}, []
    def a(self, t):
        if t not in self.alias: self.alias[t] = "t%d" % len(self.alias)
        return self.alias[t]
    def add(self, kind, t, p):
        ref = f"{t}.{p}"
        self.sel.append({("Column" if kind == "c" else "Measure"): {"Expression": {"SourceRef": {"Source": self.a(t)}}, "Property": p}, "Name": ref})
        return ref
    def build(self, order=None):
        q_ = {"Version": 2, "Select": self.sel}
        if order:
            k, t, p, d = order
            q_["OrderBy"] = [{"Direction": d, "Expression": {("Column" if k == "c" else "Measure"): {"Expression": {"SourceRef": {"Source": self.a(t)}}, "Property": p}}}]
        q_["From"] = [{"Name": a, "Entity": t, "Type": 0} for t, a in self.alias.items()]
        return q_


z = [100]


def visual(vtype, x, y, w, h, roles, title, order=None, objects=None, filters=None):
    qq, proj = Q(), {}
    for role, fields in roles.items(): proj[role] = [{"queryRef": qq.add(*f)} for f in fields]
    single = {"visualType": vtype, "projections": proj, "prototypeQuery": qq.build(order), "drillFilterOtherVisuals": True,
              "vcObjects": {"title": [{"properties": {"show": TRUE, "text": LIT(title)}}]}}
    if objects: single["objects"] = objects
    z[0] += 1
    cfg = {"name": uuid.uuid4().hex[:20], "layouts": [{"id": 0, "position": {"x": x, "y": y, "z": z[0], "width": w, "height": h, "tabOrder": z[0]}}], "singleVisual": single}
    return {"config": json.dumps(cfg), "filters": json.dumps(filters or []), "height": h, "width": w, "x": x, "y": y, "z": z[0]}


ORG, D_ = "OrgMap", "DATA_combined"
card = lambda x, t, m: visual("card", x, 10, 305, 90, {"Values": [("m", D_, m)]}, t)
page = [
    card(10, "Total HC (latest)", "Total HC (Latest Overall)"),
    card(325, "Billable HC (latest)", "Billable HC (Latest Overall)"),
    card(640, "Onsite HC (latest)", "Onsite HC (Latest Overall)"),
    card(955, "Offshore HC (latest)", "Offshore HC (Latest Overall)"),
    visual("slicer", 10, 110, 260, 600, {"Values": [("c", ORG, "CIO")]}, "CIO"),
    visual("clusteredBarChart", 280, 110, 490, 600, {"Category": [("c", ORG, "CIO")], "Y": [("m", D_, "Total HC (Latest Overall)")]},
           "Headcount by CIO", order=("m", D_, "Total HC (Latest Overall)", 2)),
    visual("pivotTable", 780, 110, 490, 600, {"Rows": [("c", ORG, "CIO"), ("c", ORG, "VP"), ("c", ORG, "AVP")],
           "Values": [("m", D_, "Total HC (Latest Overall)"), ("m", D_, "Billable HC (Latest Overall)")]}, "Headcount by CIO / VP / AVP"),
]
r = json.load(open(RPT, encoding="utf-8"))
r["sections"].append({"config": "{}", "displayName": "Leadership", "displayOption": 1, "filters": "[]", "height": 720.00,
                      "name": "ReportSection4", "visualContainers": page, "width": 1280.00})
with open(RPT, "w", encoding="utf-8", newline="\n") as fh: json.dump(r, fh, indent=2)
print("applied to", ROOT)
