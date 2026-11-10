import copy
import json
from pathlib import Path

from nrha_mcp.geometry import groups_to_refit, node_size, refit

FIXTURE = Path(__file__).parent / "fixtures" / "editor_geometry.json"


def _flows():
    return json.loads(FIXTURE.read_text())["flows"]


def _gid(flows, name):
    return next(n["id"] for n in flows if n.get("type") == "group" and n.get("name") == name)


def test_node_size_hidden_label_link():
    assert node_size({"type": "link out", "wires": []}) == (30, 30)


def test_node_size_multi_output():
    assert node_size({"type": "switch", "name": "sw", "outputs": 3, "wires": [[], [], []]})[1] == 45


def test_node_size_min_width():
    assert node_size({"type": "function", "name": "a", "wires": [[]]})[0] == 100


def test_node_size_matches_fixture_long():
    n = next(n for n in _flows() if n["id"] == "fx_long")
    assert node_size(n)[0] == 300


def test_refit_matches_editor_fixture():
    flows = _flows()
    stripped = copy.deepcopy(flows)
    for n in stripped:
        if n.get("type") == "group":
            for k in "xywh":
                n.pop(k, None)
    ids = {n["id"] for n in flows if n.get("type") == "group"}
    out = {n["id"]: n for n in refit(stripped, ids)}
    for g in flows:
        if g.get("type") != "group":
            continue
        for k in "xywh":
            assert abs(out[g["id"]][k] - g[k]) <= 20
        assert out[g["id"]]["y"] == g["y"] and out[g["id"]]["h"] == g["h"]


def test_refit_nested_inner_first():
    flows = _flows()
    inner, outer = _gid(flows, "G-inner"), _gid(flows, "G-outer")
    for n in flows:
        if n["id"] in (inner, outer):
            for k in "xywh":
                n.pop(k)
    out = {n["id"]: n for n in refit(flows, {inner})}
    i, o = out[inner], out[outer]
    assert o["x"] <= i["x"] and o["y"] <= i["y"]
    assert o["x"] + o["w"] >= i["x"] + i["w"] and o["y"] + o["h"] >= i["y"] + i["h"]


def test_refit_skips_members_without_coords():
    flows = _flows()
    gid = _gid(flows, "G-inner")
    for n in flows:
        if n["id"] == "fx_short":
            del n["x"], n["y"]
    before = copy.deepcopy(flows)
    assert refit(flows, {gid}) == before
    assert flows == before


def test_groups_to_refit_member_moved_includes_ancestors():
    f = _flows()
    after = copy.deepcopy(f)
    next(n for n in after if n["id"] == "fx_short")["x"] += 40
    assert groups_to_refit(f, after) == {_gid(f, "G-inner"), _gid(f, "G-outer")}


def test_groups_to_refit_unchanged_is_empty():
    f = _flows()
    assert groups_to_refit(f, copy.deepcopy(f)) == set()
