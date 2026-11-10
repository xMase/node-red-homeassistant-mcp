"""Layout engine: layout report and automatic placement of new nodes."""

import copy
import math

from . import geometry
from .client import NRClient
from .flows import _resolve_container

COL_W = 180
ROW_H = 80
MARGIN = 40
GUTTER = 40
TARGET_RATIO = 1.6


async def layout_check(client: NRClient, flow: str | None = None) -> dict:
    """Per tab/subflow layout report, worst first. Read-only."""
    all_flows, _ = await client.get_flows()
    if flow is None:
        containers = [f for f in all_flows if f.get("type") in ("tab", "subflow")]
    else:
        containers = [_resolve_container(all_flows, flow)]
    out = []
    for c in containers:
        members = [n for n in all_flows if n.get("z") == c["id"]]
        rects = [(n, geometry.node_rect(n)) for n in members]
        rects = [(n, r) for n, r in rects if r]
        bbox = ratio = None
        if rects:
            bbox = [min(r[0] for _, r in rects), min(r[1] for _, r in rects),
                    max(r[2] for _, r in rects), max(r[3] for _, r in rects)]
            h = bbox[3] - bbox[1]
            ratio = round((bbox[2] - bbox[0]) / h, 2) if h else None
        out.append({
            "id": c["id"], "type": c["type"], "label": c.get("label") or c.get("name", ""),
            "findings": geometry.lint(all_flows, c["id"]), "bbox": bbox, "ratio": ratio,
            "ungrouped": sum(1 for n, _ in rects if n.get("type") != "group" and not n.get("g")),
        })

    def worst(c):
        sev = [f["severity"] for f in c["findings"]]
        dev = abs(c["ratio"] - TARGET_RATIO) if c["ratio"] is not None else 0
        return (-sev.count("error"), -sev.count("warning"), -dev)

    out.sort(key=worst)
    return {"containers": out}


def columns(nodes: list[dict]) -> dict[str, int]:
    """Longest-path depth over wires among `nodes`; back edges (DFS in input order) are ignored."""
    ids = [n["id"] for n in nodes]
    known = set(ids)
    succ = {n["id"]: [t for out in (n.get("wires") or []) for t in (out or []) if t in known]
            for n in nodes}
    state: dict[str, int] = {}
    order: list[str] = []
    dag: dict[str, list[str]] = {i: [] for i in ids}

    def visit(root):
        # iterative DFS: 1 = on stack, 2 = done
        state[root] = 1
        stack = [(root, iter(succ[root]))]
        while stack:
            node, it = stack[-1]
            for t in it:
                if state.get(t) == 1:
                    continue  # back edge
                dag[node].append(t)
                if t not in state:
                    state[t] = 1
                    stack.append((t, iter(succ[t])))
                    break
            else:
                state[node] = 2
                order.append(node)
                stack.pop()

    for i in ids:
        if i not in state:
            visit(i)
    depth = dict.fromkeys(ids, 0)
    for n in reversed(order):
        for t in dag[n]:
            depth[t] = max(depth[t], depth[n] + 1)
    return depth


def _hit(a, b) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _snap(v: float) -> int:
    return int(round(v / geometry.GRID) * geometry.GRID)


def _has_xy(n: dict) -> bool:
    return geometry._num(n.get("x")) and geometry._num(n.get("y"))


def _free_block(block: list[dict], pad: int, obstacles: list[tuple]) -> None:
    cols = columns(block)
    rows: dict[int, int] = {}
    for n in block:
        c = cols[n["id"]]
        n["_rx"], n["_ry"] = c * COL_W, rows.get(c, 0) * ROW_H
        rows[c] = rows.get(c, 0) + 1
    rects = [geometry.node_rect({**n, "x": n["_rx"], "y": n["_ry"]}) for n in block]
    rel = (min(r[0] for r in rects) - pad, min(r[1] for r in rects) - pad,
           max(r[2] for r in rects) + pad, max(r[3] for r in rects) + pad)
    w, h = rel[2] - rel[0], rel[3] - rel[1]
    if obstacles:
        xs = {min(o[0] for o in obstacles)} | {o[2] + MARGIN for o in obstacles}
        ys = {min(o[1] for o in obstacles)} | {o[3] + MARGIN for o in obstacles}
        ux1, uy1 = min(o[0] for o in obstacles), min(o[1] for o in obstacles)
        ux2, uy2 = max(o[2] for o in obstacles), max(o[3] for o in obstacles)
        best = None
        for cx in xs:
            for cy in ys:
                cand = (cx - MARGIN, cy - MARGIN, cx + w + MARGIN, cy + h + MARGIN)
                if any(_hit(cand, o) for o in obstacles):
                    continue
                bw = max(ux2, cx + w) - min(ux1, cx)
                bh = max(uy2, cy + h) - min(uy1, cy)
                key = (abs(bw / bh - TARGET_RATIO), cy, cx)
                if best is None or key < best:
                    best = key
        ox, oy = best[2], best[1]
    else:
        ox, oy = 100, 100
    for n in block:
        if not geometry._num(n.get("x")):
            n["x"] = _snap(n["_rx"] - rel[0] + ox)
        if not geometry._num(n.get("y")):
            n["y"] = _snap(n["_ry"] - rel[1] + oy)


def _join_group(n: dict, group_rect, taken: list[tuple]) -> bool:
    ins = (group_rect[0] + geometry.GROUP_PAD, group_rect[1] + geometry.GROUP_PAD,
           group_rect[2] - geometry.GROUP_PAD, group_rect[3] - geometry.GROUP_PAD)
    w, h = geometry.node_size(n)
    g = geometry.GRID
    y = math.ceil(ins[1] / g) * g
    while y <= ins[3]:
        x = math.ceil(ins[0] / g) * g
        while x <= ins[2]:
            r = (x - w / 2 - g, y - h / 2 - g, x + w / 2 + g, y + h / 2 + g)
            if not any(_hit(r, t) for t in taken):
                n["x"], n["y"] = x, y
                return True
            x += g
        y += g
    return False


def place_new(flows: list[dict], new_nodes: list[dict]) -> list[dict]:
    """Deep copies of `new_nodes` with x/y filled where missing (read-only on `flows`)."""
    out = copy.deepcopy(new_nodes)
    skip = ("tab", "subflow", "group")
    todo = [n for n in out if n.get("z") and n.get("type") not in skip
            and not (_has_xy(n))]
    blocks: dict[tuple, list[dict]] = {}
    for n in todo:
        blocks.setdefault((n["z"], n.get("g")), []).append(n)
    existing = {f["id"]: f for f in flows}
    by_id = {**existing, **{n["id"]: n for n in out}}
    placed: dict[str, list[tuple]] = {}  # blocks already placed in this call, per container
    new_group_ids = {n["id"] for n in out if n.get("type") == "group"}
    for (z, g), block in blocks.items():
        everything = [m for m in list(existing.values()) + out if m.get("z") == z]
        group = existing.get(g) if g and g not in new_group_ids else None
        if group is not None and group.get("type") == "group":
            gr = geometry.node_rect(group) or geometry.member_box(by_id, group)
            mem = [by_id[i] for i in group.get("nodes") or [] if i in by_id and _has_xy(by_id[i])]
            if gr and mem:
                for n in block:
                    taken = [r for m in everything if m.get("type") != "group"
                             and (r := geometry.node_rect(m))]
                    if not _join_group(n, gr, taken):
                        n["x"] = max(m["x"] for m in mem) + COL_W
                        n["y"] = min(m["y"] for m in mem)
                continue
        obstacles = [r for m in everything
                     if (m.get("type") == "group" or not m.get("g")) and m.get("type") not in ("tab", "subflow")
                     and (r := geometry.node_rect(m))]
        obstacles += placed.get(z, [])
        pad = geometry.GROUP_PAD + geometry.BUTTON_W if g else 0
        _free_block(block, pad, obstacles)
        rects = [geometry.node_rect(n) for n in block]
        placed.setdefault(z, []).append((min(r[0] for r in rects) - pad, min(r[1] for r in rects) - pad,
                                         max(r[2] for r in rects) + pad, max(r[3] for r in rects) + pad))
    for n in out:
        n.pop("_rx", None)
        n.pop("_ry", None)
    return out
