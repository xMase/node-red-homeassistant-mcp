# tests/test_layout.py
import copy
import math

import pytest

from nrha_mcp import edit, geometry, layout
from nrha_mcp.client import NRError, NRNotFoundError
from tests.conftest import FakeNRClient

FLOWS = [
    {"id": "tA", "type": "tab", "label": "Clean"},
    {"id": "tB", "type": "tab", "label": "Messy"},
    {"id": "sf", "type": "subflow", "name": "Sub"},
    {"id": "a1", "type": "inject", "z": "tA", "x": 100, "y": 100, "wires": [[]]},
    {"id": "b1", "type": "inject", "z": "tB", "x": 100, "y": 100, "wires": [[]]},
    {"id": "b2", "type": "inject", "z": "tB", "x": 110, "y": 100, "wires": [[]]},
    {"id": "s1", "type": "change", "z": "sf", "x": 100, "y": 100, "wires": [[]]},
    {"id": "nox", "type": "change", "z": "sf", "wires": [[]]},
]


async def test_layout_check_orders_worst_first():
    res = await layout.layout_check(FakeNRClient(flows=FLOWS))
    ids = [c["id"] for c in res["containers"]]
    assert ids[0] == "tB"
    assert set(ids) == {"tA", "tB", "sf"}
    messy = res["containers"][0]
    assert messy["type"] == "tab" and messy["label"] == "Messy"
    assert messy["findings"][0]["code"] == "node-overlap"
    assert messy["ungrouped"] == 2
    assert messy["bbox"] is not None and messy["ratio"] > 0


async def test_layout_check_single_flow():
    res = await layout.layout_check(FakeNRClient(flows=FLOWS), flow="clean")
    assert [c["id"] for c in res["containers"]] == ["tA"]
    assert res["containers"][0]["findings"] == []


async def test_layout_check_subflow():
    res = await layout.layout_check(FakeNRClient(flows=FLOWS), flow="Sub")
    c = res["containers"][0]
    assert (c["id"], c["type"], c["label"]) == ("sf", "subflow", "Sub")
    assert c["ungrouped"] == 1  # node without x/y is ignored


async def test_layout_check_full_order_bbox_ratio_and_empty():
    def inj(i, z, x):
        return {"id": i, "type": "inject", "z": z, "x": x, "y": 100, "wires": [[]]}

    def grp(i, x, y):
        return {"id": i, "type": "group", "z": "err", "x": x, "y": y, "w": 200, "h": 100, "nodes": []}

    # Listed in reverse of the expected order so input order cannot fake a pass.
    flows = [
        *({"id": t, "type": "tab"} for t in ("e", "q", "w", "warn", "err")),
        inj("q1", "q", 100), inj("q2", "q", 300),
        inj("w1", "w", 100), inj("w2", "w", 1500),
        inj("v1", "warn", 100), inj("v2", "warn", 110),
        grp("g1", 0, 0), grp("g2", 100, 50),
    ]
    res = await layout.layout_check(FakeNRClient(flows=flows))
    # err (group-overlap error) outranks warn despite the smaller ratio deviation.
    assert [c["id"] for c in res["containers"]] == ["err", "warn", "w", "q", "e"]
    by_id = {c["id"]: c for c in res["containers"]}
    assert (by_id["w"]["bbox"], by_id["w"]["ratio"]) == ([50.0, 85.0, 1550.0, 115.0], 50.0)
    assert (by_id["q"]["bbox"], by_id["q"]["ratio"]) == ([50.0, 85.0, 350.0, 115.0], 10.0)
    e = by_id["e"]
    assert (e["bbox"], e["ratio"], e["findings"], e["ungrouped"]) == (None, None, [], 0)


# ---- automatic placement ----
def _rect(n):
    return geometry.node_rect(n, {})


def _hit(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _chain3(z="tA", g=None):
    ns = [{"id": "i", "type": "inject", "z": z, "wires": [["f"]]},
          {"id": "f", "type": "function", "z": z, "name": "f", "wires": [["d"]]},
          {"id": "d", "type": "debug", "z": z, "wires": []}]
    if g:
        for n in ns:
            n["g"] = g
    return ns


def test_columns_chain_and_cycle():
    nodes = [{"id": "a", "wires": [["b"]]}, {"id": "b", "wires": [["c"]]},
             {"id": "c", "wires": [["a"]]}, {"id": "z", "wires": []}]
    assert layout.columns(nodes) == {"a": 0, "b": 1, "c": 2, "z": 0}


def test_columns_retry_loop_listed_first_stays_after_its_source():
    # s -> a -> w, w's timeout wire returns to a; w comes first in input order
    nodes = [{"id": "w", "wires": [["a"]]}, {"id": "a", "wires": [["w"]]}, {"id": "s", "wires": [["a"]]}]
    assert layout.columns(nodes) == {"s": 0, "a": 1, "w": 2}


def test_place_new_left_to_right():
    out = layout.place_new([{"id": "tA", "type": "tab"}], _chain3())
    xs = [n["x"] for n in out]
    assert xs == sorted(set(xs)) and len({n["y"] for n in out}) == 1
    # left edges (not centres) sit on the grid: a column is left-aligned
    assert all(_rect(n)[0] % 20 == 0 and n["y"] % 20 == 0 for n in out)


def test_place_new_keeps_given_coords():
    new = _chain3()
    new[1].update(x=500, y=300)
    out = layout.place_new([{"id": "tA", "type": "tab"}], new)
    assert (out[1]["x"], out[1]["y"]) == (500, 300)
    assert "x" in out[0] and "x" not in new[0]


def test_place_new_keeps_user_fields():
    node = {"id": "a", "type": "inject", "z": "t", "_rx": "keep", "_ry": 1, "wires": [[]]}
    out = layout.place_new([{"id": "t", "type": "tab"}], [node])
    assert (out[0]["_rx"], out[0]["_ry"]) == ("keep", 1)
    assert isinstance(out[0]["x"], int) and isinstance(out[0]["y"], int)
    assert set(out[0]) == set(node) | {"x", "y"}


def test_place_new_lone_coordinate_is_placed_whole():
    flows = [{"id": "tA", "type": "tab"},
             {"id": "e", "type": "change", "z": "tA", "x": 200, "y": 100, "wires": [[]]}]
    out = layout.place_new(flows, [{"id": "n", "type": "change", "z": "tA", "y": 100, "wires": [[]]}])
    assert not geometry._overlap(geometry.node_rect(out[0], {}), geometry.node_rect(flows[1], {}))
    assert out[0]["x"] % 20 == 0 and out[0]["y"] % 20 == 0


def _grp(gid, x, y, w, h, z="tA", nodes=()):
    return {"id": gid, "type": "group", "z": z, "x": x, "y": y, "w": w, "h": h, "nodes": list(nodes)}


def test_place_new_avoids_existing_groups():
    flows = [{"id": "tA", "type": "tab"}, _grp("g1", 100, 100, 400, 300), _grp("g2", 560, 100, 300, 200)]
    out = layout.place_new(flows, _chain3())
    for n in out:
        assert not any(_hit(_rect(n), _rect(g)) for g in flows[1:])


def test_place_new_prefers_ratio_not_tall_column():
    # tall obstacle: a block below would give ~1:1, to the right ~2:1 -> right wins
    flows = [{"id": "tA", "type": "tab"}, _grp("g1", 100, 100, 300, 600)]
    out = layout.place_new(flows, _chain3())
    assert [(n["x"], n["y"]) for n in out] == [(490, 120), (630, 120), (770, 120)]  # centres; left edges 440 / 580 / 720


def test_place_new_wide_short_group_goes_below():
    # wide-short obstacle: to the right would give a very flat canvas, below is closer to 16:10
    g = _grp("g1", 100, 100, 600, 100)
    out = layout.place_new([{"id": "tA", "type": "tab"}, g], _chain3())
    assert min(_rect(n)[1] for n in out) >= 200


def test_place_new_group_without_rect_keeps_members_as_obstacles():
    a = {"id": "a", "type": "change", "z": "tA", "g": "gn", "x": 100, "y": 100, "wires": [[]]}
    new = [{"id": "gn", "type": "group", "z": "tA", "nodes": ["a", "b"]}, a,
           {"id": "b", "type": "change", "z": "tA", "g": "gn", "wires": [[]]}]
    out = {n["id"]: n for n in layout.place_new([{"id": "tA", "type": "tab"}], new)}
    assert not geometry._overlap(_rect(out["a"]), _rect(out["b"]))


def test_place_new_avoids_members_of_existing_rectless_group():
    flows = [{"id": "tA", "type": "tab"}, {"id": "g1", "type": "group", "z": "tA", "nodes": ["a"]},
             {"id": "a", "type": "change", "z": "tA", "g": "g1", "x": 100, "y": 100, "wires": [[]]}]
    n = layout.place_new(flows, [{"id": "n", "type": "change", "z": "tA", "wires": [[]]}])[0]
    assert not geometry._overlap(_rect(n), _rect(flows[2]))


def test_place_new_into_existing_group_free_slot():
    m = {"id": "m", "type": "change", "z": "tA", "g": "g1", "x": 200, "y": 160, "wires": [[]]}
    flows = [{"id": "tA", "type": "tab"}, _grp("g1", 100, 100, 600, 200, nodes=["m"]), m]
    new = [{"id": "n", "type": "change", "z": "tA", "g": "g1", "wires": [[]]}]
    n = layout.place_new(flows, new)[0]
    inside = (125, 125, 675, 275)
    assert inside[0] <= n["x"] <= inside[2] and inside[1] <= n["y"] <= inside[3]
    assert n["x"] % 20 == 0 and n["y"] % 20 == 0
    expanded = (_rect(m)[0] - 20, _rect(m)[1] - 20, _rect(m)[2] + 20, _rect(m)[3] + 20)
    assert not _hit(_rect(n), _rect(m)) and not _hit(_rect(n), expanded)


def test_place_new_leaves_config_nodes_unplaced():
    tab = {"id": "tA", "type": "tab"}
    sensor = {"id": "s", "type": "ha-sensor", "z": "tA", "wires": []}
    cfg = {"id": "ec", "type": "ha-entity-config", "z": "tA", "server": "srv"}
    out = layout.place_new([tab], [cfg, sensor])
    assert "x" not in out[0] and "y" not in out[0]
    alone = layout.place_new([tab], [sensor])[0]
    assert (out[1]["x"], out[1]["y"]) == (alone["x"], alone["y"])  # the config node takes no slot


def test_place_new_places_wireless_comment_and_group_member():
    flows = [{"id": "tA", "type": "tab"}, _grp("g1", 100, 100, 600, 200)]
    c = {"id": "c", "type": "comment", "z": "tA", "name": "hi"}
    m = {"id": "m", "type": "ha-entity-config", "z": "tA", "g": "g1"}
    out = layout.place_new(flows, [c, m])
    assert all("x" in n and "y" in n for n in out)


async def test_create_nodes_posts_config_node_without_xy(settings_auto):
    c = FakeNRClient(flows=[{"id": "tA", "type": "tab"}])
    cfg = {"id": "ec", "type": "ha-entity-config", "z": "tA", "server": "srv"}
    sensor = {"id": "s", "type": "ha-sensor", "z": "tA", "entityConfig": "ec", "wires": []}
    await edit.create_nodes(c, _Store(), settings_auto, nodes=[cfg, sensor], confirm=True)
    posted = {n["id"]: n for n in c.post_calls[-1][0]}
    assert "x" not in posted["ec"] and "y" not in posted["ec"]
    assert "x" in posted["s"] and "y" in posted["s"]


def test_place_new_in_subflow():
    flows = [{"id": "sf", "type": "subflow", "name": "S"},
             {"id": "s1", "type": "change", "z": "sf", "x": 100, "y": 100, "wires": [[]]}]
    out = layout.place_new(flows, _chain3(z="sf"))
    assert all("x" in n and "y" in n for n in out)
    assert not any(_hit(_rect(n), _rect(flows[1])) for n in out)


def test_place_new_skips_unplaceable_and_bad_obstacles():
    flows = [{"id": "tA", "type": "tab"}, {"id": "bad", "type": "change", "z": "tA", "x": "?", "wires": []}]
    new = [{"id": "cfg", "type": "mqtt-broker", "z": ""}, {"id": "t2", "type": "tab"}]
    out = layout.place_new(flows, new)
    assert out == new


# ---- tidy ----

class _Store:
    def snapshot(self, flows, label):
        return "/backups/x.json"


def _gbox(flows, gid):
    by_id = {n["id"]: n for n in flows}
    b = geometry.member_box(by_id, by_id[gid])
    g = by_id[gid]
    g["x"], g["y"], g["w"], g["h"] = b[0], b[1], b[2] - b[0], b[3] - b[1]


def _tidy_flows():
    fl = [{"id": "t", "type": "tab", "label": "T"},
          {"id": "G", "type": "group", "z": "t", "name": "Grp", "nodes": ["c", "b", "a"]},
          {"id": "a", "type": "inject", "name": "inject", "z": "t", "g": "G", "x": 300, "y": 100, "wires": [["b"]]},
          {"id": "b", "type": "function", "z": "t", "g": "G", "name": "b", "x": 200, "y": 100, "wires": [["c"]]},
          {"id": "c", "type": "debug", "name": "debug", "z": "t", "g": "G", "x": 100, "y": 100, "wires": []}]
    _gbox(fl, "G")
    return fl


def _client(fl):
    return FakeNRClient(flows=fl)


async def test_tidy_orders_members_by_wires(settings_propose):
    fl = _tidy_flows()
    r = await layout.tidy_layout(_client(fl), _Store(), settings_propose, flow="T")
    assert r["deployed"] is False and r["skipped_nested_parents"] == []
    ch = r["preview"]["changed"]
    assert ch["a"]["x"]["after"] < ch["b"]["x"]["after"] < ch["c"]["x"]["after"]


async def test_tidy_keeps_group_top_left(settings_auto):
    fl = _tidy_flows()
    for n in fl:
        if "x" in n:
            n["x"] += 200  # clear of the canvas margin, which would move the group
    c = _client(fl)
    g0 = next(n for n in fl if n["id"] == "G")
    r = await layout.tidy_layout(c, _Store(), settings_auto, flow="T", confirm=True)
    assert r["deployed"] is True
    g1 = next(n for n in c._flows if n["id"] == "G")
    assert abs(g1["x"] - g0["x"]) <= geometry.GRID and abs(g1["y"] - g0["y"]) <= geometry.GRID


async def test_tidy_moves_stray_out(settings_auto):
    fl = _tidy_flows()
    fl.append({"id": "s", "type": "debug", "z": "t", "x": 200, "y": 100, "wires": []})
    c = _client(fl)
    await layout.tidy_layout(c, _Store(), settings_auto, flow="T", confirm=True)
    got = {n["id"]: n for n in c._flows}
    assert not [f for f in geometry.lint(c._flows, "t") if f["code"] == "stray-in-group"]
    assert got["s"]["y"] > got["G"]["y"] + got["G"]["h"]


async def test_tidy_only_geometry_in_preview(settings_propose):
    r = await layout.tidy_layout(_client(_tidy_flows()), _Store(), settings_propose, flow="T")
    for fields in r["preview"]["changed"].values():
        assert set(fields) <= {"x", "y", "w", "h"}


async def test_tidy_growth_into_neighbour_repacks_not_refused(settings_auto):
    fl = _tidy_flows()  # three nodes stacked in one row become three columns: wider
    g0 = next(n for n in fl if n["id"] == "G")
    fl += [{"id": "H", "type": "group", "z": "t", "name": "Neigh", "nodes": ["n"],
            "x": g0["x"] + g0["w"] + 20, "y": g0["y"], "w": 160, "h": 80},
           {"id": "n", "type": "debug", "name": "debug", "z": "t", "g": "H", "x": g0["x"] + g0["w"] + 100,
            "y": g0["y"] + 40, "wires": []}]
    _gbox(fl, "H")
    # make G's members start collapsed in one column so tidy spreads them wider
    for n in fl:
        if n["id"] in ("a", "b", "c"):
            n["x"] = 100
    _gbox(fl, "G")
    c = _client(fl)
    r = await layout.tidy_layout(c, _Store(), settings_auto, flow="T", confirm=True)
    assert r["deployed"] is True, r
    assert not [f for f in geometry.lint(c._flows, "t") if f["code"] == "group-overlap"]


async def test_tidy_cycle_terminates(settings_propose):
    fl = _tidy_flows()
    next(n for n in fl if n["id"] == "c")["wires"] = [["a"]]
    r1 = await layout.tidy_layout(_client(fl), _Store(), settings_propose, flow="T")
    r2 = await layout.tidy_layout(_client(fl), _Store(), settings_propose, flow="T")
    assert "preview" in r1 and r1["preview"] == r2["preview"]


def test_only_geometry_raises_on_name_change():
    a = [{"id": "x", "name": "a", "x": 1}]
    layout.only_geometry(a, [{"id": "x", "name": "a", "x": 2}])
    with pytest.raises(NRError, match="non-geometry"):
        layout.only_geometry(a, [{"id": "x", "name": "b", "x": 1}])


async def test_tidy_skips_nested_parent(settings_propose):
    fl = _tidy_flows()
    fl.append({"id": "P", "type": "group", "z": "t", "name": "Parent", "nodes": ["G"]})
    next(n for n in fl if n["id"] == "G")["g"] = "P"
    _gbox(fl, "P")
    r = await layout.tidy_layout(_client(fl), _Store(), settings_propose, flow="T")
    assert r["skipped_nested_parents"] == ["P"]
    ch = r["preview"]["changed"]
    assert "a" in ch and "x" in ch["a"]  # child group was tidied
    assert "refused" not in r, r  # tidy of a nested child must pass the gate (no dead-lock)
    assert ch["P"]["w"]["after"] > ch["P"]["w"]["before"]  # parent refit around its wider child


async def test_tidy_nested_siblings_growth_repacks(settings_auto):
    fl = [{"id": "t", "type": "tab", "label": "T"},
          {"id": "P", "type": "group", "z": "t", "name": "P", "nodes": ["A", "B"]}]
    for gid, x in (("A", 100), ("B", 400)):
        fl += [{"id": gid, "type": "group", "z": "t", "g": "P", "name": gid, "nodes": [gid + "1", gid + "2"]},
               {"id": gid + "1", "type": "inject", "z": "t", "g": gid, "x": x, "y": 100, "wires": [[gid + "2"]]},
               {"id": gid + "2", "type": "debug", "z": "t", "g": gid, "x": x, "y": 100, "wires": []}]
        _gbox(fl, gid)
    _gbox(fl, "P")
    c = _client(fl)
    r = await layout.tidy_layout(c, _Store(), settings_auto, flow="T", confirm=True)
    assert r["deployed"] is True, r
    assert not [f for f in geometry.lint(c._flows, "t") if f["code"] == "group-overlap"]


async def test_tidy_group_filter(settings_propose):
    with pytest.raises(NRNotFoundError):
        await layout.tidy_layout(_client(_tidy_flows()), _Store(), settings_propose, flow="T", group="zzz")
    r = await layout.tidy_layout(_client(_tidy_flows()), _Store(), settings_propose, flow="T", group="grp")
    assert "preview" in r


def test_pack_current_two_columns_and_ungrouped_origin():
    fl = [{"id": "t", "type": "tab", "label": "T"}]
    for i in range(4):
        fl += [{"id": f"G{i}", "type": "group", "z": "t", "name": f"g{i}", "nodes": [f"n{i}"]},
               {"id": f"n{i}", "type": "debug", "name": "debug", "z": "t", "g": f"G{i}", "x": 100, "y": 100 + i * 200, "wires": []}]
        _gbox(fl, f"G{i}")
    out = layout.pack_groups(fl, "t")
    assert not [f for f in geometry.lint(out, "t") if f["code"] == "group-overlap"]
    assert len({n["x"] for n in out if n["type"] == "group"}) >= 2
    n0 = next(n for n in out if n["id"] == "n0")
    g0 = next(n for n in out if n["id"] == "G0")
    assert g0["x"] <= n0["x"] <= g0["x"] + g0["w"]  # descendant moved with its group
    assert len(layout.pack_groups(fl, "t", columns=1)) == len(fl)
    with pytest.raises(NRError):
        layout.pack_groups(fl, "t", order="bogus")


def _col_flows(n=6, wires=(), names=None):
    fl = [{"id": "t", "type": "tab", "label": "T"}]
    for i in range(n):
        w = [[b] for a, b in wires if a == f"n{i}"]
        fl += [{"id": f"G{i}", "type": "group", "z": "t", "name": (names or {}).get(i, f"g{i}"), "nodes": [f"n{i}"]},
               {"id": f"n{i}", "type": "debug", "name": "debug", "z": "t", "g": f"G{i}", "x": 100, "y": 100 + i * 200,
                "wires": w}]
        _gbox(fl, f"G{i}")
    return fl


def _ratio(fl):
    b = [geometry.node_rect(n, {}) for n in fl if n.get("type") == "group"]
    return (max(r[2] for r in b) - min(r[0] for r in b)) / (max(r[3] for r in b) - min(r[1] for r in b))


def test_pack_no_overlap_and_ratio():
    fl = _col_flows()
    out = layout.pack_groups(fl, "t")
    assert not [f for f in geometry.lint(out, "t") if f["code"] == "group-overlap"]
    assert len({n["x"] for n in out if n["type"] == "group"}) >= 2
    assert abs(_ratio(out) - 1.6) < abs(_ratio(fl) - 1.6)


def _order(out):
    gs = [n for n in out if n["type"] == "group"]
    return [g["id"] for g in sorted(gs, key=lambda g: (g["x"], g["y"]))]


def test_pack_connected_adjacent():
    fl = _col_flows(3, wires=[("n0", "n2")])
    out = layout.pack_groups(fl, "t", order="connected", columns=1)
    o = _order(out)
    assert abs(o.index("G0") - o.index("G2")) == 1
    cur = layout.pack_groups(fl, "t", order="current", columns=1)
    assert abs(_order(cur).index("G0") - _order(cur).index("G2")) == 2


def test_pack_connected_counts_nested_descendant_wires():
    fl = _col_flows(3, wires=[("n0", "n2")])
    for n in fl:
        if n["id"] == "G0":
            n["nodes"] = ["C0"]
        if n["id"] == "n0":
            n["g"] = "C0"  # the wired node sits in a child group of G0
    fl.append({"id": "C0", "type": "group", "z": "t", "g": "G0", "nodes": ["n0"]})
    _gbox(fl, "C0")
    _gbox(fl, "G0")

    def top_down(out):
        return [g["id"] for g in sorted((n for n in out if n["type"] == "group" and not n.get("g")),
                                        key=lambda g: g["y"])]

    assert top_down(layout.pack_groups(fl, "t", order="connected", columns=1)) == ["G0", "G2", "G1"]
    assert top_down(layout.pack_groups(fl, "t", order="current", columns=1)) == ["G0", "G1", "G2"]


def test_pack_fewer_than_two_groups_is_no_change():
    fl = [{"id": "t", "type": "tab", "label": "T"},
          {"id": "u", "type": "debug", "z": "t", "x": 100, "y": 100, "wires": []}]
    assert layout.pack_groups(fl, "t") == fl  # no groups: no crash, nothing moves
    assert layout.pack_groups(_col_flows(1), "t") == _col_flows(1)


def test_pack_name_order():
    fl = _col_flows(3, names={0: "b", 1: "C", 2: "a"})
    assert _order(layout.pack_groups(fl, "t", order="name", columns=1)) == ["G2", "G0", "G1"]


def test_pack_moves_descendants():
    fl = _col_flows(4)
    out = layout.pack_groups(fl, "t", columns=2)
    for i in range(4):
        g = next(n for n in out if n["id"] == f"G{i}")
        n = next(n for n in out if n["id"] == f"n{i}")
        assert g["x"] <= n["x"] <= g["x"] + g["w"] and g["y"] <= n["y"] <= g["y"] + g["h"]


def test_pack_respects_ungrouped_nodes():
    fl = _col_flows(4) + [{"id": "u", "type": "debug", "z": "t", "x": 100, "y": 150, "wires": []}]
    out = layout.pack_groups(fl, "t")
    assert next(n for n in out if n["id"] == "u") == next(n for n in fl if n["id"] == "u")
    ur = geometry.node_rect(next(n for n in out if n["id"] == "u"), {})
    for g in (n for n in out if n["type"] == "group"):
        assert not geometry._overlap(geometry.node_rect(g, {}), ur)


def test_pack_rechecks_block_after_shifting_past_ungrouped_bands():
    fl = _col_flows(4) + [{"id": f"u{y}", "type": "debug", "name": "debug", "z": "t", "x": 100, "y": y, "wires": []}
                          for y in (150, 380)]  # the shifted block would cover the later bands
    out = layout.pack_groups(fl, "t")
    found = {f["code"] for f in geometry.new_findings(fl, out)}
    assert not found & {"stray-in-group", "node-overlap"}
    for u in (n for n in fl if n["id"].startswith("u")):
        assert next(n for n in out if n["id"] == u["id"]) == u


_BANDS = (150, 380)  # a packed block shifted past the first band would then cover the second


async def test_arrange_does_not_cover_lower_ungrouped_band(settings_auto):
    fl = _col_flows(4) + [{"id": f"u{y}", "type": "debug", "name": "debug", "z": "t", "x": 100, "y": y, "wires": []}
                          for y in _BANDS]
    c = _client(fl)
    r = await layout.arrange_groups(c, _Store(), settings_auto, flow="T", confirm=True)
    assert r["deployed"] is True, r
    found = {f["code"] for f in geometry.new_findings(fl, c._flows)}
    assert not found & {"stray-in-group", "node-overlap"}
    for u in (n for n in fl if n["id"].startswith("u")):
        assert next(n for n in c._flows if n["id"] == u["id"]) == u


async def test_tidy_repack_does_not_cover_lower_ungrouped_band(settings_auto):
    fl = _tidy_flows()
    g0 = next(n for n in fl if n["id"] == "G")
    fl += [{"id": "H", "type": "group", "z": "t", "name": "Neigh", "nodes": ["n"]},
           {"id": "n", "type": "debug", "name": "debug", "z": "t", "g": "H", "x": g0["x"] + g0["w"] + 100,
            "y": g0["y"] + 40, "wires": []}]
    _gbox(fl, "H")
    for n in fl:
        if n["id"] in ("a", "b", "c"):
            n["x"] = 100  # tidy spreads G wider, into H, so _repack_overlaps pushes H down
    _gbox(fl, "G")
    fl += [{"id": f"u{y}", "type": "debug", "name": "debug", "z": "t", "x": 100, "y": y, "wires": []}
           for y in (140, 380)]
    c = _client(fl)
    r = await layout.tidy_layout(c, _Store(), settings_auto, flow="T", confirm=True)
    assert r["deployed"] is True, r
    old = {n["id"]: n for n in fl}
    h = next(n for n in c._flows if n["id"] == "H")
    assert (h["x"], h["y"]) != (old["H"]["x"], old["H"]["y"])  # the push-down ran
    found = {f["code"] for f in geometry.new_findings(fl, c._flows)}
    assert not found & {"stray-in-group", "node-overlap"}


def test_pack_columns_param():
    out = layout.pack_groups(_col_flows(), "t", columns=3)
    assert len({n["x"] for n in out if n["type"] == "group"}) == 3
    with pytest.raises(NRError):
        layout.pack_groups(_col_flows(), "t", columns=0)


async def test_arrange_only_geometry(settings_propose):
    fl = _col_flows()
    r = await layout.arrange_groups(_client(fl), _Store(), settings_propose, flow="T")
    assert r["deployed"] is False and r["preview"]["changed"] and not r["preview"]["added"] and not r["preview"]["removed"]
    with pytest.raises(NRError):
        await layout.arrange_groups(_client(fl), _Store(), settings_propose, flow="T", order="bogus")
    with pytest.raises(NRError):
        await layout.arrange_groups(_client(fl), _Store(), settings_propose, flow="T", columns=0)


def _dec_flows():
    fl = [{"id": "t", "type": "tab", "label": "T"},
          {"id": "A", "type": "group", "z": "t", "name": "Src", "nodes": ["S"]},
          {"id": "B", "type": "group", "z": "t", "name": "Dst", "nodes": ["T1", "T2"]},
          {"id": "S", "type": "inject", "z": "t", "g": "A", "x": 100, "y": 100, "wires": [["T1", "T2"]]},
          {"id": "T1", "type": "debug", "z": "t", "g": "B", "name": "one", "x": 100, "y": 400, "wires": []},
          {"id": "T2", "type": "debug", "z": "t", "g": "B", "x": 100, "y": 480, "wires": []}]
    _gbox(fl, "A")
    _gbox(fl, "B")
    return fl


async def _decouple(fl, settings, **kw):
    c = _client(fl)
    r = await layout.decouple_groups(c, _Store(), settings, flow="T", confirm=True, **kw)
    return c, r


async def test_decouple_one_link_out_per_port(settings_auto):
    c, r = await _decouple(_dec_flows(), settings_auto)
    assert r["deployed"] is True, r
    by_id = {n["id"]: n for n in c._flows}
    outs = [n for n in c._flows if n["type"] == "link out"]
    ins = [n for n in c._flows if n["type"] == "link in"]
    assert len(outs) == 1 and len(ins) == 2
    o = outs[0]
    assert o["g"] == "A" and o["id"] in by_id["A"]["nodes"] and sorted(o["links"]) == sorted(i["id"] for i in ins)
    assert by_id["S"]["wires"] == [[o["id"]]]
    assert all(i["g"] == "B" and i["id"] in by_id["B"]["nodes"] and i["links"] == [o["id"]] for i in ins)
    assert {i["wires"][0][0] for i in ins} == {"T1", "T2"}
    assert all(len(n["id"]) == 16 for n in outs + ins)
    assert o["x"] == 100 + layout.COL_W and o["y"] == 100 and o["name"] == "→ one, debug"


async def test_decouple_duplicate_target_in_port_links_once(settings_auto):
    fl = _dec_flows()
    next(n for n in fl if n["id"] == "S")["wires"] = [["T1", "T1"]]
    c, r = await _decouple(fl, settings_auto)
    assert r["deployed"] is True, r
    by_id = {n["id"]: n for n in c._flows}
    (o,) = [n for n in c._flows if n["type"] == "link out"]
    (i,) = [n for n in c._flows if n["type"] == "link in"]
    assert o["links"] == [i["id"]] and i["links"] == [o["id"]]
    assert by_id["S"]["wires"] == [[o["id"]]]
    assert o["name"] == "→ one" and i["name"] == "inject →"


async def test_decouple_refs_reciprocal_and_valid(settings_auto):
    from nrha_mcp.validate import validate_flows
    c, _ = await _decouple(_dec_flows(), settings_auto)
    res = validate_flows(c._flows)
    assert not [f for f in res["errors"] + res["warnings"] if f["code"].startswith("link_")]


async def test_decouple_ids_stable_and_bumped_on_rerun(settings_auto):
    fl = _dec_flows()
    assert ([n["id"] for n in layout._decouple(copy.deepcopy(fl), "t", None)]
            == [n["id"] for n in layout._decouple(copy.deepcopy(fl), "t", None)])  # propose == confirm ids
    c, _ = await _decouple(fl, settings_auto)
    by = {n["id"]: n for n in c._flows}
    c._flows.append({"id": "T3", "type": "debug", "z": "t", "g": "B", "x": 100, "y": 560, "wires": []})
    by["B"]["nodes"].append("T3")
    by["S"]["wires"][0].append("T3")  # same port again: seed "out:S:0" now collides with the first link out
    r = await layout.decouple_groups(c, _Store(), settings_auto, flow="T", confirm=True)
    assert r["deployed"] is True, r
    ids = [n["id"] for n in c._flows]
    assert len(ids) == len(set(ids))


async def test_decouple_skips_ungrouped_and_nested(settings_auto):
    fl = _dec_flows()
    fl += [{"id": "U", "type": "inject", "z": "t", "x": 500, "y": 100, "wires": [["T1"]]},
           {"id": "P", "type": "group", "z": "t", "name": "Par", "nodes": ["A"]}]
    next(n for n in fl if n["id"] == "A")["g"] = "P"
    next(n for n in fl if n["id"] == "S")["wires"] = [["T1", "m"]]
    fl.append({"id": "m", "type": "debug", "z": "t", "g": "P", "x": 100, "y": 200, "wires": []})
    next(n for n in fl if n["id"] == "P")["nodes"].append("m")
    _gbox(fl, "A")
    _gbox(fl, "P")
    c, _ = await _decouple(fl, settings_auto)
    s = next(n for n in c._flows if n["id"] == "S")
    outs = [n for n in c._flows if n["type"] == "link out"]
    assert len(outs) == 1 and s["wires"] == [[outs[0]["id"], "m"]]  # S->m is nested (P holds A): kept
    assert next(n for n in c._flows if n["id"] == "U")["wires"] == [["T1"]]  # ungrouped source untouched


async def test_decouple_group_filter(settings_propose):
    fl = _dec_flows()
    fl += [{"id": "C", "type": "group", "z": "t", "name": "Other", "nodes": ["X"]},
           {"id": "X", "type": "debug", "z": "t", "g": "C", "x": 600, "y": 100, "wires": []}]
    next(n for n in fl if n["id"] == "T2")["wires"] = [["X"]]
    _gbox(fl, "C")
    r = await layout.decouple_groups(_client(fl), _Store(), settings_propose, flow="T", group="other")
    assert len(r["preview"]["added"]) == 2 and "S" not in r["preview"]["changed"]  # only T2 -> X crosses
    with pytest.raises(NRNotFoundError):
        await layout.decouple_groups(_client(fl), _Store(), settings_propose, flow="T", group="zzz")


async def test_decouple_nothing_to_do_errors(settings_propose):
    fl = _dec_flows()
    next(n for n in fl if n["id"] == "S")["wires"] = [[]]
    with pytest.raises(NRError, match="no wires between groups"):
        await layout.decouple_groups(_client(fl), _Store(), settings_propose, flow="T")


async def test_decouple_growth_repacks_not_refused(settings_auto):
    fl = _dec_flows()
    a = next(n for n in fl if n["id"] == "A")
    fl += [{"id": "H", "type": "group", "z": "t", "name": "Neigh", "nodes": ["n"],
            "x": a["x"] + a["w"] + 20, "y": a["y"], "w": 160, "h": 80},
           {"id": "n", "type": "debug", "name": "debug", "z": "t", "g": "H", "x": a["x"] + a["w"] + 100,
            "y": a["y"] + 40, "wires": []}]
    _gbox(fl, "H")
    c, r = await _decouple(fl, settings_auto)
    assert r["deployed"] is True, r
    assert not [f for f in geometry.lint(c._flows, "t") if f["code"] == "group-overlap"]


async def test_decouple_nested_siblings_growth_repacks(settings_auto):
    fl = [{"id": "t", "type": "tab", "label": "T"},
          {"id": "P", "type": "group", "z": "t", "name": "P", "nodes": ["A", "B"]},
          {"id": "A", "type": "group", "z": "t", "g": "P", "name": "A", "nodes": ["S"]},
          {"id": "B", "type": "group", "z": "t", "g": "P", "name": "B", "nodes": ["T1"]},
          {"id": "S", "type": "inject", "z": "t", "g": "A", "x": 200, "y": 100, "wires": [["T1"]]},
          {"id": "T1", "type": "debug", "z": "t", "g": "B", "x": 420, "y": 100, "wires": []}]
    for gid in ("A", "B", "P"):
        _gbox(fl, gid)
    c, r = await _decouple(fl, settings_auto)
    assert r["deployed"] is True, r  # link out/in grow A and B into each other: repack inside P, not refused
    assert geometry.new_findings(fl, c._flows) == []


async def test_arrange_refits_stale_box_first(settings_auto):
    fl = [{"id": "t", "type": "tab", "label": "T"}]
    for gid, x in (("X", 100), ("A", 700), ("C", 1500)):
        fl += [{"id": gid, "type": "group", "z": "t", "name": gid, "nodes": [gid + "1"]},
               {"id": gid + "1", "type": "debug", "z": "t", "g": gid, "x": x, "y": 100, "wires": []}]
        _gbox(fl, gid)
    fl.append({"id": "A2", "type": "debug", "z": "t", "g": "A", "x": 1000, "y": 100, "wires": []})
    next(n for n in fl if n["id"] == "A")["nodes"].append("A2")  # A's stored box is stale
    c = _client(fl)
    r = await layout.arrange_groups(c, _Store(), settings_auto, flow="T", order="current", columns=3, confirm=True)
    assert r["deployed"] is True, r
    assert not [f for f in geometry.lint(c._flows, "t") if f["code"] == "group-overlap"]


async def test_decouple_orphan_g_is_ignored(settings_auto):
    fl = _dec_flows()
    fl.append({"id": "O", "type": "inject", "z": "t", "g": "gone", "x": 500, "y": 100, "wires": [["T1"]]})
    c, r = await _decouple(fl, settings_auto)
    assert r["deployed"] is True
    assert next(n for n in c._flows if n["id"] == "O")["wires"] == [["T1"]]


async def test_tidy_orphan_group_growth_repacks(settings_auto):
    fl = _tidy_flows()
    g0 = next(n for n in fl if n["id"] == "G")
    fl += [{"id": "H", "type": "group", "z": "t", "g": "gone", "name": "Orph", "nodes": ["n"],
            "x": g0["x"] + g0["w"] + 20, "y": g0["y"], "w": 160, "h": 80},
           {"id": "n", "type": "debug", "name": "debug", "z": "t", "g": "H", "x": g0["x"] + g0["w"] + 100,
            "y": g0["y"] + 40, "wires": []}]
    _gbox(fl, "H")
    for n in fl:
        if n["id"] in ("a", "b", "c"):
            n["x"] = 100
    _gbox(fl, "G")
    c = _client(fl)
    r = await layout.tidy_layout(c, _Store(), settings_auto, flow="T", confirm=True)
    assert r["deployed"] is True, r
    assert not [f for f in geometry.lint(c._flows, "t") if f["code"] == "group-overlap"]


async def test_tidy_parent_group_tidies_children(settings_propose):
    fl = _tidy_flows()
    fl.append({"id": "P", "type": "group", "z": "t", "name": "Parent", "nodes": ["G"]})
    next(n for n in fl if n["id"] == "G")["g"] = "P"
    _gbox(fl, "P")
    r = await layout.tidy_layout(_client(fl), _Store(), settings_propose, flow="T", group="Parent")
    assert "x" in r["preview"]["changed"]["a"]


async def test_decouple_link_outs_at_same_y_do_not_stack(settings_auto):
    fl = [{"id": "t", "type": "tab", "label": "T"},
          {"id": "A", "type": "group", "z": "t", "name": "Src", "nodes": ["S1", "S2", "S3"]},
          {"id": "B", "type": "group", "z": "t", "name": "Dst", "nodes": ["T1", "T2", "T3"]}]
    for i in (1, 2, 3):
        fl.append({"id": f"S{i}", "type": "inject", "z": "t", "g": "A", "x": 100 + 200 * (i - 1),
                   "y": 100, "wires": [[f"T{i}"]]})
        fl.append({"id": f"T{i}", "type": "debug", "z": "t", "g": "B", "x": 100, "y": 400 + 80 * i, "wires": []})
    _gbox(fl, "A")
    _gbox(fl, "B")
    c, r = await _decouple(fl, settings_auto)
    assert r["deployed"] is True, r
    outs = [n for n in c._flows if n["type"] == "link out"]
    assert len({(n["x"], n["y"]) for n in outs}) == 3
    assert not [f for f in geometry.new_findings(fl, c._flows) if f["code"] == "node-overlap"]
    assert all(abs(n["y"] - 100) <= 3 * layout.ROW_H for n in outs)


async def test_decouple_link_out_avoids_ungrouped_node(settings_auto):
    fl = _dec_flows()
    fl.append({"id": "U", "type": "debug", "z": "t", "x": 100 + layout.COL_W, "y": 100, "wires": []})
    c, r = await _decouple(fl, settings_auto)
    assert r["deployed"] is True, r
    assert not [f for f in geometry.new_findings(fl, c._flows) if f["code"] == "node-overlap"]


async def test_decouple_link_out_clears_nested_subgroup(settings_auto):
    fl = [
        {"id": "T", "type": "tab"},
        {"id": "A", "type": "group", "z": "T", "nodes": ["S", "N"]},
        {"id": "N", "type": "group", "z": "T", "g": "A", "nodes": ["K1", "K2"]},
        {"id": "B", "type": "group", "z": "T", "nodes": ["T1"]},
        {"id": "S", "type": "inject", "z": "T", "g": "A", "x": 100, "y": 180, "wires": [["T1"]]},
        {"id": "K1", "type": "debug", "z": "T", "g": "N", "x": 300, "y": 100, "wires": []},
        {"id": "K2", "type": "debug", "z": "T", "g": "N", "x": 500, "y": 260, "wires": []},
        {"id": "T1", "type": "debug", "z": "T", "g": "B", "x": 100, "y": 600, "wires": []},
    ]
    for gid in ("N", "A", "B"):
        _gbox(fl, gid)
    c, r = await _decouple(fl, settings_auto)
    assert r["deployed"] is True, r
    assert geometry.new_findings(fl, c._flows) == []


# ---- canvas-safe writes: no rect may start left of / above the canvas origin ----
def _all_rects(flows, cid):
    return [r for n in flows if n.get("z") == cid and n.get("type") not in ("tab", "subflow")
            and (r := geometry.node_rect(n, {}))]


async def test_decouple_keeps_link_in_on_canvas(settings_auto):
    fl = _dec_flows()
    for n in fl:
        if n["id"] in ("T1", "T2"):
            n["x"] = 60
        if n["id"] == "S":
            n["x"] = 600
    for gid in ("A", "B"):
        _gbox(fl, gid)
    c, r = await _decouple(fl, settings_auto)
    assert r["deployed"] is True, r
    by_id = {n["id"]: n for n in c._flows}
    li = next(n for n in c._flows if n["type"] == "link in")
    assert li["x"] < by_id["T1"]["x"]
    assert all(rect[0] >= 0 and rect[1] >= 0 for rect in _all_rects(c._flows, "t"))


def test_place_new_group_box_stays_on_canvas():
    flows = [{"id": "tA", "type": "tab"}, _grp("g1", -41, 0, 400, 300)]  # an already clipped neighbour
    new = [{"id": "NG", "type": "group", "z": "tA", "name": "New", "nodes": ["i", "f", "d"]}] + _chain3(g="NG")
    out = layout.place_new(flows, new)
    by_id = {n["id"]: n for n in out}
    box = geometry.member_box(by_id, by_id["NG"])
    assert box[0] >= 0 and box[1] >= 0
    assert not _hit(box, _rect(flows[1]))


def test_pack_groups_stays_on_canvas():
    fl = [{"id": "t", "type": "tab", "label": "T"}]
    for i, x in enumerate((35, 135)):
        fl += [{"id": f"G{i}", "type": "group", "z": "t", "name": f"g{i}", "nodes": [f"n{i}"]},
               {"id": f"n{i}", "type": "debug", "name": "debug", "z": "t", "g": f"G{i}", "x": x, "y": 100 + i * 200, "wires": []}]
    out = layout.pack_groups(fl, "t")
    assert all(r[0] >= 0 and r[1] >= 0 for r in _all_rects(out, "t"))


def _tidied(fl):
    return [n for n in fl if n.get("z") == "t"]


async def _tidy_result(settings, fl):
    c = _client(fl)
    await layout.tidy_layout(c, _Store(), settings, flow="T", confirm=True)
    return c._flows


def _overlaps(flows):
    return [f for f in geometry.lint(flows, "t") if f["code"] == "node-overlap"]


async def test_tidy_wide_nodes_do_not_overlap(settings_auto):
    long = lambda ch: ch * 40
    fl = [{"id": "t", "type": "tab", "label": "T"},
          {"id": "G", "type": "group", "z": "t", "name": "Grp", "nodes": ["a", "b", "c"]},
          {"id": "a", "type": "function", "z": "t", "g": "G", "name": long("a"), "x": 100, "y": 100, "wires": [["b"]]},
          {"id": "b", "type": "function", "z": "t", "g": "G", "name": long("b"), "x": 110, "y": 100, "wires": [["c"]]},
          {"id": "c", "type": "function", "z": "t", "g": "G", "name": long("c"), "x": 120, "y": 100, "wires": []}]
    assert geometry.node_size(fl[2], {})[0] >= 250
    _gbox(fl, "G")
    out = await _tidy_result(settings_auto, fl)
    by = {n["id"]: n for n in out}
    assert by["a"]["x"] < by["b"]["x"] < by["c"]["x"]
    assert _overlaps(out) == []


async def test_tidy_tall_nodes_do_not_overlap(settings_auto):
    fl = [{"id": "t", "type": "tab", "label": "T"},
          {"id": "G", "type": "group", "z": "t", "name": "Grp", "nodes": ["s", "x1", "x2"]},
          {"id": "s", "type": "inject", "name": "inject", "z": "t", "g": "G", "x": 100, "y": 100, "wires": [["x1", "x2"]]},
          {"id": "x1", "type": "switch", "name": "switch", "z": "t", "g": "G", "outputs": 6, "x": 300, "y": 100,
           "wires": [[], [], [], [], [], []]},
          {"id": "x2", "type": "switch", "name": "switch", "z": "t", "g": "G", "outputs": 6, "x": 300, "y": 110,
           "wires": [[], [], [], [], [], []]}]
    _gbox(fl, "G")
    out = await _tidy_result(settings_auto, fl)
    assert _overlaps(out) == []


async def test_tidy_mixed_width_gap_is_standard(settings_auto):
    fl = [{"id": "t", "type": "tab", "label": "T"},
          {"id": "G", "type": "group", "z": "t", "name": "Grp", "nodes": ["a", "b"]},
          {"id": "a", "type": "function", "z": "t", "g": "G", "name": "w" * 40, "x": 100, "y": 100, "wires": [["b"]]},
          {"id": "b", "type": "inject", "name": "inject", "z": "t", "g": "G", "x": 400, "y": 100, "wires": []}]
    _gbox(fl, "G")
    out = await _tidy_result(settings_auto, fl)
    ra, rb = (geometry.node_rect(next(n for n in out if n["id"] == i), {}) for i in "ab")
    gap = layout.COL_GAP
    assert gap <= rb[0] - ra[2] < gap + geometry.GRID  # grid rounding adds less than one cell


async def test_tidy_half_cell_offset_keeps_columns_even(settings_auto):
    # group x = 34 (14 mod 20, as the editor draws it) puts 100 px nodes on half grid cells
    ids = ["a", "b", "c", "d"]
    fl = [{"id": "t", "type": "tab", "label": "T"},
          {"id": "G", "type": "group", "z": "t", "name": "Grp", "nodes": ids}]
    fl += [{"id": i, "type": "change", "z": "t", "g": "G", "name": "x", "x": 100 + 37 * k, "y": 100,
            "wires": [[ids[k + 1]]] if k < 3 else [[]]} for k, i in enumerate(ids)]
    _gbox(fl, "G")
    fl[1]["x"] = 34
    out = await _tidy_result(settings_auto, fl)
    xs = [next(n for n in out if n["id"] == i)["x"] for i in ids]
    assert [b - a for a, b in zip(xs, xs[1:])] == [geometry.NODE_W + layout.COL_GAP] * 3
    lefts = [geometry.node_rect(next(n for n in out if n["id"] == i), {})[0] for i in ids]
    assert all(v % geometry.GRID == 0 for v in lefts)  # left edges, not centres, are on the grid


def test_place_new_two_new_groups_keep_margin():
    # a block placed earlier in the same call is an obstacle with its group padding, so new groups keep MARGIN
    def chain(p, g):
        return [{"id": p + "i", "type": "inject", "z": "tA", "g": g, "wires": [[p + "d"]]},
                {"id": p + "d", "type": "debug", "z": "tA", "g": g, "wires": []}]
    new = ([{"id": "G1", "type": "group", "z": "tA", "nodes": ["ai", "ad"]},
            {"id": "G2", "type": "group", "z": "tA", "nodes": ["bi", "bd"]}] + chain("a", "G1") + chain("b", "G2"))
    flows = [{"id": "tA", "type": "tab"}, {"id": "x", "type": "debug", "z": "tA", "x": 300, "y": 100, "wires": []}]
    by = {n["id"]: n for n in flows + layout.place_new(flows, new)}
    b1, b2 = geometry.member_box(by, by["G1"]), geometry.member_box(by, by["G2"])
    gap = max(b2[0] - b1[2], b1[0] - b2[2], b2[1] - b1[3], b1[1] - b2[3])
    assert gap >= layout.MARGIN - geometry.GRID / 2


def test_place_new_long_names_do_not_overlap():
    new = [{"id": i, "type": "function", "z": "tA", "name": i * 40, "wires": [[n]] if n else [[]]}
           for i, n in (("a", "b"), ("b", "c"), ("c", None))]
    out = layout.place_new([{"id": "tA", "type": "tab"}], new)
    assert [f for f in geometry.lint(out, "tA") if f["code"] == "node-overlap"] == []


def _stack_grp(fl, gid, ids, x0, y0, name):
    fl.append({"id": gid, "type": "group", "z": "t", "name": name, "nodes": list(ids)})
    for i, nid in enumerate(ids):
        fl.append({"id": nid, "type": "debug", "name": "debug", "z": "t", "g": gid, "x": x0, "y": y0 + i * 80, "wires": []})
    _gbox(fl, gid)


def _codes(flows, code, ids):
    return [f for f in geometry.lint(flows, "t") if f["code"] == code and set(f["ids"]) <= set(ids)]


async def test_tidy_stray_step_leaves_neighbour_members(settings_auto):
    fl = _tidy_flows()
    _stack_grp(fl, "H", ["h1", "h2", "h3"], 260, 100, "Neigh")  # H's box sits inside the grown G
    g = next(n for n in fl if n["id"] == "G")
    g["nodes"] = ["c", "b", "a"]
    c = _client(fl)
    await layout.tidy_layout(c, _Store(), settings_auto, flow="T", confirm=True)
    got = {n["id"]: n for n in c._flows}
    assert all(got[i]["g"] == "H" for i in ("h1", "h2", "h3"))
    assert not _codes(c._flows, "node-overlap", ("h1", "h2", "h3"))
    assert len({(got[i]["x"], got[i]["y"]) for i in ("h1", "h2", "h3")}) == 3


async def test_tidy_strays_do_not_overlap_each_other(settings_auto):
    fl = _tidy_flows()
    fl += [{"id": "s1", "type": "debug", "z": "t", "x": 200, "y": 100, "wires": []},
           {"id": "s2", "type": "debug", "z": "t", "x": 200, "y": 100, "wires": []}]
    c = _client(fl)
    await layout.tidy_layout(c, _Store(), settings_auto, flow="T", confirm=True)
    assert not _codes(c._flows, "node-overlap", ("s1", "s2"))
    assert not [f for f in geometry.lint(c._flows, "t")
                if f["code"] == "stray-in-group" and set(f["ids"]) & set(("s1", "s2"))]  # ids include the group


async def test_tidy_strays_settle_against_settled_strays_only(settings_auto):
    fl = _tidy_flows()
    fl += [{"id": f"s{i}", "type": "debug", "z": "t", "x": 100 + 100 * i, "y": 100, "wires": []}
           for i in (1, 2, 3)]
    c = _client(fl)
    await layout.tidy_layout(c, _Store(), settings_auto, flow="T", confirm=True)
    got = {n["id"]: n for n in c._flows}
    assert not _codes(c._flows, "node-overlap", ("s1", "s2", "s3"))
    assert not [f for f in geometry.lint(c._flows, "t")
                if f["code"] == "stray-in-group" and set(f["ids"]) & set(("s1", "s2", "s3"))]  # ids include the group
    assert got["s1"]["y"] == got["s3"]["y"] < got["s2"]["y"]  # two rows, not three


async def test_tidy_stray_avoids_node_below_group_stays_near(settings_auto):
    fl = _tidy_flows()
    fl.append({"id": "s", "type": "debug", "z": "t", "x": 200, "y": 100, "wires": []})
    probe = _client([dict(n) for n in fl])
    await layout.tidy_layout(probe, _Store(), settings_auto, flow="T", confirm=True)
    spot = next(n for n in probe._flows if n["id"] == "s")  # default landing spot
    fl.append({"id": "o", "type": "debug", "z": "t", "x": spot["x"], "y": spot["y"], "wires": []})
    c = _client(fl)
    await layout.tidy_layout(c, _Store(), settings_auto, flow="T", confirm=True)
    got = {n["id"]: n for n in c._flows}
    assert not _codes(c._flows, "node-overlap", ("s", "o"))
    assert got["s"]["y"] > got["G"]["y"] + got["G"]["h"]
    assert 0 <= got["s"]["y"] - spot["y"] <= 3 * layout.ROW_H


# ---- tidy: comments out of the columns, never widen a group ----
def _extent(by_id, ids):
    rs = [geometry.node_rect(by_id[i], {}) for i in ids]
    return min(r[0] for r in rs), max(r[2] for r in rs)


def _wide_comment_flows():
    fl = [{"id": "t", "type": "tab", "label": "T"},
          {"id": "G", "type": "group", "z": "t", "name": "Grp", "nodes": ["k", "a", "b", "c"]},
          {"id": "k", "type": "comment", "z": "t", "g": "G", "name": "x" * 280, "x": 400, "y": 60, "wires": []},
          {"id": "a", "type": "inject", "name": "inject", "z": "t", "g": "G", "x": 100, "y": 200, "wires": [["b"]]},
          {"id": "b", "type": "function", "z": "t", "g": "G", "name": "b", "x": 300, "y": 200, "wires": [["c"]]},
          {"id": "c", "type": "debug", "name": "debug", "z": "t", "g": "G", "x": 500, "y": 200, "wires": []}]
    _gbox(fl, "G")
    return fl


async def test_tidy_comment_stacks_above_block_without_widening(settings_auto):
    c = _client(_wide_comment_flows())
    await layout.tidy_layout(c, _Store(), settings_auto, flow="T", confirm=True)
    by_id = {n["id"]: n for n in c._flows}
    kw = geometry.node_size(by_id["k"], {})[0]
    assert kw > 1000
    chain_l, chain_r = _extent(by_id, ["a", "b", "c"])
    assert all(by_id["k"]["y"] < by_id[i]["y"] for i in "abc")
    assert abs(geometry.node_rect(by_id["k"], {})[0] - chain_l) <= geometry.GRID
    lo, hi = _extent(by_id, ["k", "a", "b", "c"])
    assert hi - lo == max(kw, chain_r - chain_l)



def _push_flows(extra=()):
    """G (grows wider on tidy) with neighbour H beside it, far group K, optional extra nodes."""
    fl = _tidy_flows()
    g0 = next(n for n in fl if n["id"] == "G")
    hx = layout._snap(g0["x"] + g0["w"] + 20)
    _stack_grp(fl, "H", ["h1"], hx + 80, layout._snap(g0["y"] + 40), "Neigh")
    _stack_grp(fl, "K", ["k1"], 2000, layout._snap(g0["y"] + 40), "Far")
    for n in fl:
        if n["id"] in ("a", "b", "c"):
            n["x"] = 100  # collapsed column: tidy spreads G wider, into H
    _gbox(fl, "G")
    return fl + list(extra)


def _by(c):
    return {n["id"]: n for n in c._flows}


async def test_tidy_growth_pushes_neighbour_down_only(settings_auto):
    fl = _push_flows()
    old = {n["id"]: n for n in fl}
    c = _client(fl)
    r = await layout.tidy_layout(c, _Store(), settings_auto, flow="T", confirm=True)
    assert r["deployed"] is True, r
    got = _by(c)
    assert not _codes(c._flows, "group-overlap", ("G", "H", "K"))
    assert got["H"]["y"] > old["H"]["y"] and abs(got["h1"]["x"] - old["h1"]["x"]) <= geometry.GRID // 2  # tidy re-snaps the left edge only
    assert got["h1"]["y"] - old["h1"]["y"] == got["H"]["y"] - old["H"]["y"]
    assert got["K"]["y"] == old["K"]["y"] and abs(got["K"]["x"] - old["K"]["x"]) <= geometry.GRID // 2
    assert got["k1"]["y"] == old["k1"]["y"]
    assert (got["H"]["y"] - old["H"]["y"]) % geometry.GRID == 0
    assert got["G"]["y"] < got["H"]["y"]



async def test_tidy_growth_leaves_a_side_neighbour_that_never_collided(settings_auto):
    # A grows into C below it; B sits beside A, nearer than GUTTER, before and after: only C moves
    fl = [{"id": "t", "type": "tab", "label": "T"}]
    for gid, members in (("A", [("a1", 200, 100), ("a2", 200, 140), ("a3", 200, 180)]),
                         ("B", [(f"b{i}", 390, y) for i, y in enumerate((100, 180, 260, 340))]),
                         ("C", [("c1", 200, 280)])):
        fl.append({"id": gid, "type": "group", "z": "t", "nodes": [m for m, _, _ in members]})
        fl += [{"id": m, "type": "function", "name": "function", "z": "t", "g": gid, "x": x, "y": y, "wires": [[]]} for m, x, y in members]
    for g in ("A", "B", "C"):
        _gbox(fl, g)
    assert not geometry.lint(fl, "t")
    old = {n["id"]: n for n in fl}
    c = _client(fl)
    await layout.tidy_layout(c, _Store(), settings_auto, flow="T", confirm=True)
    got = _by(c)
    assert got["C"]["y"] > old["C"]["y"]
    assert got["B"]["y"] == old["B"]["y"]

async def test_tidy_push_moves_ungrouped_node_below_only(settings_auto):
    fl = _push_flows()
    h = next(n for n in fl if n["id"] == "H")
    below = {"id": "ub", "type": "debug", "z": "t", "x": h["x"] + 80, "y": h["y"] + h["h"] + 60, "wires": []}
    away = {"id": "ua", "type": "debug", "z": "t", "x": 1500, "y": 900, "wires": []}
    fl += [below, away]
    old = {n["id"]: dict(n) for n in fl}
    c = _client(fl)
    r = await layout.tidy_layout(c, _Store(), settings_auto, flow="T", confirm=True)
    assert r["deployed"] is True, r
    got = _by(c)
    assert got["ub"]["y"] > old["ub"]["y"] and got["ub"]["x"] == old["ub"]["x"]
    assert (got["ua"]["x"], got["ua"]["y"]) == (old["ua"]["x"], old["ua"]["y"])
    assert not _codes(c._flows, "node-overlap", ("ub", "h1", "ua"))
    assert not _codes(c._flows, "stray-in-group", ("ub", "H", "G"))


async def test_tidy_push_leaves_preexisting_group_overlap(settings_auto):
    fl = _push_flows()
    _stack_grp(fl, "P1", ["p1"], 1000, 700, "P1")
    _stack_grp(fl, "P2", ["p2"], 1040, 740, "P2")  # overlaps P1 already in `before`
    old = {n["id"]: dict(n) for n in fl}
    assert _codes(fl, "group-overlap", ("P1", "P2"))
    c = _client(fl)
    r = await layout.tidy_layout(c, _Store(), settings_auto, flow="T", confirm=True)
    assert r["deployed"] is True, r
    got = _by(c)
    for i in ("P1", "P2", "p1", "p2"):  # the push moves nothing; only x changes: re-snap, then alignment (<= 2 cells)
        assert got[i]["y"] == old[i]["y"] and abs(got[i]["x"] - old[i]["x"]) <= 2 * geometry.GRID


def test_push_level_terminates_when_the_rect_cannot_move():
    # a box-less group's rect comes from `nodes`, but the push moves members by `g`; when they disagree
    # (hand-edited flow) the rect never moves, and the push must stop instead of looping forever
    import signal

    def boom(*_):
        raise TimeoutError("push-down did not terminate")
    flows = [{"id": "t", "type": "tab"},
             {"id": "G1", "type": "group", "z": "t", "nodes": [], "x": 0, "y": 0, "w": 400, "h": 200},
             {"id": "G2", "type": "group", "z": "t", "nodes": ["m"]},
             {"id": "m", "type": "debug", "z": "t", "x": 100, "y": 100, "wires": []}]
    old = signal.signal(signal.SIGALRM, boom)
    signal.alarm(5)
    try:
        layout._push_level([], flows, "t", None)
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)


async def test_tidy_push_leaves_preexisting_overlap_with_undersized_boxes(settings_auto):
    # stored boxes a few px smaller than member_box: tidy's refit grows them, which must not count as "deeper"
    fl = _push_flows()
    _stack_grp(fl, "P1", ["p1"], 1000, 700, "P1")
    _stack_grp(fl, "P2", ["p2"], 1040, 740, "P2")
    for n in fl:
        if n["id"] in ("P1", "P2"):
            n["w"] -= 2
            n["h"] -= 2
    old = {n["id"]: dict(n) for n in fl}
    c = _client(fl)
    r = await layout.tidy_layout(c, _Store(), settings_auto, flow="T", confirm=True)
    assert r["deployed"] is True, r
    got = _by(c)
    for i in ("P2", "p2"):
        assert got[i]["y"] == old[i]["y"]


async def test_tidy_nested_push_moves_ungrouped_node_below_parent(settings_auto):
    # A widens into its sibling B inside P; B is pushed down, P grows, and the free node u under P must follow
    fl = [{"id": "t", "type": "tab", "label": "T"},
          {"id": "P", "type": "group", "z": "t", "name": "P", "nodes": ["A", "B"]},
          {"id": "A", "type": "group", "z": "t", "g": "P", "name": "A", "nodes": ["a", "b", "c"]},
          {"id": "B", "type": "group", "z": "t", "g": "P", "name": "B", "nodes": ["d"]}]
    fl += [{"id": i, "type": "function", "name": "function", "z": "t", "g": "A", "x": 200, "y": 100 + 40 * k,
            "wires": [[nxt]] if nxt else [[]]} for k, (i, nxt) in enumerate((("a", "b"), ("b", "c"), ("c", None)))]
    fl += [{"id": "d", "type": "debug", "name": "debug", "z": "t", "g": "B", "x": 460, "y": 140, "wires": []}]
    for gid in ("A", "B", "P"):
        _gbox(fl, gid)
    p = next(n for n in fl if n["id"] == "P")
    fl.append({"id": "u", "type": "debug", "z": "t", "x": 300, "y": layout._snap(p["y"] + p["h"] + 60), "wires": []})
    old = {n["id"]: dict(n) for n in fl}
    c = _client(fl)
    r = await layout.tidy_layout(c, _Store(), settings_auto, flow="T", confirm=True)
    assert r["deployed"] is True, r
    got = _by(c)
    assert got["d"]["y"] > old["d"]["y"]  # B was pushed down inside P
    assert got["u"]["y"] > old["u"]["y"] and got["u"]["x"] == old["u"]["x"]
    assert not _codes(c._flows, "stray-in-group", ("P", "A", "B", "u"))


def _fn(i, name, z="t", g=None, wires=()):
    n = {"id": i, "type": "function", "z": z, "name": name, "wires": [list(wires)]}
    if g:
        n["g"] = g
    return n


def _ragged_column(z="t", g=None):
    src = {"id": "s", "type": "inject", "name": "inject", "z": z, "wires": [["m1", "m2", "m3"]]}
    if g:
        src["g"] = g
    return [src, _fn("m1", "x", z, g), _fn("m2", "a medium length name", z, g),
            _fn("m3", "a very very very long function node name indeed", z, g)]


def _assert_left_aligned(nodes):
    lefts = {geometry.node_rect(n, {})[0] for n in nodes}
    assert len(lefts) == 1 and lefts.pop() % geometry.GRID == 0
    assert len({geometry.node_size(n, {})[0] for n in nodes}) == 3  # widths really differ


async def test_tidy_column_is_left_aligned(settings_auto):
    ids = ["s", "m1", "m2", "m3"]
    fl = [{"id": "t", "type": "tab", "label": "T"},
          {"id": "G", "type": "group", "z": "t", "name": "Grp", "nodes": ids}]
    fl += _ragged_column(g="G")
    for k, n in enumerate(fl[2:]):
        n["x"], n["y"] = 100 + 13 * k, 100 + 7 * k
    _gbox(fl, "G")
    out = await _tidy_result(settings_auto, fl)
    _assert_left_aligned([n for n in out if n["id"] in ("m1", "m2", "m3")])


def test_place_new_column_is_left_aligned():
    out = layout.place_new([{"id": "tA", "type": "tab"}], _ragged_column("tA"))
    _assert_left_aligned([n for n in out if n["id"] in ("m1", "m2", "m3")])


def _xs_flows(xs):
    """One tab, one single-column group per entry of xs (node x), stacked far apart vertically."""
    fl = [{"id": "t", "type": "tab", "label": "T"}]
    for i, x in enumerate(xs):
        _stack_grp(fl, f"G{i}", [f"n{i}a", f"n{i}b"], x, 100 + i * 400, f"Grp{i}")
    return fl


def _gx(got, i):
    return got[f"G{i}"]["x"]


async def test_tidy_aligns_near_equal_group_left_edges(settings_auto):
    fl = _xs_flows([309, 309, 329])
    old = {n["id"]: n for n in fl}
    assert old["G2"]["x"] - old["G0"]["x"] == 20
    c = _client(fl)
    await layout.tidy_layout(c, _Store(), settings_auto, flow="T", confirm=True)
    got = _by(c)
    assert _gx(got, 0) == _gx(got, 1) == _gx(got, 2)
    assert abs(_gx(got, 0) - old["G0"]["x"]) <= geometry.GRID // 2
    for i in (0, 1, 2):
        for m in (f"n{i}a", f"n{i}b"):
            assert got[m]["x"] - got[f"G{i}"]["x"] == old[m]["x"] - old[f"G{i}"]["x"]
        assert got[f"G{i}"]["y"] == old[f"G{i}"]["y"]
    assert not _codes(c._flows, "group-overlap", {n["id"] for n in c._flows})
    assert not _codes(c._flows, "node-overlap", {n["id"] for n in c._flows})


async def test_tidy_aligns_group_boxes_not_node_bodies(settings_auto):
    fl = _xs_flows([309, 329])
    for n in fl:
        if n["id"] in ("n1a", "n1b"):
            n["type"] = "inject"  # left button: its group box reaches further left than the body
    _gbox(fl, "G1")
    c = _client(fl)
    await layout.tidy_layout(c, _Store(), settings_auto, flow="T", confirm=True)
    got = _by(c)
    assert _gx(got, 0) == _gx(got, 1)
    assert geometry.node_rect(got["n1a"], {})[0] - geometry.node_rect(got["n0a"], {})[0] == geometry.BUTTON_W


async def test_tidy_alignment_keeps_a_margin_to_the_canvas_edge(settings_auto):
    fl = _xs_flows([79, 79])  # boxes at x 2, left of the margin
    c = _client(fl)
    await layout.tidy_layout(c, _Store(), settings_auto, flow="T", confirm=True)
    got = _by(c)
    assert _gx(got, 0) == _gx(got, 1) >= layout.MARGIN
    assert all(geometry.node_rect(got[m], {})[0] % geometry.GRID == 0 for m in ("n0a", "n0b", "n1a", "n1b"))


async def test_tidy_alignment_keeps_a_margin_to_the_top_edge(settings_auto):
    fl = _xs_flows([109, 109])
    for n in fl:
        if n["id"] in ("G0", "n0a", "n0b"):
            n["y"] -= 60  # G0 box at the top edge (y -1 for a box made around a node at y 40)
    assert {n["id"]: n for n in fl}["G0"]["y"] < 0
    c = _client(fl)
    await layout.tidy_layout(c, _Store(), settings_auto, flow="T", confirm=True)
    got = _by(c)
    assert got["G0"]["y"] >= layout.MARGIN
    assert all(got[m]["y"] % geometry.GRID == 0 for m in ("n0a", "n0b"))
    assert not _codes(c._flows, "group-overlap", {n["id"] for n in c._flows})


async def test_tidy_alignment_ignores_a_node_of_a_missing_group(settings_auto):
    fl = _xs_flows([109, 129])
    fl.append({"id": "orphan", "type": "debug", "z": "t", "g": "missing", "x": 900, "y": 100, "wires": []})
    c = _client(fl)
    await layout.tidy_layout(c, _Store(), settings_auto, flow="T", confirm=True)
    got = _by(c)
    assert _gx(got, 0) == _gx(got, 1)


async def test_tidy_alignment_leaves_a_far_group(settings_auto):
    fl = _xs_flows([109, 129, 309])
    old = {n["id"]: n for n in fl}
    c = _client(fl)
    await layout.tidy_layout(c, _Store(), settings_auto, flow="T", confirm=True)
    got = _by(c)
    assert _gx(got, 0) == _gx(got, 1)  # the near pair aligns; tidy itself re-snaps by < GRID/2
    assert abs(_gx(got, 2) - old["G2"]["x"]) <= geometry.GRID // 2


async def test_tidy_single_group_does_not_align_others(settings_auto):
    fl = _xs_flows([109, 109, 129])
    old = {n["id"]: n for n in fl}
    c = _client(fl)
    await layout.tidy_layout(c, _Store(), settings_auto, flow="T", group="G0", confirm=True)
    assert _gx(_by(c), 2) == old["G2"]["x"]


async def test_tidy_alignment_keeps_nodes_on_the_grid_for_a_parent_and_a_leaf_group(settings_auto):
    # a parent box sits 6 px left of a leaf box (8 vs 14 mod 20): aligning the boxes exactly would move nodes off grid
    fl = [{"id": "t", "type": "tab", "label": "T"},
          {"id": "A", "type": "group", "z": "t", "nodes": ["a1", "a2"]},
          {"id": "P", "type": "group", "z": "t", "nodes": ["C"]},
          {"id": "C", "type": "group", "z": "t", "g": "P", "nodes": ["c1"]},
          {"id": "a1", "type": "function", "z": "t", "g": "A", "x": 200, "y": 100, "wires": [["a2"]]},
          {"id": "a2", "type": "function", "z": "t", "g": "A", "x": 400, "y": 100, "wires": []},
          {"id": "c1", "type": "function", "z": "t", "g": "C", "x": 200, "y": 400, "wires": []}]
    for g in ("A", "C", "P"):
        _gbox(fl, g)
    c = _client(fl)
    await layout.tidy_layout(c, _Store(), settings_auto, flow="T", confirm=True)
    got = _by(c)
    assert all(geometry.node_rect(got[m], {})[0] % geometry.GRID == 0 for m in ("a1", "a2", "c1"))


async def test_decouple_with_a_group_whose_nodes_is_null(settings_auto):
    fl = _dec_flows()
    next(n for n in fl if n["id"] == "A")["nodes"] = None  # members still carry g="A"
    c, r = await _decouple(fl, settings_auto)
    assert "error" not in r, r


async def test_second_tidy_is_noop(settings_propose, tmp_path):
    from nrha_mcp.backup import BackupStore
    c, st = FakeNRClient(flows=_tidy_flows()), BackupStore(str(tmp_path))
    assert (await layout.tidy_layout(c, st, settings_propose, flow="T", confirm=True))["deployed"] is True
    r = await layout.tidy_layout(c, st, settings_propose, flow="T", confirm=True)
    assert r["deployed"] is False and r["changed"] is False and len(c.post_calls) == 1
    assert "skipped_nested_parents" in r
    assert len(list(tmp_path.glob("*.json"))) == 1


def _unmeasured_flows():
    """Group U has an unnamed server-state-changed member (editor width unknown); group N is fully named."""
    fl = [{"id": "t", "type": "tab", "label": "T"}]
    fl += [{"id": "U", "type": "group", "z": "t", "name": "U", "nodes": ["u1", "u2"]},
           {"id": "u1", "type": "server-state-changed", "z": "t", "g": "U", "x": 500, "y": 100, "wires": [["u2"]]},
           {"id": "u2", "type": "function", "name": "f", "z": "t", "g": "U", "x": 300, "y": 100, "wires": []}]
    _gbox(fl, "U")
    _stack_grp(fl, "N", ["n1", "n2"], 800, 100, "N")
    for n in fl:
        if n["id"] in ("n1", "n2"):
            n["wires"] = [["n2"]] if n["id"] == "n1" else []
            n["x"] = 800 + (n["id"] == "n2") * 17
    _gbox(fl, "N")
    return fl


async def test_tidy_skips_group_with_unmeasured_member(settings_auto):
    fl = _unmeasured_flows()
    for n in fl:
        if n["id"] == "U":
            n["w"] += 120  # the editor's real label is wider than the server's estimate
    old = {n["id"]: dict(n) for n in fl}
    c = _client(fl)
    r = await layout.tidy_layout(c, _Store(), settings_auto, flow="T", confirm=True)
    got = _by(c)
    assert r["skipped_unmeasured"] == ["U"]
    for i in ("U", "u1", "u2"):
        assert {k: got[i][k] for k in ("x", "y")} == {k: old[i][k] for k in ("x", "y")}
    assert (got["U"]["w"], got["U"]["h"]) == (old["U"]["w"], old["U"]["h"])
    assert got["n2"]["x"] != old["n2"]["x"] or got["n2"]["y"] != old["n2"]["y"]  # the named group is tidied


async def test_tidy_one_unmeasured_group_is_a_noop(settings_auto):
    c = _client(_unmeasured_flows())
    r = await layout.tidy_layout(c, _Store(), settings_auto, flow="T", group="U", confirm=True)
    assert r["skipped_unmeasured"] == ["U"] and r["deployed"] is False and r["changed"] is False


async def test_tidy_unnamed_subflow_instance_with_definition_is_measured(settings_auto):
    fl = [{"id": "t", "type": "tab", "label": "T"},
          {"id": "sf", "type": "subflow", "name": "Helper", "in": [{}], "out": [{}]},
          {"id": "G", "type": "group", "z": "t", "name": "G", "nodes": ["i", "b"]},
          {"id": "i", "type": "subflow:sf", "z": "t", "g": "G", "x": 300, "y": 100, "wires": [["b"]]},
          {"id": "b", "type": "function", "name": "b", "z": "t", "g": "G", "x": 100, "y": 100, "wires": []}]
    _gbox(fl, "G")
    r = await layout.tidy_layout(_client(fl), _Store(), settings_auto, flow="T", confirm=True)
    assert r["skipped_unmeasured"] == []


async def test_unmeasured_group_moves_whole_with_alignment(settings_auto):
    fl = _unmeasured_flows()
    for n in fl:  # U sits left of the canvas margin: alignment shifts it whole
        if n["id"] in ("U", "u1", "u2"):
            n["x"] -= 400
        if n["id"] == "U":
            n["w"] += 120  # the editor's real label is wider than the server's estimate
    old = {n["id"]: dict(n) for n in fl}
    c = _client(fl)
    await layout.tidy_layout(c, _Store(), settings_auto, flow="T", confirm=True)
    got = _by(c)
    d = got["U"]["x"] - old["U"]["x"]
    assert d > 0
    assert (got["U"]["w"], got["U"]["h"]) == (old["U"]["w"], old["U"]["h"])
    assert all(got[i]["x"] - old[i]["x"] == d and got[i]["y"] == old[i]["y"] for i in ("u1", "u2"))


async def test_layout_check_lists_estimated_width():
    fl = _unmeasured_flows() + [{"id": "cfg", "type": "mqtt-broker"}]
    res = await layout.layout_check(FakeNRClient(flows=fl), "T")
    assert res["containers"][0]["estimated_width"] == ["u1"]


# ---- D2: one band per wire-connected component ----

def _two_chains(z="t", g=None):
    """A1 -> A2 -> {A3, A4} (fan-out) and B1 -> B2 -> B3, named, in input order A then B."""
    spec = {"A1": ["A2"], "A2": ["A3", "A4"], "A3": [], "A4": [], "B1": ["B2"], "B2": ["B3"], "B3": []}
    ns = [{"id": i, "type": "function", "name": i, "z": z, "wires": [w]} for i, w in spec.items()]
    for n in ns:
        if g:
            n["g"] = g
    return ns


def _assert_bands(by_id):
    a = [by_id[i] for i in ("A1", "A2", "A3", "A4")]
    b = [by_id[i] for i in ("B1", "B2", "B3")]
    assert min(n["y"] for n in b) > max(n["y"] for n in a)  # no y interleave between the chains
    assert by_id["A1"]["x"] == by_id["B1"]["x"] and by_id["A2"]["x"] == by_id["B2"]["x"]  # columns aligned
    assert by_id["A3"]["x"] == by_id["B3"]["x"]


async def test_tidy_parallel_chains_keep_one_band_each(settings_auto):
    fl = [{"id": "t", "type": "tab", "label": "T"},
          {"id": "G", "type": "group", "z": "t", "name": "Grp", "nodes": [], "x": 100, "y": 100, "w": 10, "h": 10}]
    ns = _two_chains(g="G")
    for k, n in enumerate(ns):  # interleaved start: rows of A and B alternate
        n["x"], n["y"] = 200, 100 + 40 * k
    fl += ns
    fl[1]["nodes"] = [n["id"] for n in ns]
    _gbox(fl, "G")
    c = _client(fl)
    await layout.tidy_layout(c, _Store(), settings_auto, flow="T", confirm=True)
    _assert_bands({n["id"]: n for n in c._flows})


def test_place_new_parallel_chains_keep_one_band_each():
    out = layout.place_new([{"id": "t", "type": "tab"}], _two_chains())
    _assert_bands({n["id"]: n for n in out})


def test_relative_positions_single_chain_unchanged():
    ns = _chain3()
    pos = layout._relative_positions(ns, {n["id"]: n for n in ns})
    assert len({y for _, y in pos.values()}) == 1 and pos["i"][1] == 0
    assert pos["i"][0] < pos["f"][0] < pos["d"][0]


async def test_tidy_moves_ungrouped_chain_as_one(settings_auto):
    fl = [{"id": "t", "type": "tab", "label": "T"},
          {"id": "G", "type": "group", "z": "t", "name": "Grp", "nodes": ["a", "b", "c"], "x": 100, "y": 100,
           "w": 10, "h": 10}]
    for i, nxt in (("a", "b"), ("b", "c"), ("c", None)):  # collapsed on one spot: tidy widens the group
        fl.append({"id": i, "type": "function", "name": i, "z": "t", "g": "G", "x": 200, "y": 100,
                   "wires": [[nxt] if nxt else []]})
    ids = [f"u{k}" for k in range(5)]
    for k, i in enumerate(ids):  # the group grows over the first nodes of this chain only
        fl.append({"id": i, "type": "function", "name": i, "z": "t", "x": 480 + 180 * k, "y": 100,
                   "wires": [[ids[k + 1]] if k < 4 else []]})
    _gbox(fl, "G")
    before = {n["id"]: dict(n) for n in fl}
    c = _client(fl)
    await layout.tidy_layout(c, _Store(), settings_auto, flow="T", confirm=True)
    got = {n["id"]: n for n in c._flows}
    d = {(got[i]["x"] - before[i]["x"], got[i]["y"] - before[i]["y"]) for i in ids}
    assert len(d) == 1 and next(iter(d))[1] > 0  # one shift for the whole chain, and it moved
    assert not [f for f in geometry.lint(c._flows, "t") if f["code"] in ("stray-in-group", "node-overlap")]


def _rel(ns):
    return layout._relative_positions(ns, {n["id"]: n for n in ns})


def _left(p, ns, i):
    return p[i][0] - geometry.node_size(next(n for n in ns if n["id"] == i), {})[0] // 2


def _col_step(n):  # distance from a column's left edge to the next one when `n` is its widest node
    return geometry.GRID * math.ceil((geometry.node_size(n, {})[0] + layout.COL_GAP) / geometry.GRID)


def _sink_nodes(extra_wires=None):
    """a -> b -> c, a -> s (wide sink, row 1); `extra_wires` adds wires to the named nodes."""
    w = {"a": ["b", "s"], "b": ["c"], "s": None, "c": None, **(extra_wires or {})}
    return [{"id": i, "type": "change", "name": "w" * 40 if i == "s" else "x", "z": "t",
             "wires": [t] if t else []} for i, t in w.items()]


def test_sink_with_free_rows_does_not_widen_its_column():
    p = _rel(_sink_nodes())
    assert p["b"][1] == p["c"][1] < p["s"][1]  # s sits below the b -> c row
    assert p["c"][0] - p["b"][0] == geometry.NODE_W + layout.COL_GAP  # s overhangs: the b -> c gap stays the normal column gap


def test_sink_widens_its_column_when_a_later_node_shares_its_rows():
    # d (col 2) is fed by b above and m below, so it sits at their mean: s's row
    ns = _sink_nodes({"a": ["b", "s", "m"], "b": ["c", "d"], "m": ["d"], "d": None})
    p = _rel(ns)
    s = ns[2]
    assert p["d"][1] == p["s"][1]
    assert _left(p, ns, "d") - _left(p, ns, "s") == _col_step(s)


def test_sink_widens_its_column_when_a_back_edge_wire_covers_its_rows():
    # e -> {g, a, a2, s}; a, a2, g -> b -> c -> g (c -> g is a back edge). b sits at the mean of a, a2, g,
    # above s's rows, so the wire g (col 1) -> b (col 2) spans s's row although no node right of s sits on it.
    ns = [{"id": i, "type": "change", "name": "w" * 40 if i == "s" else "x", "z": "t", "wires": [t]}
          for i, t in (("e", ["g", "a", "a2", "s"]), ("a", ["b"]), ("a2", ["b"]), ("s", []),
                       ("g", ["b"]), ("b", ["c"]), ("c", ["g"]))]
    assert layout.columns(ns) == {"e": 0, "a": 1, "a2": 1, "s": 1, "g": 1, "b": 2, "c": 3}
    p = _rel(ns)
    assert abs(p["b"][1] - p["s"][1]) > geometry.NODE_H  # no node of col 2 touches s's rows
    assert _left(p, ns, "b") - _left(p, ns, "s") == _col_step(ns[3])



def _wired(*spec):  # (id, port0 targets, port1 targets, ...) -> change nodes
    return [{"id": i, "type": "change", "name": i, "z": "t", "wires": [list(p) for p in ports]}
            for i, *ports in spec]


def _ys(ns):
    return {i: xy[1] for i, xy in _rel(ns).items()}


def test_column_skipping_wire_stays_straight_and_node_sits_one_lane_step_off():
    assert _ys(_wired(("s", ["m", "t"]), ("m", ["t"]), ("t",))) == {"s": 0, "m": 40, "t": 0}


def test_node_fed_from_the_upper_port_sits_above_the_lane():
    assert _ys(_wired(("s", ["m"], ["t"]), ("m", ["t"]), ("t",))) == {"s": 0, "m": -40, "t": 0}


def test_fan_out_is_centred_on_its_port():
    assert _ys(_wired(("a", ["b", "c"]), ("b",), ("c",))) == {"a": 0, "b": -40, "c": 40}


def test_fan_in_target_sits_at_the_mean_of_its_sources():
    ys = _ys(_wired(("a", ["t"]), ("b", ["t"]), ("c", ["t"]), ("t",)))
    assert ys["t"] == (ys["a"] + ys["b"] + ys["c"]) / 3 == layout.ROW_H


def test_column_neighbours_sit_one_row_step_apart():
    ns = _wired(("s", ["m"], ["t"], ["k1", "k2"]), ("m", ["t"]), ("t",), ("k1",), ("k2",))
    assert _ys(ns) == {"s": 0, "m": -40, "t": 0, "k1": 40, "k2": 100}


def _two_bands(type_c):  # a (wide change) -> b over c (narrow, type_c) -> d
    ns = _wired(("a", ["b"]), ("b",), ("c", ["d"]), ("d",))
    ns[0]["name"], ns[2]["type"] = "w" * 40, type_c
    return ns, _rel(ns)


def test_a_band_of_another_shape_does_not_widen_the_columns():
    ns, p = _two_bands("function")
    assert _left(p, ns, "d") - _left(p, ns, "c") == _col_step(ns[2])
    assert _left(p, ns, "b") - _left(p, ns, "a") == _col_step(ns[0])


def test_bands_of_one_shape_share_column_edges():
    ns, p = _two_bands("change")
    assert _left(p, ns, "d") == _left(p, ns, "b") == _col_step(ns[0])


def test_bands_with_more_nodes_of_one_kind_in_a_column_share_column_edges():
    ns = _wired(("a", ["b"]), ("a2", ["b"]), ("b",), ("c", ["d"]), ("d",))
    ns[3]["name"] = "w" * 40
    p = _rel(ns)
    assert _left(p, ns, "b") == _left(p, ns, "d") == _col_step(ns[3])


def test_bands_are_stacked_with_the_band_gap():
    assert _ys(_wired(("a", ["b"]), ("b",), ("c", ["d"]), ("d",)))["c"] == 80


def test_sink_one_lane_step_off_a_skipping_wire_does_not_widen_its_column():
    # s: port 0 -> m, port 1 -> t (skips column 1), port 2 -> k (wide sink). t sits on the lane, k one lane
    # step below it: 10 px between their edges, no shared rows, so k overhangs (UTA Thermostats, 2026-11-30)
    ns = _wired(("s", ["m"], ["t"], ["k"]), ("m", ["t"]), ("k",), ("t", ["u"]), ("u",))
    ns[2]["name"] = "w" * 40
    p = _rel(ns)
    assert (p["m"][1], p["t"][1], p["k"][1]) == (-40, 0, 40)
    assert _left(p, ns, "t") - _left(p, ns, "m") == _col_step(ns[1])


async def test_tidy_stray_chain_stays_just_below_its_group_and_pushes_the_groups_below(settings_auto):
    fl = _tidy_flows()  # G: one row of three
    _stack_grp(fl, "G2", ["g2a"], 100, 200, "Below")
    _stack_grp(fl, "G3", ["g3a"], 100, 500, "Last")
    fl += [{"id": f"s{i}", "type": "debug", "z": "t", "x": 100 + 100 * i, "y": 100, "wires": [[f"s{i + 1}"]] if i < 3 else []}
           for i in (1, 2, 3)]  # an ungrouped chain lying inside G's box
    old = {n["id"]: dict(n) for n in fl}
    c = _client(fl)
    await layout.tidy_layout(c, _Store(), settings_auto, flow="T", confirm=True)
    got = _by(c)
    g, g2, g3 = ((got[i]["x"], got[i]["y"], got[i]["x"] + got[i]["w"], got[i]["y"] + got[i]["h"])
                 for i in ("G", "G2", "G3"))
    chain = [_rect(got[i]) for i in ("s1", "s2", "s3")]
    top, bottom = min(r[1] for r in chain), max(r[3] for r in chain)
    assert g[3] <= top and top - g[3] <= 2 * layout.MARGIN  # just below G, not below the last group
    assert bottom <= g2[1] <= g3[1] and g2[1] > old["G2"]["y"]  # the groups below made room
    assert got["s1"]["x"] < got["s2"]["x"] < got["s3"]["x"] or got["s1"]["y"] < got["s2"]["y"] < got["s3"]["y"]
    assert not _codes(c._flows, "node-overlap", ("s1", "s2", "s3"))


async def test_tidy_one_group_leaves_other_groups_unchanged(settings_auto):
    # B holds an unnamed HA node: the editor drew its box 60 px narrower than the type-based estimate;
    # C sits 50 px right of B's stored box. Tidy of A alone must leave B and C as they are.
    fl = [{"id": "t", "type": "tab", "label": "T"},
          {"id": "A", "type": "group", "z": "t", "name": "A", "nodes": ["a1", "a2"]},
          {"id": "a1", "type": "inject", "name": "a1", "z": "t", "g": "A", "x": 150, "y": 640, "wires": [["a2"]]},
          {"id": "a2", "type": "debug", "name": "a2", "z": "t", "g": "A", "x": 150, "y": 640, "wires": []},
          {"id": "B", "type": "group", "z": "t", "name": "B", "nodes": ["b1"]},
          {"id": "b1", "type": "server-state-changed", "z": "t", "g": "B", "x": 200, "y": 100, "wires": [[]]},
          {"id": "C", "type": "group", "z": "t", "name": "C", "nodes": ["c1"]},
          {"id": "c1", "type": "debug", "name": "c1", "z": "t", "g": "C", "x": 0, "y": 100, "wires": []}]
    by = {n["id"]: n for n in fl}
    for gid in "AB":
        _gbox(fl, gid)
    by["B"]["w"] -= 60
    by["c1"]["x"] = by["B"]["x"] + by["B"]["w"] + 50 + 91  # C's box 50 px right of B's stored box
    _gbox(fl, "C")
    c = _client(fl)
    await layout.tidy_layout(c, _Store(), settings_auto, flow="T", group="A", confirm=True)
    got = _by(c)
    for i in ("B", "b1", "C", "c1"):
        assert got[i] == by[i], i


async def test_tidy_growth_moves_a_side_neighbour_right_to_gutter(settings_auto):
    # A widens towards C beside it and ends nearer than GUTTER, without overlap: C keeps its row and
    # moves right to GUTTER (it never jumps below A, 2026-11-30; the gap holds on both axes, 2026-12-01)
    fl = [{"id": "t", "type": "tab", "label": "T"},
          {"id": "A", "type": "group", "z": "t", "nodes": ["a1", "a2"]},
          {"id": "a1", "type": "inject", "name": "a1", "z": "t", "g": "A", "x": 100, "y": 100, "wires": [["a2"]]},
          {"id": "a2", "type": "debug", "name": "a2", "z": "t", "g": "A", "x": 220, "y": 100, "wires": []},
          {"id": "C", "type": "group", "z": "t", "nodes": ["c1"]},
          {"id": "c1", "type": "debug", "name": "c1", "z": "t", "g": "C", "x": 500, "y": 100, "wires": []}]
    _gbox(fl, "A"); _gbox(fl, "C")
    old = {n["id"]: dict(n) for n in fl}
    c = FakeNRClient(flows=fl)
    await layout.tidy_layout(c, _Store(), settings_auto, flow="T", group="A", confirm=True)
    got = _by(c)
    assert old["C"]["x"] - (got["A"]["x"] + got["A"]["w"]) < layout.GUTTER  # the fixture brings A within GUTTER of C
    assert got["C"]["x"] - (got["A"]["x"] + got["A"]["w"]) >= layout.GUTTER
    assert got["C"]["y"] == old["C"]["y"]


async def test_tidy_growth_pushes_a_neighbour_below_within_gutter(settings_auto):
    # A gets taller and ends nearer than GUTTER above C, without overlap: C moves down to GUTTER
    fl = [{"id": "t", "type": "tab", "label": "T"},
          {"id": "A", "type": "group", "z": "t", "nodes": ["a1", "a2", "a3"]},
          {"id": "a1", "type": "inject", "name": "a1", "z": "t", "g": "A", "x": 100, "y": 100, "wires": [["a2", "a3"]]},
          {"id": "a2", "type": "debug", "name": "a2", "z": "t", "g": "A", "x": 300, "y": 100, "wires": []},
          {"id": "a3", "type": "debug", "name": "a3", "z": "t", "g": "A", "x": 300, "y": 100, "wires": []},
          {"id": "C", "type": "group", "z": "t", "nodes": ["c1"]},
          {"id": "c1", "type": "debug", "name": "c1", "z": "t", "g": "C", "x": 200, "y": 0, "wires": []}]
    _gbox(fl, "A")
    by = {n["id"]: n for n in fl}
    by["c1"]["y"] = by["A"]["y"] + by["A"]["h"] + 90  # C below A, well apart before tidy
    _gbox(fl, "C")
    c = FakeNRClient(flows=fl)
    await layout.tidy_layout(c, _Store(), settings_auto, flow="T", group="A", confirm=True)
    got = _by(c)
    assert got["C"]["y"] - (got["A"]["y"] + got["A"]["h"]) >= layout.GUTTER


async def test_tidy_node_with_missing_group_moves_as_ungrouped(settings_auto):
    # G grows downwards over d, whose `g` points to a group that does not exist (the editor drops such a `g`)
    fl = [{"id": "t", "type": "tab", "label": "T"},
          {"id": "G", "type": "group", "z": "t", "name": "G", "nodes": ["a", "b", "c"]}]
    fl += [{"id": i, "type": "inject", "name": i, "z": "t", "g": "G", "x": 100, "y": 100, "wires": [[]]} for i in "abc"]
    fl += [{"id": "d", "type": "debug", "name": "d", "z": "t", "g": "GONE", "x": 90, "y": 180, "wires": []}]
    _gbox(fl, "G")
    c = _client(fl)
    await layout.tidy_layout(c, _Store(), settings_auto, flow="T", confirm=True)
    got = _by(c)
    assert not [f for f in geometry.lint(c._flows, "t") if "d" in f["ids"]]
    assert not geometry._overlap(geometry.node_rect(got["d"], got),
                                 (got["G"]["x"], got["G"]["y"], got["G"]["x"] + got["G"]["w"], got["G"]["y"] + got["G"]["h"]))


# ---- D7: a pair already under the gutter must not lose a whole grid cell ----

def _stacked_38(a_ys, lift_to=None):
    """Groups A above B, B's box top exactly 38 px below A's (a pre-existing sub-gutter gap)."""
    fl = [{"id": "t", "type": "tab", "label": "T"},
          {"id": "A", "type": "group", "z": "t", "name": "A", "nodes": [f"a{i}" for i in range(len(a_ys))]},
          {"id": "B", "type": "group", "z": "t", "name": "B", "nodes": ["b0"]}]
    fl += [{"id": f"a{i}", "type": "function", "name": "f", "z": "t", "g": "A", "x": 200, "y": y, "wires": [[]]}
           for i, y in enumerate(a_ys)]
    fl += [{"id": "b0", "type": "function", "name": "f", "z": "t", "g": "B", "x": 200, "y": 0, "wires": [[]]}]
    by_id = {n["id"]: n for n in fl}
    ra = geometry.member_box(by_id, by_id["A"])
    by_id["A"].update(x=ra[0], y=ra[1], w=ra[2] - ra[0], h=ra[3] - ra[1])
    by_id["b0"]["y"] = 20 * round((ra[3] + 38 + geometry.GROUP_PAD + geometry.NODE_H / 2) / 20)
    rb = geometry.member_box(by_id, by_id["B"])
    by_id["B"].update(x=rb[0], y=ra[3] + 38, w=rb[2] - rb[0], h=rb[3] - ra[3] - 38)
    if lift_to is not None:
        dy = lift_to - by_id["A"]["y"]
        for n in fl:
            if n.get("id") in ("A", "a0", "B", "b0"):
                n["y"] += dy
    return fl


def _gap(fl):
    by = {n["id"]: n for n in fl}
    return by["B"]["y"] - by["A"]["y"] - by["A"]["h"]


async def test_tidy_top_edge_move_keeps_gutter_to_group_below(settings_auto):
    fl = _stacked_38([100], lift_to=39)
    assert _gap(fl) == 38
    got = await _tidy_result(settings_auto, fl)
    assert {n["id"]: n for n in got}["A"]["y"] >= layout.MARGIN
    assert _gap(got) >= layout.GUTTER


async def test_tidy_growth_by_one_cell_keeps_gutter_to_group_below(settings_auto):
    fl = _stacked_38([100, 160])
    assert _gap(fl) == 38
    assert _gap(await _tidy_result(settings_auto, fl)) >= layout.GUTTER
