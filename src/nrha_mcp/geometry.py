"""Editor geometry: node sizes, rects, group boxes and group refit. Pure, no I/O.

Node x,y is the centre; group x,y is the top-left corner. Formulas mirror the
Node-RED editor (view.js, group.js).
"""
import copy
import math

GRID = 20
NODE_W = 100
NODE_H = 30
GROUP_PAD = 25
BUTTON_W = 20

SOURCE_TYPES = {
    "inject", "link in", "catch", "status", "complete", "comment", "http in", "mqtt in",
    "tcp in", "udp in", "websocket in", "server-state-changed", "trigger-state",
    "poll-state", "server-events", "ha-time", "ha-webhook", "ha-tag", "ha-zone",
    "ha-device-trigger",
}
BUTTON_SIDE = {"inject": "left", "debug": "right"}
_LINK_TYPES = {"link in", "link out", "link call"}

# Helvetica advance widths per 1000 em for ASCII 32..126.
_WIDTHS = [int(w) for w in (
    "278 278 355 556 556 889 667 191 333 333 389 584 278 333 278 278 556 556 556 556 556 556 556 556 556 556 278 278 584 584 584 556 1015 "
    "667 667 722 722 667 611 778 722 278 500 667 556 833 722 778 667 778 722 667 611 722 667 944 667 667 611 278 278 278 469 556 333 "
    "556 556 500 556 556 278 556 556 222 222 500 222 833 556 556 556 556 333 500 278 556 500 722 500 500 500 334 260 334 584"
).split()]


def text_width(text: str) -> float:
    """Width in px of `text` at 14 px Helvetica."""
    return sum(_WIDTHS[ord(c) - 32] if 32 <= ord(c) <= 126 else 556 for c in text) * 14 / 1000


def _outputs(node: dict) -> int:
    try:
        return int(node["outputs"])
    except (KeyError, TypeError, ValueError):
        return len(node.get("wires") or [])


def node_size(node: dict) -> tuple[int, int]:
    """(w, h) of a node as the editor draws it; junctions are (0, 0)."""
    ntype = node.get("type")
    if ntype == "junction":
        return (0, 0)
    outputs = _outputs(node)
    if node.get("l") is False or ("l" not in node and ntype in _LINK_TYPES):
        return (30, max(30, outputs * 15))
    label = node.get("name") or ntype or ""
    lines = str(label).split("\n")
    label_w = max(text_width(line) for line in lines)
    extra = 50 + (7 if ntype not in SOURCE_TYPES else 0)
    w = max(NODE_W, GRID * math.ceil((label_w + extra) / GRID))
    return (w, max(6 + 24 * len(lines), outputs * 15, NODE_H))


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def node_rect(node: dict) -> tuple[float, float, float, float] | None:
    """(x1, y1, x2, y2); None when the coordinates are missing."""
    if node.get("type") == "group":
        if not all(_num(node.get(k)) for k in "xywh"):
            return None
        return (node["x"], node["y"], node["x"] + node["w"], node["y"] + node["h"])
    if not (_num(node.get("x")) and _num(node.get("y"))):
        return None
    w, h = node_size(node)
    return (node["x"] - w / 2, node["y"] - h / 2, node["x"] + w / 2, node["y"] + h / 2)


def member_box(by_id: dict[str, dict], group: dict) -> tuple[float, float, float, float] | None:
    """Editor box of a group from its direct members; None when none has a rect."""
    boxes = []
    for mid in group.get("nodes") or []:
        m = by_id.get(mid)
        r = node_rect(m) if m else None
        if r:
            side = BUTTON_SIDE.get(m.get("type"))
            boxes.append((
                r[0] - GROUP_PAD - (BUTTON_W if side == "left" else 0),
                r[1] - GROUP_PAD,
                r[2] + GROUP_PAD + (BUTTON_W if side == "right" else 0),
                r[3] + GROUP_PAD,
            ))
    if not boxes:
        return None
    # The editor stores the group 1 px larger on every side than the padded member box.
    return (
        math.floor(min(b[0] for b in boxes)) - 1,
        math.floor(min(b[1] for b in boxes)) - 1,
        math.ceil(max(b[2] for b in boxes)) + 1,
        math.ceil(max(b[3] for b in boxes)) + 1,
    )


def _chain(by_id: dict[str, dict], gid: str) -> list[str]:
    """gid followed by its ancestor groups, innermost first (cycle-safe)."""
    chain, cur = [], by_id.get(gid)
    while cur is not None and cur["id"] not in chain:
        chain.append(cur["id"])
        cur = by_id.get(cur.get("g"))
    return chain


def refit(flows: list[dict], group_ids: set[str]) -> list[dict]:
    """Deep copy with x/y/w/h of the listed groups and their ancestors set to member_box."""
    out = copy.deepcopy(flows)
    by_id = {n["id"]: n for n in out if "id" in n}
    depth = {c: len(_chain(by_id, c)) for gid in group_ids for c in _chain(by_id, gid)}
    for gid in sorted(depth, key=lambda c: -depth[c]):  # deepest (innermost) first
        g = by_id[gid]
        box = member_box(by_id, g) if g.get("type") == "group" else None
        if box:
            g["x"], g["y"], g["w"], g["h"] = box[0], box[1], box[2] - box[0], box[3] - box[1]
    return out


_WATCHED = ("x", "y", "name", "l", "outputs")


def _sig(n: dict) -> tuple:
    return tuple(n.get(k) for k in _WATCHED) + (len(n.get("wires") or []),)


def groups_to_refit(before: list[dict], after: list[dict]) -> set[str]:
    """Groups in `after` whose box may be stale, plus all their ancestor groups."""
    old = {n["id"]: n for n in before if "id" in n}
    new = {n["id"]: n for n in after if "id" in n}
    hit = set()
    for n in new.values():
        if n.get("type") == "group":
            o = old.get(n["id"])
            if o is None:
                if not all(_num(n.get(k)) for k in "xywh"):
                    hit.add(n["id"])
            elif list(o.get("nodes") or []) != list(n.get("nodes") or []):
                hit.add(n["id"])
        g, o = n.get("g"), old.get(n["id"])
        if o and g in new and _sig(o) != _sig(n):
            hit.add(g)
        if o and o.get("g") != g:  # re-parented: both groups change
            hit.update(x for x in (g, o.get("g")) if x in new)
    return {c for gid in hit for c in _chain(new, gid)}
