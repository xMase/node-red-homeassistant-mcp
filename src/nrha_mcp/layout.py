"""Layout engine: layout report and automatic placement of new nodes."""

import collections
import copy
import hashlib
import math

from . import geometry
from .client import NRClient, NRError, NRNotFoundError
from .deploy import commit, current_flows
from .flows import _resolve_container

COL_W = 180
COL_GAP = 40  # px from a column's widest node to the next column (ELK 20, dagre 50, Graphviz dot ~36)
ROW_H = 60  # row step centre to centre for 30 px nodes: 30 px gap, room for the status line the editor draws at h+3 (red.js:28909)
BAND_GAP = 50  # px between stacked bands
PORT = 13  # editor: px between output ports (red.js: portY = -((numOutputs-1)/2)*13 + 13*sourcePort)
MARGIN = 40
GUTTER = 40
TARGET_RATIO = 1.6
ORDERS = ("connected", "current", "name")


async def layout_check(client: NRClient, flow: str | None = None) -> dict:
    """Per tab/subflow layout report, worst first. Read-only."""
    all_flows, _ = await client.get_flows()
    if flow is None:
        containers = [f for f in all_flows if f.get("type") in ("tab", "subflow")]
    else:
        containers = [_resolve_container(all_flows, flow)]
    out = []
    by_id = {n["id"]: n for n in all_flows if "id" in n}
    for c in containers:
        members = [n for n in all_flows if n.get("z") == c["id"]]
        rects = [(n, geometry.node_rect(n, by_id)) for n in members]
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
            "estimated_width": sorted(
                n["id"] for n, _ in rects
                if n.get("type") not in ("group", "tab", "subflow") and not geometry.config_shaped(n)
                and not geometry.width_known(n, by_id)),
            "ungrouped": sum(1 for n, _ in rects if n.get("type") != "group" and not n.get("g")),
        })

    def worst(c):
        sev = [f["severity"] for f in c["findings"]]
        dev = abs(c["ratio"] - TARGET_RATIO) if c["ratio"] is not None else 0
        return (-sev.count("error"), -sev.count("warning"), -dev)

    out.sort(key=worst)
    return {"containers": out}


def columns(nodes: list[dict]) -> dict[str, int]:
    """Longest-path depth over wires among `nodes`; back edges (DFS from sources, then input order) are ignored."""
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

    # sources first (as ELK and dagre do): a cycle's back edge is then the wire that returns into it
    has_in = {t for ts in succ.values() for t in ts}
    for i in [i for i in ids if i not in has_in] + ids:
        if i not in state:
            visit(i)
    depth = dict.fromkeys(ids, 0)
    for n in reversed(order):
        for t in dag[n]:
            depth[t] = max(depth[t], depth[n] + 1)
    return depth


COMMENT_GAP = 20  # px between stacked comments, and between the stack and the block


def _snap(v: float) -> int:
    return int(round(v / geometry.GRID) * geometry.GRID)


def _components(nodes: list[dict]) -> list[list[dict]]:
    """Wire-connected components (wires between `nodes` only, direction ignored); components are
    ordered by their first member and keep input order inside."""
    parent = {n["id"]: n["id"] for n in nodes}

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for n in nodes:
        for out in n.get("wires") or []:
            for t in out or []:
                if t in parent:
                    parent[find(n["id"])] = find(t)
    comps: dict[str, list[dict]] = {}
    for n in nodes:
        comps.setdefault(find(n["id"]), []).append(n)
    return list(comps.values())


def _relative_positions(nodes: list[dict], by_id: dict[str, dict]) -> dict[str, tuple[int, int]]:
    """Node centres by wire depth, spaced by real node size. Nodes of a column are left-aligned:
    column left edges and row steps are whole grid cells, so one snapped shift keeps every left
    edge on the grid and equal within its column (centres may sit at 10 mod 20). A node sits at the y of its
    wired source ports (the farthest source column wins), at least one row step below the node above it and
    clear of the wires that skip its column; nodes fed by one port are centred on it. A sink (no output
    wire) widens its column only when a node or wire of its band to the right shares its rows. Bands of one shape (the
    same node types in each column) share column edges; a band of another shape has its own, from 0."""
    cols = columns(nodes)
    size = {n["id"]: geometry.node_size(n, by_id) for n in nodes}
    step = lambda d: geometry.GRID * math.ceil(d / geometry.GRID)
    ids = set(size)
    succ = {n["id"]: [t for out in n.get("wires") or [] for t in out or [] if t in ids] for n in nodes}
    pred = {i: [] for i in ids}  # target -> [(source id, port offset)], forward wires only
    for n in nodes:
        k = geometry._outputs(n)
        for p, out in enumerate(n.get("wires") or []):
            for t in out or []:
                if t in ids and cols[t] > cols[n["id"]]:
                    pred[t].append((n["id"], (p - (k - 1) / 2) * PORT))
    gap = ROW_H - geometry.NODE_H
    grid = geometry.GRID

    def clear(y, floor, h, lanes):  # not above the row step, and clear of every lane
        return (floor is None or y >= floor) and all(abs(y - l) >= h / 2 + grid for l in lanes)

    def want(i):  # the y its wired source ports ask for
        if not pred[i]:
            return None
        far = min(cols[s] for s, _ in pred[i])  # the longest wire stays straight, so its lane is where it runs
        ps = [ys[s] + off for s, off in pred[i] if cols[s] == far]
        return sum(ps) / len(ps)

    ys, band = {}, {}
    low = None  # lowest edge of the bands above
    for k, comp in enumerate(_components(nodes)):  # one band per wire-connected component, stacked in input order
        mine = {n["id"] for n in comp}
        for c in sorted({cols[i] for i in mine}):
            # a wire that skips column c runs there at its source port's y: a lane the column keeps free
            lanes = [ys[s] + off for t in mine if cols[t] > c for s, off in pred[t] if cols[s] < c]
            col = [n["id"] for n in comp if cols[n["id"]] == c]
            w = {i: want(i) for i in col}
            col.sort(key=lambda i: -math.inf if w[i] is None else w[i])  # stable: input order on ties
            same = collections.Counter(w[i] for i in col if w[i] is not None)
            seen = collections.Counter()
            prev = None  # (centre y, height) of the node placed above in this column
            for i in col:
                h = size[i][1]
                floor = None if prev is None else prev[0] + step(prev[1] / 2 + gap + h / 2)  # one row step down
                if w[i] is None:
                    aim = 0 if floor is None else floor
                else:  # nodes that want the same y (a fan-out from one port) are centred on it
                    aim = w[i] + (seen[w[i]] - (same[w[i]] - 1) / 2) * ROW_H
                    seen[w[i]] += 1
                cands = [grid * round(aim / grid)] + ([floor] if floor is not None else []) \
                    + [grid * math.floor((l - grid - h / 2) / grid) for l in lanes] \
                    + [grid * math.ceil((l + grid + h / 2) / grid) for l in lanes]
                y = min((y for y in cands if clear(y, floor, h, lanes)), key=lambda y: (abs(y - aim), -y))  # ties: the lower one
                ys[i], band[i] = y, k
                prev = (y, h)
        top = min(ys[i] - size[i][1] / 2 for i in mine)
        dy = 0 if low is None else step(low + BAND_GAP - top)
        for i in mine:
            ys[i] += dy
        low = max(ys[i] + size[i][1] / 2 for i in mine)

    def span(i):
        return ys[i] - size[i][1] / 2, ys[i] + size[i][1] / 2

    def overhangs(i):  # a sink whose rows are free right of its column: its width needs no column room
        c, (top, bot) = cols[i], span(i)
        hit = lambda a, b: a < bot and b > top  # shared rows: the spans overlap (a lane step apart is free)
        mates = [j for j in ids if band[j] == band[i]]
        if any(cols[j] > c and hit(*span(j)) for j in mates):
            return False
        return not any((cols[s] <= c) != (cols[t] <= c)
                       and hit(min(span(s)[0], span(t)[0]), max(span(s)[1], span(t)[1]))
                       for s in mates for t in succ[s])

    # bands of one shape (the node types in each column, not their count) share column edges; another band never widens them
    sig = collections.defaultdict(set)
    for n in nodes:
        sig[band[n["id"]]].add((cols[n["id"]], n.get("type") or ""))
    slot = {i: (tuple(sorted(sig[band[i]])), cols[i]) for i in ids}
    width: dict[tuple, int] = {}
    for n in nodes:
        c = slot[n["id"]]
        own = 0 if not any(n.get("wires") or []) and overhangs(n["id"]) else size[n["id"]][0]
        width[c] = max(width.get(c, 0), own)
    left: dict[tuple, int] = {}
    prev = None
    for c in sorted(width):
        same = prev is not None and prev[0] == c[0]
        left[c] = left[prev] + step(width[prev] + COL_GAP) if same else 0
        prev = c
    return {n["id"]: (left[slot[n["id"]]] + size[n["id"]][0] // 2, ys[n["id"]]) for n in nodes}


def _block_box(nodes: list[dict], grouped: bool, by_id: dict[str, dict]) -> tuple:
    """Box of a block as the editor draws it: a group box when grouped, else the node rects."""
    if grouped:
        return geometry.member_box({**by_id, **{n["id"]: n for n in nodes}}, {"nodes": [n["id"] for n in nodes]})
    rects = [geometry.node_rect(n, by_id) for n in nodes]
    return (min(r[0] for r in rects), min(r[1] for r in rects),
            max(r[2] for r in rects), max(r[3] for r in rects))


def _free_block(block: list[dict], grouped: bool, obstacles: list[tuple], by_id: dict[str, dict]) -> None:
    rel_pos = _relative_positions(block, by_id)
    rel = _block_box([{**n, "x": rel_pos[n["id"]][0], "y": rel_pos[n["id"]][1]} for n in block], grouped, by_id)
    w, h = rel[2] - rel[0], rel[3] - rel[1]
    if obstacles:
        # origins are clamped so the block stays on the canvas; half a grid cell absorbs the snap
        edge = geometry.GRID // 2
        xs = {max(v, edge) for v in [min(o[0] for o in obstacles)] + [o[2] + MARGIN for o in obstacles]}
        ys = {max(v, edge) for v in [min(o[1] for o in obstacles)] + [o[3] + MARGIN for o in obstacles]}
        ux1, uy1 = min(o[0] for o in obstacles), min(o[1] for o in obstacles)
        ux2, uy2 = max(o[2] for o in obstacles), max(o[3] for o in obstacles)
        best = None
        for cx in xs:
            for cy in ys:
                cand = (cx - MARGIN, cy - MARGIN, cx + w + MARGIN, cy + h + MARGIN)
                if any(geometry._overlap(cand, o) for o in obstacles):
                    continue
                bw = max(ux2, cx + w) - min(ux1, cx)
                bh = max(uy2, cy + h) - min(uy1, cy)
                key = (abs(bw / bh - TARGET_RATIO), cy, cx)
                if best is None or key < best:
                    best = key
        ox, oy = best[2], best[1]
    else:
        ox, oy = 100, 100
    dx = _snap(ox - rel[0])  # snap the shift once: left edges stay equal within a column
    for n in block:  # a lone x or y is not a position (node_rect is None): place the node whole
        n["x"] = rel_pos[n["id"]][0] + dx
        n["y"] = _snap(rel_pos[n["id"]][1] - rel[1] + oy)


def _join_group(n: dict, group_rect, taken: list[tuple], by_id: dict[str, dict]) -> bool:
    ins = (group_rect[0] + geometry.GROUP_PAD, group_rect[1] + geometry.GROUP_PAD,
           group_rect[2] - geometry.GROUP_PAD, group_rect[3] - geometry.GROUP_PAD)
    w, h = geometry.node_size(n, by_id)
    g = geometry.GRID
    y = math.ceil((ins[1] + h / 2) / g) * g  # the whole node inside the box, not only its centre
    while y + h / 2 <= ins[3]:
        x = math.ceil((ins[0] + w / 2) / g) * g
        while x + w / 2 <= ins[2]:
            r = (x - w / 2 - g, y - h / 2 - g, x + w / 2 + g, y + h / 2 + g)
            if not any(geometry._overlap(r, t) for t in taken):
                n["x"], n["y"] = x, y
                return True
            x += g
        y += g
    return False


def place_new(flows: list[dict], new_nodes: list[dict]) -> list[dict]:
    """Deep copies of `new_nodes` with x/y filled where missing (read-only on `flows`)."""
    out = copy.deepcopy(new_nodes)
    existing = {f["id"]: f for f in flows}
    by_id = {**existing, **{n["id"]: n for n in out}}
    skip = ("tab", "subflow", "group")
    todo = [n for n in out if n.get("z") and n.get("type") not in skip
            and geometry.node_rect(n, by_id) is None and not geometry.config_shaped(n)]
    blocks: dict[tuple, list[dict]] = {}
    for n in todo:
        blocks.setdefault((n["z"], n.get("g")), []).append(n)
    placed: dict[str, list[tuple]] = {}  # blocks already placed in this call, per container
    new_group_ids = {n["id"] for n in out if n.get("type") == "group"}
    for (z, g), block in blocks.items():
        everything = [m for m in list(existing.values()) + out if m.get("z") == z]
        group = existing.get(g) if g and g not in new_group_ids else None
        if group is not None and group.get("type") == "group":
            gr = geometry.node_rect(group, by_id) or geometry.member_box(by_id, group)
            mem = [by_id[i] for i in group.get("nodes") or [] if i in by_id and geometry.node_rect(by_id[i], by_id)]
            if gr and mem:
                for n in block:
                    taken = [r for m in everything if m.get("type") != "group"
                             and (r := geometry.node_rect(m, by_id))]
                    if not _join_group(n, gr, taken, by_id):
                        n["x"] = max(m["x"] for m in mem) + COL_W
                        n["y"] = min(m["y"] for m in mem)
                continue
        obstacles = [r for m in everything
                     if (m.get("type") == "group" or not m.get("g")
                         or not (by_id.get(m["g"]) and geometry.node_rect(by_id[m["g"]], by_id)))  # rect-less group: member is the obstacle
                     and m.get("type") not in ("tab", "subflow")
                     and (r := geometry.node_rect(m, by_id))]
        obstacles += placed.get(z, [])
        _free_block(block, bool(g), obstacles, by_id)
        placed.setdefault(z, []).append(_block_box(block, bool(g), by_id))
    return out


def only_geometry(before: list[dict], after: list[dict]) -> None:
    """Raise NRError unless `after` differs from `before` only in x/y/w/h of existing nodes."""
    b = {n["id"]: n for n in before if "id" in n}
    a = {n["id"]: n for n in after if "id" in n}
    bad = [] if b.keys() == a.keys() and len(before) == len(after) else ["nodes added or removed"]
    for i in b.keys() & a.keys():
        keys = (b[i].keys() | a[i].keys()) - {"x", "y", "w", "h"}
        bad += [f"{i}.{k}" for k in sorted(keys) if b[i].get(k) != a[i].get(k)]
    if bad:
        raise NRError(f"internal: layout change touched non-geometry fields: {bad}")


def _top_rects(flows: list[dict], container_id: str, parent: str | None = None) -> list[tuple[dict, tuple]]:
    by_id = {n["id"]: n for n in flows if "id" in n}
    out = []
    for n in flows:
        if n.get("type") == "group" and n.get("z") == container_id \
                and (n.get("g") if n.get("g") in by_id else None) == parent:
            r = geometry.node_rect(n, by_id) or geometry.member_box(by_id, n)
            if r:
                out.append((n, r))
    return out


def _connected_order(flows: list[dict], items: list[tuple]) -> list[tuple]:
    """Greedy chain: start at the group with most wires, then the one most wired to those placed."""
    by_id = {m["id"]: m for m in flows if "id" in m}
    idx = {g["id"]: i for i, (g, _) in enumerate(items)}
    owner: dict[str, int] = {}
    for m in flows:
        if m.get("type") != "group" and m.get("g"):
            for gid in geometry._chain(by_id, m["g"]):
                if gid in idx:
                    owner[m["id"]] = idx[gid]
    w: dict[tuple, int] = {}
    for m in flows:
        a = owner.get(m.get("id"))
        for out in m.get("wires") or []:
            for t in out or []:
                b = owner.get(t)
                if a is not None and b is not None and a != b:
                    w[(a, b)] = w.get((a, b), 0) + 1
                    w[(b, a)] = w.get((b, a), 0) + 1
    n = len(items)
    placed: list[int] = []
    left = list(range(n))  # `current` order, so max() ties keep the first
    while left:
        key = (lambda i: sum(w.get((i, j), 0) for j in range(n))) if not placed else \
              (lambda i: sum(w.get((i, j), 0) for j in placed))
        best = max(left, key=key)
        placed.append(best)
        left.remove(best)
    return [items[i] for i in placed]


def pack_groups(flows: list[dict], container_id: str, order: str = "current",
                columns: int | None = None, parent: str | None = None) -> list[dict]:
    """Deep copy (group boxes refitted to their members first) with the container's top-level
    groups (or the child groups of `parent`) packed into columns near TARGET_RATIO."""
    if order not in ORDERS:
        raise NRError(f"unsupported order '{order}' (valid: {', '.join(ORDERS)})")
    if columns is not None and columns < 1:
        raise NRError("columns must be >= 1")
    out = geometry.refit(flows, {n["id"] for n in flows if n.get("type") == "group" and n.get("z") == container_id})
    by_id = {m["id"]: m for m in out if "id" in m}
    items = sorted(_top_rects(out, container_id, parent), key=lambda t: (t[1][1], t[1][0], t[0]["id"]))
    n = len(items)
    if n < 2:
        return out
    if order == "name":
        items.sort(key=lambda t: ((t[0].get("name") or "").lower(), t[0]["id"]))
    elif order == "connected":
        items = _connected_order(out, items)
    best = None
    for c in ([min(columns, n)] if columns else range(1, n + 1)):
        heights, widths, slots = [0] * c, [0] * c, []
        for _, r in items:
            k = heights.index(min(heights))  # shortest column, leftmost on ties
            slots.append((k, heights[k]))
            heights[k] += r[3] - r[1] + GUTTER
            widths[k] = max(widths[k], r[2] - r[0])
        w = sum(widths) + GUTTER * (c - 1)
        h = max(max(heights) - GUTTER, 1)
        key = (abs(w / h - TARGET_RATIO), c)
        if best is None or key < best[0]:
            best = (key, slots, widths, w, h)
    _, slots, widths, bw, bh = best
    ox = max(min(r[0] for _, r in items), 0)  # the packed block must stay on the canvas
    oy = max(min(r[1] for _, r in items), 0)
    while True:  # a shift can land on further ungrouped nodes; oy only grows, so this ends
        block = (ox - MARGIN, oy - MARGIN, ox + bw + MARGIN, oy + bh + MARGIN)
        hit = [r for m in out if m.get("z") == container_id and m.get("type") != "group"
               and (m.get("g") or None) == parent and (r := geometry.node_rect(m, by_id)) and geometry._overlap(block, r)]
        if not hit:
            break
        oy = max(r[3] for r in hit) + MARGIN
    for (g, r), (k, y) in zip(items, slots):
        dx = _snap(ox + sum(widths[:k]) + GUTTER * k - r[0])
        dy = _snap(oy + y - r[1])
        dx += geometry.GRID * max(0, math.ceil(-(r[0] + dx) / geometry.GRID))  # snap must not undo the clamp
        dy += geometry.GRID * max(0, math.ceil(-(r[1] + dy) / geometry.GRID))
        for m in out:
            if m is g or (m.get("g") and g["id"] in geometry._chain(by_id, m["g"])):
                if geometry._num(m.get("x")) and geometry._num(m.get("y")):
                    m["x"] += dx
                    m["y"] += dy
    return out


def _tidy_group(by_id: dict, g: dict) -> None:
    members = sorted((by_id[i] for i in g.get("nodes") or []
                      if i in by_id and by_id[i].get("type") != "group" and geometry.node_rect(by_id[i], by_id)),
                     key=lambda m: (m["y"], m["id"]))
    if not members:
        return
    old = geometry.member_box(by_id, g)
    comments = [m for m in members if m.get("type") == "comment"]
    wired = [m for m in members if m.get("type") != "comment"]
    # a long comment would widen column 0: stack comments above the wired block instead
    rel = _relative_positions(wired or members, by_id)
    if wired and comments:
        left = min(rel[m["id"]][0] - geometry.node_size(m, by_id)[0] / 2 for m in wired)
        edge = min(rel[m["id"]][1] - geometry.node_size(m, by_id)[1] / 2 for m in wired)
        for m in reversed(comments):
            w, h = geometry.node_size(m, by_id)
            cy = geometry.GRID * math.floor((edge - COMMENT_GAP - h / 2) / geometry.GRID)
            rel[m["id"]] = (left + w / 2, cy)
            edge = cy - h / 2
        members = comments + wired
    for m in members:
        m["x"], m["y"] = rel[m["id"]]
    new = geometry.member_box(by_id, g)
    tx, ty = (g["x"], g["y"]) if geometry._num(g.get("x")) and geometry._num(g.get("y")) else old[:2]
    # snap the shift once: per-node rounding of a half-cell shift alternates up and down
    dx, dy = _snap(tx - new[0]), _snap(ty - new[1])
    for m in members:
        m["x"], m["y"] = m["x"] + dx, m["y"] + dy


def _align_group_edges(result: list[dict], ids: set[str]) -> None:
    """Give top-level groups whose box left edges lie within 2 grid cells of their cluster's first
    one the cluster's most common x (ties: the smallest), and at least MARGIN from the canvas edge;
    a box whose x differs from that target by less than a grid cell stays up to GRID - 1 px right of it;
    a box above MARGIN from the top edge moves down by whole grid cells; descendants move with their group."""
    by_id = {n["id"]: n for n in result if "id" in n}

    def move(g: dict, key: str, d: int) -> None:
        for n in result:
            if n is g or (geometry._num(n.get(key)) and n.get("g") and g["id"] in geometry._chain(by_id, n["g"])):
                n[key] += d

    gs = sorted((by_id[i] for i in ids if i in by_id and not by_id[i].get("g")
                 and geometry.node_rect(by_id[i], by_id)), key=lambda g: (g["x"], g["id"]))
    clusters: list[list[dict]] = []
    for g in gs:
        if clusters and g["x"] - clusters[-1][0]["x"] <= 2 * geometry.GRID:
            clusters[-1].append(g)
        else:
            clusters.append([g])
    for cl in clusters:
        counts = collections.Counter(g["x"] for g in cl)
        target = min(counts, key=lambda x: (-counts[x], x))
        if target < MARGIN:  # whole grid cells keep the members' left edges on the grid
            target += geometry.GRID * math.ceil((MARGIN - target) / geometry.GRID)
        for g in cl:
            # whole grid cells keep members on the grid; rounding up keeps every box at or right of target
            dx = geometry.GRID * math.ceil((target - g["x"]) / geometry.GRID)
            if dx:
                move(g, "x", dx)
    for g in gs:  # the groups pushed onto the ones below are separated by _repack_overlaps
        if g["y"] < MARGIN:
            move(g, "y", geometry.GRID * math.ceil((MARGIN - g["y"]) / geometry.GRID))


def _pick_group(groups: list[dict], group: str, flow: str) -> list[dict]:
    """The one group matching an id or a unique case-insensitive name substring."""
    hits = [g for g in groups if g["id"] == group] or \
           [g for g in groups if group.lower() in (g.get("name") or "").lower()]
    if len(hits) != 1:
        raise NRNotFoundError(f"Group '{group}' not found or ambiguous in '{flow}'")
    return hits


def _push_level(before: list[dict], result: list[dict], cid: str, pid: str | None) -> None:
    """Resolve new collisions among the items of one level (child groups of `pid`, or the
    top level) in place: down for an item above or below, right for an item beside another on its right.
    Mutates `result`."""
    by_id = {n["id"]: n for n in result if "id" in n}
    before_by_id = {n["id"]: n for n in before if "id" in n}
    old = {i: geometry.node_rect(n, before_by_id) for i, n in before_by_id.items()}

    def parent(n):
        return n.get("g") if n.get("g") in by_id else None

    def rect(n):  # own box only: a push moves n's own y, so its rect always moves and the loop ends
        return geometry.node_rect(n, by_id)

    def union(rs):
        rs = [r for r in rs if r]
        return (min(r[0] for r in rs), min(r[1] for r in rs), max(r[2] for r in rs), max(r[3] for r in rs))

    # an item is (lead, members): a group or a single node, or at top level a whole ungrouped component
    items = [(n, [n]) for n in result if n.get("z") == cid and n.get("type") not in ("tab", "subflow")
             and parent(n) == pid and rect(n) and (pid is not None or n["type"] == "group")]
    if pid is None:
        items += [(c[0], c) for c in _ungrouped_components(result, cid, by_id)]
    def row(it):  # the user's rows: the rect in `before`, else the current one
        mem = it[1]
        r = union([old.get(m["id"]) for m in mem]) if all(old.get(m["id"]) for m in mem) else union(map(rect, mem))
        return r[1], r[0], it[0]["id"]

    items.sort(key=row)

    def near(a, b, gap):
        return geometry._overlap((a[0] - gap, a[1] - gap, a[2] + gap, a[3] + gap), b)

    def depth(a, b):  # penetration: the smaller intersection, so a side-by-side pair does not deepen as one grows taller
        return min(min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1]))

    placed: list[tuple[dict, list[dict]]] = []
    for n, mem in items:
        both_groups = lambda o: n["type"] == "group" and o["type"] == "group"  # noqa: E731
        rn_of = lambda: union(map(rect, mem))  # noqa: E731
        while True:
            hits, side = [], []
            for o, omem in placed:
                gap = GUTTER if both_groups(o) else geometry.GRID
                rn, ro = rn_of(), union(map(rect, omem))
                bn = union([old.get(m["id"]) for m in mem]) if all(old.get(m["id"]) for m in mem) else None
                bo = union([old.get(m["id"]) for m in omem]) if all(old.get(m["id"]) for m in omem) else None
                def worse(g):  # the pair is within `g` now and was not, or has got deeper
                    # less than one grid cell of slack: refit can grow a stored box by a few px without any real
                    # change, while every tidy move (align, push, top edge) is a whole grid cell
                    return near(rn, ro, g) and not (bn and bo and near(bn, bo, g)
                                                    and depth(rn, ro) < depth(bn, bo) + geometry.GRID)

                # above or below: the gap moves the item down; beside it, on the right: the gap moves it right
                if worse(0) or (rn[0] < ro[2] and ro[0] < rn[2] and worse(gap)):
                    hits.append((ro[3] + gap, rn[1]))
                elif rn[0] >= ro[2] and rn[1] < ro[3] and ro[1] < rn[3] and worse(gap):
                    side.append((ro[2] + gap, rn[0]))
            if not hits and not side:
                break
            key, todo = ("y", hits) if hits else ("x", side)
            d = geometry.GRID * math.ceil(max(h - top for h, top in todo) / geometry.GRID)
            ids = {m["id"] for m in mem}
            for m in result:
                if m.get("id") in ids or (n["type"] == "group" and m.get("g")
                                          and n["id"] in geometry._chain(by_id, m["g"])):
                    if geometry._num(m.get(key)):
                        m[key] += d
        placed.append((n, mem))


def _repack_overlaps(before: list[dict], result: list[dict], cid: str) -> list[dict]:
    """Where `result` has a group-overlap that `before` did not, push content down in place
    (nested siblings first, innermost parent first, then the top level). Pre-existing
    overlaps are left alone; the user's arrangement is otherwise kept."""
    by_id = {n["id"]: n for n in result if "id" in n}
    parents = sorted({g["g"] for g in by_id.values() if g.get("type") == "group" and g.get("g")
                      and g.get("z") == cid},
                     key=lambda p: -len(geometry._chain(by_id, p)))  # innermost first
    for pid in parents:
        kids = {k["id"] for k in by_id.values() if k.get("type") == "group" and k.get("g") == pid}
        if any(f["code"] == "group-overlap" and set(f["ids"]) <= kids
               for f in geometry.new_findings(before, result)):
            _push_level(before, result, cid, pid)
            result = geometry.refit(result, {pid})
            by_id = {n["id"]: n for n in result if "id" in n}
    # a grown group or a moved stray can cover what lies below it even without a new group-overlap
    _push_level(before, result, cid, None)
    return result


def _settle_below(ns: list[dict], taken: list[tuple], by_id: dict[str, dict]) -> None:
    """Move `ns` as one rigid item down in GRID steps until no rect, padded by one GRID, overlaps `taken`."""
    gr = geometry.GRID
    while any(geometry._overlap((r[0] - gr, r[1] - gr, r[2] + gr, r[3] + gr), t)
              for n in ns if (r := geometry.node_rect(n, by_id)) for t in taken):
        for n in ns:
            n["y"] += gr


def _ungrouped_components(result: list[dict], cid: str, by_id: dict[str, dict]) -> list[list[dict]]:
    """Wire-connected components of the ungrouped nodes of a container: each moves as one item.

    A node whose `g` names a missing group counts as ungrouped, as in the editor (it drops that `g` on import)."""
    return _components([n for n in result if n.get("z") == cid and n.get("type") not in ("group", "tab", "subflow")
                        and by_id.get(n.get("g")) is None and geometry.node_rect(n, by_id)])


async def tidy_layout(client: NRClient, store, settings, *, flow: str, group: str | None = None,
                      confirm: bool = False) -> dict:
    """Re-lay out members of each group by wires; see the nr_tidy_layout tool."""
    all_flows = await current_flows(client)
    cid = _resolve_container(all_flows, flow)["id"]
    groups = [g for g in all_flows if g.get("type") == "group" and g.get("z") == cid]
    if group is not None:
        by_id = {g["id"]: g for g in all_flows if "id" in g}
        picked = _pick_group(groups, group, flow)[0]["id"]
        # a parent group has no members of its own to tidy: put its descendant groups in scope
        groups = [g for g in groups if picked in geometry._chain(by_id, g["id"])]
    scope = {g["id"] for g in groups}
    skipped: list[str] = []
    unmeasured: list[str] = []

    def rebuild(flows):
        result = copy.deepcopy(flows)
        by_id = {n["id"]: n for n in result if "id" in n}
        parents = {n["g"] for n in result if n.get("type") == "group" and n.get("g")}
        skipped[:] = sorted(scope & parents)
        # a member whose editor width the server cannot know: its group stays as it is
        unmeasured[:] = sorted(
            gid for gid in (scope - parents) & by_id.keys()
            if any(m.get("type") != "group" and geometry.node_rect(m, by_id) and not geometry.width_known(m, by_id)
                   for m in (by_id.get(i) or {} for i in by_id[gid].get("nodes") or [])))
        for gid in sorted(((scope - parents) & by_id.keys()) - set(unmeasured)):
            _tidy_group(by_id, by_id[gid])
        all_ids = scope - set(unmeasured)  # refit adds the ancestors; groups out of scope stay as they are
        result = geometry.refit(result, all_ids)
        _align_group_edges(result, scope)
        by_id = {n["id"]: n for n in result if "id" in n}
        bottoms: dict[str, float] = {}
        for f in geometry.lint(result, cid):
            if f["code"] == "stray-in-group":
                gid, nid = sorted(f["ids"], key=lambda i: by_id[i]["type"] != "group")
                if by_id[nid].get("g"):
                    continue  # a member of another group: an overlap of groups, left to _repack_overlaps
                g = by_id[gid]
                bottoms[nid] = max(bottoms.get(nid, g["y"] + g["h"]), g["y"] + g["h"])
        comps = [c for c in _ungrouped_components(result, cid, by_id) if any(m["id"] in bottoms for m in c)]
        for c in comps:  # an ungrouped chain moves as one: top of the component below its lowest covering group
            ref = min(c, key=lambda m: (geometry.node_rect(m, by_id)[1], m["id"]))
            floor = max(b for m in c if (b := bottoms.get(m["id"])) is not None)
            dy = _snap(floor + MARGIN + geometry.node_size(ref, by_id)[1] / 2) - ref["y"]
            dx = _snap(ref["x"]) - ref["x"]
            for m in c:
                m["x"], m["y"] = m["x"] + dx, m["y"] + dy
        taken = []  # only components moved before: what lies below makes room in _repack_overlaps
        for c in sorted(comps, key=lambda c: min((m["y"], m["x"], m["id"]) for m in c)):
            _settle_below(c, taken, by_id)  # each settled component becomes an obstacle for the next
            taken += [geometry.node_rect(m, by_id) for m in c]
        result = geometry.refit(result, all_ids)
        result = _repack_overlaps(flows, result, cid)
        only_geometry(flows, result)
        return result

    res = await commit(client, store, settings, rebuild=rebuild,
                       summary=f"Tidy layout of '{flow}'", confirm=confirm)
    return {**res, "skipped_nested_parents": skipped,
            "skipped_unmeasured": unmeasured}


async def arrange_groups(client: NRClient, store, settings, *, flow: str, order: str = "connected",
                         columns: int | None = None, confirm: bool = False) -> dict:
    """Repack a tab's top-level groups; see the nr_arrange_groups tool."""
    if order not in ORDERS:
        raise NRError(f"unsupported order '{order}' (valid: {', '.join(ORDERS)})")
    if columns is not None and columns < 1:
        raise NRError("columns must be >= 1")
    all_flows = await current_flows(client)
    cid = _resolve_container(all_flows, flow)["id"]

    def rebuild(flows):
        result = pack_groups(flows, cid, order=order, columns=columns)
        only_geometry(flows, result)
        return result

    return await commit(client, store, settings, rebuild=rebuild,
                        summary=f"Arrange groups of '{flow}' ({order})", confirm=confirm, gate=True)


def _new_id(seed: str, used: set[str]) -> str:
    """Deterministic 16-hex id (a 409 rerun must give the same ids), bumped on collision."""
    i = 0
    while (nid := hashlib.sha256(f"{seed}:{i}".encode()).hexdigest()[:16]) in used:
        i += 1
    used.add(nid)
    return nid


def _decouple(flows: list[dict], cid: str, only: str | None) -> list[dict]:
    result = copy.deepcopy(flows)
    by_id = {n["id"]: n for n in result if "id" in n}
    used = set(by_id)

    def crosses(s, t):
        a, b = s.get("g"), t.get("g")
        return bool(a in by_id and b in by_id and a != b and b not in geometry._chain(by_id, a)
                    and a not in geometry._chain(by_id, b) and (only is None or only in (a, b)))

    outs: dict[tuple, list[dict]] = {}  # (source id, port) -> crossing targets, wire order
    for s in result:
        if s.get("z") != cid:
            continue
        for p, port in enumerate(s.get("wires") or []):
            for tid in dict.fromkeys(port or []):
                t = by_id.get(tid)
                if t and crosses(s, t):
                    outs.setdefault((s["id"], p), []).append(t)
    if not outs:
        raise NRError("no wires between groups to decouple")

    def xs(gid):
        return [m["x"] for m in result if m.get("type") != "group" and m.get("g")
                and gid in geometry._chain(by_id, m["g"]) and geometry._num(m.get("x"))]

    # A link in sits COL_W left of its group; if that clips at the canvas edge (padded as a group
    # member), move the group's members right instead, so the link in takes their old place.
    for gid in dict.fromkeys(t["g"] for ts in outs.values() for t in ts if xs(t["g"])):
        probe = geometry.node_rect({"type": "link in", "x": min(xs(gid)) - COL_W, "y": 0}, by_id)
        if probe[0] - geometry.GROUP_PAD - 1 < 0:
            for m in result:
                if m.get("id") == gid or (m.get("g") and gid in geometry._chain(by_id, m["g"])):
                    if geometry._num(m.get("x")):
                        m["x"] += COL_W

    ins: dict[str, dict] = {}
    new: list[dict] = []
    for (sid, p), targets in outs.items():
        s = by_id[sid]
        lo = {"id": _new_id(f"out:{sid}:{p}", used), "type": "link out", "mode": "link", "z": cid,
              "g": s["g"], "links": [], "wires": [], "name": "→ " + ", ".join(geometry.node_label(t, by_id) for t in targets)}
        if xs(s["g"]) and geometry._num(s.get("y")):
            lo["x"], lo["y"] = _snap(max(xs(s["g"])) + COL_W), _snap(s["y"])
        for t in targets:
            if t["id"] not in ins:
                li = {"id": _new_id(f"in:{t['id']}", used), "type": "link in", "z": cid, "g": t["g"],
                      "links": [], "wires": [[t["id"]]], "name": " →"}
                if xs(t["g"]) and geometry._num(t.get("y")):
                    li["x"], li["y"] = _snap(min(xs(t["g"])) - COL_W), _snap(t["y"])
                ins[t["id"]] = li
                li["_src"] = []
            ins[t["id"]]["links"].append(lo["id"])
            ins[t["id"]]["_src"].append(geometry.node_label(s, by_id))
            lo["links"].append(ins[t["id"]]["id"])
        ids = {t["id"] for t in targets}
        port = s["wires"][p]
        first = next(i for i, w in enumerate(port) if w in ids)
        s["wires"][p] = [w for i, w in enumerate(port) if w not in ids or i == first]
        s["wires"][p][first] = lo["id"]
        new.append(lo)
    for li in ins.values():
        li["name"] = ", ".join(li.pop("_src")) + " →"
    new += ins.values()
    taken = [r for o in result if o.get("z") == cid and o.get("type") != "group"
             and (r := geometry.node_rect(o, by_id)) is not None]
    for n in new:  # creation order; each settled node becomes an obstacle for the next
        if "x" in n and "y" in n:
            _settle_below([n], taken, by_id)
            taken.append(geometry.node_rect(n, by_id))
    for n in new:
        grp = by_id[n["g"]]
        grp["nodes"] = (grp.get("nodes") or []) + [n["id"]]  # `or`: malformed() lets a null list through
    result += new
    return geometry.refit(result, {n["g"] for n in new})


async def decouple_groups(client: NRClient, store, settings, *, flow: str, group: str | None = None,
                          confirm: bool = False) -> dict:
    """Replace wires between groups with link out/in pairs; see the nr_decouple_groups tool."""
    all_flows = await current_flows(client)
    cid = _resolve_container(all_flows, flow)["id"]
    only = None
    if group is not None:
        only = _pick_group([g for g in all_flows if g.get("type") == "group" and g.get("z") == cid],
                           group, flow)[0]["id"]

    def rebuild(flows):
        return _repack_overlaps(flows, _decouple(flows, cid, only), cid)

    return await commit(client, store, settings, rebuild=rebuild,
                        summary=f"Decouple groups of '{flow}'", confirm=confirm)
