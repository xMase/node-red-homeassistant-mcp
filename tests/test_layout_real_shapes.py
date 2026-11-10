"""Regression: tidy and arrange on anonymized real-world flows add no layout findings.

The fixture keeps only geometry (types, coordinates, groups, wires; names replaced by strings of
the same rendered width). Before the size-aware spacing, stray and pack fixes these tabs gained
up to 79 node overlaps.
"""

import json
from pathlib import Path

import pytest

from nrha_mcp import geometry, layout
from nrha_mcp.backup import BackupStore
from tests.conftest import FakeNRClient

FLOWS = json.loads((Path(__file__).parent / "fixtures" / "real_layout_shapes.json").read_text())
TABS = [n["label"] for n in FLOWS if n["type"] == "tab"]


@pytest.mark.asyncio
@pytest.mark.parametrize("tab", TABS)
@pytest.mark.parametrize("tool", [layout.tidy_layout, layout.arrange_groups], ids=["tidy", "arrange"])
async def test_real_shapes_gain_no_findings(tool, tab, settings_auto, tmp_path):
    c = FakeNRClient(flows=FLOWS)
    res = await tool(c, BackupStore(str(tmp_path)), settings_auto, flow=tab, confirm=True)
    assert res["deployed"] is True, res
    assert geometry.new_findings(FLOWS, c._flows) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("tab", ["Shape B", "Shape C"])
async def test_real_shapes_decouple_gains_no_findings(tab, settings_auto, tmp_path):
    c = FakeNRClient(flows=FLOWS)
    res = await layout.decouple_groups(c, BackupStore(str(tmp_path)), settings_auto, flow=tab, confirm=True)
    assert res["deployed"] is True, res
    assert geometry.new_findings(FLOWS, c._flows) == []
