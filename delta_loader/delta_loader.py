#!/usr/bin/env python3
"""
delta_loader.py - batch that turns newly arrived source files into DELTA partition files
for the ZCOP / Portfolio Intelligence Power BI semantic model.

Sources handled
  staffing  TD BANK ZCOP *.xlsx (sheet DATA) or DATA_combined*.csv -> model_feed/staffing/staffing_<YYYY-MM-DD>.csv   (one file per LOAD_DATE)
  movement  TD BANK ZCOP *.xlsx (sheet RU-RD, header row 2) or RU-RD_combined*.csv -> model_feed/movement/movement_<YYYY-MM-DD>.csv   (one file per LOAD_DATE)
  oir       TD Bank OIR <d mon yyyy>.xlsx -> model_feed/oir/oir_<YYYY-MM-DD>.csv           (one file per OIR file date)
  forecast  Q<n> ... Projection*.xlsx   -> model_feed/forecast/forecast_<...>_<ver>.csv + forecast_current.csv
  opportunity OptyList*.xlsx            -> model_feed/opportunity/opportunity_current.csv (replaced when the file changes; external id from opportunity_id_map.csv)
  org       CIO VP AVP Mapping*.xlsx (Master Data) -> model_feed/org/org_current.csv (employee -> CIO/VP/AVP/LOB; no names, emails or rates)

How "delta" works
  * A source file whose size/modified time/SHA-1 is unchanged since the last run is skipped.
  * Otherwise the file is scanned once and every LOAD_DATE gets a row count and an order-independent
    content hash. Only dates that are new, or whose content changed (a restated day), are written.
  * Partition files are written atomically (temp file, then rename), so the Power BI refresh never
    sees a half-written file. Re-running with the same input does nothing.
  * State is kept in <state_dir>/delta_state.json; a manifest of every partition is written to
    <output_dir>/_manifest.csv after each run.

Usage
  python delta_loader.py --config config.json                 # normal run (all enabled sources)
  python delta_loader.py --config config.json --dry-run       # show what would be written
  python delta_loader.py --config config.json --source oir,forecast
  python delta_loader.py --config config.json --rebuild staffing   # forget state + partitions for one source
Exit code: 0 = ok, 1 = finished with warnings, 2 = at least one source failed.
Requires: Python 3.9+, openpyxl (for xlsx sources: staffing/movement from the ZCOP workbook, oir, forecast, org).
"""
import argparse, csv, datetime as dt, fnmatch, glob, hashlib, json, logging, os, re, sys, tempfile, time
from collections import Counter, defaultdict

sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))   # bundled openpyxl, for machines without pip access
csv.field_size_limit(2 ** 31 - 1)
LOG = logging.getLogger("delta")
WARNINGS = []
ISSUES = []                  # structured copy of every warning/failure, written to _quality/data_quality*.csv
CURRENT_SOURCE = [""]        # set by main() while a source is processed

_ISSUE_RULES = [             # (keyword in message, issue type, severity)
    ("control total", "ControlTotalMismatch", "warning"),
    ("excel error", "ExcelError", "error"),
    ("not a valid number", "InvalidCell", "warning"),
    ("duplicated key", "DuplicateKey", "warning"),
    ("duplicated sr_id", "DuplicateKey", "warning"),
    ("column(s) missing", "MissingColumn", "error"),
    ("new column", "NewColumn", "info"),
    ("dropped from forecast_current", "OverlapDropped", "info"),
    ("not loaded", "LoadFailure", "error"),
    ("failed", "LoadFailure", "error"),
    ("skipped", "RowsSkipped", "warning"),
]


def warn(msg, issue_type=None, severity=None):
    WARNINGS.append(msg)
    LOG.warning(msg)
    low = msg.lower()
    itype, sev = "General", "warning"
    for kw, t, sv in _ISSUE_RULES:
        if kw in low: itype, sev = t, sv; break
    if issue_type: itype = issue_type
    if severity: sev = severity
    m = re.match(r"\s*\[(\w+)\]", msg)
    source = m.group(1) if m else CURRENT_SOURCE[0]
    f = re.search(r"([\w&()\-\. ]+?\.(?:xlsx|xlsm|csv))", msg)
    fname = f.group(1).strip() if f else ""
    owner = ""
    if source == "forecast" and fname:
        try: owner = forecast_owner(fname)[2]
        except Exception: owner = ""
    ISSUES.append({"Source": source, "File": fname, "Owner": owner, "IssueType": itype, "Severity": sev, "Detail": msg})


def write_quality(out_dir, stamp):
    """Latest run -> _quality/data_quality_latest.csv (replaced every run); every run appended to _quality/data_quality.csv."""
    qdir = os.path.join(out_dir, "_quality"); os.makedirs(qdir, exist_ok=True)
    head = ["RunId", "RunTime", "Source", "File", "Owner", "IssueType", "Severity", "Detail"]
    now = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    rows = [[stamp, now] + [i[k] for k in ("Source", "File", "Owner", "IssueType", "Severity", "Detail")] for i in ISSUES]
    atomic_write_csv(os.path.join(qdir, "data_quality_latest.csv"), head, rows)
    hist = os.path.join(qdir, "data_quality.csv"); old = []
    if os.path.exists(hist):
        with open(hist, newline="", encoding="utf-8-sig") as fh:
            rd = csv.reader(fh); next(rd, None); old = [r for r in rd if r]
    atomic_write_csv(hist, head, old + rows)
    return len(rows)


# ---------------------------------------------------------------- helpers
def sha1_file(path, bufsize=1 << 20):
    h = hashlib.sha1()
    with open(path, "rb") as f:
        while True:
            b = f.read(bufsize)
            if not b: break
            h.update(b)
    return h.hexdigest()


def file_sig(path):
    st = os.stat(path)
    return {"size": st.st_size, "mtime_ns": st.st_mtime_ns}


def atomic_write_csv(path, header, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(suffix=".tmp", dir=os.path.dirname(path))
    os.close(fd)
    try:
        with open(tmp, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(header)
            for r in rows: w.writerow(r)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp): os.remove(tmp)


DATE_FORMATS = ("%d-%m-%Y %H:%M", "%d-%m-%Y", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d", "%d/%m/%Y", "%d/%m/%Y %H:%M")


def parse_date(text):
    t = (text or "").strip()
    if not t: return None
    for fmt in DATE_FORMATS:
        try:
            return dt.datetime.strptime(t, fmt).date()
        except ValueError:
            continue
    return None


def iso(v):
    if isinstance(v, dt.datetime): return v.date().isoformat()
    if isinstance(v, dt.date): return v.isoformat()
    return v


def clean_text(v, max_len=0):
    if v is None: return ""
    if isinstance(v, (dt.datetime, dt.date)): return iso(v)
    s = str(v).replace("\r\n", " ").replace("\n", " ").replace("\r", " ").replace("\t", " ").strip()
    if max_len and len(s) > max_len: s = s[:max_len] + "..."
    return s


def find_files(base_dirs, patterns):
    out = []
    for p in patterns:
        if os.path.isabs(p): out.extend(glob.glob(p))          # absolute pattern: used as given
        else:
            for d in base_dirs: out.extend(glob.glob(os.path.join(d, p)))
    # newest last so that a later file overrides an earlier one for the same partition
    out = sorted({os.path.abspath(x) for x in out if not os.path.basename(x).startswith("~$")},
                 key=lambda x: (os.stat(x).st_mtime_ns, x))
    return out


# ---------------------------------------------------------------- state
class State:
    def __init__(self, state_dir):
        self.path = os.path.join(state_dir, "delta_state.json")
        os.makedirs(state_dir, exist_ok=True)
        self.data = {}
        if os.path.exists(self.path):
            with open(self.path, encoding="utf-8") as f: self.data = json.load(f)

    def src(self, name):
        return self.data.setdefault(name, {"files": {}, "partitions": {}})

    def save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f: json.dump(self.data, f, indent=1, sort_keys=True)
        os.replace(tmp, self.path)


def write_manifest(out_dir, state):
    rows = []
    for s, v in state.data.items():
        for pk, p in sorted(v["partitions"].items()):
            rows.append([s, pk, p.get("output", ""), p.get("rows", ""), p.get("hash", ""), p.get("source_file", ""), p.get("written_at", "")])
    atomic_write_csv(os.path.join(out_dir, "_manifest.csv"),
                     ["Source", "Partition", "OutputFile", "Rows", "ContentHash", "SourceFile", "WrittenAt"], rows)


def cell_text(c):
    """Excel cell -> text the same way a CSV export would show it."""
    if c is None: return ""
    if isinstance(c, (dt.datetime, dt.date)): return iso(c)
    if isinstance(c, bool): return "TRUE" if c else "FALSE"
    if isinstance(c, float) and c.is_integer(): return str(int(c))
    return str(c)


def read_rows(path, cfg):
    """Generator: first item is the header, then data rows (lists of text), for a .csv or an .xlsx sheet.
    xlsx: cfg 'sheet' (name) and 'header_row' (1-based, default 1); empty rows are skipped; rows are padded/cut to the header width."""
    if path.lower().endswith((".xlsx", ".xlsm")):
        import openpyxl
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            sheet = cfg.get("sheet")
            if sheet not in wb.sheetnames: raise ValueError(f"{os.path.basename(path)}: sheet '{sheet}' not found (has {wb.sheetnames})")
            hr = cfg.get("header_row", 1); header = None
            for i, r in enumerate(wb[sheet].iter_rows(values_only=True), 1):
                if i < hr: continue
                if i == hr:
                    header = [cell_text(c).strip() for c in r]; yield header; continue
                if all(c is None or c == "" for c in r): continue
                r = [cell_text(c) for c in r]; n = len(header)
                yield (r + [""] * n)[:n]
        finally:
            wb.close()
    else:
        with open(path, newline="", encoding="utf-8-sig", errors="replace") as f:
            rd = csv.reader(f)
            yield next(rd)
            for row in rd: yield row


# ---------------------------------------------------------------- dated CSV sources (staffing, movement)
def process_dated_csv(name, cfg, ctx):
    scfg = ctx["state"].src(name)
    out_dir = os.path.join(ctx["output_dir"], name)
    files = find_files(ctx["input_dirs"], cfg["patterns"])
    LOG.info("[%s] %d candidate file(s)", name, len(files))
    date_col = cfg["date_column"]
    keycols = cfg.get("key", [])
    plan_all = {}      # date -> every candidate (oldest file first); the newest one that passes validation becomes the plan
    scanned = {}       # file -> header info
    for path in files:
        sig = file_sig(path)
        prev = scfg["files"].get(path)
        if prev and prev["size"] == sig["size"] and prev["mtime_ns"] == sig["mtime_ns"]:
            LOG.info("[%s] unchanged (size/mtime): %s", name, os.path.basename(path)); continue
        sha = sha1_file(path)
        if prev and prev.get("sha1") == sha:
            LOG.info("[%s] unchanged (content): %s", name, os.path.basename(path))
            scfg["files"][path] = {**sig, "sha1": sha}; continue
        LOG.info("[%s] scanning %s (%.1f MB)", name, os.path.basename(path), sig["size"] / 1048576)
        if True:
            rd = read_rows(path, cfg)
            header = next(rd)
            full_idx, seen_names = [], set()
            for i, h in enumerate(header):
                if not h.strip() or h.startswith(cfg.get("drop_prefix", "_")): continue
                if h in seen_names:
                    warn(f"[{name}] {os.path.basename(path)}: column '{h}' appears more than once (column {i + 1}); only the first one is used", "DuplicateColumn", "warning"); continue
                seen_names.add(h); full_idx.append(i)
            if path.lower().endswith(".csv") or cfg.get("xlsx_schema_check", True):
                check_schema(name, cfg, ctx, [header[i] for i in full_idx])    # drift is checked against ALL source columns
            want = cfg.get("keep_columns")
            if want:
                absent = [c for c in want if c not in header]
                if absent: raise ValueError(f"{os.path.basename(path)}: keep_columns not found in source file: {absent}")
                keep_idx = [i for i in full_idx if header[i] in want]
            else:
                keep_idx = full_idx
            out_header = [header[i] for i in keep_idx]
            if date_col not in header: raise ValueError(f"{os.path.basename(path)}: column {date_col} not found")
            di = header.index(date_col)
            kidx = [header.index(k) for k in keycols if k in header]
            ncol = len(header)
            stats = {}
            bad = 0
            tchecks = [(header.index(c), c) for c, k in (cfg.get("column_types") or {}).items() if k == "number" and c in header]
            achecks = [(header.index(c), c, {str(v).upper() for v in vals}) for c, vals in (cfg.get("allowed_values") or {}).items() if c in header]
            for row in rd:
                if len(row) != ncol: bad += 1; continue
                d = parse_date(row[di])
                if d is None: bad += 1; continue
                s = stats.get(d)
                if s is None: s = stats[d] = {"rows": 0, "hash": 0, "keys": Counter(), "bad": Counter(), "samples": {}}
                for ci, col in tchecks:
                    v = row[ci].strip()
                    if v:
                        try: float(v)
                        except ValueError: s["bad"][(col, "number")] += 1; s["samples"].setdefault(col, v[:30])
                for ci, col, okset in achecks:
                    v = row[ci].strip()
                    if v and v.upper() not in okset: s["bad"][(col, "value")] += 1; s["samples"].setdefault(col, v[:30])
                s["rows"] += 1
                s["hash"] = (s["hash"] + int(hashlib.md5("\x1f".join([d.isoformat() if i == di else row[i] for i in keep_idx]).encode("utf-8", "replace")).hexdigest()[:16], 16)) & 0xFFFFFFFFFFFFFFFF
                if kidx: s["keys"][tuple(row[i] for i in kidx)] += 1
            if bad: warn(f"[{name}] {os.path.basename(path)}: {bad} row(s) skipped (bad column count or unreadable date)")
        num_pos = [out_header.index(c) for c, k in (cfg.get("column_types") or {}).items() if k == "number" and c in out_header]
        scanned[path] = {"header": header, "keep_idx": keep_idx, "out_header": out_header, "di": di, "num_pos": num_pos, "sig": {**sig, "sha1": sha}}
        name_date = date_from_name(path) if path.lower().endswith((".xlsx", ".xlsm")) else None
        for d, s in stats.items():
            dups = sum(1 for c in s["keys"].values() if c > 1)
            plan_all.setdefault(d, []).append({"file": path, "rows": s["rows"], "hash": f'{s["hash"]:016x}', "dups": dups, "bad": s["bad"], "samples": s["samples"], "name_date": name_date})   # later file wins
    # validation: a day that fails a hard check is NOT loaded (nothing is written or recorded for it; fix the file and run again, or use --override-blocks)
    today, min_d = dt.date.today(), dt.date.fromisoformat(cfg.get("min_load_date", "2020-01-01"))
    rule = cfg.get("file_date_rule")
    plan = {}
    for d in sorted(plan_all):
        for p in reversed(plan_all[d]):                 # newest file first; an invalid one falls back to the next older file for that day
            reason = None
            if d > today: reason = f"LOAD_DATE {d} is in the future"
            elif d < min_d: reason = f"LOAD_DATE {d} is before {min_d}"
            elif p["name_date"] and rule == "single" and d != p["name_date"]: reason = f"LOAD_DATE {d} does not match the date in the file name ({p['name_date']})"
            elif p["name_date"] and rule == "max" and d > p["name_date"]: reason = f"LOAD_DATE {d} is after the date in the file name ({p['name_date']})"
            if reason:
                warn(f"[{name}] {os.path.basename(p['file'])}: day {d} not loaded - {reason}" + (" (override: loaded anyway)" if ctx.get("override_blocks") else ""), "BlockedPartition", "error")
                if not ctx.get("override_blocks"): continue
            plan[d] = p; break
    # decide what to write
    todo = []
    for d, p in sorted(plan.items()):
        ps = scfg["partitions"].get(d.isoformat())
        if ctx["since"] and d < ctx["since"]: continue
        if ps is None: todo.append((d, p, "NEW"))
        elif ps["hash"] != p["hash"] or ps["rows"] != p["rows"]: todo.append((d, p, "REPLACED"))
        else: LOG.debug("[%s] %s unchanged", name, d)
    swing = cfg.get("row_swing")
    if swing:                                           # a day far smaller/larger than the day before it is suspicious (partial or wrong file)
        known = {dt.date.fromisoformat(k): v["rows"] for k, v in scfg["partitions"].items()}
        known.update({d: p["rows"] for d, p in plan.items()})
        kept = []
        for d, p, a in todo:
            earlier = [x for x in known if x < d]
            ref = known[max(earlier)] if earlier else 0
            if ref and p["rows"] < ref * (1 - swing.get("block", 0.5)) and not ctx.get("override_blocks"):
                warn(f"[{name}] {os.path.basename(p['file'])}: day {d} not loaded - {p['rows']} rows against {ref} on the previous day", "BlockedPartition", "error"); continue
            if ref and abs(p["rows"] - ref) > ref * swing.get("warn", 0.1):
                warn(f"[{name}] {d}: row count {p['rows']} differs by more than {int(swing.get('warn', 0.1) * 100)}% from the previous day ({ref})", "RowCountSwing", "warning")
            kept.append((d, p, a))
        todo = kept
    for d, p, action in todo:
        for (col, kind), n in sorted(p["bad"].items()):
            what = "is not a number" if kind == "number" else "is not an expected value"
            warn(f"[{name}] {d}: {n} value(s) in {col} {what}, e.g. '{p['samples'].get(col, '')}'" + (" (blanked in the feed)" if kind == "number" else ""),
                 "InvalidCell" if kind == "number" else "InvalidValue", "warning")
    for d, p, action in todo:
        if p["dups"]: warn(f"[{name}] {d}: {p['dups']} duplicated key(s) on {keycols} (kept as-is)")
    LOG.info("[%s] %d partition(s) to write (%d new, %d replaced)", name, len(todo),
             sum(1 for t in todo if t[2] == "NEW"), sum(1 for t in todo if t[2] == "REPLACED"))
    result = {"new": 0, "replaced": 0, "rows": 0}
    if ctx["dry_run"]:
        for d, p, a in todo: LOG.info("  [dry-run] %s %s %s rows=%d", name, a, d, p["rows"])
        return result
    # pass 2: write requested dates, one source file at a time, in chunks to bound open handles
    by_file = defaultdict(list)
    for d, p, a in todo: by_file[p["file"]].append((d, p, a))
    for path, items in by_file.items():
        info = scanned[path]
        for i in range(0, len(items), 80):
            chunk = {d: (p, a) for d, p, a in items[i:i + 80]}
            handles = {}
            try:
                for d in chunk:
                    fn = os.path.join(out_dir, f"{name}_{d.isoformat()}.csv")
                    os.makedirs(out_dir, exist_ok=True)
                    fd, tmp = tempfile.mkstemp(suffix=".tmp", dir=out_dir); os.close(fd)
                    fh = open(tmp, "w", newline="", encoding="utf-8-sig")
                    w = csv.writer(fh); w.writerow(info["out_header"])
                    handles[d] = (fh, w, tmp, fn, [0])
                if True:
                    rd = read_rows(path, cfg); next(rd)
                    ncol = len(info["header"]); di = info["di"]; keep = info["keep_idx"]
                    for row in rd:
                        if len(row) != ncol: continue
                        d = parse_date(row[di])
                        h = handles.get(d)
                        if h is None: continue
                        out = [row[j] for j in keep]
                        out[keep.index(di)] = d.isoformat()          # LOAD_DATE as ISO yyyy-mm-dd
                        for pos in info["num_pos"]:                  # a non-numeric cell in a number column is blanked (and was reported)
                            if out[pos].strip():
                                try: float(out[pos])
                                except ValueError: out[pos] = ""
                        h[1].writerow(out); h[4][0] += 1
                for d, (fh, w, tmp, fn, cnt) in handles.items():
                    fh.close()
                    os.replace(tmp, fn)
                    p, a = chunk[d]
                    if cnt[0] != p["rows"]: warn(f"[{name}] {d}: wrote {cnt[0]} rows, expected {p['rows']}")
                    scfg["partitions"][d.isoformat()] = {"rows": p["rows"], "hash": p["hash"], "output": os.path.relpath(fn, ctx["output_dir"]),
                                                         "source_file": os.path.basename(path), "written_at": dt.datetime.now().isoformat(timespec="seconds")}
                    result["new" if a == "NEW" else "replaced"] += 1; result["rows"] += p["rows"]
                    LOG.info("[%s] %s %s (%d rows)", name, a, d, p["rows"])
            finally:
                for d, (fh, w, tmp, fn, cnt) in handles.items():
                    try: fh.close()
                    except Exception: pass
                    if os.path.exists(tmp): os.remove(tmp)
    for path, info in scanned.items(): scfg["files"][path] = info["sig"]
    return result


def check_schema(name, cfg, ctx, out_header):
    sf = cfg.get("expected_schema")
    if not sf: return
    sf = os.path.join(ctx["config_dir"], sf)
    if not os.path.exists(sf): return
    expected = [l.rstrip("\r\n") for l in open(sf, encoding="utf-8") if l.strip()]
    missing = [c for c in expected if c not in out_header]
    extra = [c for c in out_header if c not in expected]
    if extra: warn(f"[{name}] new column(s) not in the model schema (will be ignored by the model until added): {extra[:10]}")
    if missing:
        msg = f"[{name}] column(s) missing from source file: {missing[:10]}"
        if ctx["allow_drift"]: warn(msg)
        else: raise ValueError(msg + "  (use --allow-schema-drift to load anyway)")


# ---------------------------------------------------------------- OIR (xlsx, one file = one daily partition)
OIR_DEFAULT_COLS = ["Load Date", "TD demand ID", "RLS_ID", "SR_ID_1", "SR_ID_2", "Project Name", "PROJECT_DESCRIPTION", "INDENT_CREATED_ON",
    "SERVICE_LINE", "PRACTICE", "SLDU", "ESSENTIAL_SKILL", "PM_NAME", "TM_NAME", "EM", "OPEN POS", "Comments", "Remark", "LOCATION",
    "DEM_ST_DATE", "DEM_END_DATE", "JOBCODE_2", "SR_BAND", "SR_CLASSIFICATIONS", "DERIVED_INDENT_COUNTRY", "DERIVED_INDENT_CITY", "FPP/FCP/TNM",
    "CURRENT_STATUS", "CURRENT_STATUS_CHANGE_DATE", "Current_Sub_Status", "IFP_STATUS", "IFP_Sub_Status", "Recruit_TA_STATUS", "Recruit_Sub_Status",
    "Contract_TA_STATUS", "Contract_Sub_Status", "FULFILLMENT MODE", "Base EFD", "Current EFD", "Recruit_TDOJ", "Contract_TDOJ", "CRITICALITY",
    "High Focus", "Category", "Open or Fullfilled", "OPP_ID", "INDENT_STATUS", "Status Age", "Status Age Bucket", "Demand Age", "Demand Age Bucket",
    "SL_DM_NAME", "Demand Type"]
MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def date_from_name(path):
    m = re.search(r"(\d{1,2})[\s_\-]*([A-Za-z]{3})[a-z]*[\s_\-,]*(\d{4})", os.path.basename(path))
    if m and m.group(2).lower() in MONTHS:
        try: return dt.date(int(m.group(3)), MONTHS[m.group(2).lower()], int(m.group(1)))
        except ValueError: return None
    return None


OIR_NUMBER_COLS = {"OPEN POS", "Status Age", "Demand Age"}
OIR_DATE_COLS = {"Load Date", "INDENT_CREATED_ON", "DEM_ST_DATE", "DEM_END_DATE", "CURRENT_STATUS_CHANGE_DATE", "Base EFD", "Current EFD", "Recruit_TDOJ", "Contract_TDOJ"}


def typed_cell(col, val, sid, bad):
    """OIR cells the model types as number or date: anything else (a typo such as 's') is blanked and reported, so one bad cell cannot break the refresh."""
    if not val: return val
    if col in OIR_NUMBER_COLS:
        try: float(val); return val
        except ValueError: bad.append((sid, col, val)); return ""
    if col in OIR_DATE_COLS and not re.fullmatch(r"\d{4}-\d\d-\d\d", val):
        bad.append((sid, col, val)); return ""
    return val


def process_oir(name, cfg, ctx):
    import openpyxl
    scfg = ctx["state"].src(name)
    out_dir = os.path.join(ctx["output_dir"], name)
    files = find_files(ctx["input_dirs"], cfg["patterns"])
    LOG.info("[%s] %d candidate file(s)", name, len(files))
    cols = cfg.get("keep_columns") or OIR_DEFAULT_COLS
    maxlen = cfg.get("max_text_length", 500)
    result = {"new": 0, "replaced": 0, "rows": 0}
    chosen = {}                       # partition date -> path (latest file wins)
    for path in files:
        d = date_from_name(path)
        if d is None: warn(f"[{name}] cannot read a date from file name, skipped: {os.path.basename(path)}"); continue
        chosen[d] = path
    for d, path in sorted(chosen.items()):
        if ctx["since"] and d < ctx["since"]: continue
        sig = file_sig(path); prev = scfg["files"].get(path)
        if prev and prev["size"] == sig["size"] and prev["mtime_ns"] == sig["mtime_ns"] and d.isoformat() in scfg["partitions"]:
            LOG.info("[%s] unchanged: %s", name, os.path.basename(path)); continue
        sha = sha1_file(path)
        ps = scfg["partitions"].get(d.isoformat())
        if prev and prev.get("sha1") == sha and ps:
            scfg["files"][path] = {**sig, "sha1": sha}; LOG.info("[%s] unchanged (content): %s", name, os.path.basename(path)); continue
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        sheet = [s for s in wb.sheetnames if re.match(r"^OIR\s*\d", s.strip(), re.I) and "pivot" not in s.lower()]
        if not sheet: raise ValueError(f"{os.path.basename(path)}: no sheet named 'OIR <date>' (found {wb.sheetnames})")
        rows_iter = wb[sheet[0]].iter_rows(values_only=True)
        header = None
        for r in rows_iter:
            hh = [str(c).strip() if c is not None else "" for c in r]
            if "SR_ID_2" in hh: header = hh; break
        if header is None: raise ValueError(f"{os.path.basename(path)}: header row with SR_ID_2 not found")
        idx = {h: i for i, h in enumerate(header) if h}
        miss = [c for c in cols if c not in idx]
        if miss: warn(f"[{name}] {os.path.basename(path)}: expected column(s) missing, written blank: {miss}")
        deleted = {}
        if "Sheet2" in wb.sheetnames:
            s2 = list(wb["Sheet2"].iter_rows(values_only=True))
            if s2:
                h2 = [str(c).strip() if c is not None else "" for c in s2[0]]
                if "SR_ID_2" in h2:
                    for r in s2[1:]:
                        dd = dict(zip(h2, r))
                        if dd.get("SR_ID_2"): deleted[str(dd["SR_ID_2"]).strip()] = True
        out_header = ["LoadDate", "DemandID", "DemandKey", "ProjectCode", "OppID", "IsActiveDemand"] + [c for c in cols]
        out_rows, seen, bad_cells = [], Counter(), []
        for r in rows_iter:
            if not any(v is not None and str(v).strip() for v in r): continue
            get = lambda c: r[idx[c]] if c in idx and idx[c] < len(r) else None
            sid = clean_text(get("SR_ID_2"))
            if not sid: continue
            seen[sid] += 1
            status = clean_text(get("CURRENT_STATUS"))
            txt = clean_text(get("Comments")) + " " + clean_text(get("Remark"))
            is_del = bool(re.search(r"delet", txt, re.I)) or status.startswith("22.") or sid in deleted
            out_rows.append([d.isoformat(), sid, f"{d.isoformat()}|{sid}", clean_text(get("Project Name")), clean_text(get("OPP_ID")),
                             "FALSE" if is_del else "TRUE"] + [typed_cell(c, clean_text(get(c), maxlen if c in ("Comments", "Remark") else 0), sid, bad_cells) for c in cols])
        if bad_cells: warn(f"[{name}] {d}: {len(bad_cells)} cell(s) not a valid number/date were blanked so the model can load, e.g. {bad_cells[:3]}")
        dup = [k for k, c in seen.items() if c > 1]
        if dup: warn(f"[{name}] {d}: {len(dup)} duplicated SR_ID_2 value(s), e.g. {dup[:3]}")
        content_hash = hashlib.sha1("\n".join("\x1f".join(x) for x in out_rows).encode("utf-8")).hexdigest()
        if ps and ps["hash"] == content_hash and ps["rows"] == len(out_rows):
            scfg["files"][path] = {**sig, "sha1": sha}; LOG.info("[%s] %s content identical, nothing to write", name, d); continue
        action = "NEW" if ps is None else "REPLACED"
        if ctx["dry_run"]: LOG.info("  [dry-run] %s %s %s rows=%d", name, action, d, len(out_rows)); continue
        fn = os.path.join(out_dir, f"{name}_{d.isoformat()}.csv")
        atomic_write_csv(fn, out_header, out_rows)
        scfg["partitions"][d.isoformat()] = {"rows": len(out_rows), "hash": content_hash, "output": os.path.relpath(fn, ctx["output_dir"]),
                                             "source_file": os.path.basename(path), "written_at": dt.datetime.now().isoformat(timespec="seconds")}
        scfg["files"][path] = {**sig, "sha1": sha}
        result["new" if action == "NEW" else "replaced"] += 1; result["rows"] += len(out_rows)
        LOG.info("[%s] %s %s (%d rows, %d active)", name, action, d, len(out_rows), sum(1 for x in out_rows if x[5] == "TRUE"))
    return result


# ---------------------------------------------------------------- forecast (xlsx, one version per file content)
QUARTER_START = {1: 4, 2: 7, 3: 10, 4: 1}          # fiscal quarter -> first calendar month (Q1 = Apr-Jun)


# words and numbers that only mark a COPY or VERSION of a file ("... Kalidass R (2)", "... Shriram C M 1", "- Copy", "_final", "v2", "rev3")
_VERSION_WORDS = r"(?:copy|final|latest|new|old|revised?|revision|updated?|upd|draft|backup|bkp|v\d+|ver|version|rev)"
_OWNER_TAILS = [
    r"\(\s*(?:\d+|" + _VERSION_WORDS + r"\s*\d*)\s*\)\s*$",                       # (2)  (copy)  (final)  (v2)
    r"[\s_\-]+" + _VERSION_WORDS + r"[\s_\-]*\d*\s*$",                              # " copy"  "_final"  " v2"  "-rev3"
    r"[\s_\-]+\d{1,2}\s*$",                                                          # " 1"  "_2"  (small trailing number)
    r"[\s_\-]*\d{1,2}(?:st|nd|rd|th)?[\s_\-]+[A-Za-z]{3,9}[\s_\-,]*(?:\d{2,4})?(?:[\s_\-]+.*)?$",  # "-25th Nov", " 25 Nov 2026" (date of the file)
    r"[\s_\-]+\d{1,2}[\s_\-.]\d{1,2}[\s_\-.]\d{2,4}\s*$",                       # " 25-11-2026"
]


def clean_owner(rest):
    """Owner name from the part of the file name after 'Projection': strip, repeatedly, every trailing copy/version/date marker."""
    prev = None
    rest = (rest or "").strip(" -_")
    while rest != prev:
        prev = rest
        for pat in _OWNER_TAILS:
            rest = re.sub(pat, "", rest, flags=re.I).strip(" -_")
    return rest


def forecast_owner(path):
    base = os.path.splitext(os.path.basename(path))[0]
    m = re.match(r"^Q(\d)\s+(.+?)\s+Projection[\s\-]*(.*)$", base, re.I)
    if not m: return None, "", base
    q, portfolio, rest = int(m.group(1)), m.group(2).strip(), m.group(3)
    return q, portfolio, clean_owner(rest) or "(unassigned)"


def quarter_months(q, mtime):
    start = QUARTER_START[q]
    best = None
    for y in (mtime.year - 1, mtime.year, mtime.year + 1):
        d0 = dt.date(y, start, 1)
        gap = abs((d0 - mtime.date()).days)
        if best is None or gap < best[0]: best = (gap, y)
    y = best[1]
    out = []
    for k in range(3):
        mm = start + k
        out.append(dt.date(y + (mm - 1) // 12, (mm - 1) % 12 + 1, 1))
    return out


def classify(project):
    p = (project or "").lower()
    if "at risk" in p or "atrisk" in p or "at-risk" in p: return "AtRisk"
    if "upside" in p: return "Upside"
    return "Confirmed"


def parse_forecast_main(path, q, mtime):
    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    sheet = next((s for s in wb.sheetnames if s.strip().lower() == "main"), None)
    if sheet is None: raise ValueError("no 'Main' sheet")
    rows = []
    for i, r in enumerate(wb[sheet].iter_rows(values_only=True)):
        rows.append(list(r));
        if i > 400: break
    hdr_i = None
    for i, r in enumerate(rows[:10]):
        names = [str(c).strip().lower() if c is not None else "" for c in r]
        if any(n in ("sow", "project name", "project _name", "project_name") for n in names[:6]): hdr_i = i; break
    if hdr_i is None: raise ValueError("header row (SOW / Project Name) not found in 'Main'")
    hdr = [str(c).strip() if c is not None else "" for c in rows[hdr_i]]
    low = [h.lower() for h in hdr]
    def col(*opts):
        for o in opts:
            for j, h in enumerate(low):
                if h == o: return j
        return None
    sow_i = col("sow"); proj_i = col("project name", "project _name", "project_name"); type_i = col("ont", "type"); cat_i = col("catergry", "category"); dm_i = col("dm")
    months = quarter_months(q, mtime) if q else None
    month_cols, stop = [], len(hdr)
    for j, h in enumerate(low):
        if j <= (proj_i or 0): continue
        if "total" in h: stop = j; break
        mm = re.search(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)", h)
        m3 = re.match(r"^m([123])\b", h)
        if m3 and months: month_cols.append((j, months[int(m3.group(1)) - 1]))
        elif mm and months:
            mo = next((m for m in months if m.month == MONTHS[mm.group(1)]), None)
            if mo: month_cols.append((j, mo))
            elif re.search(r"rev|actual", h): warn(f"{os.path.basename(path)}: column '{hdr[j]}' is outside quarter Q{q}, ignored")
        elif re.search(r"rev", h) and months: pass
    if not month_cols: raise ValueError("no month columns recognised in 'Main'")
    control = rows[hdr_i - 1] if hdr_i > 0 else []
    out, blanks = [], 0
    for r in rows[hdr_i + 1:]:
        first = [str(c).strip().lower() if c is not None else "" for c in r[:max(3, (proj_i or 0) + 1)]]
        if any(f.startswith("grand total") for f in first): break
        proj = clean_text(r[proj_i]) if proj_i is not None and proj_i < len(r) else ""
        if not proj:
            blanks += 1
            if blanks >= 2: break
            continue
        blanks = 0
        vals, errs = [], []
        for j, mo in month_cols:
            v = r[j] if j < len(r) else None
            if isinstance(v, str) and v.strip().startswith("#"): errs.append((mo, v.strip()))
            try: v = float(v) if v is not None and str(v).strip() != "" else None
            except (TypeError, ValueError): v = None
            vals.append((mo, v))
        if errs:
            warn(f"{os.path.basename(path)}: row '{proj}' (SOW {clean_text(r[sow_i]) if sow_i is not None and sow_i < len(r) else ''}) has Excel error value(s) "
                 f"{sorted({e for _, e in errs})} in {', '.join(f'{m:%Y-%m}' for m, _ in errs)}; counted as blank", "ExcelError", "error")
        if all(v is None for _, v in vals): continue
        out.append(dict(SOW=clean_text(r[sow_i]) if sow_i is not None and sow_i < len(r) else "", Project=proj,
                        Type=clean_text(r[type_i]) if type_i is not None and type_i < len(r) else "",
                        SourceCategory=clean_text(r[cat_i]) if cat_i is not None and cat_i < len(r) else "",
                        DM=clean_text(r[dm_i]) if dm_i is not None and dm_i < len(r) else "", vals=vals))
    # control total check
    for j, mo in month_cols:
        try: ctl = float(control[j]) if j < len(control) and control[j] is not None else None
        except (TypeError, ValueError): ctl = None
        if ctl is not None:
            tot = sum(v for x in out for m2, v in x["vals"] if m2 == mo and v is not None)
            if abs(tot - ctl) > 5: warn(f"{os.path.basename(path)}: month {mo:%Y-%m} parsed total {tot:,.0f} differs from sheet control total {ctl:,.0f}")
    return out


FC_HEADER = ["Portfolio", "Owner", "Quarter", "SOW", "ProjectName", "Type", "SourceCategory", "DM", "RevenueType", "MonthStart", "MonthIndex",
             "RevenueUSD", "SourceFile", "FileVersion", "FileModified"]


def process_forecast(name, cfg, ctx):
    scfg = ctx["state"].src(name)
    out_dir = os.path.join(ctx["output_dir"], name)
    files = find_files([ctx["forecast_dir"]] if ctx["forecast_dir"] else ctx["input_dirs"], cfg["patterns"])
    LOG.info("[%s] %d candidate file(s)", name, len(files))
    result = {"new": 0, "replaced": 0, "rows": 0}
    changed = False
    for path in files:
        q, portfolio, owner = forecast_owner(path)
        if q is None: warn(f"[{name}] file name not recognised (expected 'Q<n> <portfolio> Projection - <owner>'), skipped: {os.path.basename(path)}"); continue
        try:
            sig = file_sig(path); prev = scfg["files"].get(path)
            if prev and prev["size"] == sig["size"] and prev["mtime_ns"] == sig["mtime_ns"]: continue
            sha = sha1_file(path); ver = sha[:8]
        except OSError as e:
            warn(f"[{name}] {os.path.basename(path)}: not loaded - cannot read the file (open in Excel or still syncing?): {e.strerror or e}", "FileLocked", "error"); continue
        scfg["files"][path] = {**sig, "sha1": sha}
        if ver in scfg["partitions"]: LOG.info("[%s] version %s already loaded (%s)", name, ver, os.path.basename(path)); continue
        mtime = dt.datetime.fromtimestamp(sig["mtime_ns"] / 1e9)
        try:
            items = parse_forecast_main(path, q, mtime)
        except Exception as e:
            warn(f"[{name}] {os.path.basename(path)}: not loaded - {e}"); scfg["files"].pop(path, None); continue
        rows = []
        for x in items:
            for k, (mo, v) in enumerate(x["vals"], 1):
                if v is None: continue
                rows.append([portfolio, owner, f"Q{q}", x["SOW"], x["Project"], x["Type"], x["SourceCategory"], x["DM"], classify(x["Project"]),
                             mo.isoformat(), k, round(v, 2), os.path.basename(path), ver, mtime.strftime("%Y-%m-%d %H:%M:%S")])
        fn = os.path.join(out_dir, f"forecast_{re.sub(r'[^A-Za-z0-9]+', '-', portfolio + '_' + owner).strip('-')}_Q{q}_{ver}.csv")
        if ctx["dry_run"]: LOG.info("  [dry-run] forecast NEW %s rows=%d", os.path.basename(path), len(rows)); continue
        atomic_write_csv(fn, FC_HEADER, rows)
        scfg["partitions"][ver] = {"rows": len(rows), "hash": ver, "output": os.path.relpath(fn, ctx["output_dir"]), "source_file": os.path.basename(path),
                                   "written_at": dt.datetime.now().isoformat(timespec="seconds"), "owner_key": f"{portfolio}|{owner}|Q{q}".lower(), "mtime": mtime.isoformat()}
        result["new"] += 1; result["rows"] += len(rows); changed = True
        LOG.info("[%s] NEW version %s %s (%d rows)", name, ver, os.path.basename(path), len(rows))
    if changed or not os.path.exists(os.path.join(out_dir, "forecast_current.csv")):
        if not ctx["dry_run"]: build_forecast_current(name, scfg, ctx, out_dir)
    return result


def build_forecast_current(name, scfg, ctx, out_dir):
    """Latest version per (portfolio, owner, quarter); then drop rows duplicated by a newer file (same quarter/SOW/project/month)."""
    latest = {}
    for ver, p in scfg["partitions"].items():
        k = p["owner_key"]
        if k not in latest or p["mtime"] > latest[k][1]["mtime"]: latest[k] = (ver, p)
    pool = []
    for ver, p in latest.values():
        with open(os.path.join(ctx["output_dir"], p["output"]), newline="", encoding="utf-8-sig") as f:
            for r in csv.DictReader(f): pool.append(r)
    def rkey(r):
        # same quarter/SOW/project/month/type = the same line. A line WITHOUT a SOW (e.g. "Invoicing upside") is only the same line within one owner.
        return (r["Quarter"], r["SOW"], r["ProjectName"].strip().lower(), r["MonthStart"], r["RevenueType"], "" if r["SOW"].strip() else r["Portfolio"] + "|" + r["Owner"])
    best = {}
    for r in pool:
        k = rkey(r)
        if k not in best or r["FileModified"] > best[k]["FileModified"]: best[k] = r
    dropped = [r for r in pool if best[rkey(r)] is not r]
    cur = sorted(best.values(), key=lambda r: (r["Quarter"], r["Portfolio"], r["Owner"], r["SOW"], r["ProjectName"], r["MonthStart"]))
    atomic_write_csv(os.path.join(out_dir, "forecast_current.csv"), FC_HEADER, [[r[h] for h in FC_HEADER] for r in cur])
    if dropped:
        files = sorted({r["SourceFile"] for r in dropped})
        warn(f"[forecast] {len(dropped)} row(s) dropped from forecast_current as duplicates of a newer file (same SOW/project/month); older file(s): {files}")
        atomic_write_csv(os.path.join(ctx["report_dir"], "forecast_overlaps.csv"), FC_HEADER, [[r[h] for h in FC_HEADER] for r in dropped])
    LOG.info("[forecast] forecast_current.csv rebuilt: %d row(s) from %d latest file version(s)", len(cur), len(latest))


# ---------------------------------------------------------------- main
def process_snapshot(name, cfg, ctx):
    """Current-state source (one Excel sheet -> one CSV, fully replaced when the newest file changes).
    cfg: patterns, sheet (optional), header_row (default 1), key_column, columns {source header: output header},
         id_map {source_column, map_file, target, status} (optional: adds an external id looked up in a map file)."""
    import openpyxl
    scfg = ctx["state"].src(name)
    files = find_files(ctx["input_dirs"], cfg["patterns"])
    out_path = os.path.join(ctx["output_dir"], name, cfg.get("output", f"{name}_current.csv"))
    result = {"new": 0, "replaced": 0, "rows": 0}
    if not files:
        warn(f"[{name}] no input file found for {cfg['patterns']}"); return result
    path = files[-1]                                     # newest file wins
    sig = file_sig(path); prev = scfg["files"].get(path)
    imap = cfg.get("id_map")
    idm_path = os.path.join(ctx["config_dir"], imap["map_file"]) if imap else None
    idm_sig = file_sig(idm_path) if idm_path and os.path.exists(idm_path) else None
    if (prev and prev["size"] == sig["size"] and prev["mtime_ns"] == sig["mtime_ns"] and prev.get("map") == idm_sig
            and os.path.exists(out_path)):
        LOG.info("[%s] unchanged: %s", name, os.path.basename(path)); return result
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws = wb[cfg["sheet"]] if cfg.get("sheet") else wb.worksheets[0]
    rows = list(ws.iter_rows(values_only=True))
    hr = cfg.get("header_row", 1) - 1
    header = [clean_text(h) for h in rows[hr]]
    missing = [c for c in cfg["columns"] if c not in header]
    if missing and not ctx["allow_drift"]: raise ValueError(f"{os.path.basename(path)}: columns missing {missing}")
    ix = {c: header.index(c) for c in cfg["columns"] if c in header}
    out_header = [cfg["columns"][c] for c in ix]
    idm = {}
    if imap:
        if idm_sig:
            with open(idm_path, encoding="utf-8-sig", newline="") as f:
                for r in csv.DictReader(f): idm[r["SourceItemID"].strip()] = (r["ExternalOpportunityID"].strip(), r["ExternalIDStatus"].strip())
        src_i = header.index(imap["source_column"])
        out_header += [imap["target"], imap["status"]]
    kc = header.index(cfg["key_column"]) if cfg.get("key_column") else None
    data, unmapped = [], 0
    for r in rows[hr + 1:]:
        if kc is not None:
            if not clean_text(r[kc]): continue
        elif not any(v not in (None, "") for v in r): continue
        rec = [clean_text(r[i], cfg.get("max_text_length", 500)) for i in ix.values()]
        if imap:
            sid = clean_text(r[src_i])
            if sid in idm: rec += list(idm[sid])
            else:
                rec += [f"UNMAPPED-{sid}", "UNMAPPED"]; unmapped += 1
        data.append(rec)
    if unmapped: warn(f"[{name}] {unmapped} row(s) have no entry in {imap['map_file']}; they get UNMAPPED-<id> keys")
    h = hashlib.md5("\n".join("\x1f".join(x) for x in sorted(data)).encode("utf-8")).hexdigest()
    old = scfg["partitions"].get("current", {}).get("hash")
    if ctx["dry_run"]:
        LOG.info("[dry-run] %s rows=%d changed=%s", name, len(data), h != old); return result
    if h != old or not os.path.exists(out_path):
        atomic_write_csv(out_path, out_header, data)
        scfg["partitions"]["current"] = {"rows": len(data), "hash": h, "output": os.path.relpath(out_path, ctx["output_dir"]),
                                         "source_file": os.path.basename(path), "written_at": dt.datetime.now().isoformat(timespec="seconds")}
        result["replaced" if old else "new"] = 1; result["rows"] = len(data)
        LOG.info("[%s] wrote %s (%d rows) from %s", name, os.path.basename(out_path), len(data), os.path.basename(path))
    else:
        LOG.info("[%s] file touched but content identical - nothing written", name)
    scfg["files"] = {path: {**sig, "map": idm_sig}}
    return result


PROCESSORS = {"staffing": process_dated_csv, "movement": process_dated_csv, "oir": process_oir, "forecast": process_forecast, "opportunity": process_snapshot, "org": process_snapshot}


def main(argv=None):
    ap = argparse.ArgumentParser(description="Create delta partition files for the Power BI semantic model.")
    ap.add_argument("--config", default="config.json")
    ap.add_argument("--source", help="comma list: staffing,movement,oir,forecast (default: all enabled)")
    ap.add_argument("--dry-run", action="store_true", help="report what would be written; change nothing")
    ap.add_argument("--rebuild", help="source name: delete its partitions and state, then reload from the input files")
    ap.add_argument("--since", help="only handle partitions dated on/after YYYY-MM-DD")
    ap.add_argument("--allow-schema-drift", action="store_true", help="load even if expected columns are missing")
    ap.add_argument("--override-blocks", action="store_true", help="load days that failed a hard check (future date, date not matching the file name, big drop in rows)")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)
    cfg_path = os.path.abspath(a.config); cdir = os.path.dirname(cfg_path)
    cfg = json.load(open(cfg_path, encoding="utf-8"))
    rel = lambda p: p if os.path.isabs(p) else os.path.normpath(os.path.join(cdir, p))
    out_dir, state_dir, log_dir, rep_dir = rel(cfg["output_dir"]), rel(cfg.get("state_dir", "state")), rel(cfg.get("log_dir", "logs")), rel(cfg.get("report_dir", "reports"))
    for d in (out_dir, state_dir, log_dir, rep_dir): os.makedirs(d, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO, format="%(asctime)s %(levelname)-7s %(message)s",
                        handlers=[logging.StreamHandler(sys.stdout), logging.FileHandler(os.path.join(log_dir, f"delta_{stamp}.log"), encoding="utf-8")])
    state = State(state_dir)
    ctx = {"state": state, "output_dir": out_dir, "report_dir": rep_dir, "config_dir": cdir, "dry_run": a.dry_run, "allow_drift": a.allow_schema_drift, "override_blocks": a.override_blocks,
           "since": dt.date.fromisoformat(a.since) if a.since else None, "input_dirs": [rel(d) for d in cfg["input_dirs"]],
           "forecast_dir": rel(cfg["forecast_dir"]) if cfg.get("forecast_dir") else None}
    wanted = [s.strip() for s in a.source.split(",")] if a.source else [s for s, c in cfg["sources"].items() if c.get("enabled", True)]
    if a.rebuild:
        if a.rebuild not in PROCESSORS: sys.exit(f"unknown source {a.rebuild}")
        if a.dry_run: LOG.info("[dry-run] would delete state and partitions for %s", a.rebuild)
        else:
            import shutil
            shutil.rmtree(os.path.join(out_dir, a.rebuild), ignore_errors=True); state.data.pop(a.rebuild, None); state.save()
            LOG.info("rebuild: cleared %s", a.rebuild)
        wanted = [a.rebuild]
    failed, summary = False, {}
    t0 = time.time()
    for s in wanted:
        if s not in PROCESSORS: LOG.error("unknown source %s", s); failed = True; continue
        CURRENT_SOURCE[0] = s
        try:
            summary[s] = PROCESSORS[s](s, cfg["sources"][s], ctx)
            if not a.dry_run: state.save()
        except Exception as e:
            LOG.exception("[%s] FAILED: %s", s, e); failed = True; summary[s] = {"error": str(e)}
            ISSUES.append({"Source": s, "File": "", "Owner": "", "IssueType": "LoadFailure", "Severity": "error", "Detail": f"[{s}] FAILED: {e}"})
    if not a.dry_run:
        write_manifest(out_dir, state)
        nq = write_quality(out_dir, stamp)
        LOG.info("data quality: %d issue(s) written to %s", nq, os.path.join(out_dir, "_quality"))
        with open(os.path.join(rep_dir, f"run_{stamp}.json"), "w", encoding="utf-8") as f:
            json.dump({"started": stamp, "seconds": round(time.time() - t0, 1), "summary": summary, "warnings": WARNINGS}, f, indent=1)
    LOG.info("done in %.1fs: %s", time.time() - t0, json.dumps(summary))
    return 2 if failed else (1 if WARNINGS else 0)


if __name__ == "__main__":
    sys.exit(main())
