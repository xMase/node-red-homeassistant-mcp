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
             {"id": "g3", "type": "group", "z": "t1", "nodes": ["c3"]}]
    res = validate_flows(flows)
    assert res["valid"] is True
    assert sorted(w["node_id"] for w in res["warnings"] if w["code"] == "group_no_description") == ["g1", "g2"]
