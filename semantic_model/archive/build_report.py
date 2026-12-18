"""DO NOT RUN: the saved ZCOP_Model project (edited and saved in Power BI Desktop on 02-Dec-2026) is now the master report.
Running this would overwrite your changes. Kept only as the record of how the first version was generated.
"""
raise SystemExit("Retired: edit the saved project instead (see README).")
"""Writes the 3 report pages into ZCOP_Model.Report/report.json (legacy report format, as saved by Desktop).
Close Power BI Desktop WITHOUT saving before running this, then reopen ZCOP_Model.pbip.
Run: python build_report.py
"""
import json, os, uuid

HERE = os.path.dirname(os.path.abspath(__file__))
PATH = os.path.join(HERE, "ZCOP_Model.Report", "report.json")
LIT = lambda s: {"expr": {"Literal": {"Value": "'" + s + "'"}}}
TRUE = {"expr": {"Literal": {"Value": "true"}}}


class Q:
    """Builds a prototypeQuery. fields: ("c"|"m", Table, Property)."""
    def __init__(self):
        self.alias, self.sel = {}, []

    def a(self, t):
        if t not in self.alias: self.alias[t] = "t%d" % len(self.alias)
        return self.alias[t]

    def add(self, kind, t, p):
        ref = f"{t}.{p}"
        node = {"Column" if kind == "c" else "Measure": {"Expression": {"SourceRef": {"Source": self.a(t)}}, "Property": p}}
        self.sel.append({**node, "Name": ref})
        return ref

    def build(self, order=None):
        q = {"Version": 2, "From": [{"Name": a, "Entity": t, "Type": 0} for t, a in self.alias.items()], "Select": self.sel}
        if order:
            kind, t, p, d = order
            q["OrderBy"] = [{"Direction": d, "Expression": {("Column" if kind == "c" else "Measure"): {
                "Expression": {"SourceRef": {"Source": self.a(t)}}, "Property": p}}}]
            q["From"] = [{"Name": a, "Entity": t, "Type": 0} for t, a in self.alias.items()]
        return q


z = [0]


def visual(vtype, x, y, w, h, roles, title, order=None, objects=None, filters=None):
    q, proj = Q(), {}
    for role, fields in roles.items():
        proj[role] = [{"queryRef": q.add(*f)} for f in fields]
    single = {"visualType": vtype, "projections": proj, "prototypeQuery": q.build(order),
              "drillFilterOtherVisuals": True,
              "vcObjects": {"title": [{"properties": {"show": TRUE, "text": LIT(title)}}]}}
    if objects: single["objects"] = objects
    name = uuid.uuid4().hex[:20]
    z[0] += 1
    cfg = {"name": name, "layouts": [{"id": 0, "position": {"x": x, "y": y, "z": z[0], "width": w, "height": h, "tabOrder": z[0]}}],
           "singleVisual": single}
    return {"config": json.dumps(cfg), "filters": json.dumps(filters or []), "height": h, "width": w, "x": x, "y": y, "z": z[0]}


def card(x, y, w, h, tbl, meas, title=None):
    return visual("card", x, y, w, h, {"Values": [("m", tbl, meas)]}, title or meas)


def slicer(x, y, w, h, tbl, col, title, dropdown=True):
    obj = {"data": [{"properties": {"mode": LIT("Dropdown")}}]} if dropdown else None
    return visual("slicer", x, y, w, h, {"Values": [("c", tbl, col)]}, title, objects=obj)


D, O, R, F = "DATA_combined", "OIR", "RU-RD_combined", "Forecast"
TOT, BIL = "Total HC (Latest Overall)", "Billable HC (Latest Overall)"
ONS, OFF = "Onsite HC (Latest Overall)", "Offshore HC (Latest Overall)"

# ---------------------------------------------------------------- page 1: workforce
p1 = [
    slicer(10, 10, 310, 50, "DateDim", "Date", "Snapshot date", dropdown=False),
    slicer(330, 10, 310, 50, D, "LOB", "LOB"),
    slicer(650, 10, 310, 50, D, "CIO", "CIO"),
    slicer(970, 10, 300, 50, D, "SERVICE_LINE", "Service line"),
    card(10, 70, 305, 90, D, TOT, "Total HC (latest)"),
    card(325, 70, 305, 90, D, BIL, "Billable HC (latest)"),
    card(640, 70, 305, 90, D, ONS, "Onsite HC (latest)"),
    card(955, 70, 315, 90, D, OFF, "Offshore HC (latest)"),
    visual("lineChart", 10, 170, 620, 260, {"Category": [("c", "DateDim", "Date")], "Y": [("m", D, "Total HC"), ("m", D, "Billable HC")]},
           "Headcount trend"),
    visual("barChart", 640, 170, 630, 260, {"Category": [("c", D, "LOB")], "Y": [("m", D, ONS), ("m", D, OFF)]},
           "Headcount by LOB: onsite vs offshore", order=("m", D, ONS, 2)),
    visual("pivotTable", 10, 440, 1260, 270, {"Rows": [("c", D, "PM_NAME")], "Columns": [("c", D, "ONS_OFF_FLAG")], "Values": [("m", D, TOT)]},
           "Headcount by project manager"),
]

# ---------------------------------------------------------------- page 2: demand & movement
p2 = [
    card(10, 10, 245, 90, O, "Open Roles (Latest)", "Open roles (latest)"),
    card(265, 10, 245, 90, O, "Aged Roles (>30 days)", "Aged roles >30 days"),
    card(520, 10, 245, 90, R, "RU (Latest)", "Ramp-up (latest day)"),
    card(775, 10, 245, 90, R, "RD (Latest)", "Ramp-down (latest day)"),
    card(1030, 10, 240, 90, O, "Open Roles vs Ramp-down (Latest)", "Open roles minus ramp-down"),
    visual("clusteredColumnChart", 10, 110, 410, 260, {"Category": [("c", O, "Demand Age Bucket")], "Y": [("m", O, "Open Roles (Latest)")]},
           "Open roles by age bucket"),
    visual("clusteredBarChart", 430, 110, 410, 260, {"Category": [("c", O, "SERVICE_LINE")], "Y": [("m", O, "Open Roles (Latest)")]},
           "Open roles by service line", order=("m", O, "Open Roles (Latest)", 2)),
    visual("clusteredColumnChart", 850, 110, 420, 260, {"Category": [("c", "DateDim", "Date")], "Y": [("m", R, "RU Count"), ("m", R, "RD Count")]},
           "Ramp-up and ramp-down by day"),
    visual("tableEx", 10, 380, 1260, 330,
           {"Values": [("c", O, "Project Name"), ("c", O, "SR_ID_2"), ("c", O, "PM_NAME"), ("c", O, "SERVICE_LINE"),
                       ("c", O, "Demand Age"), ("c", O, "CURRENT_STATUS")]},
           "Open roles to chase (latest OIR, oldest first)", order=("c", O, "Demand Age", 2),
           filters=[{"name": "latestOpen",
                     "expression": {"Measure": {"Expression": {"SourceRef": {"Entity": O}}, "Property": "Open Roles (Latest)"}},
                     "filter": {"Version": 2, "From": [{"Name": "o", "Entity": O, "Type": 0}],
                                "Where": [{"Condition": {"Comparison": {"ComparisonKind": 1,
                                           "Left": {"Measure": {"Expression": {"SourceRef": {"Source": "o"}}, "Property": "Open Roles (Latest)"}},
                                           "Right": {"Literal": {"Value": "0L"}}}}}]},
                     "type": "Advanced"}]),
]

# ---------------------------------------------------------------- page 3: forecast
p3 = [
    card(10, 10, 410, 90, F, "Forecast Confirmed", "Confirmed revenue (USD)"),
    card(430, 10, 410, 90, F, "Forecast At Risk", "At-risk revenue (USD)"),
    card(850, 10, 420, 90, F, "Forecast Upside", "Upside revenue (USD)"),
    visual("columnChart", 10, 110, 410, 280,
           {"Category": [("c", "Dim_Month", "Label")], "Y": [("m", F, "Forecast Confirmed"), ("m", F, "Forecast At Risk"), ("m", F, "Forecast Upside")]},
           "Forecast revenue by month and confidence"),
    visual("clusteredBarChart", 430, 110, 410, 280, {"Category": [("c", F, "Portfolio")], "Y": [("m", F, "Forecast Revenue")]},
           "Forecast revenue by portfolio", order=("m", F, "Forecast Revenue", 2)),
    visual("lineClusteredColumnComboChart", 850, 110, 420, 280,
           {"Category": [("c", F, "Owner")], "Y": [("m", F, "Forecast Revenue")], "Y2": [("m", F, "HC on Forecast SOWs (Latest)")]},
           "Forecast revenue (bars) and headcount on owner's SOWs (line)"),
    visual("pivotTable", 10, 400, 1260, 310, {"Rows": [("c", "Dim_SOW", "SOW")], "Values": [("m", F, "Forecast Revenue"), ("m", D, TOT)]},
           "Revenue forecast vs headcount by SOW"),
]


def section(i, name, vis):
    return {"config": "{}", "displayName": name, "displayOption": 1, "filters": "[]", "height": 720.00,
            "name": f"ReportSection{i}", "visualContainers": vis, "width": 1280.00}


report = json.load(open(PATH, encoding="utf-8"))
report["sections"] = [section(1, "Workforce", p1), section(2, "Demand and Movement", p2), section(3, "Forecast", p3)]
with open(PATH, "w", encoding="utf-8", newline="\n") as fh:
    json.dump(report, fh, indent=2)
print("pages:", [(s["displayName"], len(s["visualContainers"])) for s in report["sections"]])
