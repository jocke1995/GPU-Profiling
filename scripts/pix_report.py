#!/usr/bin/env python3
"""
pix_report.py - turn a PIX GPU capture event list into a profiling report.

Inputs (pick one per capture):
  * a PIX GPU capture (.wpix) - exported automatically with pixtool (Windows + PIX required);
    the export is cached as <capture>.events.csv next to the .wpix
  * a CSV written by `pixtool open-capture X.wpix save-event-list out.csv --counters=...`
    (or by pix-mcp's pix_save_event_list)
  * the SQLite index built by pix-mcp's pix_index_events

Modes:
  summary  CAPTURE            pass tree (inclusive/self GPU time), event-type mix, top events
  diff     BEFORE AFTER       per-pass and total deltas between two captures

Only the Python standard library is used.

Examples:
  python pix_report.py summary frame.wpix --budget-ms 16.67
  python pix_report.py diff before.wpix after.wpix
  python pix_report.py summary frame.csv --budget-ms 16.67
  python pix_report.py summary index.sqlite --depth 3 --min-pct 1
  python pix_report.py diff before.csv after.csv
  python pix_report.py summary frame.csv --format json > report.json
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sqlite3
import statistics
import sys
from dataclasses import dataclass, field

# --------------------------------------------------------------------------- model


@dataclass
class Event:
    gid: int
    name: str
    etype: str
    kind: str                      # draw | dispatch | copy | barrier | clear | marker | other
    dur_ns: float | None
    start_ns: float | None
    queue: str
    node: "Node | None" = None


@dataclass
class Node:
    name: str
    parent: "Node | None" = None
    children: list = field(default_factory=list)
    events: list = field(default_factory=list)   # leaf events directly under this marker
    # filled by aggregate()
    self_ns: float = 0.0
    incl_ns: float = 0.0
    counts: dict = field(default_factory=dict)
    first_start: float | None = None
    last_end: float | None = None

    def path(self) -> str:
        parts, n = [], self
        while n is not None and n.parent is not None:
            parts.append(n.name)
            n = n.parent
        return " / ".join(reversed(parts)) or "<root>"


# --------------------------------------------------------------------------- helpers

def norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


DUR_PREFERENCE = ["gpuduration", "toptoeopduration", "executionduration", "eoptoeopduration", "duration"]
START_PREFERENCE = ["executionstarttime", "gpustarttime", "starttime", "toptime", "start"]


def pick(keys, preferred, contains=None):
    nk = {norm(k): k for k in keys}
    for p in preferred:
        for n, k in nk.items():
            if n == p or (n.startswith(p) and re.fullmatch(p + r"(ns|us|ms|nanoseconds|microseconds|milliseconds)?", n)):
                return k
    if contains:
        for n, k in nk.items():
            if contains in n:
                return k
    return None


def unit_scale(header: str | None, forced: str | None) -> float:
    """Multiplier to convert the column's values to nanoseconds."""
    u = forced
    if u is None and header:
        h = header.lower()
        if "(ms)" in h or h.endswith(" ms") or "millisec" in h:
            u = "ms"
        elif "(us)" in h or "(µs)" in h or h.endswith(" us") or "microsec" in h:
            u = "us"
        else:
            u = "ns"
    return {"ns": 1.0, "us": 1e3, "ms": 1e6}.get(u or "ns", 1.0)


def to_float(v) -> float | None:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace(",", "")
    if not s or s.lower() in ("n/a", "na", "-", "none", "null"):
        return None
    try:
        return float(s)
    except ValueError:
        m = re.match(r"^([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)\s*(ns|us|µs|ms)?$", s)
        if not m:
            return None
        val = float(m.group(1))
        return val * {"ns": 1, "us": 1e3, "µs": 1e3, "ms": 1e6}.get(m.group(2) or "ns", 1) if m.group(2) else val


KIND_RULES = [
    ("barrier", r"barrier"),
    ("dispatch", r"dispatch|raytrac|buildraytracingaccel"),
    ("draw", r"draw|executeindirect"),
    ("copy", r"copy|resolve|update.*subresource|writebufferimmediate"),
    ("clear", r"clear|discard"),
]


def classify(name: str, etype: str) -> str:
    t = (etype or "").lower()
    n = (name or "").lower()
    if "marker" in t or "pixevent" in t or t in ("begin", "end"):
        return "marker"
    for kind, rx in KIND_RULES:
        if re.search(rx, t):
            return kind
    for kind, rx in KIND_RULES:
        if re.search(rx, n):
            return kind
    return "other"


# --------------------------------------------------------------------------- loaders

def load_csv(path: str, unit: str | None, dur_col: str | None):
    with open(path, newline="", encoding="utf-8-sig") as f:
        sample = f.read(8192)
        f.seek(0)
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        rows = list(csv.DictReader(f, dialect=dialect))
    if not rows:
        raise InputError(f"{path}: no rows")
    keys = list(rows[0].keys())

    col_id = pick(keys, ["globalid", "eventid", "id", "gid"])
    col_name = pick(keys, ["name", "eventname", "actionname", "markername", "rangename", "label", "description", "event"])
    col_type = pick(keys, ["eventtype", "type"])
    col_depth = pick(keys, ["depth", "level", "nestinglevel", "nestdepth"])
    col_parent = pick(keys, ["parentmarkerid", "parentid", "parent", "parentmarker"])
    col_queue = pick(keys, ["queue", "queuename", "commandqueue", "queueid"])
    col_dur = dur_col if dur_col else pick(keys, DUR_PREFERENCE, contains="duration")
    col_start = pick(keys, START_PREFERENCE, contains="start")
    scale = unit_scale(col_dur, unit)
    sscale = unit_scale(col_start, unit)

    info = {"source": path, "format": "csv", "columns": keys, "duration_column": col_dur,
            "start_column": col_start, "hierarchy": None}
    if not col_name:
        raise InputError(f"{path}: could not find an event name column in {keys}")
    if not col_dur:
        print(f"warning: {path}: no duration column found; timings will be empty. "
              f"Re-export with GPU duration counters, or pass --duration-col.", file=sys.stderr)

    raw = []
    for i, r in enumerate(rows):
        gid = int(to_float(r.get(col_id)) or i) if col_id else i
        name = (r.get(col_name) or "").strip()
        etype = (r.get(col_type) or "").strip() if col_type else ""
        d = to_float(r.get(col_dur)) if col_dur else None
        s = to_float(r.get(col_start)) if col_start else None
        raw.append({
            "gid": gid, "name": name, "etype": etype,
            "depth": int(to_float(r.get(col_depth)) or 0) if col_depth else None,
            "parent": r.get(col_parent) if col_parent else None,
            "queue": (r.get(col_queue) or "").strip() if col_queue else "",
            "dur": d * scale if d is not None else None,
            "start": s * sscale if s is not None else None,
        })
    root, events = build_tree_from_rows(raw, has_depth=col_depth is not None,
                                        has_parent=col_parent is not None, info=info)
    return root, events, info


def build_tree_from_rows(raw, has_depth, has_parent, info):
    root = Node("<frame>")
    events: list[Event] = []

    def mk(r):
        return Event(r["gid"], r["name"], r["etype"], classify(r["name"], r["etype"]),
                     r["dur"], r["start"], r["queue"])

    if has_parent:
        info["hierarchy"] = "parent-id column"
        nodes: dict[str, Node] = {}
        # markers are rows that some other row names as parent, or rows typed as markers
        parent_ids = {str(r["parent"]).strip() for r in raw if r["parent"] not in (None, "", "0", "-1")}
        for r in raw:
            if str(r["gid"]) in parent_ids or classify(r["name"], r["etype"]) == "marker":
                nodes[str(r["gid"])] = Node(r["name"])
        for r in raw:
            key = str(r["gid"])
            p = str(r["parent"]).strip() if r["parent"] not in (None, "") else ""
            parent = nodes.get(p, root)
            if key in nodes:
                nodes[key].parent = parent
                parent.children.append(nodes[key])
            else:
                e = mk(r)
                e.node = parent
                parent.events.append(e)
                events.append(e)
        return root, events

    if has_depth:
        info["hierarchy"] = "depth column"
        stack: list[tuple[int, Node]] = [(-1, root)]
        for i, r in enumerate(raw):
            d = r["depth"] or 0
            while stack and stack[-1][0] >= d:
                stack.pop()
            parent = stack[-1][1] if stack else root
            nxt = raw[i + 1]["depth"] if i + 1 < len(raw) else None
            is_marker = classify(r["name"], r["etype"]) == "marker" or (nxt is not None and nxt > d)
            if is_marker:
                n = Node(r["name"], parent)
                parent.children.append(n)
                stack.append((d, n))
            else:
                e = mk(r)
                e.node = parent
                parent.events.append(e)
                events.append(e)
        return root, events

    # begin/end marker events in sequence
    BEGIN_RX = r"beginevent|begin_event|markerbegin|marker begin|pixbegin|^begin\b"
    END_RX = r"endevent|end_event|markerend|marker end|pixend|^end\b"

    def tag_of(r):
        return (r["etype"] + " " + r["name"]).lower()

    def is_query(tag):  # BeginQuery/EndQuery are real GPU commands, not markers
        return "query" in tag

    begins = [r for r in raw if re.search(BEGIN_RX, tag_of(r)) and not is_query(tag_of(r))]
    if begins:
        info["hierarchy"] = "begin/end marker events"
        stack = [root]
        for r in raw:
            tag = tag_of(r)
            if not is_query(tag) and re.search(BEGIN_RX, tag):
                n = Node(re.sub(r"(?i)^(pix)?begin(event)?[:\s-]*", "", r["name"]) or r["name"], stack[-1])
                stack[-1].children.append(n)
                stack.append(n)
            elif not is_query(tag) and re.search(END_RX, tag):
                if len(stack) > 1:
                    stack.pop()
            else:
                e = mk(r)
                e.node = stack[-1]
                stack[-1].events.append(e)
                events.append(e)
        return root, events

    info["hierarchy"] = "none (flat list)"
    for r in raw:
        e = mk(r)
        e.node = root
        root.events.append(e)
        events.append(e)
    return root, events


def load_sqlite(path: str, unit: str | None, dur_col: str | None):
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "events" not in tables:
        raise InputError(f"{path}: no 'events' table (tables: {sorted(tables)}). Is this a pix-mcp index?")

    nodes: dict[int, Node] = {}
    root = Node("<frame>")
    if "markers" in tables:
        mrows = list(con.execute("SELECT * FROM markers ORDER BY depth, start_global_id"))
        for m in mrows:
            nodes[m["id"]] = Node(m["name"])
        for m in mrows:
            parent = nodes.get(m["parent_id"], root) if m["parent_id"] is not None else root
            nodes[m["id"]].parent = parent
            parent.children.append(nodes[m["id"]])

    erows = list(con.execute("SELECT * FROM events ORDER BY global_id"))
    counter_keys: set[str] = set()
    parsed = []
    for e in erows:
        try:
            c = json.loads(e["counters"]) if e["counters"] else {}
        except (TypeError, json.JSONDecodeError):
            c = {}
        counter_keys.update(c.keys())
        parsed.append((e, c))
    col_dur = dur_col if dur_col else pick(counter_keys, DUR_PREFERENCE, contains="duration")
    col_start = pick(counter_keys, START_PREFERENCE, contains="start")
    scale, sscale = unit_scale(col_dur, unit), unit_scale(col_start, unit)

    info = {"source": path, "format": "pix-mcp sqlite", "columns": sorted(counter_keys),
            "duration_column": col_dur, "start_column": col_start, "hierarchy": "pix-mcp markers table"}
    if not col_dur:
        print(f"warning: {path}: no duration counter in index; rebuild with "
              f"pix_index_events(counter_groups=[...]) including GPU duration.", file=sys.stderr)

    events: list[Event] = []
    marker_ids = set(nodes)
    for e, c in parsed:
        kind = classify(e["name"], e["event_type"])
        if kind == "marker" or e["global_id"] in marker_ids:
            continue
        d = to_float(c.get(col_dur)) if col_dur else None
        s = to_float(c.get(col_start)) if col_start else None
        ev = Event(e["global_id"], e["name"] or "", e["event_type"] or "", kind,
                   d * scale if d is not None else None, s * sscale if s is not None else None,
                   str(e["queue"] or ""))
        parent = nodes.get(e["parent_marker_id"], root)
        ev.node = parent
        parent.events.append(ev)
        events.append(ev)
    con.close()
    return root, events, info


# --------------------------------------------------------------------------- .wpix via pixtool

# Counter selections tried in order until the exported CSV has a duration column.
# None = pixtool's default columns. Override with --pix-counters.
DEFAULT_COUNTER_ATTEMPTS = ["*Duration*,*Start*", "*", None]


def find_pixtool(explicit: str | None) -> str:
    cands = [explicit, os.environ.get("PIXTOOL"), os.environ.get("PIX_MCP_PIXTOOL")]
    for c in cands:
        if c and os.path.isfile(c):
            return c
    import glob
    import shutil
    on_path = shutil.which("pixtool") or shutil.which("pixtool.exe")
    if on_path:
        return on_path
    roots = [os.environ.get("ProgramFiles", r"C:\Program Files"), r"C:\Program Files"]
    found = []
    for r in roots:
        found += glob.glob(os.path.join(r, "Microsoft PIX", "*", "pixtool.exe"))
    if found:
        # newest version folder (names like 2603.25) sort naturally by numeric parts
        def ver(p):
            return [int(x) for x in re.findall(r"\d+", os.path.basename(os.path.dirname(p)))]
        return sorted(set(found), key=ver)[-1]
    raise InputError("Could not find pixtool.exe. Install PIX, or pass --pixtool / set PIXTOOL to its full path.")


def csv_has_duration(path: str) -> bool:
    try:
        with open(path, newline="", encoding="utf-8-sig") as f:
            header = next(csv.reader(f), [])
    except (OSError, StopIteration):
        return False
    return pick(header, DUR_PREFERENCE, contains="duration") is not None


def export_wpix(wpix: str, pixtool: str | None, counters: str | None, refresh: bool) -> str:
    """Export a .wpix event list to <capture>.events.csv next to it (cached), return its path."""
    import subprocess
    out = os.path.splitext(wpix)[0] + ".events.csv"
    if not refresh and os.path.isfile(out) and os.path.getmtime(out) >= os.path.getmtime(wpix) \
            and csv_has_duration(out):
        print(f"using cached export {out} (pass --refresh to re-export)", file=sys.stderr)
        return out
    tool = find_pixtool(pixtool)
    attempts = [counters] if counters else DEFAULT_COUNTER_ATTEMPTS
    last_output = ""
    for c in attempts:
        cmd = [tool, "open-capture", wpix, "save-event-list", out]
        if c:
            cmd.append(f"--counters={c}")
        print(f"running: {' '.join(cmd)}  (replays the capture on this GPU; can take a while)", file=sys.stderr)
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
        except subprocess.TimeoutExpired:
            raise InputError("pixtool timed out after 30 minutes.")
        last_output = (p.stdout or "") + (p.stderr or "")
        if p.returncode == 0 and os.path.isfile(out) and csv_has_duration(out):
            return out
        print(f"  -> no usable timing data (exit {p.returncode}); trying next counter selection", file=sys.stderr)
    if os.path.isfile(out):
        print("warning: exported without a GPU duration column; report will lack timings.\n"
              "Run `pixtool open-capture X.wpix list-counters` and pass --pix-counters with the duration counter.",
              file=sys.stderr)
        return out
    raise InputError(f"pixtool failed to export {wpix}:\n{last_output.strip()[-2000:]}")


# --------------------------------------------------------------------------- Nsight GPU Trace

# Nsight Graphics 2026.1+ has no supported offline reader for .ngfx-gputrace files. The official
# path is the GPU Trace "auto export", which writes tab-separated tables (some named *.xls) into
# a folder next to the trace. We read those tables.
NSIGHT_TABLE_EXT = (".tsv", ".xls", ".csv", ".txt")
NSIGHT_PREFERRED = ("action", "event", "marker", "range", "stage", "workload")
NSIGHT_MAX_BYTES = 200 * 1024 * 1024


class InputError(Exception):
    """A problem with the user's input that should be shown as a friendly message."""


def is_text_table(path: str) -> bool:
    try:
        with open(path, "rb") as f:
            head = f.read(4096)
    except OSError:
        return False
    if head.startswith(b"\xd0\xcf\x11\xe0") or b"\x00" in head:   # real Excel / binary
        return False
    return b"\t" in head or b"," in head


def table_header(path: str) -> list[str]:
    with open(path, newline="", encoding="utf-8-sig", errors="replace") as f:
        line = f.readline()
    delim = "\t" if line.count("\t") >= line.count(",") else ","
    return next(csv.reader([line], delimiter=delim), [])


def nsight_export_dir(path: str) -> str | None:
    if os.path.isdir(path):
        return path
    base = os.path.splitext(path)[0]
    parent = os.path.dirname(os.path.abspath(path))
    stem = os.path.basename(base)
    cands = [base, base + "_export", base + "-export", os.path.join(parent, "export")]
    try:
        cands += sorted(os.path.join(parent, d) for d in os.listdir(parent)
                        if d.startswith(stem) and os.path.isdir(os.path.join(parent, d)))
    except OSError:
        pass
    for c in cands:
        if os.path.isdir(c) and any(f.lower().endswith(NSIGHT_TABLE_EXT) for f in os.listdir(c)):
            return c
    return None


def pick_nsight_table(folder: str) -> str:
    scored = []
    for root, _, files in os.walk(folder):
        for fn in files:
            p = os.path.join(root, fn)
            if not fn.lower().endswith(NSIGHT_TABLE_EXT) or not is_text_table(p):
                continue
            hdr = table_header(p)
            has_name = pick(hdr, ["name", "actionname", "markername", "rangename", "eventname", "label"]) is not None
            has_dur = pick(hdr, DUR_PREFERENCE, contains="duration") is not None
            if not (has_name and has_dur):
                continue
            size = os.path.getsize(p)
            score = (size <= NSIGHT_MAX_BYTES,
                     any(k in fn.lower() for k in NSIGHT_PREFERRED),
                     pick(hdr, ["depth", "level", "parentid", "parent"]) is not None,
                     -size)
            scored.append((score, p))
    if not scored:
        raise InputError(f"No table with event names and durations found in {folder}.")
    return max(scored)[1]


def resolve_nsight(path: str) -> str:
    folder = nsight_export_dir(path)
    if folder is None:
        raise InputError(
            "This Nsight GPU Trace has no exported data next to it.\n"
            "Nsight Graphics files can't be read directly by other programs. In Nsight Graphics,\n"
            "enable 'Auto Export' in the GPU Trace settings and capture again (or export the\n"
            "trace from the GPU Trace view), then drop the trace or the export folder here.")
    return pick_nsight_table(folder)


# --------------------------------------------------------------------------- dispatch

def load(path, unit, dur_col, wpix_opts=None):
    low = path.lower()
    fmt = None
    if low.endswith(".wpix"):
        o = wpix_opts or {}
        path = export_wpix(path, o.get("pixtool"), o.get("counters"), o.get("refresh", False))
        fmt = "PIX capture"
    elif low.endswith((".ngfx-gputrace", ".nsight-gputrace")) or os.path.isdir(path):
        path = resolve_nsight(path)
        fmt = "Nsight GPU Trace export"
    elif low.endswith((".ngfx-capture", ".ngfx-bincap", ".ngfx-gfxcap")):
        raise InputError("This is an Nsight Graphics *frame capture*, which has no timing data.\n"
                         "Use a GPU Trace instead (Nsight Graphics > GPU Trace Profiler, with Auto Export on).")
    with open(path, "rb") as f:
        magic = f.read(16)
    if magic.startswith(b"SQLite format 3"):
        root, events, info = load_sqlite(path, unit, dur_col)
    else:
        root, events, info = load_csv(path, unit, dur_col)
    if fmt:
        info["format"] = f"{fmt} ({info['format']})"
    return root, events, info


# --------------------------------------------------------------------------- analysis

def filter_queue(root: Node, events: list[Event], queue: str | None):
    if not queue:
        return events
    q = queue.lower()
    keep = [e for e in events if q in e.queue.lower()]
    def prune(n: Node):
        n.events = [e for e in n.events if q in e.queue.lower()]
        for c in n.children:
            prune(c)
    prune(root)
    return keep


def aggregate(n: Node):
    n.self_ns = sum(e.dur_ns or 0.0 for e in n.events)
    n.counts = {}
    starts, ends = [], []
    for e in n.events:
        n.counts[e.kind] = n.counts.get(e.kind, 0) + 1
        if e.start_ns is not None:
            starts.append(e.start_ns)
            ends.append(e.start_ns + (e.dur_ns or 0.0))
    n.incl_ns = n.self_ns
    for c in n.children:
        aggregate(c)
        n.incl_ns += c.incl_ns
        for k, v in c.counts.items():
            n.counts[k] = n.counts.get(k, 0) + v
        if c.first_start is not None:
            starts.append(c.first_start)
            ends.append(c.last_end)
    n.first_start = min(starts) if starts else None
    n.last_end = max(ends) if ends else None


def walk(n: Node, depth=0):
    yield n, depth
    for c in n.children:
        yield from walk(c, depth + 1)


def unique_paths(root: Node) -> dict[str, Node]:
    """Path -> node, disambiguating repeated sibling names with #2, #3..."""
    out: dict[str, Node] = {}
    def rec(n: Node, prefix: str):
        seen: dict[str, int] = {}
        for c in n.children:
            seen[c.name] = seen.get(c.name, 0) + 1
            nm = c.name if seen[c.name] == 1 else f"{c.name} #{seen[c.name]}"
            p = f"{prefix} / {nm}" if prefix else nm
            out[p] = c
            rec(c, p)
    rec(root, "")
    return out


def ms(ns: float | None) -> str:
    return "-" if ns is None else f"{ns / 1e6:.3f}"


def build_summary(root, events, info, args):
    aggregate(root)
    total = root.incl_ns
    wall = (root.last_end - root.first_start) if root.first_start is not None else None
    durs = [e.dur_ns for e in events if e.dur_ns is not None]
    kinds: dict[str, dict] = {}
    for e in events:
        k = kinds.setdefault(e.kind, {"count": 0, "ns": 0.0})
        k["count"] += 1
        k["ns"] += e.dur_ns or 0.0
    queues: dict[str, float] = {}
    for e in events:
        queues[e.queue or "?"] = queues.get(e.queue or "?", 0.0) + (e.dur_ns or 0.0)

    passes = []
    for n, d in walk(root):
        if n is root or d > args.depth:
            continue
        pct = 100.0 * n.incl_ns / total if total else 0.0
        if pct < args.min_pct:
            continue
        passes.append({"path": n.path(), "name": n.name, "depth": d, "incl_ns": n.incl_ns,
                       "self_ns": n.self_ns, "pct": pct, "counts": n.counts,
                       "wall_ns": (n.last_end - n.first_start) if n.first_start is not None else None})

    top = sorted((e for e in events if e.dur_ns is not None), key=lambda e: e.dur_ns, reverse=True)[: args.top]

    # simple heuristics worth a human look
    flags = []
    if wall and total and total > wall * 1.05:
        flags.append(f"Summed event time ({ms(total)} ms) exceeds wall time ({ms(wall)} ms): work overlaps "
                     f"(async compute / multiple queues). Per-pass % is of summed time, not wall time.")
    nb = kinds.get("barrier", {}).get("count", 0)
    if nb and len(events) and nb / len(events) > 0.25:
        flags.append(f"{nb} of {len(events)} events are barriers ({100*nb/len(events):.0f}%): check for "
                     f"unbatched ResourceBarrier calls and needless transitions.")
    if durs:
        med = statistics.median(durs)
        tiny = sum(1 for x in durs if x < 5_000)
        if len(durs) > 500 and tiny / len(durs) > 0.6:
            flags.append(f"{tiny} events under 5 µs (median {med/1e3:.1f} µs): likely CPU/submission bound "
                         f"or many tiny draws - consider instancing/merging and check CPU-side timing.")
    if args.budget_ms and wall:
        flags.append(f"GPU frame wall time {ms(wall)} ms vs budget {args.budget_ms:.2f} ms "
                     f"({100 * wall / (args.budget_ms * 1e6):.0f}% of budget).")
    if info.get("duration_column") is None:
        flags.append("No GPU duration data found - only structure/counts are reported.")

    return {"info": info, "total_event_ns": total, "wall_ns": wall, "event_count": len(events),
            "kinds": kinds, "queues": queues, "passes": passes,
            "top": [{"gid": e.gid, "name": e.name, "kind": e.kind, "dur_ns": e.dur_ns,
                     "pass": e.node.path() if e.node else "", "queue": e.queue} for e in top],
            "flags": flags, "budget_ms": args.budget_ms}


def print_summary_md(s):
    i = s["info"]
    print(f"# GPU frame report: {os.path.basename(i['source'])}\n")
    print(f"- Source format: {i['format']}; hierarchy: {i['hierarchy']}")
    print(f"- Duration column: `{i['duration_column']}`; start column: `{i['start_column']}`")
    print(f"- Events: {s['event_count']}; summed GPU time: {ms(s['total_event_ns'])} ms"
          + (f"; wall time: {ms(s['wall_ns'])} ms" if s["wall_ns"] else ""))
    if s["budget_ms"]:
        print(f"- Budget: {s['budget_ms']:.2f} ms")
    if s["flags"]:
        print("\n## Things to look at\n")
        for f in s["flags"]:
            print(f"- {f}")
    print("\n## Event mix\n")
    print("| Kind | Count | GPU ms | % |\n|---|---:|---:|---:|")
    tot = s["total_event_ns"] or 1
    for k, v in sorted(s["kinds"].items(), key=lambda kv: -kv[1]["ns"]):
        print(f"| {k} | {v['count']} | {ms(v['ns'])} | {100*v['ns']/tot:.1f} |")
    if len(s["queues"]) > 1:
        print("\n## Queues\n")
        print("| Queue | GPU ms |\n|---|---:|")
        for q, ns in sorted(s["queues"].items(), key=lambda kv: -kv[1]):
            print(f"| {q} | {ms(ns)} |")
    print("\n## Passes (inclusive time)\n")
    print("| Pass | Incl ms | Self ms | % | Draws | Dispatches | Barriers |\n|---|---:|---:|---:|---:|---:|---:|")
    for p in s["passes"]:
        c = p["counts"]
        print(f"| {'&nbsp;&nbsp;' * (p['depth'] - 1)}{p['name']} | {ms(p['incl_ns'])} | {ms(p['self_ns'])} | "
              f"{p['pct']:.1f} | {c.get('draw', 0)} | {c.get('dispatch', 0)} | {c.get('barrier', 0)} |")
    print(f"\n## Top {len(s['top'])} events\n")
    print("| GID | Event | Kind | ms | Pass |\n|---:|---|---|---:|---|")
    for e in s["top"]:
        print(f"| {e['gid']} | {e['name'][:60]} | {e['kind']} | {ms(e['dur_ns'])} | {e['pass']} |")


def build_diff(a, b, args):
    ra, ea, ia = a
    rb, eb, ib = b
    aggregate(ra)
    aggregate(rb)
    pa, pb = unique_paths(ra), unique_paths(rb)
    rows = []
    for path in sorted(set(pa) | set(pb)):
        if path.count(" / ") >= args.depth + 1:
            continue
        na, nb = pa.get(path), pb.get(path)
        x = na.incl_ns if na else None
        y = nb.incl_ns if nb else None
        delta = (y or 0.0) - (x or 0.0)
        rows.append({"path": path, "before_ns": x, "after_ns": y, "delta_ns": delta,
                     "pct": (100.0 * delta / x) if x else None,
                     "status": "same" if na and nb else ("new" if nb else "removed"),
                     "draws": ((na.counts.get("draw", 0) if na else 0), (nb.counts.get("draw", 0) if nb else 0))})
    rows.sort(key=lambda r: -abs(r["delta_ns"]))
    rows = [r for r in rows if abs(r["delta_ns"]) >= args.min_delta_us * 1e3 or r["status"] != "same"]
    wa = (ra.last_end - ra.first_start) if ra.first_start is not None else None
    wb = (rb.last_end - rb.first_start) if rb.first_start is not None else None
    return {"before": ia["source"], "after": ib["source"],
            "total_before_ns": ra.incl_ns, "total_after_ns": rb.incl_ns,
            "wall_before_ns": wa, "wall_after_ns": wb,
            "events_before": len(ea), "events_after": len(eb), "rows": rows[: args.top]}


def print_diff_md(d):
    print(f"# GPU frame diff\n\n- Before: `{d['before']}`\n- After: `{d['after']}`\n")
    def line(label, x, y):
        if x is None or y is None:
            return
        pct = f" ({100*(y-x)/x:+.1f}%)" if x else ""
        print(f"- {label}: {ms(x)} → {ms(y)} ms, Δ {ms(y-x)} ms{pct}")
    line("Summed GPU time", d["total_before_ns"], d["total_after_ns"])
    line("Wall time", d["wall_before_ns"], d["wall_after_ns"])
    print(f"- Events: {d['events_before']} → {d['events_after']}\n")
    print("| Pass | Before ms | After ms | Δ ms | Δ % | Draws | Status |\n|---|---:|---:|---:|---:|---|---|")
    for r in d["rows"]:
        pct = f"{r['pct']:+.1f}" if r["pct"] is not None else "-"
        print(f"| {r['path']} | {ms(r['before_ns'])} | {ms(r['after_ns'])} | {r['delta_ns']/1e6:+.3f} | "
              f"{pct} | {r['draws'][0]}→{r['draws'][1]} | {r['status']} |")


# --------------------------------------------------------------------------- cli

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", choices=["summary", "diff"])
    ap.add_argument("inputs", nargs="+", help="CSV event list or pix-mcp SQLite index (two for diff)")
    ap.add_argument("--format", choices=["md", "json"], default="md")
    ap.add_argument("--depth", type=int, default=4, help="max marker depth to show (default 4)")
    ap.add_argument("--min-pct", type=float, default=0.5, help="hide passes below this %% of frame")
    ap.add_argument("--top", type=int, default=25, help="rows in top-events / diff tables")
    ap.add_argument("--budget-ms", type=float, help="GPU frame budget, e.g. 16.67 or 8.33")
    ap.add_argument("--queue", help="only events whose queue name contains this text")
    ap.add_argument("--unit", choices=["ns", "us", "ms"], help="override time unit of the input")
    ap.add_argument("--duration-col", help="exact duration column / counter name to use")
    ap.add_argument("--pixtool", help=".wpix input: path to pixtool.exe (default: newest PIX install)")
    ap.add_argument("--pix-counters", help=".wpix input: counter selection passed to pixtool --counters=")
    ap.add_argument("--refresh", action="store_true", help=".wpix input: re-export even if a cached CSV exists")
    ap.add_argument("--min-delta-us", type=float, default=10.0, help="diff: hide changes smaller than this")
    args = ap.parse_args(argv)
    wopts = {"pixtool": args.pixtool, "counters": args.pix_counters, "refresh": args.refresh}

    if args.mode == "summary":
        if len(args.inputs) != 1:
            ap.error("summary takes one input")
        root, events, info = load(args.inputs[0], args.unit, args.duration_col, wopts)
        events = filter_queue(root, events, args.queue)
        s = build_summary(root, events, info, args)
        if args.format == "json":
            json.dump(s, sys.stdout, indent=2, default=str)
            print()
        else:
            print_summary_md(s)
    else:
        if len(args.inputs) != 2:
            ap.error("diff takes two inputs: BEFORE AFTER")
        loaded = []
        for p in args.inputs:
            root, events, info = load(p, args.unit, args.duration_col, wopts)
            events = filter_queue(root, events, args.queue)
            loaded.append((root, events, info))
        d = build_diff(loaded[0], loaded[1], args)
        if args.format == "json":
            json.dump(d, sys.stdout, indent=2, default=str)
            print()
        else:
            print_diff_md(d)


if __name__ == "__main__":
    try:
        main()
    except InputError as e:
        sys.exit(f"error: {e}")
