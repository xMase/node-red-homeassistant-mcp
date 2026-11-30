import pytest

import copy

from nrha_mcp import edit, layout, subflow_edit
from nrha_mcp.client import NRError
from tests.conftest import FakeNRClient
from nrha_mcp.deploy import diff_flows, commit


def test_diff_detects_add_remove_change():
    before = [{"id": "a", "name": "x"}, {"id": "b"}]
    after = [{"id": "a", "name": "y"}, {"id": "c"}]
    d = diff_flows(before, after)
    assert d["added"] == ["c"]
    assert d["removed"] == ["b"]
    assert d["changed"] == {"a": {"name": {"before": "x", "after": "y"}}}


class StubStore:
    def __init__(self):
        self.snapshots = []
    def snapshot(self, flows, label):
        self.snapshots.append((flows, label))
        return f"/backups/{len(self.snapshots)}.json"


@pytest.mark.asyncio
async def test_propose_mode_does_not_write(fake_client, settings_propose):
    store = StubStore()
    def rebuild(flows):
        out = [dict(f) for f in flows]
        out.append({"id": "new", "type": "debug", "z": "tab1"})
        return out
    res = await commit(fake_client, store, settings_propose,
                       rebuild=rebuild, summary="add debug", confirm=False)
    assert res["deployed"] is False
    assert res["preview"]["added"] == ["new"]
    assert store.snapshots == []          # no backup taken on preview
    assert fake_client.post_calls == []    # nothing posted


@pytest.mark.asyncio
async def test_confirm_writes_and_backs_up(fake_client, settings_propose):
    store = StubStore()
    def rebuild(flows):
        out = [dict(f) for f in flows]
        out.append({"id": "new", "type": "debug", "z": "tab1"})
        return out
    res = await commit(fake_client, store, settings_propose,
                       rebuild=rebuild, summary="add debug", confirm=True)
    assert res["deployed"] is True
    assert len(store.snapshots) == 1       # backup before write
    assert len(fake_client.post_calls) == 1
    assert "new" in res["changes"]["added"]


@pytest.mark.asyncio
async def test_auto_mode_writes_without_confirm(fake_client, settings_auto):
    store = StubStore()
    rebuild = lambda flows: [dict(f) for f in flows] + [{"id": "new", "type": "debug", "z": "tab1"}]
    res = await commit(fake_client, store, settings_auto,
                       rebuild=rebuild, summary="add", confirm=False)
    assert res["deployed"] is True


@pytest.mark.asyncio
async def test_conflict_triggers_single_retry(settings_auto):
    # client whose rev changes once between read and write, then settles
    from tests.conftest import FakeNRClient
    client = FakeNRClient()
    store = StubStore()
    calls = {"n": 0}
    real_post = client.post_flows
    async def flaky_post(flows, rev):
        calls["n"] += 1
        if calls["n"] == 1:
            client._rev = "moved"          # simulate concurrent change
            raise __import__("nrha_mcp.client", fromlist=["NRConflictError"]).NRConflictError("x")
        return await real_post(flows, rev)
    client.post_flows = flaky_post
    rebuild = lambda flows: [dict(f) for f in flows] + [{"id": "new", "type": "debug", "z": "tab1"}]
    res = await commit(client, store, settings_auto, rebuild=rebuild, summary="retry", confirm=True)
    assert res["deployed"] is True
    assert calls["n"] == 2                  # retried once after conflict


# --- refit + gate -----------------------------------------------------------

from nrha_mcp.client import NRConflictError
from tests.conftest import FakeNRClient


def _n(i, x, y, **kw):
    return {"id": i, "type": "debug", "z": "t", "name": i, "x": x, "y": y, "wires": [], **kw}


def _grp(i, members, x, y, w, h):
    return {"id": i, "type": "group", "z": "t", "name": i, "nodes": members,
            "x": x, "y": y, "w": w, "h": h}


def _tab():
    return {"id": "t", "type": "tab", "label": "T"}


def _moved(node_id, **fields):
    def rebuild(flows):
        return [{**n, **fields} if n["id"] == node_id else dict(n) for n in flows]
    return rebuild


async def test_commit_refits_group_on_member_move(settings_propose):
    flows = [_tab(), _n("a", 200, 200, g="g"), _grp("g", ["a"], 100, 100, 200, 200)]
    client = FakeNRClient(flows)
    res = await commit(client, StubStore(), settings_propose,
                       rebuild=_moved("a", x=400), summary="mv")
    assert "w" in res["preview"]["changed"]["g"]
    assert "checks" in res


async def test_commit_refuses_new_group_overlap(settings_auto):
    flows = [_tab(), _grp("A", [], 100, 100, 200, 200), _grp("B", [], 600, 100, 200, 200)]
    client, store = FakeNRClient(flows), StubStore()
    res = await commit(client, store, settings_auto,
                       rebuild=_moved("B", x=150), summary="mv", confirm=True)
    assert res["deployed"] is False
    assert "nr_arrange_groups" in res["hint"]
    assert res["refused"] and res["checks"]["layout"]
    assert client.post_calls == [] and store.snapshots == []


async def test_commit_refuses_in_propose_preview(settings_propose):
    flows = [_tab(), _grp("A", [], 100, 100, 200, 200), _grp("B", [], 600, 100, 200, 200)]
    client, store = FakeNRClient(flows), StubStore()
    res = await commit(client, store, settings_propose, rebuild=_moved("B", x=150), summary="mv")
    assert res["deployed"] is False and res["refused"] and "hint" in res
    assert res["checks"]["layout"]
    assert "next" not in res  # a refused change is never offered for confirm
    assert client.post_calls == [] and store.snapshots == []


async def test_commit_existing_overlap_does_not_block(settings_auto):
    flows = [_tab(), _grp("A", [], 100, 100, 200, 200), _grp("B", [], 150, 100, 200, 200),
             _n("a", 1000, 1000)]
    res = await commit(FakeNRClient(flows), StubStore(), settings_auto,
                       rebuild=_moved("a", name="renamed"), summary="r", confirm=True)
    assert res["deployed"] is True


async def test_commit_refuses_new_validation_error(settings_auto):
    flows = [_tab(), _n("a", 100, 100)]
    client = FakeNRClient(flows)
    res = await commit(client, StubStore(), settings_auto,
                       rebuild=_moved("a", wires=[["ghost"]]), summary="w", confirm=True)
    assert res["deployed"] is False
    assert "validation" in res["hint"]
    assert client.post_calls == []


async def test_commit_refuses_malformed_change(settings_auto):
    flows = [_tab(), _grp("G", [], 100, 100, 200, 200), _n("a", 1000, 1000)]
    client, store = FakeNRClient(flows), StubStore()
    res = await commit(client, store, settings_auto,
                       rebuild=_moved("a", g=["G"]), summary="g", confirm=True)
    assert res["deployed"] is False and "in the change" in res["refused"]
    assert [f["message"] for f in res["checks"]["validation"]] == ["Node 'a': 'g' must be a string"]
    assert res["preview"]["changed"]["a"]["g"]["after"] == ["G"]  # the refused change stays visible
    assert client.post_calls == [] and store.snapshots == []


async def test_commit_refuses_existing_malformed_before_rebuild(settings_auto):
    flows = [_tab(), _n("a", 100, 100, g=["G"]), _n("b", 400, 100)]
    client, store = FakeNRClient(flows), StubStore()

    def rebuild(fl):
        raise AssertionError("rebuild must not run on malformed flows")
    res = await commit(client, store, settings_auto, rebuild=rebuild, summary="r", confirm=True)
    assert res["deployed"] is False and "already in Node-RED" in res["refused"]
    assert "editor" in res["hint"]
    assert client.post_calls == [] and store.snapshots == []


async def test_commit_reports_new_warning_without_blocking(settings_auto):
    flows = [_tab(), _n("a", 100, 100)]

    def rebuild(fl):
        return [dict(n) for n in fl] + [_n("b", 100, 100)]
    res = await commit(FakeNRClient(flows), StubStore(), settings_auto,
                       rebuild=rebuild, summary="add", confirm=True)
    assert res["deployed"] is True
    assert res["checks"]["layout"][0]["code"] == "node-overlap"


async def test_commit_gate_false_skips_refit_and_gate(settings_auto):
    flows = [_tab(), _grp("A", [], 100, 100, 200, 200), _grp("B", [], 600, 100, 200, 200)]
    res = await commit(FakeNRClient(flows), StubStore(), settings_auto,
                       rebuild=_moved("B", x=150), summary="r", confirm=True, gate=False)
    assert res["deployed"] is True
    assert "checks" not in res


async def test_commit_conflict_retry_reruns_gate(settings_auto):
    base = [_tab(), _grp("A", [], 100, 100, 200, 200), _grp("B", [], 600, 100, 200, 200)]
    # The first post raises a conflict and swaps in fresh flows (same groups plus node m).
    # rebuild moves B to x=1000 on its first call (no overlap) and to x=150 on the re-run
    # (overlaps A), so only the retry's gate can refuse.
    fresh = [_tab(), _grp("A", [], 100, 100, 200, 200), _grp("B", [], 600, 100, 200, 200),
             _n("m", 1, 1)]

    class Conflicting(FakeNRClient):
        async def post_flows(self, flows, rev):
            self.post_calls.append((flows, rev))
            self._flows = copy.deepcopy(fresh)
            self._rev = "r1"
            raise NRConflictError("rev mismatch")

    client = Conflicting(base)
    calls = []

    def rebuild(flows):
        calls.append(1)
        x = 150 if len(calls) > 1 else 1000  # overlap only on the re-run
        return [{**n, "x": x} if n["id"] == "B" else dict(n) for n in flows]

    store = StubStore()
    res = await commit(client, store, settings_auto, rebuild=rebuild, summary="s", confirm=True)
    assert res["deployed"] is False and "refused" in res
    assert len(client.post_calls) == 1
    assert len(store.snapshots) == 1


@pytest.mark.parametrize("call", [
    lambda c, s, st: edit.add_wire(c, s, st, from_id="a", output_index=0, to_id="b"),
    lambda c, s, st: subflow_edit.instantiate_subflow(c, s, st, subflow="S", z="t1"),
    lambda c, s, st: subflow_edit.add_subflow_port(c, s, st, subflow="S"),
    lambda c, s, st: subflow_edit.remove_subflow_port(c, s, st, subflow="S", index=0),
    lambda c, s, st: subflow_edit.delete_subflow(c, s, st, subflow="S"),
    lambda c, s, st: subflow_edit.create_subflow(
        c, s, st, name="N", internal_nodes=[{"id": "i1", "type": "function"}], outputs=[]),
    lambda c, s, st: layout.tidy_layout(c, s, st, flow="T"),
    lambda c, s, st: layout.arrange_groups(c, s, st, flow="T"),
    lambda c, s, st: layout.decouple_groups(c, s, st, flow="T"),
])
async def test_lookup_tools_refuse_existing_malformed(settings_auto, call):
    flows = [
        {"id": "t1", "type": "tab", "label": "T"},
        {"id": "a", "type": "inject", "z": "t1", "x": 100, "y": 100, "wires": [[]]},
        {"id": "b", "type": "debug", "z": "t1", "x": 300, "y": 100},
        {"id": "sf", "type": "subflow", "name": "S", "in": [], "out": []},
        {"type": "inject", "z": "t1"},
        {"id": "sf2", "type": "subflow", "name": 5},
    ]
    client = FakeNRClient(flows)
    with pytest.raises(NRError, match="already in Node-RED"):
        await call(client, StubStore(), settings_auto)
    assert client.post_calls == []


# --- no-op writes -----------------------------------------------------------

@pytest.mark.parametrize("confirm", [False, True])
async def test_noop_commit_writes_nothing(fake_client, settings_propose, confirm):
    store = StubStore()
    res = await commit(fake_client, store, settings_propose, rebuild=lambda f: [dict(n) for n in f],
                       summary="noop", confirm=confirm)
    assert res["deployed"] is False and res["changed"] is False and "next" not in res
    assert res["summary"] == "noop" and "checks" in res
    assert store.snapshots == [] and fake_client.post_calls == []


async def test_tab_reorder_is_still_deployed(fake_client, settings_auto):
    res = await commit(fake_client, StubStore(), settings_auto, rebuild=lambda f: list(reversed(f)),
                       summary="reorder", gate=False)
    assert res["deployed"] is True


async def test_conflict_retry_noop_when_other_client_did_it(settings_auto):
    c = FakeNRClient()
    target = [dict(n) for n in c._flows] + [{"id": "new", "type": "debug", "z": "tab1"}]

    async def post(flows, rev):
        c._flows, c._rev = [dict(n) for n in target], "moved"  # the other client deployed the same change
        raise NRConflictError("x")
    c.post_flows = post
    store = StubStore()
    res = await commit(c, store, settings_auto, gate=False, summary="add",
                       rebuild=lambda f: f if any(n["id"] == "new" for n in f) else [dict(n) for n in f] + [target[-1]])
    assert res["deployed"] is False and res["changed"] is False and len(store.snapshots) == 1
