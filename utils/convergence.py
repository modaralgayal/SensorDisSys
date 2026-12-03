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
  1. Each node's mean over time, with the current average of all nodes (dashed line).
  2. The current topology: the nodes on a circle in join order, with their links and
     degree. Each node has the same color as its line in chart 1. Above 16 nodes it
     is drawn as an adjacency matrix instead.
  3. Spread over time: the largest difference between two nodes in any single weight,
     on a log scale. This goes to 0 when the nodes agree.
  4. Sum of all nodes' means over time. Flat between joins when the total is kept.
Dotted vertical lines mark topology changes (epochs).

The current average is the mean of every node's latest value. It is what the swarm
converges on: when all nodes agree, it is their common value. It moves when a node joins,
and drifts slowly, because the averaging doesn't keep the total exactly.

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
LOG_FLOOR = 1e-12   # smallest value on a log axis, so a spread of exactly 0 still has a place
MATRIX_ABOVE = 16   # above this many nodes, the topology is drawn as a matrix instead of a circle
PALETTE = ["#1f77b4", "#ff7f0e", "#2ca02c", "#d62728", "#9467bd",
           "#8c564b", "#e377c2", "#17becf", "#bcbd22", "#7f7f7f"]


def parse_ts(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


def read_records(stream):
    """Yield (kind, node, seconds, value) for each relevant log line.

    kind "weights":  value is the weight vector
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
            yield "weights", node, parse_ts(rec["ts"]), rec["weights"]
        elif msg == "join sent" and rec.get("uri"):
            yield "join", node, parse_ts(rec["ts"]), rec["uri"]
        elif msg == "topology applied":
            yield "topology", node, parse_ts(rec["ts"]), (rec.get("epoch", 0), rec.get("peers", []))


def analyse(records):
    """Turn the records into the data for the page. Times are seconds since the first record.

    series:     node -> [(x, mean of its weights)]
    average:    [(x, mean of every node's current mean)], what the swarm converges on
    spread:     [(x, largest difference between two nodes in any single weight)]
    total:      [(x, sum of every node's current mean)]
    epochs:     [(x, epoch)] for the first time each epoch shows up
    topology:   join order, links and current epoch
    """
    series, latest = {}, {}
    average, spread, total, epochs = [], [], [], []
    joined, uri_node, topology_of = {}, {}, {}
    # Lines from different pods can arrive out of order, so go through them in time order.
    records = sorted(records, key=lambda rec: rec[2])
    t0 = records[0][2] if records else 0
    for kind, node, t, value in records:
        x = t - t0
        if kind == "join":
            joined.setdefault(node, t)
            uri_node[value] = node
            continue
        if kind == "topology":
            if not epochs or value[0] > epochs[-1][1]:
                epochs.append((x, value[0]))
            topology_of[node] = value
            continue

        series.setdefault(node, []).append((x, sum(value) / len(value)))
        latest[node] = value
        current_sum = sum(sum(w) / len(w) for w in latest.values())
        total.append((x, current_sum))
        average.append((x, current_sum / len(latest)))
        if len(latest) > 1:
            # compare the nodes weight by weight, the mean alone can hide a disagreement
            spread.append((x, max(max(ws) - min(ws) for ws in zip(*latest.values()))))

    # Each link is listed once, by the node that dials it. Peers are uris, so map them to names.
    edges = {frozenset((node, uri_node[uri]))
             for node, (_, peers) in topology_of.items()
             for uri in peers if uri in uri_node}
    return {
        "series": series,
        "average": average,
        "spread": spread,
        "total": total,
        "epochs": epochs,
        "topology": {
            "order": sorted(joined, key=joined.get),  # join order
            "edges": edges,
            "epoch": max((epoch for epoch, _ in topology_of.values()), default=None),
        },
    }


def svg_chart(lines, dashed=None, markers=(), log=False, width=900, height=340, pad=56):
    """lines: list of (color, [(x, y), ...]). Returns an SVG string.

    dashed:  [(x, y)] drawn as a dashed black line (the current average)
    markers: [(x, label)] drawn as vertical lines (the epochs)
    log:     logarithmic y axis
    """
    dashed = dashed or []

    def fy(y):
        return math.log10(max(y, LOG_FLOOR)) if log else y

    points = [p for _, pts in lines for p in pts]
    if not points:
        return "<p>No data.</p>"
    xs = [x for x, _ in points + dashed]
    ys = [fy(y) for _, y in points + dashed]
    x0, x1 = min(xs), max(xs)
    if x1 == x0:
        x1 = x0 + 1
    y0, y1 = min(ys), max(ys)
    if y1 - y0 < 1e-9:
        y0, y1 = y0 - 0.5, y1 + 0.5

    def sx(x):
        return pad + (x - x0) / (x1 - x0) * (width - 2 * pad)

    def sy(y):
        return height - pad - (fy(y) - y0) / (y1 - y0) * (height - 2 * pad)

    top, bottom = pad / 2, height - pad
    parts = [f'<svg viewBox="0 0 {width} {height}" xmlns="http://www.w3.org/2000/svg">',
             f'<rect x="{pad}" y="{top}" width="{width - 2 * pad}" '
             f'height="{height - 1.5 * pad}" fill="none" stroke="#ccc"/>']
    for value in (y0, (y0 + y1) / 2, y1):
        text = f"{10 ** value:.0e}" if log else f"{value:.3f}"
        y = height - pad - (value - y0) / (y1 - y0) * (height - 2 * pad)
        parts.append(f'<text x="{pad - 6}" y="{y + 4}" font-size="11" '
                     f'text-anchor="end">{text}</text>')
    for value in (x0, x1):
        parts.append(f'<text x="{sx(value)}" y="{height - pad + 16}" font-size="11" '
                     f'text-anchor="middle">{value:.0f}s</text>')
    for x, label in markers:
        if x0 <= x <= x1:
            parts.append(f'<line x1="{sx(x):.1f}" x2="{sx(x):.1f}" y1="{top}" y2="{bottom}" '
                         f'stroke="#bbb" stroke-dasharray="2 3"/>')
            parts.append(f'<text x="{sx(x) + 3:.1f}" y="{top + 11}" font-size="10" '
                         f'fill="#888">{html.escape(str(label))}</text>')
    if dashed:
        coords = " ".join(f"{sx(x):.1f},{sy(y):.1f}" for x, y in dashed)
        parts.append(f'<polyline points="{coords}" fill="none" stroke="#000" '
                     f'stroke-dasharray="6 4"/>')
    for color, pts in lines:
        coords = " ".join(f"{sx(x):.1f},{sy(y):.1f}" for x, y in pts)
        parts.append(f'<polyline points="{coords}" fill="none" stroke="{color}" '
                     f'stroke-width="2"/>')
    parts.append("</svg>")
    return "\n".join(parts)


def svg_topology(order, edges, colors, degree, size=420, pad=40):
    """Draw the nodes on a circle in join order, with a line per link.

    Above MATRIX_ABOVE nodes the circle gets too crowded, so draw the adjacency matrix instead.
    """
    if not order:
        return "<p>No nodes have joined yet.</p>"
    if len(order) > MATRIX_ABOVE:
        return svg_matrix(order, edges, colors, size)

    center = size / 2
    radius = 0 if len(order) == 1 else center - pad
    pos = {}
    for i, node in enumerate(order):
        angle = 2 * math.pi * i / len(order) - math.pi / 2  # node 0 at the top
        pos[node] = (angle, center + radius * math.cos(angle), center + radius * math.sin(angle))

    parts = [f'<svg viewBox="0 0 {size} {size}" xmlns="http://www.w3.org/2000/svg">']
    for edge in edges:
        a, b = tuple(edge)
        if a in pos and b in pos:
            (_, x1, y1), (_, x2, y2) = pos[a], pos[b]
            parts.append(f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
                         f'stroke="#999" stroke-width="1.5"/>')
    for node in order:
        angle, x, y = pos[node]
        label = html.escape(node.rsplit("-", 1)[-1])  # sensornode-3 -> 3
        # the degree goes just outside the circle, next to the node
        dx, dy = x + 24 * math.cos(angle), y + 24 * math.sin(angle)
        parts.append(f'<g><title>{html.escape(node)}: {degree[node]} links</title>'
                     f'<circle cx="{x:.1f}" cy="{y:.1f}" r="13" fill="{colors.get(node, "#999")}" '
                     f'stroke="#fff" stroke-width="2"/>'
                     f'<text x="{x:.1f}" y="{y + 4:.1f}" font-size="11" fill="#fff" '
                     f'text-anchor="middle">{label}</text>'
                     f'<text x="{dx:.1f}" y="{dy + 4:.1f}" font-size="10" fill="#888" '
                     f'text-anchor="middle">{degree[node]}</text></g>')
    parts.append("</svg>")
    return "\n".join(parts)


def svg_matrix(order, edges, colors, size, pad=24):
    """Adjacency matrix in join order: a dark cell where two nodes are linked.

    Rings show up as bands along the diagonal, and the links between rings as blocks next to them.
    """
    n = len(order)
    cell = (size - pad) / n
    index = {node: i for i, node in enumerate(order)}
    parts = [f'<svg viewBox="0 0 {size} {size}" xmlns="http://www.w3.org/2000/svg">',
             f'<rect x="{pad}" y="{pad}" width="{size - pad}" height="{size - pad}" '
             f'fill="#fafafa" stroke="#ccc"/>']
    for i, node in enumerate(order):
        # a strip in the node's color along both axes ties the matrix to the legend
        color = colors.get(node, "#999")
        parts.append(f'<rect x="{pad + i * cell:.1f}" y="{pad - 6}" width="{cell:.1f}" '
                     f'height="5" fill="{color}"/>')
        parts.append(f'<rect x="{pad - 6}" y="{pad + i * cell:.1f}" width="5" '
                     f'height="{cell:.1f}" fill="{color}"/>')
    for edge in edges:
        a, b = tuple(edge)
        if a in index and b in index:
            for i, j in ((index[a], index[b]), (index[b], index[a])):
                parts.append(f'<rect x="{pad + j * cell:.1f}" y="{pad + i * cell:.1f}" '
                             f'width="{cell:.1f}" height="{cell:.1f}" fill="#444"/>')
    step = max(1, n // 8)  # label about 8 rows, the rest would overlap
    for i in range(0, n, step):
        label = html.escape(order[i].rsplit("-", 1)[-1])
        parts.append(f'<text x="{pad - 9}" y="{pad + (i + 0.5) * cell + 3:.1f}" font-size="9" '
                     f'text-anchor="end">{label}</text>')
    parts.append("</svg>")
    return "\n".join(parts)


def legend(nodes):
    items = "".join(f'<span style="margin-right:14px"><span style="color:{color}">'
                    f'&#9632;</span> {html.escape(node)}</span>'
                    for node, color in nodes)
    return f'<div>{items}</div>'


def render(stats, refresh=None):
    series, topology = stats["series"], stats["topology"]
    nodes = sorted(set(series) | set(topology["order"]))
    colors = {node: PALETTE[i % len(PALETTE)] for i, node in enumerate(nodes)}
    markers = [(x, f"e{epoch}") for x, epoch in stats["epochs"]]

    means = svg_chart([(colors[n], series[n]) for n in sorted(series)],
                      dashed=stats["average"], markers=markers)
    spread_svg = svg_chart([("#333", stats["spread"])], markers=markers, log=True)
    total_svg = svg_chart([("#333", stats["total"])], markers=markers)

    degree = {node: sum(node in edge for edge in topology["edges"]) for node in topology["order"]}
    topology_svg = svg_topology(topology["order"], topology["edges"], colors, degree)
    topology_text = f'{len(topology["edges"])} links'
    if topology["epoch"] is not None:
        topology_text += f' &middot; epoch {topology["epoch"]}'
    if degree:
        avg = sum(degree.values()) / len(degree)
        topology_text += (f' &middot; degree {min(degree.values())}&ndash;{max(degree.values())}'
                          f' (avg {avg:.1f})')

    average = stats["average"][-1][1] if stats["average"] else None
    average_text = "n/a" if average is None else f"{average:.4f}"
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
 .note {{ color: #666; font-size: 0.9em; }}
 .row {{ display: flex; flex-wrap: wrap; gap: 24px; align-items: flex-start; }}
 .row > div {{ min-width: 0; }}
 .wide {{ flex: 2 1 520px; }}
 .narrow {{ flex: 1 1 300px; max-width: 460px; }}
 .half {{ flex: 1 1 420px; }}
</style></head>
<body>
<h1>Weight convergence</h1>
<p>Nodes: {len(nodes)} &middot; Current average (dashed): <b>{average_text}</b></p>
{waiting}
<div class="row">
<div class="wide">
<h2>Node means over time</h2>
{legend([(n, colors[n]) for n in nodes])}
{means}
<div class="note">Dashed: the average of every node's current value, which is what the nodes converge on.
Dotted lines: topology changes (epochs).</div>
</div>
<div class="narrow">
<h2>Topology</h2>
<div>{topology_text}</div>
{topology_svg}
</div>
</div>
<div class="row">
<div class="half">
<h2>Spread across nodes</h2>
<div class="note">Largest max &minus; min across nodes of any single weight. Log scale.</div>
{spread_svg}
</div>
<div class="half">
<h2>Sum of node values</h2>
<div class="note">Sum of every node's mean. Flat between joins when the averaging keeps the total.</div>
{total_svg}
</div>
</div>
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
    write_atomic(path, render(analyse([]), refresh=refresh))
    while True:
        time.sleep(interval)
        with lock:
            snapshot = list(records)
        write_atomic(path, render(analyse(snapshot), refresh=refresh))
        if not reader.is_alive():
            break
    # stdin closed: make sure the final state is written.
    with lock:
        snapshot = list(records)
    write_atomic(path, render(analyse(snapshot)))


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

    stats = analyse(read_records(sys.stdin))
    if not stats["series"]:
        sys.exit("no 'broadcast' or 'weights updated' events found on stdin")
    sys.stdout.write(render(stats))


if __name__ == "__main__":
    main()
