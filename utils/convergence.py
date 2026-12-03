#!/usr/bin/env python3
"""Plot how each node's weights converge, from the nodes' JSON logs.

usage:
  stern -l app=sensornode -o raw | python3 utils/convergence.py > convergence.html
  kubectl logs -l app=sensornode --prefix | sed 's/^[^{]*//' | python3 utils/convergence.py > convergence.html

Live mode keeps reading the stream and rewrites the page every few seconds.
The page reloads itself, so leave the browser tab open:
  stern -l app=sensornode -o raw | python3 utils/convergence.py --live convergence.html

Reads JSON log lines on stdin and writes one self-contained HTML page
(inline SVG, no dependencies). The "broadcast" and "weights updated" events give
the weights, and "join sent" and "topology applied" give the topology.
Each node's value is the mean of its weight vector.

Charts:
  1. Each node's mean over time, with the reference average (dashed line).
  2. The current topology: the nodes on a circle in join order, with their links.
     Each node has the same color as its line in chart 1.
  3. Spread (max - min across nodes) over time. This goes to 0 when the nodes agree.

The reference is the mean of each node's first observed value. Nodes that start
before logging begins can make it inexact.

The topology is the one the connection server sent, not the open connections.
Right after a join, some nodes may still show the previous epoch for a moment.
"""
import argparse
import html
import json
import math
import os
import sys
import threading
import time
from datetime import datetime

EVENTS = ("broadcast", "weights updated")
TOPOLOGY_EVENTS = ("join sent", "topology applied")
PALETTE = ["#1f77b4", "#ff7f0e", "#2ca02c", "#d62728", "#9467bd",
           "#8c564b", "#e377c2", "#17becf", "#bcbd22", "#7f7f7f"]


def parse_ts(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


def read_records(stream):
    """Yield (kind, node, seconds, value) for each relevant log line.

    kind "weights":  value is the mean weight
    kind "join":     value is the node's own uri
    kind "topology": value is (epoch, peer uris)
    """
    for line in stream:
        start = line.find("{")
        if start < 0:
            continue
        try:
            rec = json.loads(line[start:])
        except ValueError:
            continue
        msg, node = rec.get("msg"), rec.get("node")
        if not node:
            continue
        if msg in EVENTS and rec.get("weights"):
            weights = rec["weights"]
            yield "weights", node, parse_ts(rec["ts"]), sum(weights) / len(weights)
        elif msg == "join sent" and rec.get("uri"):
            yield "join", node, parse_ts(rec["ts"]), rec["uri"]
        elif msg == "topology applied":
            yield "topology", node, parse_ts(rec["ts"]), (rec.get("epoch", 0), rec.get("peers", []))


def analyse(records):
    series, initial, latest, spread = {}, {}, {}, []
    t0 = None
    joined, uri_node, topology_of = {}, {}, {}
    for kind, node, t, value in records:
        if kind == "join":
            joined.setdefault(node, t)
            uri_node[value] = node
            continue
        if kind == "topology":
            topology_of[node] = value
            continue
        t0 = t if t0 is None else t0
        x = t - t0
        initial.setdefault(node, value)
        series.setdefault(node, []).append((x, value))
        latest[node] = value
        if len(latest) > 1:
            spread.append((x, max(latest.values()) - min(latest.values())))
    reference = sum(initial.values()) / len(initial) if initial else None

    # Each link is listed once, by the node that dials it. Peers are uris, so map them to names.
    edges = {frozenset((node, uri_node[uri]))
             for node, (_, peers) in topology_of.items()
             for uri in peers if uri in uri_node}
    topology = {
        "order": sorted(joined, key=joined.get),  # join order
        "edges": edges,
        "epoch": max((epoch for epoch, _ in topology_of.values()), default=None),
    }
    return series, reference, spread, topology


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


def svg_topology(order, edges, colors, size=420, pad=40):
    """Draw the nodes on a circle in join order, with a line per link."""
    if not order:
        return "<p>No nodes have joined yet.</p>"
    center = size / 2
    radius = 0 if len(order) == 1 else center - pad
    pos = {}
    for i, node in enumerate(order):
        angle = 2 * math.pi * i / len(order) - math.pi / 2  # node 0 at the top
        pos[node] = (center + radius * math.cos(angle), center + radius * math.sin(angle))

    parts = [f'<svg viewBox="0 0 {size} {size}" xmlns="http://www.w3.org/2000/svg">']
    for edge in edges:
        a, b = tuple(edge)
        if a in pos and b in pos:
            (x1, y1), (x2, y2) = pos[a], pos[b]
            parts.append(f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
                         f'stroke="#999" stroke-width="1.5"/>')
    for node in order:
        x, y = pos[node]
        label = html.escape(node.rsplit("-", 1)[-1])  # sensornode-3 -> 3
        parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="13" fill="{colors.get(node, "#999")}" '
                     f'stroke="#fff" stroke-width="2"/>')
        parts.append(f'<text x="{x:.1f}" y="{y + 4:.1f}" font-size="11" fill="#fff" '
                     f'text-anchor="middle">{label}</text>')
    parts.append("</svg>")
    return "\n".join(parts)


def legend(nodes):
    items = "".join(f'<span style="margin-right:14px"><span style="color:{color}">'
                    f'&#9632;</span> {html.escape(node)}</span>'
                    for node, color in nodes)
    return f'<div>{items}</div>'


def render(series, reference, spread, topology, refresh=None):
    nodes = sorted(set(series) | set(topology["order"]))
    colors = {node: PALETTE[i % len(PALETTE)] for i, node in enumerate(nodes)}
    means = svg_chart([(colors[n], series[n]) for n in sorted(series)], reference)
    topology_svg = svg_topology(topology["order"], topology["edges"], colors)
    spread_svg = svg_chart([("#333", spread)])
    ref_text = "n/a" if reference is None else f"{reference:.4f}"
    epoch_text = "" if topology["epoch"] is None else f' &middot; epoch {topology["epoch"]}'
    waiting = ("" if series else
               "<p><i>Waiting for weights. They appear once at least two nodes are connected.</i></p>")
    refresh_tag = (f'<meta http-equiv="refresh" content="{refresh}">'
                   if refresh else "")
    return f"""<!doctype html>
<html><head><meta charset="utf-8"><title>Convergence</title>{refresh_tag}
<style>
 body {{ font-family: sans-serif; margin: 24px; color: #222; }}
 svg {{ max-width: 100%; height: auto; }}
 h2 {{ margin-bottom: 4px; }}
 .row {{ display: flex; flex-wrap: wrap; gap: 24px; align-items: flex-start; }}
 .row > div {{ min-width: 0; }}
 .wide {{ flex: 2 1 520px; }}
 .narrow {{ flex: 1 1 300px; max-width: 460px; }}
</style></head>
<body>
<h1>Weight convergence</h1>
<p>Nodes: {len(nodes)} &middot; Reference average (dashed): <b>{ref_text}</b></p>
{waiting}
<div class="row">
<div class="wide">
<h2>Node means over time</h2>
{legend([(n, colors[n]) for n in nodes])}
{means}
</div>
<div class="narrow">
<h2>Topology</h2>
<div>{len(topology["edges"])} links{epoch_text}</div>
{topology_svg}
</div>
</div>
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
    # Write the page right away, so it can be opened before any data arrives.
    write_atomic(path, render(*analyse([]), refresh=refresh))
    while True:
        time.sleep(interval)
        with lock:
            snapshot = list(records)
        write_atomic(path, render(*analyse(snapshot), refresh=refresh))
        if not reader.is_alive():
            break
    # stdin closed: make sure the final state is written.
    with lock:
        snapshot = list(records)
    write_atomic(path, render(*analyse(snapshot)))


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

    series, reference, spread, topology = analyse(read_records(sys.stdin))
    if not series:
        sys.exit("no 'broadcast' or 'weights updated' events found on stdin")
    sys.stdout.write(render(series, reference, spread, topology))


if __name__ == "__main__":
    main()
