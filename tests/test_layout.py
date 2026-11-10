# tests/test_layout.py
from nrha_mcp import layout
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
