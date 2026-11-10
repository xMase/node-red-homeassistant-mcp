# tests/test_layout.py
from nrha_mcp import geometry, layout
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


# ---- automatic placement ----
def _rect(n):
    return geometry.node_rect(n)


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


def test_place_new_left_to_right():
    out = layout.place_new([{"id": "tA", "type": "tab"}], _chain3())
    xs = [n["x"] for n in out]
    assert xs == sorted(set(xs)) and len({n["y"] for n in out}) == 1
    assert all(n["x"] % 20 == 0 and n["y"] % 20 == 0 for n in out)


def test_place_new_keeps_given_coords():
    new = _chain3()
    new[1].update(x=500, y=300)
    out = layout.place_new([{"id": "tA", "type": "tab"}], new)
    assert (out[1]["x"], out[1]["y"]) == (500, 300)
    assert "x" in out[0] and "x" not in new[0]


def _grp(gid, x, y, w, h, z="tA", nodes=()):
    return {"id": gid, "type": "group", "z": z, "x": x, "y": y, "w": w, "h": h, "nodes": list(nodes)}


def test_place_new_avoids_existing_groups():
    flows = [{"id": "tA", "type": "tab"}, _grp("g1", 100, 100, 400, 300), _grp("g2", 560, 100, 300, 200)]
    out = layout.place_new(flows, _chain3())
    for n in out:
        assert not any(_hit(_rect(n), _rect(g)) for g in flows[1:])


def test_place_new_prefers_ratio_not_tall_column():
    flows = [{"id": "tA", "type": "tab"}, _grp("g1", 100, 100, 300, 400)]
    out = layout.place_new(flows, _chain3())
    assert all(_rect(n)[0] >= 400 for n in out)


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
