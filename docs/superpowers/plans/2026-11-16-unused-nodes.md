# Unused-node warnings Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `validate_flows` reports nodes a flow does not use as `unused_*` warnings with a `certain:` / `verify:` message prefix.

**Architecture:** One private pass `_check_unused` in `src/nrha_mcp/validate.py`, called at the end of `validate_flows` on the well-formed nodes, appending to `warnings`. No new tool, no client change; `nr_validate_flow` and `deploy.commit`'s before/after warning diff pick the codes up unchanged.

**Tech Stack:** Python 3.11+, pytest (`asyncio_mode = "auto"`).

**Spec:** `docs/superpowers/specs/2026-11-16-unused-nodes-design.md`

## Global Constraints

- Warnings only: `valid` and `errors` never change because of these rules.
- Finding shape stays `{code, node_id, message}` (+ `focus` via `_finding`); certainty is the message prefix `certain:` or `verify:`.
- Codes exactly: `unused_link_in`, `unused_config`, `unused_context_write`, `unused_isolated`.
- Disabled nodes (`d: true`) are never candidates.
- Subflow definition port wires count as wires: `in[].wires[].id` = that member has an input; `out[].wires[]` / `status.wires[]` entries (they carry `port`) = that member has an output.
- Tool count stays 39; no change to `tests/test_server_smoke.py` or `scripts/smoke_e2e.py` tool lists.
- Messages must be deterministic (reader ids sorted): `deploy._vkey` keys on the message.

## Review Focus

1. A member of a subflow definition wired only through the subflow ports must not be flagged — test `test_subflow_port_wires_count`.
2. Key `k1` must not count as read by a node that only mentions `k10` — test `test_context_key_whole_word`.
3. A flow-scope dynamic reader on ANOTHER tab must not downgrade a candidate to `verify`; a global-scope one must — tests `test_context_dynamic_reader_scope`.
4. Malformed nodes (wrong field types) must not crash the pass — it runs on the `ok` list only; covered by existing `test_wrong_field_types_reported_without_crash` staying green.
5. Cost on a real instance (~800 nodes, run twice per write by `deploy.commit`): referenced values are collected in one pass per call, never per pair — checked in Task 2 Step 3 timing.

---

### Task 1: `_check_unused` and its tests

**Files:**
- Modify: `src/nrha_mcp/validate.py` (new `_check_unused`; one call in `validate_flows` after `_check_links`)
- Test: `tests/test_validate.py` (append)

**Interfaces:**
- Produces: `_check_unused(ok: list[dict], warnings: list[dict], focus_ids) -> None` — appends findings built with `_finding(code, node_id, message, focus_ids)`.

Rules (from the spec, verbatim in behaviour):

| Code | Candidate when | Prefix |
|---|---|---|
| `unused_link_in` | type `link in`, id in no `links` of any `link out` / `link call` | `certain:`; `verify:` if any `link call` has `linkType == "dynamic"` |
| `unused_config` | no `x`, type not in `tab`/`subflow`/`group`/`ui_base`/`global-config`, id not equal to any string value (recursively, any depth) of any other node | `certain:` |
| `unused_context_write` | no output (own `wires` empty and not fed to a subflow out/status port), writes ≥1 key (`outputProperties[].propertyType in {flow, global}` → `property`; change `rules[]` with `t == "set"` and `pt in {flow, global}` → `p`), and every written key matches `\bKEY\b` in no other node's JSON | `certain:` if no dynamic reader in scope, else `verify:` listing the reader ids sorted. Scope: nodes with the same `z` for `flow`, all nodes for `global`. Dynamic reader: `func` or `initialize` matches `\b(flow|global)\.(get\(\s*[^'"\s)]|keys\()` with the matching scope word |
| `unused_isolated` | has a `wires` key, type not `comment` / `link in`, no input (no node wires to it, no subflow in-port feeds it), no output (as above), no non-empty `links`; skip if `entityConfig` present, if type is `function` with non-blank `initialize`, if type starts with `ui_` or `ui-`; also skip if `unused_context_write` already flagged it | always `verify:` with text "no wire in or out; check the type does not act on its own" |

- [ ] **Step 1: Write the failing tests** (append to `tests/test_validate.py`; build tiny flows with `_tab()` and inline dicts; helper `def _unused(flows): return {(w["code"], w["node_id"]): w["message"] for w in validate_flows(flows)["warnings"] if w["code"].startswith("unused_")}`)

```python
def test_unused_link_in():
    li = {"id": "li", "type": "link in", "z": "t1", "x": 0, "y": 0, "links": [], "wires": [["d"]]}
    d = {"id": "d", "type": "debug", "z": "t1", "x": 0, "y": 0, "wires": []}
    u = _unused([_tab(), li, d])
    assert u[("unused_link_in", "li")].startswith("certain:")
    lo = {"id": "lo", "type": "link out", "z": "t1", "x": 0, "y": 0, "links": ["li"], "wires": []}
    assert ("unused_link_in", "li") not in _unused([_tab(), li, d, lo])
    dyn = {"id": "lc", "type": "link call", "z": "t1", "x": 0, "y": 0, "linkType": "dynamic", "links": [], "wires": [[]]}
    assert _unused([_tab(), li, d, dyn])[("unused_link_in", "li")].startswith("verify:")

def test_unused_config():
    c = {"id": "c1", "type": "mqtt-broker"}
    assert _unused([_tab(), c])[("unused_config", "c1")].startswith("certain:")
    user = {"id": "m", "type": "mqtt in", "z": "t1", "x": 0, "y": 0, "broker": "c1", "wires": [["d"]]}
    d = {"id": "d", "type": "debug", "z": "t1", "x": 0, "y": 0, "wires": []}
    assert ("unused_config", "c1") not in _unused([_tab(), c, user, d])
    assert not _unused([_tab(), {"id": "u", "type": "ui_base"}, {"id": "gc", "type": "global-config"}])
```

Plus these tests, each a few lines in the same style (a server-state-changed `s1` on `t1` with `"wires": [[]]` and `outputProperties: [{"property": "k1", "propertyType": "flow", "value": "", "valueType": "entityState"}]`):
- `test_context_write_unread_is_certain` → `("unused_context_write","s1")` starts `certain:`; and no `unused_isolated` for `s1`.
- `test_context_write_read_literal` → add function on `t1` with `func: "return flow.get('k1')"` wired from an inject → no `unused_context_write`.
- `test_context_key_whole_word` → only reader mentions `k10` → still flagged.
- `test_context_dynamic_reader_scope` → function `f9` on `t1` with `func: "flow.get(K)"` → message starts `verify:` and contains `f9`; same function on tab `t2` instead → `certain:`; writer with `propertyType: "global"` and dynamic `global.get(K)` on `t2` → `verify:`.
- `test_change_node_set_flow` → change node `ch` with `rules: [{"t": "set", "p": "k2", "pt": "flow"}]`, `"wires": [[]]`, fed by an inject → flagged `unused_context_write`.
- `test_context_write_with_output_not_flagged` → `s1` with `"wires": [["d"]]` → no `unused_*` for `s1`.
- `test_unused_isolated` → `api-call-service` `a1` with `"wires": [[]]`, nothing wires to it → `("unused_isolated","a1")` starts `verify:`. No finding for: same with `entityConfig: "ec"` (and a config `ec` referenced by it), `function` with `initialize: "x=1"`, type `ui_text`, type `comment`, `a1` with `d: True`.
- `test_subflow_port_wires_count` → subflow def `{"id":"sf","type":"subflow","in":[{"wires":[{"id":"n1"}]}],"out":[{"wires":[{"id":"n1","port":0}]}]}` and `n1` (`function`, `z: "sf"`, `"wires": [[]]`) → no `unused_*` for `n1`; a writer `s2` in `sf` with `"wires": [[]]` fed to `out` → no `unused_context_write`.
- `test_unused_is_warning_only` → any flagged flow above keeps `validate_flows(...)["valid"] is True`.

- [ ] **Step 2: Run to verify they fail**

Run: `.venv/bin/pytest tests/test_validate.py -k "unused or context or subflow_port or change_node" -q`
Expected: FAIL (no `unused_*` codes yet).

- [ ] **Step 3: Implement `_check_unused(ok, warnings, focus_ids)` in `src/nrha_mcp/validate.py`** and call it as the last line before `return` in `validate_flows`. Collect once per call: input set (all `wires` targets + subflow in-port ids), output-fed set (subflow out/status port ids), all link targets, the set of every string value of every node (recursive), and `json.dumps` per node for the key search. Put the `ui_base` / `global-config` skip behind `# shortcut: editor's hasUsers:false types, add one when a new palette type is wrongly flagged`.

- [ ] **Step 4: Run to verify they pass**

Run: `.venv/bin/pytest tests/test_validate.py -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/nrha_mcp/validate.py tests/test_validate.py
git commit -m "feat(validate): warn on unused link-in, config, context-write and isolated nodes"
```

### Task 2: docstring, suite fallout, real-data acceptance

**Files:**
- Modify: `src/nrha_mcp/server.py` (`nr_validate_flow` docstring)
- Modify: tests elsewhere ONLY if they assert an empty warning list on a fixture that is deliberately unwired (filter out `unused_*` codes there; do not rewire fixtures, do not relax other assertions)

**Interfaces:**
- Consumes: Task 1's `unused_*` warnings.

- [ ] **Step 1: Docstring** — append to `nr_validate_flow`'s docstring one sentence: "Also warns `unused_*` (orphan link in, unreferenced config node, context write nobody reads, isolated node); each message starts `certain:` or `verify:` — check `verify:` ones, then delete with nr_delete_nodes."

- [ ] **Step 2: Full suite**

Run: `.venv/bin/pytest -q`
Expected: all pass (432 before this plan + Task 1's new tests). Fix only fallout of the kind named under Files.

- [ ] **Step 3: Real-data acceptance (offline, no Node-RED access)**

Run: `.venv/bin/python -c "import json,time;from nrha_mcp.validate import validate_flows as v;f=json.load(open('.tmp/prod-live-esposizione-unused.json'));t=time.time();w=[(x['code'],x['node_id'],x['message'][:7]) for x in v(f)['warnings'] if x['code'].startswith('unused_')];print(round(time.time()-t,3));print(*sorted(w),sep='\n')"`
Expected exactly these 5 rows:
```
('unused_context_write', '5e0a501100001003', 'verify:')
('unused_context_write', '5e0a501100001004', 'verify:')
('unused_isolated', '10c183ca23d42f6b', 'verify:')
('unused_isolated', '3d8d33dae78aa663', 'verify:')
('unused_link_in', 'muovi_tapparella_lucernaio', 'certain:')
```
and the time under 0.5 s. Any other row is a false positive to bring back to the user, not to suppress.

- [ ] **Step 4: Commit**

```bash
git add src/nrha_mcp/server.py tests/
git commit -m "docs(validate): nr_validate_flow names the unused_* warnings"
```
