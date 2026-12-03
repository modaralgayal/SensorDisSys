#!/usr/bin/env python3
"""Plot how each node's weights converge, from the nodes' JSON logs.

usage:
  stern -l 'app in (sensornode, connserver)' -o raw | python3 utils/convergence.py > convergence.html
  kubectl logs -l 'app in (sensornode, connserver)' --prefix | sed 's/^[^{]*//' | python3 utils/convergence.py > convergence.html

Live mode keeps reading the stream and rewrites the page every few seconds.
The page reloads itself, so leave the browser tab open:
  stern -l 'app in (sensornode, connserver)' -o raw | python3 utils/convergence.py --live convergence.html

Reads JSON log lines on stdin and writes one self-contained HTML page
(inline SVG, no dependencies). The "weights generated", "broadcast" and "weights updated"
events give the weights, and "join sent" and "topology applied" give the topology.
Each node's value is the mean of its weight vector.

The page:
  - The key numbers, and the settings the nodes run with.
  - Each node's value over time, with the current average of all nodes (dashed line).
    With more than one ring, the lines are colored by ring.
  - The current topology. Each ring is drawn as its own circle, with one band per pair
    of linked rings: a snaking grid for a chain of rings, one big circle for a loop of
    rings (above 64 nodes: an adjacency matrix). Nodes are labelled with
    their id and filled by their value against the current average, on a log scale:
    full color for the largest difference since the last topology change, white at
    1/10000 of it. Links fade the same way as their two
    ends agree. Logs without ring data get one circle in join order instead.
  - Spread over time: the largest difference between two nodes in any single weight,
    on a log scale. This goes to 0 when the nodes agree.
  - Inside vs between rings: the spread inside each ring, and the spread between the
    ring averages (dashed). Shows whether the rings agree internally before they
    agree with each other.
  - Ring averages: the average of each ring over time, with the average of all nodes
    (dashed). Shows the rings pulling towards each other.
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

EVENTS = ("weights generated", "broadcast", "weights updated")
LOG_FLOOR = 1e-12   # smallest value on a log axis, so a spread of exactly 0 still has a place
CIRCLE_MAX = 16     # without ring data, more nodes than this are drawn as a matrix instead of a circle
RINGS_MAX = 64      # with ring data, more nodes than this are drawn as a matrix instead of rings
COLOR_DECADES = 4   # powers of ten from full color to white in the topology view
STALE_AFTER = 15    # seconds without a line from a node before the page warns (at least 3 broadcasts)
SETTLE_TIME = 10    # seconds after a topology change before connections are expected to match
PALETTE = ["#1f77b4", "#ff7f0e", "#2ca02c", "#d62728", "#9467bd",
           "#8c564b", "#e377c2", "#17becf", "#bcbd22", "#7f7f7f"]


def parse_ts(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


def read_records(stream):
    """Yield (kind, node, seconds, value) for each relevant log line.

    kind "settings": value is the node's settings, from its "weights generated" line
    kind "weights":  value is the weight vector
    kind "join":     value is the node's own uri
    kind "topology": value is (epoch, peer uris, id, ring), id and ring are None in older logs
    kind "assigned": value is (epoch, names, rings, peer ids), the whole topology from the
                     connection server's "topology sent" line
    kind "peers":    value is how many connections the node has open, from its "broadcast" line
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
        if msg == "weights generated":
            settings = {key: rec.get(key) for key in
                        ("step_size", "broadcast_ms", "weight_mean", "weight_stddev", "seed")}
            settings["weight_count"] = len(rec.get("weights", []))
            yield "settings", node, parse_ts(rec["ts"]), settings
        if msg == "topology sent" and "rings" in rec:
            yield "assigned", node, parse_ts(rec["ts"]), (rec["epoch"], rec["names"], rec["rings"],
                                                           rec["peers"])
        if msg == "broadcast" and "peers" in rec:
            yield "peers", node, parse_ts(rec["ts"]), rec["peers"]
        if msg in EVENTS and rec.get("weights"):
            yield "weights", node, parse_ts(rec["ts"]), rec["weights"]
        elif msg == "join sent" and rec.get("uri"):
            yield "join", node, parse_ts(rec["ts"]), rec["uri"]
        elif msg == "topology applied":
            yield "topology", node, parse_ts(rec["ts"]), (rec.get("epoch", 0), rec.get("peers", []),
                                                           rec.get("id"), rec.get("ring"))


def spread_of(vectors):
    """Largest difference between two of the vectors in any single weight."""
    return max(max(ws) - min(ws) for ws in zip(*vectors))


def analyse(records):
    """Turn the records into the data for the page. Times are seconds since the first record.

    series:     node -> [(x, mean of its weights)]
    average:    [(x, mean of every node's current mean)], what the swarm converges on
    spread:     [(x, spread across all nodes)]
    inside:     ring -> [(x, spread across the nodes of that ring)], once there are two rings
    between:    [(x, spread across the ring averages)], once there are two rings
    ring_avg:   ring -> [(x, average of that ring's nodes)], once there are two rings
    epochs:     [(x, epoch)] for the first time each epoch shows up
    settings:   the settings the nodes logged at startup, or None in older logs
    topology:   join order, links, current epoch, rings, and the latest values to color it with.
                From the connection server's log when it is there (one consistent picture),
                otherwise pieced together from the nodes' own topology lines.
    health:     nodes the page has no recent data from, nodes still on an older epoch, and
                nodes with a different number of open connections than assigned
    """
    series, latest = {}, {}
    scale = 0.0  # largest distance of a node from the average this epoch, the full color in the view
    average, spread, epochs, between = [], [], [], []
    inside, ring_avg = {}, {}
    settings = None
    joined, uri_node, topology_of = {}, {}, {}
    ring_now = {}  # node -> ring in its latest topology
    assigned = None  # (x, epoch, names, rings, peer ids) from the connection server
    last_seen, open_peers = {}, {}  # node -> x of its latest line, node -> (x, open connections)
    # Lines from different pods can arrive out of order, so go through them in time order.
    records = sorted(records, key=lambda rec: rec[2])
    t0 = records[0][2] if records else 0
    for kind, node, t, value in records:
        x = t - t0
        if kind != "assigned":
            last_seen[node] = x
        if kind == "assigned":
            if not epochs or value[0] > epochs[-1][1]:
                epochs.append((x, value[0]))
                scale = 0.0
            assigned = (x, *value)
            ring_now = dict(zip(value[1], value[2]))
            continue
        if kind == "peers":
            open_peers[node] = (x, value)
            continue
        if kind == "settings":
            settings = settings or value
            continue
        if kind == "join":
            joined.setdefault(node, t)
            uri_node[value] = node
            continue
        if kind == "topology":
            if not epochs or value[0] > epochs[-1][1]:
                epochs.append((x, value[0]))
                scale = 0.0  # new topology, so a newcomer shows in full color again
            topology_of[node] = value
            if value[3] is not None and assigned is None:
                ring_now[node] = value[3]
            continue

        series.setdefault(node, []).append((x, sum(value) / len(value)))
        latest[node] = value
        current_sum = sum(sum(w) / len(w) for w in latest.values())
        average.append((x, current_sum / len(latest)))
        scale = max(scale, max(abs(sum(w) / len(w) - average[-1][1]) for w in latest.values()))
        if len(latest) > 1:
            # compare the nodes weight by weight, the mean alone can hide a disagreement
            spread.append((x, spread_of(latest.values())))

        groups = {}
        for n, w in latest.items():
            if n in ring_now:
                groups.setdefault(ring_now[n], []).append(w)
        if len(groups) > 1:
            for ring, vectors in groups.items():
                if len(vectors) > 1:
                    inside.setdefault(ring, []).append((x, spread_of(vectors)))
            ring_means = {ring: [sum(ws) / len(ws) for ws in zip(*vectors)]
                          for ring, vectors in groups.items()}
            between.append((x, spread_of(ring_means.values())))
            for ring, mean in ring_means.items():
                ring_avg.setdefault(ring, []).append((x, sum(mean) / len(mean)))

    if assigned:
        _, epoch, names, rings, dials = assigned
        topology = {
            "source": "the connection server",
            "order": names,  # join order
            "edges": {frozenset((names[u], names[v])) for u in range(len(names)) for v in dials[u]},
            "epoch": epoch,
            "ids": {name: i for i, name in enumerate(names)},
            "rings": dict(zip(names, rings)),
        }
    else:
        # Each link is listed once, by the node that dials it. Peers are uris, so map them to names.
        topology = {
            "source": "the nodes' own logs",
            "order": sorted(joined, key=joined.get),  # join order
            "edges": {frozenset((node, uri_node[uri]))
                      for node, (_, peers, _, _) in topology_of.items()
                      for uri in peers if uri in uri_node},
            "epoch": max((t[0] for t in topology_of.values()), default=None),
            "ids": {node: t[2] for node, t in topology_of.items() if t[2] is not None},
            "rings": {node: t[3] for node, t in topology_of.items() if t[3] is not None},
        }
    topology.update({
        "values": {node: sum(w) / len(w) for node, w in latest.items()},
        "vectors": latest,
        "average": average[-1][1] if average else None,
        "scale": scale,
    })

    end = records[-1][2] - t0 if records else 0
    broadcast_s = (settings or {}).get("broadcast_ms", 5000) / 1000
    stale_after = max(STALE_AFTER, 3 * broadcast_s)
    nodes = topology["order"]
    health = {
        "stale_after": stale_after,
        "stale": [n for n in nodes if end - last_seen.get(n, -math.inf) > stale_after],
        "behind": [], "mismatch": [], "checked": assigned is not None,
    }
    if assigned and end - assigned[0] > SETTLE_TIME:
        degree = {n: sum(n in edge for edge in topology["edges"]) for n in nodes}
        health["behind"] = [n for n in nodes if n in topology_of
                            and topology_of[n][0] < topology["epoch"] and n not in health["stale"]]
        # only broadcasts from after the topology had time to settle say something
        health["mismatch"] = [(n, open_peers[n][1], degree[n]) for n in nodes
                              if n in open_peers and open_peers[n][0] > assigned[0] + SETTLE_TIME
                              and open_peers[n][1] != degree[n] and n not in health["stale"]]
    return {
        "series": series,
        "average": average,
        "spread": spread,
        "inside": inside,
        "between": between,
        "ring_avg": ring_avg,
        "epochs": epochs,
        "settings": settings,
        "topology": topology,
        "health": health,
    }


SUPERSCRIPT = str.maketrans("-0123456789", "⁻⁰¹²³⁴⁵⁶⁷⁸⁹")


def fmt_number(v, digits=3):
    """A readable number: 0.0123, and 1.2 × 10⁻⁸ only once plain decimals get too long."""
    if v == 0:
        return "0"
    exponent = math.floor(math.log10(abs(v)))
    if exponent < -6:
        mantissa = v / 10 ** exponent
        power = f"10{str(exponent).translate(SUPERSCRIPT)}"
        return power if round(mantissa, 1) == 1 else f"{mantissa:.1f} &times; {power}"
    text = f"{v:.{max(0, digits - 1 - exponent)}f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def nice_step(span, count):
    """A round step (1, 2 or 5 times a power of ten) that splits span into about count parts."""
    raw = span / count
    power = 10 ** math.floor(math.log10(raw))
    return next(m * power for m in (1, 2, 5, 10) if m * power >= raw)


def thin(points, x0, x1, columns, envelope):
    """One point per pixel column, so the page stays small however long the run is.

    envelope: keep the lowest value in each column instead of the last one. For the spreads:
    right after a message arrives, a node is briefly ahead of the rest, which spikes the
    spread for a few milliseconds. The lowest value is what it settles back to.
    """
    width = (x1 - x0) / columns or 1
    kept = {}
    for x, y in points:
        column = int((x - x0) / width)
        if envelope and column in kept:
            kept[column] = (kept[column][0], min(kept[column][1], y))
        else:
            kept[column] = (x, y)
    return [kept[c] for c in sorted(kept)]


def svg_chart(lines, dashed=None, markers=(), log=False, envelope=False, x_range=None,
              width=900, height=340, pad=52):
    """lines: list of (color, [(x, y), ...]). Returns an SVG string.

    dashed:   [(x, y)] drawn as a dashed black line
    markers:  [(x, label)] drawn as vertical lines (the epochs)
    log:      logarithmic y axis
    envelope: thin the lines to their lowest value per pixel column (see thin)
    x_range:  (start, end) in seconds, so charts side by side share their time axis
    """
    dashed = dashed or []

    def fy(y):
        return math.log10(max(y, LOG_FLOOR)) if log else y

    points = [p for _, pts in lines for p in pts]
    if not points:
        return '<p class="empty">No data yet.</p>'
    xs = [x for x, _ in points + dashed]
    ys = [fy(y) for _, y in points + dashed]
    x0, x1 = x_range or (min(xs), max(xs))
    if x1 == x0:
        x1 = x0 + 1
    y0, y1 = min(ys), max(ys)
    if y1 - y0 < 1e-9:
        y0, y1 = y0 - 0.5, y1 + 0.5
    if log:
        y0, y1 = math.floor(y0), math.ceil(y1)  # whole powers of ten at the edges
        step = max(1, math.ceil((y1 - y0) / 5))
        y_ticks = [(v, fmt_number(10.0 ** v)) for v in range(y0, y1 + 1, step)]
    else:
        step = nice_step(y1 - y0, 5)
        y0, y1 = math.floor(y0 / step) * step, math.ceil(y1 / step) * step
        decimals = max(0, -math.floor(math.log10(step)))
        y_ticks = [(y0 + i * step, f"{y0 + i * step:.{decimals}f}")
                   for i in range(round((y1 - y0) / step) + 1)]
    left, right, top, bottom = pad, width - 12, 12, height - 28

    def sx(x):
        return left + (x - x0) / (x1 - x0) * (right - left)

    def sy_axis(v):  # v is already on the axis scale (log10 on a log axis)
        return bottom - (v - y0) / (y1 - y0) * (bottom - top)

    def sy(y):
        return sy_axis(fy(y))

    def polyline(pts, style):
        pts = thin(pts, x0, x1, right - left, envelope)
        coords = " ".join(f"{sx(x):.1f},{sy(y):.1f}" for x, y in pts)
        return f'<polyline points="{coords}" fill="none" {style}/>'

    parts = [f'<svg viewBox="0 0 {width} {height}" xmlns="http://www.w3.org/2000/svg" '
             f'font-size="11" fill="#555">']
    for v, text in y_ticks:
        parts.append(f'<line x1="{left}" x2="{right}" y1="{sy_axis(v):.1f}" y2="{sy_axis(v):.1f}" '
                     f'stroke="#eee"/>')
        parts.append(f'<text x="{left - 6}" y="{sy_axis(v) + 4:.1f}" text-anchor="end">{text}</text>')
    x_step = nice_step(x1 - x0, 6)
    for i in range(math.ceil(x0 / x_step), math.floor(x1 / x_step) + 1):
        parts.append(f'<text x="{sx(i * x_step):.1f}" y="{bottom + 18}" '
                     f'text-anchor="middle">{i * x_step:g}s</text>')
    parts.append(f'<rect x="{left}" y="{top}" width="{right - left}" height="{bottom - top}" '
                 f'fill="none" stroke="#ccc"/>')
    last_label = -1e9
    for x, label in markers:
        if x0 <= x <= x1:
            parts.append(f'<line x1="{sx(x):.1f}" x2="{sx(x):.1f}" y1="{top}" y2="{bottom}" '
                         f'stroke="#bbb" stroke-dasharray="2 3"/>')
            if sx(x) - last_label > 28:  # joins close together would write over each other
                parts.append(f'<text x="{sx(x) + 3:.1f}" y="{top + 11}" font-size="10" '
                             f'fill="#999">{html.escape(str(label))}</text>')
                last_label = sx(x)
    for color, pts in lines:
        parts.append(polyline(pts, f'stroke="{color}" stroke-width="1.6" stroke-opacity="0.85"'))
    if dashed:
        parts.append(polyline(dashed, 'stroke="#000" stroke-width="1.6" stroke-dasharray="6 4"'))
    parts.append("</svg>")
    return "\n".join(parts)


def intensity(difference, scale):
    """How strongly to show a difference, from 0 to 1, on a log scale like the spread charts.

    1 at the largest difference of this epoch, and every factor of ten less takes off
    1 / COLOR_DECADES, so the colors keep fading for as long as the nodes keep converging.
    """
    if not scale or difference <= 0:
        return 0.0
    return max(0.0, min(1.0, 1 + math.log10(difference / scale) / COLOR_DECADES))


def value_color(node, look):
    """Fill for a node: blue below the current average, white at it, red above it."""
    value = look["values"].get(node)
    if value is None:
        return "#ddd"
    t = intensity(abs(value - look["average"]), look["scale"])
    end = (178, 24, 43) if value > look["average"] else (33, 102, 172)
    r, g, b = (round(255 + (c - 255) * t) for c in end)
    return f"rgb({r},{g},{b})"


def disagreement(a, b, look):
    """0 when the two nodes hold the same weights, 1 at the largest difference of this epoch."""
    va, vb = look["vectors"].get(a), look["vectors"].get(b)
    if va is None or vb is None:
        return 0.0
    return intensity(max(abs(x - y) for x, y in zip(va, vb)), look["scale"])


def tint(color, amount):
    """color (#rrggbb) mixed with white, as a solid color: amount 0 is white, 1 is the color."""
    rgb = (int(color[i:i + 2], 16) for i in (1, 3, 5))
    r, g, b = (round(255 + (c - 255) * amount) for c in rgb)
    return f"rgb({r},{g},{b})"


def svg_link(x1, y1, x2, y2, strength, width=1.0):
    """A link that is dark and thick while its ends disagree, and fades as they agree."""
    return (f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="#444" '
            f'stroke-opacity="{0.12 + 0.88 * strength:.2f}" '
            f'stroke-width="{width * (1 + 3 * strength):.1f}" stroke-linecap="round"/>')


def svg_node(node, label, x, y, r, look, tip):
    """A node filled by its value. Hovering shows the pod name and details."""
    return (f'<g><title>{html.escape(node)}: {tip}</title>'
            f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r:.1f}" fill="{value_color(node, look)}" '
            f'stroke="#666" stroke-width="1.5"/>'
            f'<text x="{x:.1f}" y="{y + r * 0.32:.1f}" font-size="{r * 0.85:.1f}" fill="#222" '
            f'text-anchor="middle">{html.escape(str(label))}</text></g>')


def tip(node, topology, degree):
    value = topology["values"].get(node)
    parts = [f"{degree[node]} links"]
    if node in topology["ids"]:
        parts = [f'id {topology["ids"][node]}', f'ring {topology["rings"][node]}'] + parts
    if value is not None:
        parts.append(f"value {value:.4f}")
    return ", ".join(parts)


def svg_topology(topology, ring_colors, degree, size=420):
    """Pick the clearest view for the number of nodes and the data the logs have."""
    order = topology["order"]
    if not order:
        return '<p class="empty">No nodes have joined yet.</p>'
    if topology["rings"] and len(order) <= RINGS_MAX:
        return svg_rings(topology, ring_colors, degree, size)
    if len(order) <= CIRCLE_MAX:
        return svg_circle(topology, degree, size)
    node_colors = {node: ring_colors.get(topology["rings"].get(node), "#999") for node in order}
    return svg_matrix(order, topology["edges"], node_colors, size)


def svg_circle(topology, degree, size, pad=40):
    """All nodes on one circle in join order, with a line per link. Used for logs without rings."""
    order = topology["order"]
    center = size / 2
    radius = 0 if len(order) == 1 else center - pad
    pos = {}
    for i, node in enumerate(order):
        angle = 2 * math.pi * i / len(order) - math.pi / 2  # node 0 at the top
        pos[node] = (angle, center + radius * math.cos(angle), center + radius * math.sin(angle))

    parts = [f'<svg viewBox="0 0 {size} {size}" xmlns="http://www.w3.org/2000/svg">']
    for edge in topology["edges"]:
        a, b = tuple(edge)
        if a in pos and b in pos:
            (_, x1, y1), (_, x2, y2) = pos[a], pos[b]
            parts.append(svg_link(x1, y1, x2, y2, disagreement(a, b, topology)))
    for node in order:
        angle, x, y = pos[node]
        # the degree goes just outside the circle, next to the node
        dx, dy = x + 24 * math.cos(angle), y + 24 * math.sin(angle)
        label = node.rsplit("-", 1)[-1]  # no ids in these logs: sensornode-3 -> 3
        parts.append(svg_node(node, label, x, y, 13, topology, tip(node, topology, degree)))
        parts.append(f'<text x="{dx:.1f}" y="{dy + 4:.1f}" font-size="10" fill="#888" '
                     f'text-anchor="middle">{degree[node]}</text>')
    parts.append("</svg>")
    return "\n".join(parts)


def svg_rings(topology, ring_colors, degree, size):
    """Each ring as its own small circle.

    Every node of a ring links to every node of the next ring, so those links are drawn as one
    band per pair of rings, shaded by the largest disagreement among them. A chain of rings is
    laid out in a grid that snakes (left to right, then right to left), so neighbouring rings
    sit next to each other. A loop of rings (RING_LOOP=1) goes around one big circle instead.
    """
    members = {}
    for node in topology["order"]:
        if node in topology["rings"]:
            members.setdefault(topology["rings"][node], []).append(node)
    for nodes in members.values():
        nodes.sort(key=topology["ids"].get)  # around the ring in id order
    rings = sorted(members)

    inside, between = [], {}
    for edge in topology["edges"]:
        a, b = sorted(edge, key=lambda n: topology["rings"].get(n, -1))
        if a not in topology["rings"] or b not in topology["rings"]:
            continue
        ra, rb = topology["rings"][a], topology["rings"][b]
        if ra == rb:
            inside.append((a, b))
        else:
            between.setdefault((ra, rb), []).append(disagreement(a, b, topology))
    loop = len(rings) > 2 and (rings[0], rings[-1]) in between
    largest = max(len(nodes) for nodes in members.values())

    if loop:
        # the rings around one big circle, ring 0 at the top, as big as fits without overlap
        s = math.sin(math.pi / len(rings))
        disk = size / 2 * s / (1 + s) * 0.85
        big = size / 2 - disk - 2
        ring_radius = disk * 0.68
        node_r = min(13.0, 0.7 * math.pi * ring_radius / largest, disk - ring_radius - 2)
        height = size
        center = {}
        for i, ring in enumerate(rings):
            angle = 2 * math.pi * i / len(rings) - math.pi / 2
            center[ring] = (size / 2 + big * math.cos(angle), size / 2 + big * math.sin(angle))
    else:
        cols = math.ceil(math.sqrt(len(rings)))
        rows = math.ceil(len(rings) / cols)
        cell = size / cols
        ring_radius = cell * 0.3
        node_r = min(13.0, 0.7 * math.pi * ring_radius / largest)
        disk = ring_radius + node_r + 6
        height = rows * cell
        center = {}
        for i, ring in enumerate(rings):
            row, col = divmod(i, cols)
            if row % 2:
                col = cols - 1 - col
            center[ring] = ((col + 0.5) * cell, (row + 0.5) * cell)

    pos = {}
    for ring, nodes in members.items():
        cx, cy = center[ring]
        radius = 0 if len(nodes) == 1 else ring_radius
        for i, node in enumerate(nodes):
            angle = 2 * math.pi * i / len(nodes) - math.pi / 2
            pos[node] = (cx + radius * math.cos(angle), cy + radius * math.sin(angle))

    band = min(disk * 0.08, 4.0)  # up to 4x this while the rings disagree
    parts = [f'<svg viewBox="0 0 {size} {height:.0f}" xmlns="http://www.w3.org/2000/svg">']
    # bands from center to center, the disks drawn on top leave the part between the rings
    for (ra, rb), strengths in between.items():
        (x1, y1), (x2, y2) = center[ra], center[rb]
        parts.append(svg_link(x1, y1, x2, y2, max(strengths), width=band))
    for ring in rings:
        cx, cy = center[ring]
        # tinted with the ring's color in the charts; a lone clique stays grey
        color = ring_colors[ring] if len(rings) > 1 else "#999999"
        # solid, so the bands behind it only show between the rings
        parts.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{disk:.1f}" fill="{tint(color, 0.08)}" '
                     f'stroke="{tint(color, 0.45)}"/>')
        parts.append(f'<text x="{cx:.1f}" y="{cy + 4:.1f}" font-size="{min(11.0, disk / 3):.1f}" '
                     f'fill="{color}" text-anchor="middle">ring {ring}</text>')
    for (ra, rb), strengths in between.items():
        (x1, y1), (x2, y2) = center[ra], center[rb]
        parts.append(f'<text x="{(x1 + x2) / 2:.1f}" y="{(y1 + y2) / 2 + 4:.1f}" font-size="11" '
                     f'fill="#333" stroke="#fff" stroke-width="3" paint-order="stroke" '
                     f'text-anchor="middle"><title>{len(strengths)} links between ring {ra} '
                     f'and ring {rb}</title>{len(strengths)}</text>')
    for a, b in inside:
        (x1, y1), (x2, y2) = pos[a], pos[b]
        parts.append(svg_link(x1, y1, x2, y2, disagreement(a, b, topology)))
    for node, (x, y) in pos.items():
        parts.append(svg_node(node, topology["ids"][node], x, y, node_r, topology,
                              tip(node, topology, degree)))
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


def legend(items):
    spans = "".join(f'<span><span style="color:{color}">&#9632;</span> {html.escape(name)}</span>'
                    for name, color in items)
    return f'<div class="key">{spans}</div>'


def settings_text(settings):
    if not settings:
        return "Settings: not in these logs (nodes from before the settings were logged)."
    seed = settings["seed"] if settings["seed"] is not None else "random"
    return (f'Step size {settings["step_size"]:g} &middot; broadcast every '
            f'{settings["broadcast_ms"] / 1000:g} s &middot; {settings["weight_count"]} weights per node, '
            f'starting from mean {settings["weight_mean"]:g}, std {settings["weight_stddev"]:g} '
            f'&middot; seed {seed}')


def health_text(health, has_nodes):
    """One line on whether the page can be trusted: missing data, old epochs, missing links."""
    if not has_nodes:
        return ""

    def names(nodes):
        shown = ", ".join(nodes[:8]) + (", ..." if len(nodes) > 8 else "")
        return html.escape(shown)

    problems = []
    if health["stale"]:
        problems.append(f'<span title="{names(health["stale"])}">no data from {len(health["stale"])} '
                        f'node(s) for over {health["stale_after"]:g} s, so their lines are frozen '
                        f'here (missing logs, or the node is stuck)</span>')
    if health["behind"]:
        problems.append(f'<span title="{names(health["behind"])}">{len(health["behind"])} node(s) '
                        f'still on an older epoch</span>')
    if health["mismatch"]:
        detail = names([f"{n}: {have} of {want}" for n, have, want in health["mismatch"]])
        problems.append(f'<span title="{detail}">{len(health["mismatch"])} node(s) with a different '
                        f'number of connections than assigned</span>')
    if problems:
        return ('<div class="health warn">&#9888; ' + "; ".join(problems)
                + '. Hover for the nodes.</div>')
    checked = ", connections match the assigned topology" if health["checked"] else ""
    return f'<div class="health ok">&#10003; All nodes reporting{checked}.</div>'


def render(stats, refresh=None):
    series, topology = stats["series"], stats["topology"]
    nodes = sorted(set(series) | set(topology["order"]))
    rings = sorted(set(topology["rings"].values()))
    ring_colors = {ring: PALETTE[i % len(PALETTE)] for i, ring in enumerate(rings)}
    if len(rings) > 1:
        # one color per ring: 40 different colors can't be told apart anyway
        colors = {node: ring_colors.get(topology["rings"].get(node), "#999") for node in nodes}
        key = legend([(f"ring {ring}", ring_colors[ring]) for ring in rings])
    else:
        colors = {node: PALETTE[i % len(PALETTE)] for i, node in enumerate(nodes)}
        key = legend([(node, colors[node]) for node in nodes])
    markers = [(x, f"e{epoch}") for x, epoch in stats["epochs"]]
    end = max((pts[-1][0] for pts in series.values()), default=0)

    means = svg_chart([(colors[n], series[n]) for n in sorted(series)],
                      dashed=stats["average"], markers=markers, x_range=(0, end))
    small = {"markers": markers, "x_range": (0, end), "width": 480, "height": 300}
    spread_svg = svg_chart([("#333", stats["spread"])], log=True, envelope=True, **small)
    if stats["ring_avg"]:
        ring_avg_svg = svg_chart([(ring_colors.get(ring, "#999"), pts)
                                  for ring, pts in sorted(stats["ring_avg"].items())],
                                 dashed=stats["average"], **small)
    else:
        ring_avg_svg = '<p class="empty">Appears once there are two rings.</p>'
    if stats["between"]:
        rings_svg = svg_chart([(ring_colors.get(ring, "#999"), pts)
                               for ring, pts in sorted(stats["inside"].items())],
                              dashed=stats["between"], log=True, envelope=True, **small)
    else:
        rings_svg = '<p class="empty">Appears once there are two rings.</p>'

    degree = {node: sum(node in edge for edge in topology["edges"]) for node in topology["order"]}
    topology_svg = svg_topology(topology, ring_colors, degree)
    topology_text = f'{len(topology["edges"])} links'
    if len(rings) > 2:
        ring_pairs = {frozenset(topology["rings"].get(n) for n in edge) for edge in topology["edges"]}
        linked = frozenset((rings[0], rings[-1])) in ring_pairs
        topology_text += " &middot; loop of rings" if linked else " &middot; chain of rings"
    if degree and min(degree.values()) == max(degree.values()):
        topology_text += f' &middot; degree {min(degree.values())}'
    elif degree:
        avg = sum(degree.values()) / len(degree)
        topology_text += (f' &middot; degree {min(degree.values())}&ndash;{max(degree.values())}'
                          f' (avg {avg:.1f})')

    def stat(label, value):
        return f'<div class="stat"><div class="label">{label}</div><div class="value">{value}</div></div>'

    average = stats["average"][-1][1] if stats["average"] else None
    spread = stats["spread"][-1][1] if stats["spread"] else None
    stat_strip = "".join([
        stat("Nodes", len(nodes)),
        stat("Rings", len(rings) if rings else "&ndash;"),
        stat("Epoch", topology["epoch"] if topology["epoch"] is not None else "&ndash;"),
        stat("Current average", "&ndash;" if average is None else f"{average:.4f}"),
        stat("Spread", "&ndash;" if spread is None else fmt_number(spread)),
    ])
    waiting = ("" if series else
               '<p class="empty">Waiting for nodes. Each node shows up once it has started.</p>')
    refresh_tag = (f'<meta http-equiv="refresh" content="{refresh}">'
                   if refresh else "")
    return f"""<!doctype html>
<html><head><meta charset="utf-8"><title>Convergence</title>{refresh_tag}
<style>
 body {{ font-family: system-ui, sans-serif; margin: 0; padding: 20px 28px; background: #f5f6f8; color: #222; }}
 h1 {{ margin: 0 0 12px; font-size: 22px; }}
 h2 {{ margin: 0 0 2px; font-size: 15px; }}
 .stats {{ display: flex; flex-wrap: wrap; gap: 10px; }}
 .stat {{ background: #fff; border: 1px solid #e2e4e8; border-radius: 6px; padding: 6px 14px; min-width: 80px; }}
 .stat .label {{ font-size: 11px; color: #777; text-transform: uppercase; letter-spacing: .04em; }}
 .stat .value {{ font-size: 18px; font-weight: 600; }}
 .settings {{ margin-top: 8px; font-size: 12px; color: #666; }}
 .health {{ margin-top: 8px; font-size: 13px; padding: 6px 10px; border-radius: 6px; display: inline-block; }}
 .health.ok {{ color: #2e6b30; background: #e8f3e8; }}
 .health.warn {{ color: #7a4a00; background: #fff1d6; border: 1px solid #f0c36d; }}
 .grid {{ display: grid; gap: 16px; margin-top: 16px; align-items: start; }}
 .top {{ grid-template-columns: minmax(0, 2fr) minmax(0, 1fr); }}
 .bottom {{ grid-template-columns: repeat(3, minmax(0, 1fr)); }}
 @media (max-width: 1100px) {{ .top, .bottom {{ grid-template-columns: minmax(0, 1fr); }} }}
 .card {{ background: #fff; border: 1px solid #e2e4e8; border-radius: 8px; padding: 12px 14px; }}
 .note {{ color: #666; font-size: 12px; margin-bottom: 6px; }}
 .key {{ font-size: 12px; margin-bottom: 4px; display: flex; flex-wrap: wrap; gap: 4px 12px; }}
 .empty {{ color: #888; font-style: italic; }}
 svg {{ width: 100%; height: auto; display: block; }}
</style></head>
<body>
<h1>Swarm convergence</h1>
<div class="stats">{stat_strip}</div>
<div class="settings">{settings_text(stats["settings"])}</div>
{health_text(stats["health"], bool(topology["order"]))}
{waiting}
<div class="grid top">
<section class="card">
<h2>Node values over time</h2>
<div class="note">One line per node (the mean of its weights). Dashed: the average of all nodes,
where they end up. Dotted: topology changes.</div>
{key}
{means}
</section>
<section class="card">
<h2>Topology</h2>
<div class="note">As assigned by {topology["source"]}. {topology_text}. Color: <span style="color:#2166ac">&#9632;</span> below the average,
<span style="color:#b2182b">&#9632;</span> above it, white when it agrees (log scale). Dark links: the two
ends still disagree. Numbers on the bands: links between two rings. Hover a node for details.</div>
{topology_svg}
</section>
</div>
<div class="grid bottom">
<section class="card">
<h2>Spread across all nodes</h2>
<div class="note">Biggest difference between two nodes. Log scale.</div>
{spread_svg}
</section>
<section class="card">
<h2>Inside vs between rings</h2>
<div class="note">Solid: spread inside each ring. Dashed: spread between the ring averages. Log scale.</div>
{rings_svg}
</section>
<section class="card">
<h2>Ring averages</h2>
<div class="note">The average of each ring. Dashed: the average of all nodes.</div>
{ring_avg_svg}
</section>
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
