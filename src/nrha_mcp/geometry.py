"""Editor geometry: node sizes, rects, group boxes and group refit. Pure, no I/O.

Node x,y is the centre; group x,y is the top-left corner. Formulas mirror the
Node-RED editor (view.js, group.js).
"""
import copy
import math
import re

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


def _definition(node: dict, by_id: dict[str, dict]) -> dict | None:
    """The subflow definition of an instance (`type: "subflow:<id>"`), when it is in `by_id`."""
    ntype = node.get("type")
    if isinstance(ntype, str) and ntype.startswith("subflow:"):
        d = by_id.get(ntype[len("subflow:"):])
        return d if d is not None and d.get("type") == "subflow" else None
    return None


def _js_number(v) -> bool:
    """JS `!isNaN(Number(v))` for the values a flow holds (an absent key is NaN)."""
    if isinstance(v, (bool, int, float)):
        return True
    if not isinstance(v, str):
        return False
    try:
        float(v.strip() or 0)
        return True
    except ValueError:
        return False  # shortcut: "0x10"/"Infinity" read as NaN; Node-RED forms never store them


def _js_to_number(v) -> float:
    """JS `Number(v)` for the values a flow holds (missing/other string: NaN)."""
    if isinstance(v, (bool, int, float)):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v.strip() or 0)
        except ValueError:
            return math.nan
    return math.nan


def _js_str(v) -> str:
    """How JS prints `v` in a string concatenation."""
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def _core_label(node: dict) -> str | None:
    """Label of an unnamed core change/trigger/switch node (Node-RED 5.0.9 label functions), a pure
    function of the node's JSON; None for any other type.

    shortcut: en-US labels; an editor set to de/fr/es/pt-BR/ru/zh shows other text (no Italian catalog
    exists, so it falls back to en-US) — add a catalog lookup if a non-English editor is reported"""
    t = node.get("type")
    if t == "switch":
        return "switch"
    if t == "change":
        rules = node.get("rules")
        if isinstance(rules, list):  # an empty list is truthy in JS
            if len(rules) != 1 or not isinstance(rules[0], dict):
                return f"change: {len(rules)} rules"
            r = rules[0]
            p = re.sub(r"^#:\(\S+?\)::", "", _js_str(r["p"]), flags=re.S) if "p" in r else "undefined"
            verb = {"set": "set", "change": "change", "move": "move"}.get(r.get("t"), "delete")
            return f"{verb} {r.get('pt') or 'msg'}.{p}"
        if rules:
            return None
        verb = {"replace": "set", "change": "change", "move": "move"}.get(node.get("action"), "delete")
        return f"{verb} msg.{_js_str(node['property']) if 'property' in node else 'undefined'}"
    if t == "trigger":
        d = _js_to_number(node.get("duration"))
        units = _js_str(node["units"]) if "units" in node else "undefined"
        if d > 0:
            return f"trigger {_js_str(node['duration'])}{units}"
        if d < 0:
            return f"resend every {_js_str(-d)}{units}"
        return "trigger & block"
    return None


def editor_label(node: dict, by_id: dict[str, dict]) -> str | None:
    """Label text the editor shows without the core suffix (`label_suffix`), or None when the server
    cannot know it: the name; an unnamed subflow instance's definition name; the label of an unnamed
    core change/trigger/switch."""
    d = _definition(node, by_id)
    return node.get("name") or (d.get("name") if d else None) or _core_label(node)


def node_label(node: dict, by_id: dict[str, dict]) -> str:
    """`editor_label`, else the type."""
    return editor_label(node, by_id) or node.get("type") or ""


def label_suffix(node: dict) -> str:
    """What the editor appends to the label of core inject/debug/join/batch nodes (Node-RED 5.0.9
    label functions); a tab is drawn as one space and a trailing space has no width."""
    t = node.get("type")
    s = ""
    if t == "inject":
        if node.get("once"):
            s = " ¹"
        rep = node.get("repeat")
        if (rep and not (_js_number(rep) and float(str(rep).strip() or 0) == 0)) or node.get("crontab"):
            s = " ↻"
    elif t == "debug" and node.get("console") in (True, "true"):
        s = " ⇲"
    elif t == "join" and node.get("mode") == "custom" and _js_number(node.get("count")):
        s = f" {node['count']}" + ("+" if node.get("accumulate") is True else "")
    elif t == "batch":
        if node.get("mode") == "count" and _js_number(node.get("count")):
            s = f" {node['count']}"
        if node.get("mode") == "interval" and _js_number(node.get("interval")):
            s += f" {node['interval']}s"
    return s.rstrip()


def width_known(node: dict, by_id: dict[str, dict]) -> bool:
    """True when `node_size` gives the editor width, not a guess from the type.

    The editor computes the label of an unnamed palette node in the browser (HA entity, MQTT topic),
    which the server cannot know. Known: a hidden label, a link node or junction, or any node whose
    `editor_label` is known (named; unnamed subflow instance with its definition in `by_id`; unnamed
    core change/trigger/switch)."""
    if node.get("type") == "junction" or node.get("l") is False \
            or ("l" not in node and node.get("type") in _LINK_TYPES):
        return True
    return editor_label(node, by_id) is not None


def node_size(node: dict, by_id: dict[str, dict]) -> tuple[int, int]:
    """(w, h) of a node as the editor draws it; junctions are (0, 0).

    The width comes from the label (`node_label` plus `label_suffix`). A subflow instance has an input port
    when its definition has `in` entries."""
    ntype = node.get("type")
    if ntype == "junction":
        return (0, 0)
    outputs = _outputs(node)
    if node.get("l") is False or ("l" not in node and ntype in _LINK_TYPES):
        return (30, max(30, outputs * 15))
    label = node_label(node, by_id) + label_suffix(node)
    lines = re.split(r"(?<!\\)\\n ", str(label))  # the editor breaks a label only at a literal backslash-n-space
    label_w = max(text_width(line) for line in lines)
    d = _definition(node, by_id)
    has_input = bool(d.get("in")) if d else ntype not in SOURCE_TYPES
    extra = 50 + (7 if has_input else 0)
    w = max(NODE_W, GRID * math.ceil((label_w + extra) / GRID))
    return (w, max(6 + 24 * len(lines), outputs * 15, NODE_H))


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def config_shaped(n) -> bool:
    """A node without coordinates is a config node unless it has `wires`, a group or is a comment.

    The editor writes `wires` on every flow node and never on a config node; Node-RED's runtime then
    treats any node with x/y as a flow node, so a config node must never be given coordinates."""
    return "wires" not in n and not n.get("g") and n.get("type") != "comment"


def node_rect(node: dict, by_id: dict[str, dict]) -> tuple[float, float, float, float] | None:
    """(x1, y1, x2, y2); None when the coordinates are missing."""
    if node.get("type") == "group":
        if not all(_num(node.get(k)) for k in "xywh"):
            return None
        return (node["x"], node["y"], node["x"] + node["w"], node["y"] + node["h"])
    if not (_num(node.get("x")) and _num(node.get("y"))):
        return None
    w, h = node_size(node, by_id)
    return (node["x"] - w / 2, node["y"] - h / 2, node["x"] + w / 2, node["y"] + h / 2)


def member_box(by_id: dict[str, dict], group: dict) -> tuple[float, float, float, float] | None:
    """Editor box of a group from its direct members; None when none has a rect."""
    boxes = []
    for mid in group.get("nodes") or []:
        m = by_id.get(mid)
        r = node_rect(m, by_id) if m else None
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
    """Groups in `after` whose box may be stale, plus all their ancestor groups.

    A group whose box only moved (same w/h) is not stale when every member moved with it by the same
    (dx, dy) and kept its size: the editor keeps the box of a group moved whole.
    """
    old = {n["id"]: n for n in before if "id" in n}
    new = {n["id"]: n for n in after if "id" in n}

    def moved_whole(gid, d):
        return all(_num(o.get("x")) and _num(o.get("y")) and (m.get("x"), m.get("y")) == (o["x"] + d[0], o["y"] + d[1])
                   for m in new.values() if m.get("g") == gid and (o := old.get(m["id"])))

    shift = {}  # group id -> (dx, dy) when the group and all its members moved by it
    for n in new.values():
        o = old.get(n["id"])
        if n.get("type") == "group" and o and node_rect(o, old) and node_rect(n, new) \
                and (o["w"], o["h"]) == (n["w"], n["h"]):
            d = (n["x"] - o["x"], n["y"] - o["y"])
            if moved_whole(n["id"], d):
                shift[n["id"]] = d
    hit = set()
    for n in new.values():
        if n.get("type") == "group":
            o = old.get(n["id"])
            if o is None:
                if node_rect(n, new) is None:
                    hit.add(n["id"])
            elif list(o.get("nodes") or []) != list(n.get("nodes") or []):
                hit.add(n["id"])
        g, o = n.get("g"), old.get(n["id"])
        if o and g in new and (_sig(o) != _sig(n) or node_size(o, old) != node_size(n, new)):
            d = shift.get(g)
            rigid = d and _sig({**o, "x": o["x"] + d[0], "y": o["y"] + d[1]}) == _sig(n) \
                and node_size(o, old) == node_size(n, new) \
                and (n.get("type") != "group" or n["id"] in shift)  # a nested group must have moved whole too
            if not rigid:
                hit.add(g)
        if o and o.get("g") != g:  # re-parented: both groups change
            hit.update(x for x in (g, o.get("g")) if x in new)
    return {c for gid in hit for c in _chain(new, gid)}


def _overlap(a, b) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _inside(inner, outer) -> bool:
    return inner[0] >= outer[0] and inner[1] >= outer[1] and inner[2] <= outer[2] and inner[3] <= outer[3]


def lint(flows: list[dict], container_id: str | None = None) -> list[dict]:
    """Layout findings per container (a node's `z`); nodes without a rect are skipped.

    Pairwise per container: fine for flow-sized tabs.
    """
    by_id = {n["id"]: n for n in flows if "id" in n}
    boxes: dict = {}  # container -> [(node, rect)]
    for n in flows:
        r = node_rect(n, by_id) if "id" in n and n.get("type") not in ("tab", "subflow") else None
        if r and (container_id is None or n.get("z") == container_id):
            boxes.setdefault(n.get("z"), []).append((n, r))
    out = []

    def add(code, severity, container, ids, message):
        out.append({"code": code, "severity": severity, "container": container,
                    "ids": sorted(ids), "message": message})

    for z, items in boxes.items():
        groups = [(n, r) for n, r in items if n.get("type") == "group"]
        plain = [(n, r) for n, r in items if n.get("type") != "group"]
        for i, (a, ra) in enumerate(groups):
            for b, rb in groups[i + 1:]:
                if _overlap(ra, rb) and a["id"] not in _chain(by_id, b["id"]) and b["id"] not in _chain(by_id, a["id"]):
                    add("group-overlap", "error", z, [a["id"], b["id"]],
                        f"groups '{a.get('name')}' and '{b.get('name')}' overlap")
            for mid in a.get("nodes") or []:
                m = by_id.get(mid)
                rm = node_rect(m, by_id) if m else None
                if rm and not _inside(rm, ra):
                    add("group-escape", "error", z, [a["id"], mid],
                        f"node '{mid}' is outside its group '{a.get('name')}'")
        for n, rn in plain:
            own = _chain(by_id, n["g"]) if n.get("g") else []
            for g, rg in groups:
                if g["id"] not in own and _inside(rn, rg):
                    add("stray-in-group", "warning", z, [g["id"], n["id"]],
                        f"node '{n['id']}' sits inside group '{g.get('name')}' but is not a member")
        for i, (a, ra) in enumerate(plain):
            for b, rb in plain[i + 1:]:
                if _overlap(ra, rb):
                    add("node-overlap", "warning", z, [a["id"], b["id"]],
                        f"nodes '{a['id']}' and '{b['id']}' overlap")
    return out


def new_findings(before: list[dict], after: list[dict]) -> list[dict]:
    """Findings of `after` that `before` did not already have (keyed by code and ids)."""
    seen = {(f["code"], tuple(f["ids"])) for f in lint(before)}
    return [f for f in lint(after) if (f["code"], tuple(f["ids"])) not in seen]
