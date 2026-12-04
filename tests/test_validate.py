from nrha_mcp.validate import validate_flows


def _tab(id="t1"):
    return {"id": id, "type": "tab"}


def test_valid_flow():
    flows = [_tab(), {"id": "n1", "type": "function", "z": "t1", "wires": [[]]}]
    res = validate_flows(flows)
    assert res["valid"] is True
    assert res["errors"] == []
    assert res["checked"] == 2


def test_duplicate_id():
    flows = [_tab(), {"id": "n1", "type": "function", "z": "t1"},
             {"id": "n1", "type": "debug", "z": "t1"}]
    res = validate_flows(flows)
    assert res["valid"] is False
    assert any(e["code"] == "duplicate_id" for e in res["errors"])


def test_wire_to_missing():
    flows = [_tab(), {"id": "n1", "type": "function", "z": "t1", "wires": [["ghost"]]}]
    res = validate_flows(flows)
    assert any(e["code"] == "wire_to_missing" and e["node_id"] == "n1" for e in res["errors"])


def test_bad_z():
    flows = [{"id": "n1", "type": "function", "z": "nope", "wires": [[]]}]
    res = validate_flows(flows)
    assert any(e["code"] == "bad_z" for e in res["errors"])


def _bad_g(flows):
    return {e["node_id"] for e in validate_flows(flows)["errors"] if e["code"] == "bad_g"}


def test_bad_g_cross_tab_missing_or_non_group():
    flows = [_tab("t"), _tab("u"), {"id": "G", "type": "group", "z": "t", "nodes": []},
             {"id": "x", "type": "function", "z": "u", "g": "G"},
             {"id": "y", "type": "function", "z": "t", "g": "nope"},
             {"id": "w", "type": "function", "z": "t", "g": "x"}]
    assert _bad_g(flows) == {"x", "y", "w"}


def test_bad_g_accepts_nested_group_and_subflow_group():
    flows = [_tab("t"), {"id": "s", "type": "subflow"},
             {"id": "G", "type": "group", "z": "t", "nodes": []},
             {"id": "G2", "type": "group", "z": "t", "g": "G", "nodes": []},
             {"id": "m", "type": "function", "z": "t", "g": "G2"},
             {"id": "SG", "type": "group", "z": "s", "nodes": []},
             {"id": "sm", "type": "function", "z": "s", "g": "SG"}]
    assert _bad_g(flows) == set()


def test_missing_type():
    flows = [_tab(), {"id": "n1", "z": "t1"}]
    res = validate_flows(flows)
    assert any(e["code"] == "missing_type" for e in res["errors"])


def test_group_member_missing():
    flows = [_tab(), {"id": "g1", "type": "group", "z": "t1", "nodes": ["ghost"]}]
    res = validate_flows(flows)
    assert any(e["code"] == "group_member_missing" for e in res["errors"])


def test_unregistered_type_is_warning():
    flows = [_tab(), {"id": "n1", "type": "weird-node", "z": "t1", "wires": [[]]}]
    res = validate_flows(flows, registered_types={"function", "debug"})
    assert res["valid"] is True  # warnings don't fail
    assert any(w["code"] == "unregistered_type" for w in res["warnings"])


def test_subflow_instance_and_structural_types_exempt_from_type_warning():
    flows = [_tab(),
             {"id": "n1", "type": "function", "z": "t1", "wires": [[]]},
             {"id": "n2", "type": "subflow:abc", "z": "t1", "wires": [[]]}]
    res = validate_flows(flows, registered_types={"function"})
    assert not any(w["code"] == "unregistered_type" for w in res["warnings"])


def test_server_ref_missing_is_warning():
    flows = [_tab(), {"id": "n1", "type": "server-state-changed", "z": "t1",
                      "server": "ghost", "wires": [[]]}]
    res = validate_flows(flows)
    assert any(w["code"] == "server_ref_missing" for w in res["warnings"])


def test_valid_server_ref_no_warning():
    flows = [_tab(),
             {"id": "srv1", "type": "server", "z": "", "name": "HA"},
             {"id": "n1", "type": "server-state-changed", "z": "t1",
              "server": "srv1", "wires": [[]]}]
    res = validate_flows(flows)
    assert not any(w["code"] == "server_ref_missing" for w in res["warnings"])


def test_focus_ids_marks_findings():
    flows = [_tab(), {"id": "n1", "type": "function", "z": "t1", "wires": [["ghost"]]}]
    res = validate_flows(flows, focus_ids={"n1"})
    err = next(e for e in res["errors"] if e["code"] == "wire_to_missing")
    assert err.get("focus") is True


import pytest

from nrha_mcp import validate


@pytest.mark.asyncio
async def test_validate_flow_audits_current(fake_client):
    # conftest SAMPLE_FLOWS is structurally valid
    res = await validate.validate_flow(fake_client)
    assert res["valid"] is True


@pytest.mark.asyncio
async def test_validate_flow_merges_proposed_nodes(fake_client):
    new = [{"id": "x1", "type": "function", "z": "tab1", "wires": [["ghost"]]}]
    res = await validate.validate_flow(fake_client, nodes=new)
    assert res["valid"] is False
    err = next(e for e in res["errors"] if e["code"] == "wire_to_missing")
    assert err["node_id"] == "x1"
    assert err.get("focus") is True


@pytest.mark.asyncio
async def test_validate_flow_uses_registered_types(fake_client):
    fake_client.nodes = [{"types": ["function", "debug"]}]
    new = [{"id": "x1", "type": "mystery", "z": "tab1", "wires": [[]]}]
    res = await validate.validate_flow(fake_client, nodes=new)
    assert any(w["code"] == "unregistered_type" and w["node_id"] == "x1"
               for w in res["warnings"])


def test_malformed_flat_wires_no_false_positive():
    # a flat `wires` (agent mistake) must not be iterated char-by-char into bogus findings
    flows = [_tab(), {"id": "n1", "type": "function", "z": "t1", "wires": ["n9"]}]
    res = validate_flows(flows)
    assert not any(e["code"] == "wire_to_missing" for e in res["errors"])
    assert [e["code"] for e in res["errors"]] == ["bad_field_type"]


def test_wrong_field_types_reported_without_crash():
    flows = [_tab(),
             {"id": "a", "type": "debug", "z": "t1", "g": ["G"], "wires": [["b"]]},
             {"id": "b", "type": "link out", "z": "t1", "links": "abc"},
             {"id": "G", "type": "group", "z": "t1", "name": 5, "nodes": []},
             {"id": "c", "type": "debug", "z": "t1", "wires": [["a"]]},
             {"id": "d", "type": ["tab"]},
             {"id": "t2", "type": "tab", "label": 7},
             {"id": 5, "type": "debug"},
             "not a node"]
    res = validate_flows(flows)
    msgs = sorted(e["message"] for e in res["errors"])
    assert all(e["code"] == "bad_field_type" for e in res["errors"])
    assert msgs == ["Node '5': 'id' must be a string", "Node 'G': 'name' must be a string",
                    "Node 'a': 'g' must be a string", "Node 'b': 'links' must be a list of node ids",
                    "Node 'd': 'type' must be a string", "Node 'not a node' must be an object",
                    "Node 't2': 'label' must be a string"]


def _link(id, type, links, **kw):
    return {"id": id, "type": type, "z": "t1", "links": links, **kw}


def test_link_ref_missing():
    res = validate_flows([_tab(), _link("o1", "link out", ["ghost"])])
    assert any(e["code"] == "link_ref_missing" and e["node_id"] == "o1" for e in res["errors"])


def test_link_one_way():
    res = validate_flows([_tab(), _link("a", "link out", ["b"]), _link("b", "link in", [])])
    assert any(w["code"] == "link_one_way" and w["node_id"] == "b" for w in res["warnings"])
    assert res["valid"] is True


def test_link_pair_ok():
    res = validate_flows([_tab(), _link("a", "link out", ["b"]), _link("b", "link in", ["a"])])
    assert not [f for f in res["errors"] + res["warnings"] if f["code"].startswith("link_")]


def test_link_call_and_return_not_checked_for_reciprocity():
    flows = [_tab(), _link("c", "link call", ["b"]), _link("b", "link in", []),
             _link("r", "link out", ["ghost"], mode="return")]
    res = validate_flows(flows)
    assert not [f for f in res["errors"] + res["warnings"] if f["code"].startswith("link_")]



def test_group_without_named_comment_is_a_warning_not_an_error():
    flows = [_tab(),
             {"id": "c1", "type": "comment", "z": "t1", "g": "g1", "name": "  "},
             {"id": "c3", "type": "comment", "z": "t1", "g": "g3", "name": "Turns on the porch light"},
             {"id": "g1", "type": "group", "z": "t1", "nodes": ["c1"]},
             {"id": "g2", "type": "group", "z": "t1", "nodes": [], "info": "not shown on the canvas"},
             {"id": "g3", "type": "group", "z": "t1", "nodes": ["c3"]},
             {"id": "g4", "type": "group", "z": "t1", "nodes": [], "name": "Porch light"},
             {"id": "g5", "type": "group", "z": "t1", "nodes": [], "name": "  "}]
    res = validate_flows(flows)
    assert res["valid"] is True
    assert sorted(w["node_id"] for w in res["warnings"] if w["code"] == "group_no_description") == ["g1", "g2", "g5"]


def _unused(flows):
    return {(w["code"], w["node_id"]): w["message"] for w in validate_flows(flows)["warnings"]
            if w["code"].startswith("unused_")}


def _n(id, type, **kw):
    return {"id": id, "type": type, "z": "t1", "x": 0, "y": 0, **kw}


def _writer(id="s1", z="t1", key="k1", wires=None):
    return _n(id, "server-state-changed", z=z, wires=[[]] if wires is None else wires,
              outputProperties=[{"property": key, "propertyType": "flow", "value": "", "valueType": "entityState"}])


def test_unused_link_in():
    li = {"id": "li", "type": "link in", "z": "t1", "x": 0, "y": 0, "links": [], "wires": [["d"]]}
    d = {"id": "d", "type": "debug", "z": "t1", "x": 0, "y": 0, "wires": []}
    u = _unused([_tab(), li, d])
    assert u[("unused_link_in", "li")].startswith("verify:")
    lo = {"id": "lo", "type": "link out", "z": "t1", "x": 0, "y": 0, "links": ["li"], "wires": []}
    assert ("unused_link_in", "li") not in _unused([_tab(), li, d, lo])


def test_unused_config():
    c = {"id": "c1", "type": "mqtt-broker"}
    assert _unused([_tab(), c])[("unused_config", "c1")].startswith("verify:")
    user = {"id": "m", "type": "mqtt in", "z": "t1", "x": 0, "y": 0, "broker": "c1", "wires": [["d"]]}
    d = {"id": "d", "type": "debug", "z": "t1", "x": 0, "y": 0, "wires": []}
    assert ("unused_config", "c1") not in _unused([_tab(), c, user, d])
    assert not _unused([_tab(), {"id": "u", "type": "ui_base"}, {"id": "gc", "type": "global-config"}])


def test_unused_config_needs_no_x_and_no_wires():
    new_debug = {"id": "d", "type": "debug", "z": "t1", "wires": []}  # a new flow node without x/y
    assert ("unused_config", "d") not in _unused([_tab(), new_debug])
    # same rule as nr_create_nodes placement: a comment or a group member is a flow node
    new_comment = {"id": "c", "type": "comment", "z": "t1"}
    new_member = {"id": "m", "type": "function", "z": "t1", "g": "g1"}
    u = _unused([_tab(), new_comment, new_member])
    assert ("unused_config", "c") not in u and ("unused_config", "m") not in u
    assert ("unused_config", "e") in _unused([_tab(), {"id": "e", "type": "ha-entity-config", "z": "t1"}])


def test_context_write_unread():
    u = _unused([_tab(), _writer()])
    assert u[("unused_context_write", "s1")].startswith("verify:")
    assert ("unused_isolated", "s1") not in u


def test_context_write_read_literal():
    reader = _n("f", "function", func="return flow.get('k1')", wires=[[]])
    inj = _n("i", "inject", wires=[["f"]])
    assert ("unused_context_write", "s1") not in _unused([_tab(), _writer(), reader, inj])


def test_context_key_whole_word():
    reader = _n("f", "function", func="return flow.get('k10')", wires=[[]])
    inj = _n("i", "inject", wires=[["f"]])
    assert ("unused_context_write", "s1") in _unused([_tab(), _writer(), reader, inj])


def test_change_node_set_flow():
    ch = _n("ch", "change", rules=[{"t": "set", "p": "k2", "pt": "flow"}], wires=[[]])
    inj = _n("i", "inject", wires=[["ch"]])
    assert ("unused_context_write", "ch") in _unused([_tab(), ch, inj])


def test_context_write_with_output_not_flagged():
    d = _n("d", "debug", wires=[])
    u = _unused([_tab(), _writer(wires=[["d"]]), d])
    assert not [k for k in u if k[1] == "s1"]


def test_unused_isolated():
    a1 = _n("a1", "api-call-service", wires=[[]])
    assert _unused([_tab(), a1])[("unused_isolated", "a1")].startswith("verify:")
    ec = {"id": "ec", "type": "ha-entity-config"}
    for other in (
        {**a1, "entityConfig": "ec"},
        _n("a1", "function", initialize="x=1", wires=[[]]),
        _n("a1", "ui_text", wires=[[]]),
        _n("a1", "comment", wires=[[]]),
        {**a1, "d": True},
    ):
        assert not [k for k in _unused([_tab(), ec, other]) if k[1] == "a1"]


def test_subflow_port_wires_count():
    sf = {"id": "sf", "type": "subflow", "in": [{"wires": [{"id": "n1"}]}], "out": [{"wires": [{"id": "n1", "port": 0}]}]}
    n1 = {"id": "n1", "type": "function", "z": "sf", "x": 0, "y": 0, "wires": [[]]}
    assert not [k for k in _unused([_tab(), sf, n1]) if k[1] == "n1"]
    s2 = _writer("s2", z="sf")
    sf2 = {"id": "sf", "type": "subflow", "in": [], "out": [{"wires": [{"id": "s2", "port": 0}]}]}
    assert ("unused_context_write", "s2") not in _unused([_tab(), sf2, s2])


def test_unused_is_warning_only():
    res = validate_flows([_tab(), _writer()])
    assert res["valid"] is True
    assert any(w["code"] == "unused_context_write" for w in res["warnings"])


def _reader(code):
    return [_n("f", "function", wires=[[]], func=code), _n("if", "inject", wires=[["f"]])]


def test_context_key_base_name():
    assert ("unused_context_write", "s1") not in _unused([_tab(), _writer(key="obj.x"), *_reader("return flow.get('obj').x")])
    assert ("unused_context_write", "s1") not in _unused(
        [_tab(), _writer(key="#:(file)::k3"), *_reader("return flow.get('k3','file')")])
    assert _unused([_tab(), _writer(key="#:(file)::k4")])[("unused_context_write", "s1")].startswith("verify:")
    msg = _unused([_tab(), _writer(key="a-b")])[("unused_context_write", "s1")]
    assert msg.startswith("verify:") and "context key format not recognized" in msg


def test_subflow_port_shapes_are_checked():
    n = _n("n1", "function", wires=[[]])
    res = validate_flows([_tab(), {**n, "in": "abc"}])
    assert not [e for e in res["errors"] if "'in'" in e["message"]]
    res = validate_flows([_tab(), {"id": "sf", "type": "subflow", "out": {"x": 1}}])
    assert any(e["code"] == "bad_field_type" and e["node_id"] == "sf" for e in res["errors"])


def test_unused_skips_disabled_nodes():
    li = {"id": "li", "type": "link in", "z": "t1", "x": 0, "y": 0, "links": [], "wires": [[]], "d": True}
    assert not _unused([_tab(), li])
    assert not _unused([_tab(), {"id": "c1", "type": "mqtt-broker", "d": True}])
    assert not _unused([_tab(), {**_writer(), "d": True}])


def test_non_list_rules_and_output_properties_are_not_malformed():
    for bad in (5, "x", {}):
        ch = _n("ch", "change", rules=bad, wires=[[]])
        w = {**_writer(), "outputProperties": bad}
        res = validate_flows([_tab(), ch, w])
        assert not [e for e in res["errors"] if e["code"] == "bad_field_type"]


def test_context_writer_with_empty_or_non_string_keys():
    ch = _n("ch", "change", rules=[{"t": "set", "p": "", "pt": "flow"}],
            outputProperties=[{"property": 123, "propertyType": "flow"}], wires=[[]])
    u = _unused([_tab(), ch])
    assert ("unused_context_write", "ch") not in u
    assert ("unused_isolated", "ch") in u  # no keys, no wires in or out: judged as isolated


def test_context_writer_never_isolated_even_when_read():
    reader = _n("f", "function", func="return flow.get('k1')", wires=[[]])
    inj = _n("i", "inject", wires=[["f"]])
    u = _unused([_tab(), _writer(), reader, inj])
    assert not [k for k in u if k[1] == "s1"]
