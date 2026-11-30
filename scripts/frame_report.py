#!/usr/bin/env python3
"""
GPU Frame Report - drag-and-drop front end for pix_report.py.

Drop ONE capture on the program            -> a frame report
Drop TWO captures on the program           -> a before/after comparison (older file = before)

Accepted: PIX GPU captures (.wpix), Nsight GPU Traces (.ngfx-gputrace with its auto-export
folder, or the export folder itself), and exported event lists (.csv / .tsv / .xls).

The report is a single self-contained HTML file written next to the (first) capture and opened
in your browser. Nothing is uploaded anywhere: this program makes no network connections and
the HTML loads no external resources.
"""
from __future__ import annotations

import argparse
import html
import os
import sys
import time
import traceback
import webbrowser

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pix_report as pr  # noqa: E402

APP = "GPU Frame Report"


# --------------------------------------------------------------------------- html

CSS = """
:root{--bg:#fff;--fg:#1a1a1a;--mut:#6b6b6b;--line:#e6e6e6;--bar:#4a7bd0;--bad:#c0392b;--good:#1e8449;--soft:#f6f7f9}
@media (prefers-color-scheme:dark){:root{--bg:#16181c;--fg:#e8e8e8;--mut:#9a9a9a;--line:#2c2f36;--bar:#6f9be8;--bad:#ff6b5b;--good:#4cd08a;--soft:#1e2127}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.45 system-ui,Segoe UI,sans-serif}
main{max-width:1100px;margin:0 auto;padding:28px 24px 60px}h1{font-size:22px;margin:0 0 4px}h2{font-size:16px;margin:28px 0 10px}
.mut{color:var(--mut)}.cards{display:flex;gap:12px;flex-wrap:wrap;margin:18px 0}
.card{background:var(--soft);border:1px solid var(--line);border-radius:10px;padding:12px 16px;min-width:150px}
.card b{display:block;font-size:22px;font-variant-numeric:tabular-nums}.card span{color:var(--mut);font-size:12px}
table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}
th,td{padding:6px 8px;border-bottom:1px solid var(--line);text-align:left;vertical-align:middle}
th{font-size:12px;color:var(--mut);font-weight:600}td.n,th.n{text-align:right;white-space:nowrap}
.barcell{width:28%}.bar{height:8px;background:var(--bar);border-radius:4px;min-width:1px}
.flags{background:var(--soft);border:1px solid var(--line);border-radius:10px;padding:10px 16px}
.flags li{margin:4px 0}.up{color:var(--bad)}.down{color:var(--good)}
details{margin-top:24px}summary{cursor:pointer;color:var(--mut)}code{font-size:12px}
footer{margin-top:40px;color:var(--mut);font-size:12px}
"""


def esc(x) -> str:
    return html.escape(str(x))


def page(title: str, body: str) -> str:
    return (f"<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
            f"<meta http-equiv='Content-Security-Policy' content=\"default-src 'none'; style-src 'unsafe-inline'\">"
            f"<title>{esc(title)}</title><style>{CSS}</style></head><body><main>{body}"
            f"<footer>Generated {esc(time.strftime('%Y-%m-%d %H:%M'))} by {APP}. "
            f"Created entirely on this computer; nothing was uploaded.</footer></main></body></html>")


def card(value, label) -> str:
    return f"<div class='card'><b>{esc(value)}</b><span>{esc(label)}</span></div>"


def ms(ns) -> str:
    return "-" if ns is None else f"{ns / 1e6:.3f}"


def summary_html(s: dict, source_name: str) -> str:
    i = s["info"]
    total, wall = s["total_event_ns"], s["wall_ns"]
    frame = wall if wall else total
    cards = card(f"{ms(frame)} ms", "GPU frame time" + ("" if wall else " (summed)"))
    if frame:
        cards += card(f"{1e9 / frame:.0f}", "max FPS if GPU bound")
        cards += card(f"{100 * frame / 16.667e6:.0f}%", "of 60 FPS budget")
        cards += card(f"{100 * frame / 8.333e6:.0f}%", "of 120 FPS budget")
    cards += card(s["event_count"], "GPU events")

    out = [f"<h1>{esc(source_name)}</h1><div class='mut'>{esc(i['format'])}</div><div class='cards'>{cards}</div>"]
    if s["flags"]:
        out.append("<h2>Things to look at</h2><ul class='flags'>" +
                   "".join(f"<li>{esc(f)}</li>" for f in s["flags"]) + "</ul>")

    out.append("<h2>Passes</h2><table><tr><th>Pass</th><th class='n'>GPU ms</th><th class='n'>% of frame</th>"
               "<th class='barcell'></th><th class='n'>Draws</th><th class='n'>Dispatches</th><th class='n'>Barriers</th></tr>")
    for p in s["passes"]:
        c = p["counts"]
        pad = 14 * (p["depth"] - 1)
        out.append(f"<tr><td style='padding-left:{8 + pad}px'>{esc(p['name'])}</td><td class='n'>{ms(p['incl_ns'])}</td>"
                   f"<td class='n'>{p['pct']:.1f}</td><td class='barcell'><div class='bar' style='width:{min(p['pct'],100):.1f}%'></div></td>"
                   f"<td class='n'>{c.get('draw', 0)}</td><td class='n'>{c.get('dispatch', 0)}</td><td class='n'>{c.get('barrier', 0)}</td></tr>")
    if not s["passes"]:
        out.append("<tr><td colspan='7' class='mut'>No markers found in this capture, so there are no passes. "
                   "See the most expensive events below.</td></tr>")
    out.append("</table>")

    out.append("<h2>Most expensive events</h2><table><tr><th class='n'>ID</th><th>Event</th><th>Type</th>"
               "<th class='n'>GPU ms</th><th>Pass</th></tr>")
    for e in s["top"]:
        out.append(f"<tr><td class='n'>{esc(e['gid'])}</td><td>{esc(e['name'][:80])}</td><td>{esc(e['kind'])}</td>"
                   f"<td class='n'>{ms(e['dur_ns'])}</td><td class='mut'>{esc(e['pass'])}</td></tr>")
    out.append("</table>")

    tot = total or 1
    out.append("<h2>Work by type</h2><table><tr><th>Type</th><th class='n'>Count</th><th class='n'>GPU ms</th><th class='n'>%</th></tr>")
    for k, v in sorted(s["kinds"].items(), key=lambda kv: -kv[1]["ns"]):
        out.append(f"<tr><td>{esc(k)}</td><td class='n'>{v['count']}</td><td class='n'>{ms(v['ns'])}</td>"
                   f"<td class='n'>{100 * v['ns'] / tot:.1f}</td></tr>")
    out.append("</table>")

    out.append("<details><summary>Technical details</summary><p class='mut'>"
               f"Data file: <code>{esc(i['source'])}</code><br>Timing column: <code>{esc(i['duration_column'])}</code>"
               f"<br>Start column: <code>{esc(i['start_column'])}</code><br>Pass structure from: {esc(i['hierarchy'])}"
               f"<br>Summed GPU time {ms(total)} ms" + (f", wall time {ms(wall)} ms" if wall else "") +
               "<br>Note: PIX GPU captures are replays and do not overlap work across queues.</p></details>")
    return "".join(out)


def diff_html(d: dict, before_name: str, after_name: str) -> str:
    def delta_cls(v):
        return "up" if v > 0 else ("down" if v < 0 else "")

    a = d["wall_before_ns"] or d["total_before_ns"]
    b = d["wall_after_ns"] or d["total_after_ns"]
    dd = (b or 0) - (a or 0)
    pct = f"{100 * dd / a:+.1f}%" if a else "-"
    cards = card(f"{ms(a)} ms", "before") + card(f"{ms(b)} ms", "after") + \
        f"<div class='card'><b class='{delta_cls(dd)}'>{dd / 1e6:+.3f} ms</b><span>change ({esc(pct)})</span></div>"
    out = [f"<h1>Before / after comparison</h1><div class='mut'>Before: {esc(before_name)}<br>After: {esc(after_name)}</div>"
           f"<div class='cards'>{cards}</div>",
           "<h2>Biggest changes per pass</h2><table><tr><th>Pass</th><th class='n'>Before ms</th><th class='n'>After ms</th>"
           "<th class='n'>Change ms</th><th class='n'>Change %</th><th>Note</th></tr>"]
    for r in d["rows"]:
        p = f"{r['pct']:+.1f}" if r["pct"] is not None else "-"
        note = {"new": "only in after", "removed": "only in before"}.get(r["status"], "")
        out.append(f"<tr><td>{esc(r['path'])}</td><td class='n'>{ms(r['before_ns'])}</td><td class='n'>{ms(r['after_ns'])}</td>"
                   f"<td class='n {delta_cls(r['delta_ns'])}'>{r['delta_ns'] / 1e6:+.3f}</td><td class='n'>{esc(p)}</td>"
                   f"<td class='mut'>{note}</td></tr>")
    if not d["rows"]:
        out.append("<tr><td colspan='6' class='mut'>No pass changed by more than 10 µs.</td></tr>")
    out.append("</table><p class='mut'>Red = slower, green = faster. Changes of a few percent can be noise; "
               "capture both versions under the same conditions.</p>")
    return "".join(out)


# --------------------------------------------------------------------------- run

def opts(**kw) -> argparse.Namespace:
    base = dict(depth=4, min_pct=0.5, top=25, budget_ms=None, queue=None, unit=None,
                duration_col=None, min_delta_us=10.0)
    base.update(kw)
    return argparse.Namespace(**base)


def out_path(src: str, suffix: str) -> str:
    src = os.path.abspath(src.rstrip("\\/"))
    return os.path.splitext(src)[0] + suffix


def run(paths: list[str], open_browser: bool = True, refresh: bool = False) -> str:
    wopts = {"refresh": refresh}
    paths = [p for p in paths if p]
    if len(paths) == 1:
        p = paths[0]
        print(f"Reading {p} ...")
        root, events, info = pr.load(p, None, None, wopts)
        s = pr.build_summary(root, events, info, opts())
        name = os.path.basename(p.rstrip("\\/"))
        target = out_path(p, ".report.html")
        doc = page(f"{name} - {APP}", summary_html(s, name))
    elif len(paths) == 2:
        before, after = sorted(paths, key=lambda x: os.path.getmtime(x))
        loaded = []
        for p in (before, after):
            print(f"Reading {p} ...")
            loaded.append(pr.load(p, None, None, wopts))
        d = pr.build_diff(loaded[0], loaded[1], opts(top=40, depth=3))
        bn, an = os.path.basename(before.rstrip("\\/")), os.path.basename(after.rstrip("\\/"))
        target = out_path(after, ".compare.html")
        doc = page(f"{bn} vs {an} - {APP}", diff_html(d, bn, an))
    else:
        raise pr.InputError("Drop one capture for a report, or two captures to compare them.")
    with open(target, "w", encoding="utf-8") as f:
        f.write(doc)
    print(f"Report written to {target}")
    if open_browser:
        if os.name == "nt":
            os.startfile(target)  # type: ignore[attr-defined]
        else:
            webbrowser.open("file://" + target)
    return target


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="GPUFrameReport", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("captures", nargs="*")
    ap.add_argument("--no-open", action="store_true", help="don't open the report in the browser")
    ap.add_argument("--refresh", action="store_true", help="re-export a .wpix even if a cached export exists")
    args = ap.parse_args(argv)

    interactive = getattr(sys, "frozen", False) or not args.captures
    if not args.captures:
        print(f"{APP}\n\nDrag one capture onto this program to get a report,\n"
              "or drag two captures onto it to compare them.\n\n"
              "Or paste a file path here and press Enter (leave empty to quit):")
        line = input("> ").strip().strip('"')
        if not line:
            return 0
        args.captures = [line]
    try:
        run(args.captures, open_browser=not args.no_open, refresh=args.refresh)
        return 0
    except pr.InputError as e:
        print(f"\nCould not make a report:\n{e}")
    except Exception:  # noqa: BLE001 - show anything unexpected instead of closing silently
        print("\nSomething went wrong. Details:\n")
        traceback.print_exc()
    if interactive:
        input("\nPress Enter to close.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
