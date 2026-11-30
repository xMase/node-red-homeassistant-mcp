# tests/test_edit.py
import pytest

from nrha_mcp import edit
from nrha_mcp.backup import BackupStore
from nrha_mcp.client import NRError, NRNotFoundError
from tests.conftest import FakeNRClient, SAMPLE_FLOWS


@pytest.mark.asyncio
async def test_safe_deploy_preview_only(fake_client, settings_propose, tmp_path):
    from nrha_mcp.backup import BackupStore
    store = BackupStore(str(tmp_path))
    res = await edit.safe_deploy(fake_client, store, settings_propose,
                                 node_id="n2", fields={"name": "calc2"}, confirm=False)
    assert res["deployed"] is False
    assert res["preview"]["changed"]["n2"]["name"]["after"] == "calc2"
    assert fake_client.post_calls == []


@pytest.mark.asyncio
async def test_safe_deploy_confirm_writes(fake_client, settings_propose, tmp_path):
    from nrha_mcp.backup import BackupStore
    store = BackupStore(str(tmp_path))
    res = await edit.safe_deploy(fake_client, store, settings_propose,
                                 node_id="n2", fields={"name": "calc2"}, confirm=True)
    assert res["deployed"] is True
    assert len(fake_client.post_calls) == 1


@pytest.mark.asyncio
async def test_safe_deploy_rejects_immutable(fake_client, settings_auto, tmp_path):
    from nrha_mcp.backup import BackupStore
    store = BackupStore(str(tmp_path))
    with pytest.raises(NRError):
        await edit.safe_deploy(fake_client, store, settings_auto,
                               node_id="n2", fields={"z": "other"}, confirm=True)


@pytest.mark.asyncio
async def test_add_wire_idempotent(fake_client, settings_auto, tmp_path):
    from nrha_mcp.backup import BackupStore
    store = BackupStore(str(tmp_path))
    # n2 already wires to n3; adding again is a no-op
    res = await edit.add_wire(fake_client, store, settings_auto,
                              from_id="n2", output_index=0, to_id="n3", confirm=True)
    assert res.get("already_existed") is True
    assert fake_client.post_calls == []


@pytest.mark.asyncio
async def test_safe_deploy_many(fake_client, settings_auto, tmp_path):
    from nrha_mcp.backup import BackupStore
    store = BackupStore(str(tmp_path))
    res = await edit.safe_deploy_many(fake_client, store, settings_auto, updates=[
        {"node_id": "n2", "fields": {"name": "a"}},
        {"node_id": "n3", "fields": {"name": "b"}},
    ], confirm=True)
    assert res["deployed"] is True
    assert len(fake_client.post_calls) == 1   # single atomic deploy


@pytest.mark.asyncio
async def test_create_nodes_validates_and_writes(fake_client, settings_auto, tmp_path):
    from nrha_mcp.backup import BackupStore
    store = BackupStore(str(tmp_path))
    res = await edit.create_nodes(fake_client, store, settings_auto,
        nodes=[{"id": "n9", "type": "debug", "z": "tab1"}], confirm=True)
    assert res["deployed"] is True
    flows, _ = await fake_client.get_flows()
    assert any(f["id"] == "n9" for f in flows)


@pytest.mark.asyncio
async def test_create_nodes_wrong_field_type_rejected(fake_client, settings_auto, tmp_path):
    with pytest.raises(NRError, match="'g' must be a string"):
        await edit.create_nodes(fake_client, BackupStore(str(tmp_path)), settings_auto,
            nodes=[{"id": "x1", "type": "debug", "z": "tab1", "g": ["G"]}], confirm=True)
    assert fake_client.post_calls == []


@pytest.mark.asyncio
async def test_create_nodes_duplicate_id_rejected(fake_client, settings_auto, tmp_path):
    from nrha_mcp.backup import BackupStore
    store = BackupStore(str(tmp_path))
    with pytest.raises(NRError):
        await edit.create_nodes(fake_client, store, settings_auto,
            nodes=[{"id": "n2", "type": "debug", "z": "tab1"}], confirm=True)


@pytest.mark.asyncio
async def test_delete_nodes_cleans_refs(fake_client, settings_auto, tmp_path):
    from nrha_mcp.backup import BackupStore
    store = BackupStore(str(tmp_path))
    res = await edit.delete_nodes(fake_client, store, settings_auto,
        node_ids=["n3"], confirm=True)
    assert res["deployed"] is True
    flows, _ = await fake_client.get_flows()
    # n3 removed; group g1 no longer lists it; n2 wires no longer reference it
    g1 = next(f for f in flows if f["id"] == "g1")
    n2 = next(f for f in flows if f["id"] == "n2")
    assert "n3" not in g1["nodes"]
    assert all("n3" not in out for out in n2["wires"])


@pytest.mark.asyncio
async def test_delete_tab_refused(fake_client, settings_auto, tmp_path):
    from nrha_mcp.backup import BackupStore
    store = BackupStore(str(tmp_path))
    with pytest.raises(NRError):
        await edit.delete_nodes(fake_client, store, settings_auto, node_ids=["tab1"], confirm=True)


@pytest.mark.asyncio
async def test_create_nodes_unknown_tab_rejected(fake_client, settings_auto, tmp_path):
    store = BackupStore(str(tmp_path))
    with pytest.raises(NRError):
        await edit.create_nodes(fake_client, store, settings_auto,
                                nodes=[{"id": "x", "type": "debug", "z": "no_such_tab"}],
                                confirm=True)


@pytest.mark.asyncio
async def test_restore_backup_redeploys(fake_client, settings_auto, tmp_path):
    store = BackupStore(str(tmp_path))
    original_flows = [{"id": "tab1", "type": "tab", "label": "Test"}]
    backup_path = store.snapshot(original_flows, "test snapshot")
    res = await edit.restore_backup(fake_client, store, settings_auto,
                                    path=str(backup_path), confirm=True)
    assert res["deployed"] is True
    deployed_flows, _ = await fake_client.get_flows()
    assert deployed_flows == original_flows


@pytest.mark.asyncio
async def test_create_tab_and_nodes_in_one_call(fake_client, settings_auto, tmp_path):
    # A new tab plus nodes that target it, all in a single create — the nodes'
    # `z` must validate against the tab being created in the same batch.
    store = BackupStore(str(tmp_path))
    res = await edit.create_nodes(fake_client, store, settings_auto, nodes=[
        {"id": "tabX", "type": "tab", "label": "MCP Test"},
        {"id": "injX", "type": "inject", "z": "tabX", "name": "tick", "wires": [["dbgX"]]},
        {"id": "dbgX", "type": "debug", "z": "tabX", "name": "dbg", "wires": [[]]},
    ], confirm=True)
    assert res["deployed"] is True
    flows, _ = await fake_client.get_flows()
    ids = {f["id"] for f in flows}
    assert {"tabX", "injX", "dbgX"} <= ids


@pytest.mark.asyncio
async def test_delete_empty_tab(settings_auto, tmp_path):
    client = FakeNRClient(flows=SAMPLE_FLOWS + [{"id": "tab2", "type": "tab", "label": "TMP"}])
    store = BackupStore(str(tmp_path))
    res = await edit.delete_nodes(client, store, settings_auto, node_ids=["tab2"], confirm=True)
    assert res["deployed"] is True
    flows, _ = await client.get_flows()
    assert all(f["id"] != "tab2" for f in flows)


@pytest.mark.asyncio
async def test_delete_tab_with_nodes_reports_count(fake_client, settings_auto, tmp_path):
    store = BackupStore(str(tmp_path))
    with pytest.raises(NRError, match="4 object"):   # n1, n2, n3, g1
        await edit.delete_nodes(fake_client, store, settings_auto, node_ids=["tab1"], confirm=True)


@pytest.mark.asyncio
async def test_delete_tab_together_with_all_its_nodes(fake_client, settings_auto, tmp_path):
    store = BackupStore(str(tmp_path))
    res = await edit.delete_nodes(fake_client, store, settings_auto,
                                  node_ids=["tab1", "n1", "n2", "n3", "g1"], confirm=True)
    assert res["deployed"] is True
    flows, _ = await fake_client.get_flows()
    assert [f["id"] for f in flows] == ["srv1"]


@pytest.mark.asyncio
async def test_delete_tab_with_scoped_config_node_refused(settings_auto, tmp_path):
    client = FakeNRClient(flows=[{"id": "tab2", "type": "tab", "label": "TMP"},
                                 {"id": "cfg", "type": "server", "z": "tab2", "name": "scoped"}])
    store = BackupStore(str(tmp_path))
    with pytest.raises(NRError, match="1 object"):
        await edit.delete_nodes(client, store, settings_auto, node_ids=["tab2"], confirm=True)


@pytest.mark.asyncio
async def test_restore_backup_bypasses_gate(settings_auto, tmp_path):
    bad = [{"id": "t", "type": "tab", "label": "T"},
           {"id": "a", "type": "debug", "z": "t", "x": 100, "y": 100, "wires": [["ghost"]]}]
    store = BackupStore(str(tmp_path))
    path = store.snapshot(bad, "bad")
    client = FakeNRClient([{"id": "t", "type": "tab", "label": "T"}])
    res = await edit.restore_backup(client, store, settings_auto, path=str(path), confirm=True)
    assert res["deployed"] is True


async def test_create_nodes_new_group_gets_box(fake_client, settings_auto, tmp_path):
    store = BackupStore(str(tmp_path))
    tab = next(f["id"] for f in SAMPLE_FLOWS if f.get("type") == "tab")
    nodes = [
        {"id": "ng", "type": "group", "z": tab, "name": "G", "nodes": ["na", "nb"]},
        {"id": "na", "type": "inject", "z": tab, "g": "ng", "wires": [["nb"]]},
        {"id": "nb", "type": "debug", "z": tab, "g": "ng", "wires": []},
    ]
    res = await edit.create_nodes(fake_client, store, settings_auto, nodes=nodes, confirm=True)
    assert res["deployed"] is True
    posted = {n["id"]: n for n in fake_client.post_calls[-1][0]}
    g = posted["ng"]
    for m in ("na", "nb"):
        assert g["x"] < posted[m]["x"] < g["x"] + g["w"] and g["y"] < posted[m]["y"] < g["y"] + g["h"]


async def test_create_nodes_joins_existing_group(settings_auto, tmp_path):
    from nrha_mcp import geometry
    seed = [{"id": "t", "type": "tab", "label": "T"},
            {"id": "G", "type": "group", "z": "t", "nodes": ["a"]},
            {"id": "a", "type": "function", "z": "t", "g": "G", "x": 100, "y": 100, "wires": []}]
    client = FakeNRClient(geometry.refit(seed, {"G"}))
    await edit.create_nodes(client, BackupStore(str(tmp_path)), settings_auto,
                            nodes=[{"id": "n", "type": "function", "z": "t", "g": "G"}], confirm=True)
    posted = {n["id"]: n for n in client.post_calls[-1][0]}
    assert posted["G"]["nodes"] == ["a", "n"]
    assert geometry._inside(geometry.node_rect(posted["n"], {}), geometry.node_rect(posted["G"], {}))


async def test_create_nodes_cross_tab_group_refused(settings_auto, tmp_path):
    seed = [{"id": "t", "type": "tab"}, {"id": "u", "type": "tab"},
            {"id": "G", "type": "group", "z": "t", "nodes": ["a"]},
            {"id": "a", "type": "function", "z": "t", "g": "G", "x": 100, "y": 100, "wires": []}]
    client = FakeNRClient(seed)
    res = await edit.create_nodes(client, BackupStore(str(tmp_path)), settings_auto,
                                  nodes=[{"id": "n", "type": "function", "z": "u", "g": "G"}], confirm=True)
    assert res["deployed"] is False and "refused" in res
    assert any(e["code"] == "bad_g" for e in res["checks"]["validation"])
    assert client.post_calls == []


async def test_create_nodes_config_node_not_placed(fake_client, settings_auto, tmp_path):
    store = BackupStore(str(tmp_path))
    await edit.create_nodes(fake_client, store, settings_auto,
                            nodes=[{"id": "cfgx", "type": "mqtt-broker", "z": ""}], confirm=True)
    posted = {n["id"]: n for n in fake_client.post_calls[-1][0]}
    assert "x" not in posted["cfgx"] and "y" not in posted["cfgx"]


@pytest.mark.asyncio
async def test_delete_nodes_cleans_links_and_group_refs(settings_auto, tmp_path):
    flows = [{"id": "t", "type": "tab"},
             {"id": "P", "type": "group", "z": "t", "nodes": ["C"]},
             {"id": "C", "type": "group", "z": "t", "g": "P", "nodes": []},
             {"id": "G", "type": "group", "z": "t", "nodes": []},
             {"id": "M", "type": "debug", "z": "t", "g": "C", "wires": []},
             {"id": "lo", "type": "link out", "z": "t", "links": ["li"], "wires": []},
             {"id": "li", "type": "link in", "z": "t", "links": ["lo"], "wires": [[]]}]
    c = FakeNRClient(flows=flows)
    res = await edit.delete_nodes(c, BackupStore(str(tmp_path)), settings_auto,
                                  node_ids=["li", "C"], confirm=True)
    assert res["deployed"] is True, res
    got = {n["id"]: n for n in c._flows}
    assert got["lo"]["links"] == []
    assert got["M"]["g"] == "P"


@pytest.mark.asyncio
async def test_delete_nested_group_adds_members_to_surviving_ancestor_nodes(settings_auto, tmp_path):
    flows = [{"id": "t", "type": "tab"},
             {"id": "G", "type": "group", "z": "t", "nodes": ["P"]},
             {"id": "P", "type": "group", "z": "t", "g": "G", "nodes": ["n1", "n2"]},
             {"id": "n1", "type": "debug", "z": "t", "g": "P", "wires": []},
             {"id": "n2", "type": "debug", "z": "t", "g": "P", "wires": []}]
    c = FakeNRClient(flows=flows)
    res = await edit.delete_nodes(c, BackupStore(str(tmp_path)), settings_auto,
                                  node_ids=["P"], confirm=True)
    assert res["deployed"] is True, res
    got = {n["id"]: n for n in c._flows}
    assert got["n1"]["g"] == got["n2"]["g"] == "G"
    assert sorted(got["G"]["nodes"]) == ["n1", "n2"]


@pytest.mark.asyncio
async def test_delete_group_chain_members_land_on_nearest_surviving_ancestor(settings_auto, tmp_path):
    flows = [{"id": "t", "type": "tab"},
             {"id": "G", "type": "group", "z": "t", "nodes": ["M"]},
             {"id": "M", "type": "group", "z": "t", "g": "G", "nodes": ["P"]},
             {"id": "P", "type": "group", "z": "t", "g": "M", "nodes": ["n1"]},
             {"id": "n1", "type": "debug", "z": "t", "g": "P", "wires": []}]
    c = FakeNRClient(flows=flows)
    res = await edit.delete_nodes(c, BackupStore(str(tmp_path)), settings_auto,
                                  node_ids=["P", "M"], confirm=True)
    assert res["deployed"] is True, res
    got = {n["id"]: n for n in c._flows}
    assert got["n1"]["g"] == "G"
    assert got["G"]["nodes"] == ["n1"]


@pytest.mark.asyncio
async def test_delete_group_moves_surviving_subgroup_to_ancestor(settings_auto, tmp_path):
    flows = [{"id": "t", "type": "tab"},
             {"id": "G", "type": "group", "z": "t", "nodes": ["P"]},
             {"id": "P", "type": "group", "z": "t", "g": "G", "nodes": ["S", "n2"]},
             {"id": "S", "type": "group", "z": "t", "g": "P", "nodes": ["n1"]},
             {"id": "n1", "type": "debug", "z": "t", "g": "S", "x": 200, "y": 100, "wires": []},
             {"id": "n2", "type": "debug", "z": "t", "g": "P", "x": 200, "y": 200, "wires": []}]
    c = FakeNRClient(flows=flows)
    res = await edit.delete_nodes(c, BackupStore(str(tmp_path)), settings_auto,
                                  node_ids=["P"], confirm=True)
    assert res["deployed"] is True, res
    got = {n["id"]: n for n in c._flows}
    assert got["S"]["g"] == got["n2"]["g"] == "G"
    assert sorted(got["G"]["nodes"]) == ["S", "n2"]
    assert got["n1"]["g"] == "S" and got["S"]["nodes"] == ["n1"]


async def test_create_nodes_joins_a_group_whose_nodes_is_null(settings_auto, tmp_path):
    seed = [{"id": "t", "type": "tab", "label": "T"},
            {"id": "G", "type": "group", "z": "t", "nodes": None, "x": 0, "y": 0, "w": 400, "h": 200}]
    client = FakeNRClient(seed)
    res = await edit.create_nodes(client, BackupStore(str(tmp_path)), settings_auto,
                                  nodes=[{"id": "n", "type": "function", "z": "t", "g": "G"}], confirm=True)
    assert res["deployed"] is True, res
    assert {n["id"]: n for n in client._flows}["G"]["nodes"] == ["n"]


async def test_delete_nested_group_reparents_into_an_ancestor_whose_nodes_is_null(settings_auto, tmp_path):
    flows = [{"id": "t", "type": "tab"},
             {"id": "G", "type": "group", "z": "t", "nodes": None},
             {"id": "P", "type": "group", "z": "t", "g": "G", "nodes": ["n1"]},
             {"id": "n1", "type": "debug", "z": "t", "g": "P", "wires": []},
             {"id": "w", "type": "debug", "z": "t", "wires": None},
             {"id": "li", "type": "link in", "z": "t", "links": None, "wires": [[]]}]
    c = FakeNRClient(flows=flows)
    res = await edit.delete_nodes(c, BackupStore(str(tmp_path)), settings_auto, node_ids=["P"], confirm=True)
    assert res["deployed"] is True, res
    got = {n["id"]: n for n in c._flows}
    assert got["n1"]["g"] == "G" and got["G"]["nodes"] == ["n1"]


async def test_create_nodes_wide_node_joins_inside_the_group_box(settings_auto, tmp_path):
    from nrha_mcp import geometry
    seed = [{"id": "t", "type": "tab", "label": "T"},
            {"id": "G", "type": "group", "z": "t", "nodes": ["a", "b"]},
            {"id": "a", "type": "function", "z": "t", "g": "G", "x": 200, "y": 300, "wires": []},
            {"id": "b", "type": "function", "z": "t", "g": "G", "x": 800, "y": 100, "wires": []}]
    seed = geometry.refit(seed, {"G"})  # the top-left corner is free: a centre-only check spills left
    box = geometry.node_rect(next(n for n in seed if n["id"] == "G"), {})
    client = FakeNRClient(seed)
    await edit.create_nodes(client, BackupStore(str(tmp_path)), settings_auto,
                            nodes=[{"id": "c", "type": "comment", "z": "t", "g": "G", "name": "w" * 40}], confirm=True)
    posted = {n["id"]: n for n in client.post_calls[-1][0]}
    assert geometry._inside(geometry.node_rect(posted["c"], {}), box)  # whole node, not only its centre
    assert geometry.node_rect(posted["G"], {}) == box


class _NoSnapshot:
    def snapshot(self, flows, label):
        return "/x"


@pytest.mark.parametrize("renames", [["A much longer subflow name"], ["A much longer subflow name", "X"]])
async def test_renaming_a_subflow_definition_refits_groups_of_its_unnamed_instances(renames, settings_auto):
    from nrha_mcp import geometry
    fl = [{"id": "t", "type": "tab", "label": "T"},
          {"id": "sf", "type": "subflow", "name": "H", "in": [{}], "out": [{}]},
          {"id": "G", "type": "group", "z": "t", "name": "G", "nodes": ["i"]},
          {"id": "i", "type": "subflow:sf", "z": "t", "g": "G", "x": 200, "y": 100, "wires": [[]]}]
    client = FakeNRClient(flows=geometry.refit(fl, {"G"}))
    for name in renames:
        r = await edit.safe_deploy(client, _NoSnapshot(), settings_auto, node_id="sf",
                                   fields={"name": name}, confirm=True)
        assert r["deployed"], r
    by = {n["id"]: n for n in client._flows}
    b = geometry.member_box(by, by["G"])
    assert (by["G"]["x"], by["G"]["y"], by["G"]["w"], by["G"]["h"]) == (b[0], b[1], b[2] - b[0], b[3] - b[1])
