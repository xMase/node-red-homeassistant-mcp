import copy
import json
from pathlib import Path

import pytest

from nrha_mcp.geometry import groups_to_refit, lint, new_findings, node_label, node_size, refit, width_known

FIXTURE = Path(__file__).parent / "fixtures" / "editor_geometry.json"


def _flows():
    return json.loads(FIXTURE.read_text())["flows"]


def _gid(flows, name):
    return next(n["id"] for n in flows if n.get("type") == "group" and n.get("name") == name)


def test_node_size_hidden_label_link():
    assert node_size({"type": "link out", "wires": []}, {}) == (30, 30)


def test_node_size_multi_output():
    assert node_size({"type": "switch", "name": "sw", "outputs": 3, "wires": [[], [], []]}, {})[1] == 45


def test_node_size_min_width():
    assert node_size({"type": "function", "name": "a", "wires": [[]]}, {})[0] == 100


def test_node_size_matches_fixture_long():
    n = next(n for n in _flows() if n["id"] == "fx_long")
    assert node_size(n, {})[0] == 300


def test_refit_matches_editor_fixture():
    flows = _flows()
    stripped = copy.deepcopy(flows)
    for n in stripped:
        if n.get("type") == "group":
            for k in "xywh":
                n.pop(k, None)
    before = copy.deepcopy(stripped)
    ids = {n["id"] for n in flows if n.get("type") == "group"}
    out = {n["id"]: n for n in refit(stripped, ids)}
    assert stripped == before  # refit must not mutate its input: rebuild closures (pack_groups) refit their own input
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


def _grp(gid, x, y, w, h, nodes=(), g=None, z="t"):
    d = {"id": gid, "type": "group", "z": z, "name": gid, "nodes": list(nodes), "x": x, "y": y, "w": w, "h": h}
    if g:
        d["g"] = g
    return d


def _fn(nid, x, y, g=None, z="t"):
    d = {"id": nid, "type": "function", "z": z, "name": "f", "x": x, "y": y, "wires": [[]]}
    if g:
        d["g"] = g
    return d


def test_groups_to_refit_membership_change():
    before = [_grp("A", 0, 0, 200, 100, ["n"]), _grp("B", 400, 0, 200, 100), _fn("n", 100, 50, g="A")]
    moved = copy.deepcopy(before)  # n leaves A and joins B without moving
    moved[0]["nodes"], moved[1]["nodes"], moved[2]["g"] = [], ["n"], "B"
    assert groups_to_refit(before, moved) == {"A", "B"}
    deleted = [before[0] | {"nodes": []}, before[1]]  # n deleted: only A's member list shows it
    assert groups_to_refit(before, deleted) == {"A"}
    retagged = copy.deepcopy(before)  # only g changes (safe_deploy fields={"g": "B"}): nodes lists untouched
    retagged[2]["g"] = "B"
    assert groups_to_refit(before, retagged) == {"A", "B"}


def _codes(findings):
    return sorted(f["code"] for f in findings)


def test_lint_group_overlap():
    fl = [_grp("a", 0, 0, 100, 100), _grp("b", 50, 50, 100, 100)]
    out = lint(fl)
    assert [(f["code"], f["severity"], f["ids"], f["container"]) for f in out] == [
        ("group-overlap", "error", ["a", "b"], "t")]


def test_lint_nested_not_overlap():
    fl = [_grp("a", 0, 0, 200, 200, ["b"]), _grp("b", 10, 10, 50, 50, g="a")]
    assert lint(fl) == []


def test_lint_nested_three_levels_clean():
    fl = [
        _grp("a", 0, 0, 400, 400, ["b"]),
        _grp("b", 10, 10, 300, 300, ["c"], g="a"),
        _grp("c", 20, 20, 100, 100, ["n"], g="b"),
        _fn("n", 70, 70, g="c"),
    ]
    assert lint(fl) == []


def test_lint_group_cycle_terminates():
    # a g cycle passes validate.malformed, so _chain's guard is all that keeps the deploy gate from hanging
    fl = [_grp("a", 0, 0, 100, 100, g="b"), _grp("b", 50, 50, 100, 100, g="a")]
    assert lint(fl) == []


def test_lint_group_escape():
    fl = [_grp("a", 0, 0, 100, 100, ["n"]), _fn("n", 90, 50, g="a")]
    out = lint(fl)
    assert [(f["code"], f["severity"], f["ids"]) for f in out] == [("group-escape", "error", ["a", "n"])]


def test_lint_group_without_box_not_checked():
    g = _grp("a", 0, 0, 100, 100, ["n"])
    del g["w"]
    assert lint([g, _fn("n", 500, 500, g="a")]) == []


def test_lint_stray_in_group():
    fl = [_grp("a", 0, 0, 300, 300), _fn("n", 150, 150)]
    out = lint(fl)
    assert [(f["code"], f["severity"], f["ids"]) for f in out] == [("stray-in-group", "warning", ["a", "n"])]


def test_lint_node_overlap_is_warning():
    out = lint([_fn("a", 100, 100), _fn("b", 120, 100)])
    assert [(f["code"], f["severity"], f["ids"]) for f in out] == [("node-overlap", "warning", ["a", "b"])]


def test_lint_in_subflow_container():
    fl = [_fn("a", 100, 100, z="sf"), _fn("b", 120, 100, z="sf"), _fn("c", 100, 100, z="t"), _fn("d", 500, 500, z="t")]
    out = lint(fl, "sf")
    assert [(f["code"], f["container"]) for f in out] == [("node-overlap", "sf")]
    assert len(lint(fl)) == 1  # tab "t" has no overlap, only "sf"


def test_lint_skips_nodes_without_rect():
    fl = [_fn("a", 100, 100), {"id": "b", "type": "function", "z": "t"}]
    assert lint(fl) == []


def test_lint_fixture_is_clean():
    assert not [f for f in lint(_flows()) if f["severity"] == "error"]


def test_new_findings_only_new():
    before = [_fn("a", 100, 100), _fn("b", 120, 100)]
    after = before + [_fn("c", 100, 110)]
    out = new_findings(before, after)
    assert {tuple(f["ids"]) for f in out} == {("a", "c"), ("b", "c")}


def test_node_size_breaks_a_label_only_where_the_editor_does():
    # the editor splits on a literal backslash-n-space (red.js convertLineBreakCharacter); a real newline stays one line
    one, two = node_size({"type": "comment", "name": "a"}, {}), node_size({"type": "comment", "name": "a\\n b"}, {})
    assert two[1] > one[1]
    assert node_size({"type": "comment", "name": "a\nb"}, {})[1] == one[1]
    assert node_size({"type": "comment", "name": "a\\\\n b"}, {})[1] == one[1]  # escaped: no break


def _sf_flows(def_name="Sensor Pump", inputs=1, inst_name=None, with_def=True):
    flows = [{"id": "t", "type": "tab", "label": "T"}]
    if with_def:
        flows.append({"id": "d0d7a1b2c3d4e5f6", "type": "subflow", "name": def_name, "in": [{}] * inputs, "out": []})
    inst = {"id": "i", "type": "subflow:d0d7a1b2c3d4e5f6", "z": "t", "x": 200, "y": 100, "wires": []}
    if inst_name:
        inst["name"] = inst_name
    return flows + [inst]


def _by_id(flows):
    return {n["id"]: n for n in flows}


def test_unnamed_subflow_instance_is_sized_from_its_definition_name():
    fl = _sf_flows()
    named = {"type": "function", "name": "Sensor Pump", "wires": []}
    assert node_size(fl[2], _by_id(fl)) == node_size(named, {})
    assert node_size(fl[2], _by_id(fl))[0] < node_size(fl[2], {})[0]  # not the "subflow:<id>" label


def test_subflow_instance_input_extra_comes_from_definition_in():
    widths = {}
    for k in range(1, 12):  # some label width sits just under a grid cell, so the 7 px input extra moves it
        for n in (0, 1):
            fl = _sf_flows(def_name="W" * k, inputs=n)
            widths[k, n] = node_size(fl[2], _by_id(fl))[0]
    assert all(widths[k, 0] <= widths[k, 1] for k in range(1, 12))
    assert any(widths[k, 0] < widths[k, 1] for k in range(1, 12))


def test_named_subflow_instance_keeps_its_own_name():
    fl = _sf_flows(def_name="Very Long Definition Name Here", inst_name="x")
    assert node_size(fl[2], _by_id(fl)) == node_size({"type": "function", "name": "x", "wires": []}, {})


def test_subflow_instance_without_definition_falls_back():
    fl = _sf_flows(with_def=False)
    assert node_size(fl[1], {}) == node_size({"type": "function", "name": "subflow:d0d7a1b2c3d4e5f6", "wires": []}, {})
    assert node_size(fl[1], _by_id(fl)) == node_size(fl[1], {})


def _group_around(fl, w):
    # instance centre x=200: a box 1 px wider than the padded rect of the real label fits, a "subflow:<id>" label does not
    fl.append({"id": "g", "type": "group", "z": "t", "name": "G", "nodes": ["i"], "x": 200 - w / 2 - 26,
               "y": 100 - 15 - 26, "w": w + 52, "h": 82})
    fl[2]["g"] = "g"
    return fl


def test_lint_unnamed_instance_fits_group_with_its_real_label():
    fl = _sf_flows()
    w = node_size(fl[2], _by_id(fl))[0]
    assert not [f for f in lint(_group_around(fl, w)) if f["code"] == "group-escape"]


def test_lint_reports_escape_when_definition_name_is_long():
    fl = _sf_flows()
    w = node_size(fl[2], _by_id(fl))[0]
    fl = _group_around(fl, w)
    fl[1]["name"] = "A Much Longer Subflow Definition Name"
    assert [f["code"] for f in lint(fl) if f["code"] == "group-escape"] == ["group-escape"]


def test_width_known():
    from nrha_mcp.geometry import width_known
    d = {"id": "sf", "type": "subflow", "name": "H"}
    by_id = {"sf": d}
    assert width_known({"type": "debug", "name": "x"}, by_id)
    assert width_known({"type": "junction"}, by_id)
    assert width_known({"type": "debug", "l": False}, by_id)
    assert width_known({"type": "link out"}, by_id)
    assert width_known({"type": "subflow:sf"}, by_id)
    assert not width_known({"type": "subflow:sf"}, {})
    assert not width_known({"type": "server-state-changed"}, by_id)


def test_groups_to_refit_member_size_change_without_member_edit():
    before = _sf_flows(def_name="Sensor") + [_grp("G", 0, 0, 300, 100, nodes=["i"])]
    before[-2]["g"] = "G"
    after = copy.deepcopy(before)
    after[1]["name"] = "A much longer subflow name"  # only the definition changed
    assert groups_to_refit(before, after) == {"G"}


def test_groups_to_refit_rigid_move_is_not_stale():
    before = [_grp("A", 0, 0, 300, 100, nodes=["n"]), _fn("n", 100, 50, g="A")]
    after = copy.deepcopy(before)
    for n in after:
        n["x"] += 40
        n["y"] += 20
    assert groups_to_refit(before, after) == set()
    after[1]["x"] += 20  # a member moved inside the box: stale
    assert groups_to_refit(before, after) == {"A"}


def test_groups_to_refit_partial_move_is_stale():
    # box and one member moved, the other member stayed: not a whole-group move
    before = [_grp("A", 0, 0, 300, 100, nodes=["n", "m"]), _fn("n", 100, 50, g="A"), _fn("m", 30, 50, g="A")]
    after = copy.deepcopy(before)
    after[0]["x"] += 100
    after[1]["x"] += 100
    assert groups_to_refit(before, after) == {"A"}
    # nested: parent and child group moved, the child's member stayed
    before = [_grp("P", 0, 0, 400, 200, nodes=["C"]), _grp("C", 10, 10, 300, 100, nodes=["k"]),
              _fn("k", 100, 50, g="C")]
    before[1]["g"] = "P"
    after = copy.deepcopy(before)
    after[0]["x"] += 40
    after[1]["x"] += 40
    assert "P" in groups_to_refit(before, after)


def test_groups_to_refit_rigid_move_with_size_change_is_stale():
    before = _sf_flows(def_name="Sensor") + [_grp("G", 0, 0, 300, 100, nodes=["i"])]
    before[-2]["g"] = "G"
    after = copy.deepcopy(before)
    after[1]["name"] = "A much longer subflow name"
    for n in after[2:]:
        n["x"] += 40
    assert groups_to_refit(before, after) == {"G"}


def test_label_suffix_follows_the_core_label_functions():
    from nrha_mcp.geometry import label_suffix
    cases = [
        ({"type": "inject", "once": True}, "¹"),
        ({"type": "inject", "once": True, "repeat": "5"}, "↻"),
        ({"type": "inject", "repeat": "0"}, ""),
        ({"type": "inject", "crontab": "00 08 * * *"}, "↻"),
        ({"type": "debug", "console": "true"}, "⇲"),
        ({"type": "join", "mode": "custom", "count": "1"}, "1"),
        ({"type": "join", "mode": "custom", "count": "2", "accumulate": True}, "2+"),
        ({"type": "join", "mode": "custom", "count": ""}, ""),  # "join " : a trailing space has no width
        ({"type": "join", "mode": "auto", "count": "3"}, ""),
        ({"type": "batch", "mode": "interval", "interval": "3600"}, "3600s"),
        ({"type": "change", "name": "x"}, ""),
    ]
    for node, want in cases:
        assert label_suffix(node).strip() == want, node


def test_named_join_is_measured_with_its_count():
    named = {"type": "join", "name": "join 1", "mode": "custom", "count": "1", "wires": [[]]}
    # "join 1 1" crosses a grid step that "join 1" does not (the editor drew 120 px)
    assert node_size(named, {})[0] > node_size({**named, "mode": "auto"}, {})[0]


_RULE = lambda **k: {"rules": [k]}  # noqa: E731


@pytest.mark.parametrize("node,label", [
    ({"type": "switch"}, "switch"),
    ({"type": "change", "action": "replace", "property": "payload"}, "set msg.payload"),
    ({"type": "change", "action": "change", "property": "p"}, "change msg.p"),
    ({"type": "change", "action": "move", "property": "p"}, "move msg.p"),
    ({"type": "change", "action": "delete", "property": "p"}, "delete msg.p"),
    ({"type": "change", "rules": None, "action": "replace", "property": "a"}, "set msg.a"),
    ({"type": "change", "rules": False}, "delete msg.undefined"),
    ({"type": "change"}, "delete msg.undefined"),
    ({"type": "change", "rules": []}, "change: 0 rules"),
    ({"type": "change", **_RULE(t="set", p="x", pt="flow")}, "set flow.x"),
    ({"type": "change", **_RULE(t="change", p="x")}, "change msg.x"),
    ({"type": "change", **_RULE(t="move", p="x", pt="")}, "move msg.x"),
    ({"type": "change", **_RULE(t="delete", p="x")}, "delete msg.x"),
    ({"type": "change", **_RULE(t="set", p="#:(file)::k", pt="flow")}, "set flow.k"),
    ({"type": "change", **_RULE(t="set")}, "set msg.undefined"),
    ({"type": "change", "rules": [{}, {}]}, "change: 2 rules"),
    ({"type": "trigger", "duration": "250", "units": "ms"}, "trigger 250ms"),
    ({"type": "trigger", "duration": 5.0, "units": "s"}, "trigger 5s"),
    ({"type": "trigger", "duration": "1.50", "units": "s"}, "trigger 1.50s"),
    ({"type": "trigger", "duration": "-5", "units": "s"}, "resend every 5s"),
    ({"type": "trigger", "duration": "-2.5", "units": "min"}, "resend every 2.5min"),
    ({"type": "trigger", "duration": "5"}, "trigger 5undefined"),
    ({"type": "trigger", "duration": "", "units": "s"}, "trigger & block"),
    ({"type": "trigger", "duration": "0", "units": "s"}, "trigger & block"),
    ({"type": "trigger", "units": "s"}, "trigger & block"),
    ({"type": "trigger", "duration": "abc", "units": "s"}, "trigger & block"),
])
def test_node_label_unnamed_core(node, label):
    assert node_label(node, {}) == label
    assert width_known(node, {})


def test_node_label_name_wins_and_unknown_falls_back_to_type():
    assert node_label({"type": "change", "name": "mine"}, {}) == "mine"
    assert node_label({"type": "ha-wait-until"}, {}) == "ha-wait-until"


@pytest.mark.parametrize("t", ["ha-wait-until", "server-state-changed"])
def test_width_known_unnamed_palette_type_is_false(t):
    assert not width_known({"type": t}, {})
    assert width_known({"type": t, "name": "x"}, {})
