#!/usr/bin/env python3
"""Plot how each node's weights converge, from the nodes' JSON logs.

usage:
  stern -l app=sensornode -o raw | python3 utils/convergence.py > convergence.html
  kubectl logs -l app=sensornode --prefix | sed 's/^[^{]*//' | python3 utils/convergence.py > convergence.html

Live mode keeps reading the stream and rewrites the page every few seconds.
The page reloads itself, so leave the browser tab open:
  stern -l app=sensornode -o raw | python3 utils/convergence.py --live convergence.html

Reads JSON log lines on stdin and writes one self-contained HTML page
(inline SVG, no dependencies). Only "broadcast" and "weights updated" events
are used. Each node's value is the mean of its weight vector.

Charts:
  1. Each node's mean over time, with the reference average (dashed line).
  2. Spread (max - min across nodes) over time. This goes to 0 when the nodes agree.

The reference is the mean of each node's first observed value. Nodes that start
before logging begins can make it inexact.
"""
import argparse
import html
import json
import os
import sys
import threading
import time
from datetime import datetime

EVENTS = ("broadcast", "weights updated")
PALETTE = ["#1f77b4", "#ff7f0e", "#2ca02c", "#d62728", "#9467bd",
           "#8c564b", "#e377c2", "#17becf", "#bcbd22", "#7f7f7f"]


def parse_ts(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


def read_records(stream):
    """Yield (node, seconds, mean_weight) for each relevant log line."""
    for line in stream:
        start = line.find("{")
        if start < 0:
            continue
        try:
            rec = json.loads(line[start:])
        except ValueError:
            continue
        weights = rec.get("weights")
        if rec.get("msg") not in EVENTS or not weights or not rec.get("node"):
            continue
        yield rec["node"], parse_ts(rec["ts"]), sum(weights) / len(weights)


def analyse(records):
    series, initial, latest, spread = {}, {}, {}, []
    t0 = None
    for node, t, mean in records:
        t0 = t if t0 is None else t0
        x = t - t0
        initial.setdefault(node, mean)
        series.setdefault(node, []).append((x, mean))
        latest[node] = mean
        if len(latest) > 1:
            spread.append((x, max(latest.values()) - min(latest.values())))
    reference = sum(initial.values()) / len(initial) if initial else None
    return series, reference, spread


def svg_chart(lines, reference=None, width=900, height=340, pad=56):
    """lines: list of (color, [(x, y), ...]). Returns an SVG string."""
    points = [p for _, pts in lines for p in pts]
    if not points:
        return "<p>No data.</p>"
    xs = [x for x, _ in points]
    ys = [y for _, y in points] + ([reference] if reference is not None else [])
    x0, x1 = min(xs), max(xs)
    if x1 == x0:
        x1 = x0 + 1
    y0, y1 = min(ys), max(ys)
    if y1 - y0 < 1e-9:
        y0, y1 = y0 - 0.5, y1 + 0.5

    def sx(x):
        return pad + (x - x0) / (x1 - x0) * (width - 2 * pad)

    def sy(y):
        return height - pad - (y - y0) / (y1 - y0) * (height - 2 * pad)

    parts = [f'<svg viewBox="0 0 {width} {height}" xmlns="http://www.w3.org/2000/svg">',
             f'<rect x="{pad}" y="{pad / 2}" width="{width - 2 * pad}" '
             f'height="{height - 1.5 * pad}" fill="none" stroke="#ccc"/>']
    for value in (y0, (y0 + y1) / 2, y1):
        parts.append(f'<text x="{pad - 6}" y="{sy(value) + 4}" font-size="11" '
                     f'text-anchor="end">{value:.3f}</text>')
    for value in (x0, x1):
        parts.append(f'<text x="{sx(value)}" y="{height - pad + 16}" font-size="11" '
                     f'text-anchor="middle">{value:.0f}s</text>')
    if reference is not None:
        parts.append(f'<line x1="{pad}" x2="{width - pad}" y1="{sy(reference)}" '
                     f'y2="{sy(reference)}" stroke="#000" stroke-dasharray="6 4"/>')
    for color, pts in lines:
        coords = " ".join(f"{sx(x):.1f},{sy(y):.1f}" for x, y in pts)
        parts.append(f'<polyline points="{coords}" fill="none" stroke="{color}" '
                     f'stroke-width="2"/>')
    parts.append("</svg>")
    return "\n".join(parts)


def legend(nodes):
    items = "".join(f'<span style="margin-right:14px"><span style="color:{color}">'
                    f'&#9632;</span> {html.escape(node)}</span>'
                    for node, color in nodes)
    return f'<div>{items}</div>'


def render(series, reference, spread, refresh=None):
    nodes = sorted(series)
    colors = {node: PALETTE[i % len(PALETTE)] for i, node in enumerate(nodes)}
    means = svg_chart([(colors[n], series[n]) for n in nodes], reference)
    spread_svg = svg_chart([("#333", spread)])
    ref_text = "n/a" if reference is None else f"{reference:.4f}"
    refresh_tag = (f'<meta http-equiv="refresh" content="{refresh}">'
                   if refresh else "")
    return f"""<!doctype html>
<html><head><meta charset="utf-8"><title>Convergence</title>{refresh_tag}
<style>
 body {{ font-family: sans-serif; margin: 24px; color: #222; }}
 svg {{ max-width: 100%; height: auto; }}
 h2 {{ margin-bottom: 4px; }}
</style></head>
<body>
<h1>Weight convergence</h1>
<p>Nodes: {len(nodes)} &middot; Reference average (dashed): <b>{ref_text}</b></p>
<h2>Node means over time</h2>
{legend([(n, colors[n]) for n in nodes])}
{means}
<h2>Spread across nodes (max &minus; min)</h2>
{spread_svg}
</body></html>
"""


def write_atomic(path, text):
    """Write via a temp file and rename, so the browser never reads a half-written page."""
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def follow(stream, records, lock):
    """Read log lines as they arrive and append parsed records (runs in a thread)."""
    for rec in read_records(stream):
        with lock:
            records.append(rec)


def live(path, interval):
    """Keep reading stdin and rewrite the HTML file every `interval` seconds."""
    records, lock = [], threading.Lock()
    reader = threading.Thread(target=follow, args=(sys.stdin, records, lock), daemon=True)
    reader.start()
    refresh = max(1, int(interval))
    while True:
        time.sleep(interval)
        with lock:
            snapshot = list(records)
        if snapshot:
            series, reference, spread = analyse(snapshot)
            write_atomic(path, render(series, reference, spread, refresh=refresh))
        if not reader.is_alive():
            break
    # stdin closed: make sure the final state is written.
    with lock:
        snapshot = list(records)
    if snapshot:
        series, reference, spread = analyse(snapshot)
        write_atomic(path, render(series, reference, spread))


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--live", metavar="FILE",
                        help="keep following stdin and rewrite FILE every --interval seconds; "
                             "open FILE in a browser and it reloads itself")
    parser.add_argument("--interval", type=float, default=2.0,
                        help="seconds between rewrites in --live mode (default 2)")
    args = parser.parse_args()

    if args.live:
        live(args.live, args.interval)
        return

    series, reference, spread = analyse(read_records(sys.stdin))
    if not series:
        sys.exit("no 'broadcast' or 'weights updated' events found on stdin")
    sys.stdout.write(render(series, reference, spread))


if __name__ == "__main__":
    main()
