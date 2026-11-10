# Layout Engine (Phase 1) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The server places new nodes, keeps group boxes correct, refuses writes that create new layout or consistency errors, deploys with type `nodes`, and can check, tidy, arrange and decouple an existing tab.

**Architecture:** A pure `geometry.py` (editor formulas, lint, refit) is used by `deploy.commit` (refit + gate on every write) and by a new `layout.py` (placement in `nr_create_nodes`, and the four layout tools, each a pure `rebuild` handed to `commit`).

**Tech Stack:** Python 3.11+, mcp 2.x `MCPServer`, httpx, pytest + pytest-asyncio (`asyncio_mode = "auto"`), Playwright MCP (Task 0 only).

**Spec:** `docs/superpowers/specs/2026-11-10-layout-editing-readonly-design.md` (§1, §2, §3, §8, Testing, Attribution; Phase 1).

## Global Constraints

- Every flow write goes through `deploy.commit` with a pure `rebuild(flows) -> proposed` (deep-copy, never mutate input).
- Adding a tool updates THREE places: `@mcp.tool()` in `src/nrha_mcp/server.py`; `expected` set **and** `len(names) == N` in `tests/test_server_smoke.py`; `EXPECTED_TOOLS` in `scripts/smoke_e2e.py`. `tests/test_tool_count_sync.py` must pass. Count after Phase 1: 35 → 39.
- Domain failures raise `NRError` subclasses; tools are thin `_wrap(...)` wrappers.
- Node `x`, `y` = node centre; group `x`, `y` = top-left, `w`, `h` = size. Grid 20 px.
- Constants (in `geometry.py`): `GRID = 20`, `NODE_W = 100`, `NODE_H = 30`, `GROUP_PAD = 25`, `BUTTON_W = 20`; (in `layout.py`): `COL_W = 180`, `ROW_H = 80`, `MARGIN = 40`, `GUTTER = 40`, `TARGET_RATIO = 1.6`.
- Nodes without numeric `x` and `y` are skipped by lint, refit and placement-as-obstacle (never crash on them).
- No new dependencies. No code copied from ljmerza/nodered-mcp.
- Code, comments, commit messages in English. Commits end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. No push.
- Run tests with `.venv/bin/pytest -q`; the full suite must stay green after every task.

## Review Focus

1. **Nested groups** (a group whose `g` is another group): lint must not report parent/child as `group-overlap`; refit must size the child before the parent. → tests in Task 2 and Task 3.
2. **Subflow definitions as containers** (`z` = subflow id): lint, placement and the tools work there exactly as on tabs. → tests in Task 3 and Task 6.
3. **Real-world partial data**: groups created through the API without `x/y/w/h`, config nodes without `z`/`x`, nodes without `x`/`y`. No crash, no false error. → tests in Task 2, Task 3, Task 5.
4. **Wire cycles** (feedback loops) in placement and tidy: column assignment must terminate and be deterministic. → tests in Task 7 and Task 8.
5. **A layout tool on a crowded tab must not dead-lock against the gate**: tidy/decouple grow boxes into neighbours; they must resolve their own new overlaps (repack) so the AI is never stuck. → tests in Task 8 and Task 10.

---

### Task 0: Editor geometry fixture (controller task — Opus session, not the implementer)

**Files:**
- Create: `tests/fixtures/editor_geometry.json`

- [ ] **Step 1:** `docker compose up -d nodered`; open `http://localhost:1880` with the Playwright MCP tools.
- [ ] **Step 2:** In the editor (via `browser_evaluate` on `RED.view.importNodes` + `RED.group` APIs, or by hand), build on a fresh tab: an `inject` named `tick`, a `function` named `a much longer function name for width`, a `switch` with 3 outputs named `sw`, a `debug` named `dbg`, a `link out` and a `link in` (labels hidden by default), a `function` named `short`. Group {tick, sw, dbg} as `G-outer`; inside it nest a group `G-inner` around {short}; put the long function and the two links in a group `G-links`. Deploy.
- [ ] **Step 3:** `GET /flows` (API v2) and save `{"flows": [...]}` as `tests/fixtures/editor_geometry.json` (only that tab's content + the tab node). Check no personal data is in it.
- [ ] **Step 4:** Commit: `test: editor-computed geometry fixture for layout tests`.

---

### Task 1: Deploy with type `nodes`

**Files:**
- Modify: `src/nrha_mcp/client.py:125-131` (`post_flows` header)
- Test: `tests/test_client.py`

**Interfaces:** Produces: `NRClient.post_flows` sends `Node-RED-Deployment-Type: nodes`.

- [ ] **Step 1: Failing test** `test_post_flows_uses_nodes_deployment_type`: with the httpx mock transport used elsewhere in `tests/test_client.py`, capture the POST request; `assert req.headers["Node-RED-Deployment-Type"] == "nodes"`.
- [ ] **Step 2:** Run `.venv/bin/pytest tests/test_client.py -q` → FAIL (`full`).
- [ ] **Step 3:** Change the header value to `"nodes"`. Leave `scripts/smoke_e2e.py`'s seed POST as is (it seeds an empty instance).
- [ ] **Step 4:** Full suite → PASS.
- [ ] **Step 5:** Commit `fix(client): deploy only modified nodes (Deployment-Type nodes)`.

---

### Task 2: `geometry.py` — sizes, boxes, refit

**Files:**
- Create: `src/nrha_mcp/geometry.py`
- Test: `tests/test_geometry.py`

**Interfaces:**
- Produces:
  - `text_width(text: str) -> float` — px at 14 px Helvetica.
  - `node_size(node: dict) -> tuple[int, int]` — `(w, h)`; junction `(0, 0)`.
  - `node_rect(node: dict) -> tuple[float, float, float, float] | None` — `(x1, y1, x2, y2)` from centre; `None` without numeric `x`/`y`. For `type == "group"`: `(x, y, x+w, y+h)` from stored fields, `None` if any missing.
  - `member_box(by_id: dict[str, dict], group: dict) -> tuple[float, float, float, float] | None` — editor box from members (`None` if no member has a rect).
  - `refit(flows: list[dict], group_ids: set[str]) -> list[dict]` — pure; deep copy with `x, y, w, h` of each listed group (and its ancestors) set to `member_box`, innermost first; ints snapped as the editor stores them (no grid snap). Groups whose `member_box` is `None` unchanged.
  - `groups_to_refit(before: list[dict], after: list[dict]) -> set[str]` — groups in `after` that are new without a complete `x/y/w/h`, or whose `nodes` list changed, or that have a direct member added/removed or whose `x`, `y`, `name`, `l`, `outputs` or `len(wires)` changed; plus all their ancestor groups.

Formulas (spec §1; editor `view.js:1006-1012`, `group.js:574-577`):

```
hidden label: l is False, or ("l" not in node and type in {"link in","link out","link call"})  → w = 30, h = max(30, outputs*15)
junction: (0, 0)
else: w = max(100, 20*ceil((label_w + 50 + (7 if has_inputs else 0)) / 20)); h = max(6 + 24*lines, outputs*15, 30)
label = name if non-empty else type; lines = label.split("\n"); label_w = max(text_width(line))
outputs = node["outputs"] if int-like else len(node.get("wires") or [])
has_inputs = type not in SOURCE_TYPES
SOURCE_TYPES = {"inject","link in","catch","status","complete","comment","http in","mqtt in","tcp in","udp in","websocket in","server-state-changed","trigger-state","poll-state","server-events","ha-time","ha-webhook","ha-tag","ha-zone","ha-device-trigger"}
BUTTON_SIDE = {"inject": "left", "debug": "right"}
member_box over direct members m with rect (x1,y1,x2,y2):
  x  = min(x1 - 25 - (20 if BUTTON_SIDE.get(type)=="left"  else 0))
  y  = min(y1 - 25)
  x2 = max(x2 + 25 + (20 if BUTTON_SIDE.get(type)=="right" else 0))
  y2 = max(y2 + 25)
  (a nested group member uses its stored rect with the same 25 padding)
```

Helvetica widths, units per 1000 em, ASCII 32..126 in order (`text_width = sum(widths)*14/1000`, any other char 556):

```
278 278 355 556 556 889 667 191 333 333 389 584 278 333 278 278 556 556 556 556 556 556 556 556 556 556 278 278 584 584 584 556 1015
667 667 722 722 667 611 778 722 278 500 667 556 833 722 778 667 778 722 667 611 722 667 944 667 667 611 278 278 278 469 556 333
556 556 500 556 556 278 556 556 222 222 500 222 833 556 556 556 556 333 500 278 556 500 722 500 500 500 334 260 334 584
```

- [ ] **Step 1: Failing tests:**
  - `test_node_size_hidden_label_link`: `node_size({"type":"link out","wires":[]}) == (30, 30)`.
  - `test_node_size_multi_output`: a `switch` named `sw` with `"outputs": 3` → `h == 45`.
  - `test_node_size_min_width`: `node_size({"type":"function","name":"a","wires":[[]]})[0] == 100`.
  - `test_refit_matches_editor_fixture`: load `tests/fixtures/editor_geometry.json`; strip `x,y,w,h` from every group; `refit(flows, all group ids)`; for each group `abs(diff) <= 20` on each of `x, y, w, h` vs the fixture; `y` and `h` exact (`== `) for groups whose members have one-line labels.
  - `test_refit_nested_inner_first`: fixture `G-inner` refit inside `G-outer`: outer box contains inner box.
  - `test_refit_skips_members_without_coords`: group whose members lack `x`/`y` → returned unchanged, no exception.
  - `test_groups_to_refit_member_moved_includes_ancestors`: move the node in `G-inner` → `{"G-inner id", "G-outer id"}`.
  - `test_groups_to_refit_unchanged_is_empty`: `groups_to_refit(f, deepcopy(f)) == set()`.
- [ ] **Step 2:** Run → FAIL (module missing).
- [ ] **Step 3:** Implement. If the fixture disagrees with the formula for nested groups, the fixture wins; record the rule in a one-line comment.
- [ ] **Step 4:** Run `tests/test_geometry.py` → PASS; full suite → PASS.
- [ ] **Step 5:** Commit `feat(geometry): editor node/group geometry and group refit`.

---

### Task 3: `geometry.py` — lint and new findings

**Files:**
- Modify: `src/nrha_mcp/geometry.py`
- Test: `tests/test_geometry.py`

**Interfaces:**
- Consumes: Task 2 functions.
- Produces:
  - `lint(flows: list[dict], container_id: str | None = None) -> list[dict]` — finding `{"code", "severity", "container", "ids", "message"}`, `ids` sorted list.
  - `new_findings(before: list[dict], after: list[dict]) -> list[dict]` — findings of `after` whose `(code, tuple(ids))` is not in `before`.

Rules (per container = `z`; skip anything with no rect):
- `group-overlap` (error): two group rects intersect with positive area and neither is an ancestor of the other.
- `group-escape` (error): a direct member's rect is not fully inside its group's stored rect. A group without a stored rect is not checked.
- `stray-in-group` (warning): a non-group node's rect is fully inside a group rect, and that group is neither the node's group nor an ancestor of it.
- `node-overlap` (warning): two non-group node rects intersect with positive area.

- [ ] **Step 1: Failing tests:** `test_lint_group_overlap`, `test_lint_nested_not_overlap`, `test_lint_group_escape`, `test_lint_group_without_box_not_checked`, `test_lint_stray_in_group`, `test_lint_node_overlap_is_warning`, `test_lint_in_subflow_container` (container = subflow id), `test_lint_fixture_is_clean` (editor fixture → no error), `test_new_findings_only_new` (before has one overlap, after has it plus another → only the other).
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement (pairwise per container is fine).
- [ ] **Step 4:** Run → PASS; full suite → PASS.
- [ ] **Step 5:** Commit `feat(geometry): layout lint and new-findings diff`.

---

### Task 4: Link-consistency validation

**Files:**
- Modify: `src/nrha_mcp/validate.py` (`validate_flows`)
- Test: `tests/test_validate.py`

**Interfaces:** Produces two codes in `validate_flows` output: error `link_ref_missing`, warning `link_one_way`.

- [ ] **Step 1: Failing tests:**
  - `test_link_ref_missing`: `link out` with `"links": ["ghost"]` → error `link_ref_missing`, `node_id` = the link out.
  - `test_link_one_way`: `link out` A lists `link in` B, B's `links` is `[]` → warning `link_one_way` on B.
  - `test_link_pair_ok`: both list each other → no link findings.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement for types `link out`, `link in`, `link call` (a `link call` only needs its targets to exist; no reciprocity). A `link out` with `mode == "return"` has no `links` to check.
- [ ] **Step 4:** Run → PASS; full suite → PASS.
- [ ] **Step 5:** Commit `feat(validate): link node reference checks`.

---

### Task 5: Refit and gate in `deploy.commit`

**Files:**
- Modify: `src/nrha_mcp/deploy.py:31-66` (`commit`), `src/nrha_mcp/edit.py:107-114` (`restore_backup`)
- Test: `tests/test_deploy.py`

**Interfaces:**
- Consumes: `geometry.refit`, `geometry.groups_to_refit`, `geometry.lint`, `geometry.new_findings`, `validate.validate_flows`.
- Produces: `commit(client, store, settings, *, rebuild, summary, confirm=False, gate=True) -> dict`.
  - Preview / deployed results gain `"checks": {"layout": [...], "validation": [...]}` (new findings only; validation entries are new errors and new warnings keyed on `(code, node_id, message)`).
  - Blocked result (any new layout finding with severity `error`, or any new validation error), returned regardless of `confirm` and deploy mode, nothing posted, no backup:
    `{"deployed": False, "refused": "<one line: N new layout/validation error(s)>", "hint": "<text>", "summary": ..., "preview": ..., "checks": ...}`
  - `hint` text, joined with " " for the codes present:
    - `group-overlap`: `"A group box would overlap another: run nr_arrange_groups on that tab, then retry."`
    - `group-escape`: `"A group box would not cover its members: drop x/y/w/h from the group change and let the server size it."`
    - any validation error: `"Fix the validation errors listed in checks.validation."`
- Order inside `commit` (also on the 409 retry path): `proposed = rebuild(flows)`; if `gate`: `proposed = geometry.refit(proposed, geometry.groups_to_refit(flows, proposed))`, then the gate; then preview/confirm/backup/post as today.
- `edit.restore_backup` calls `commit(..., gate=False)`.

- [ ] **Step 1: Failing tests:**
  - `test_commit_refits_group_on_member_move` (group + member with coords; rebuild moves the member 200 px right; preview `changed[group]` has `w`).
  - `test_commit_refuses_new_group_overlap` (rebuild moves group B onto group A; `confirm=True`; result has `refused`, `"nr_arrange_groups"` in `hint`; `fake_client.post_calls == []`; store has no snapshot).
  - `test_commit_existing_overlap_does_not_block` (flows already overlapping; rebuild renames a node; deployed).
  - `test_commit_refuses_new_validation_error` (rebuild adds a wire to a missing node).
  - `test_commit_reports_new_warning_without_blocking` (rebuild adds a node overlapping another; deployed; `checks.layout[0]["code"] == "node-overlap"`).
  - `test_commit_gate_false_skips_refit_and_gate` (restore-like rebuild into an overlapping state with `gate=False` → deployed).
  - `test_commit_conflict_retry_reruns_gate`: a fake client whose first `post_flows` raises `NRConflictError` and whose fresh flows make the proposal overlap → `refused`, one failed post only.
  - `test_restore_backup_bypasses_gate` in `tests/test_edit.py`.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement. Existing tests that break because they deploy a newly invalid state: fix the test data, not the gate, unless the test's purpose is that state (then report it).
- [ ] **Step 4:** Full suite → PASS.
- [ ] **Step 5:** Commit `feat(deploy): refit group boxes and gate new layout/validation errors`.

---

### Task 6: Container resolver and `nr_layout_check`

**Files:**
- Modify: `src/nrha_mcp/flows.py` (add resolver next to `_resolve_tab`, line 38)
- Create: `src/nrha_mcp/layout.py`
- Modify: `src/nrha_mcp/server.py` (tool), `tests/test_server_smoke.py`, `scripts/smoke_e2e.py`
- Test: `tests/test_layout.py`, `tests/test_flows.py`

**Interfaces:**
- Produces:
  - `flows._resolve_container(all_flows: list[dict], name_or_id: str) -> dict` — a `tab` or `subflow` node: exact id first, else unique case-insensitive substring of tab `label` / subflow `name`; ambiguous or none → `NRNotFoundError` (same messages style as `_resolve_tab`).
  - `layout.layout_check(client, flow: str | None = None) -> dict` → `{"containers": [{"id", "type", "label", "findings": [...], "bbox": [x1, y1, x2, y2] | None, "ratio": float | None, "ungrouped": int}]}`, ordered by (error count desc, warning count desc, `abs(ratio - 1.6)` desc). `bbox` = union of group rects and node rects; `ratio` = width/height; `ungrouped` = flow nodes with a rect and no `g`.
  - Tool `nr_layout_check(flow: str | None = None) -> str`, docstring: `"Read-only layout report per tab/subflow: overlaps, group boxes not covering members, stray nodes, size ratio, ungrouped count; worst first."`
- [ ] **Step 1: Failing tests:** `test_resolve_container_subflow_by_name`, `test_resolve_container_ambiguous`, `test_layout_check_orders_worst_first`, `test_layout_check_single_flow`, `test_layout_check_subflow`; tool registered (three places).
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Full suite incl. `tests/test_tool_count_sync.py` → PASS (count 36).
- [ ] **Step 5:** Commit `feat(layout): nr_layout_check`.

---

### Task 7: Automatic placement in `nr_create_nodes`

**Files:**
- Modify: `src/nrha_mcp/layout.py`, `src/nrha_mcp/edit.py:83-104` (`create_nodes` rebuild), `src/nrha_mcp/server.py` (`nr_create_nodes` docstring)
- Test: `tests/test_layout.py`, `tests/test_edit.py`

**Interfaces:**
- Consumes: `geometry.node_rect`, `geometry.node_size`, `geometry.member_box`.
- Produces:
  - `layout.columns(nodes: list[dict]) -> dict[str, int]` — longest-path depth over wires among `nodes` only; back edges found by DFS in input order are ignored; isolated nodes 0. Reused by Tasks 8–9.
  - `layout.place_new(flows: list[dict], new_nodes: list[dict]) -> list[dict]` — deep copies of `new_nodes` with `x`, `y` filled where missing; nodes that have both keep them; `tab`/`subflow`/`group` and nodes without `z` are not placed.
  - `create_nodes` rebuild becomes `copy.deepcopy(flows) + layout.place_new(flows, nodes)` (validation unchanged).

Placement rules (spec §3):
- Unplaced nodes are split into blocks by `(z, g)`. A block whose `g` is a group **created in the same call** (or no `g`) is a free block; a block whose `g` is an **existing** group joins that group.
- Free block: `x = col*COL_W`, `y = row*ROW_H` (row = order within the column, input order), relative; block rect = union of node rects, inflated by `GROUP_PAD + BUTTON_W` on every side if the block has a `g`. Obstacles = rects of groups and of ungrouped nodes in that container (plus blocks already placed in this call). Candidate top-left origins: `x ∈ {min obstacle x1} ∪ {r.x2 + MARGIN}`, `y ∈ {min obstacle y1} ∪ {r.y2 + MARGIN}`; keep candidates whose block rect, inflated by `MARGIN`, hits no obstacle; pick the one minimising `abs(union_ratio - TARGET_RATIO)` then smaller `y` then smaller `x`. No obstacles → origin `(100, 100)`. Translate, snap centres to `GRID`.
- Joining an existing group: scan candidate centres on the grid inside the group rect inset by `GROUP_PAD`, row-major; first where the node rect inflated by `GRID` hits no node rect in the container. None → `x = max member x + COL_W`, `y = min member y`.

- [ ] **Step 1: Failing tests:**
  - `test_columns_chain_and_cycle` (`a→b→c→a` terminates; `a:0, b:1, c:2`).
  - `test_place_new_left_to_right` (inject→function→debug unplaced → strictly increasing `x`, equal `y`, all multiples of 20).
  - `test_place_new_keeps_given_coords`.
  - `test_place_new_avoids_existing_groups` (tab with two groups; new block rect never intersects them).
  - `test_place_new_prefers_ratio_not_tall_column` (tab with one wide-short group at top; block goes to its right, not below).
  - `test_place_new_into_existing_group_free_slot`.
  - `test_place_new_in_subflow`.
  - `test_create_nodes_new_group_gets_box` (`tests/test_edit.py`: create group + 2 members without coords, confirm → posted group has `x,y,w,h` covering members).
  - `test_create_nodes_config_node_not_placed` (`z` absent is still refused today — keep; a node with `z: ""` gets no coords).
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement; update `nr_create_nodes` docstring: `"Create nodes/groups (each needs id,type; flow nodes need z). Omit x/y and the server places them left→right in free space; group boxes are sized by the server. A group needs its 'nodes' list AND g=<groupId> on each member. Confirm-gated, backup-first."`
- [ ] **Step 4:** Full suite → PASS.
- [ ] **Step 5:** Commit `feat(layout): place new nodes automatically`.

---

### Task 8: `nr_tidy_layout`

**Files:**
- Modify: `src/nrha_mcp/layout.py`, `src/nrha_mcp/server.py`, `tests/test_server_smoke.py`, `scripts/smoke_e2e.py`
- Test: `tests/test_layout.py`

**Interfaces:**
- Consumes: `layout.columns`, `geometry.refit`, `geometry.lint`, `geometry.new_findings`, `flows._resolve_container`, `deploy.commit`.
- Produces:
  - `layout.pack_groups(flows: list[dict], container_id: str, order: str = "current", columns: int | None = None) -> list[dict]` — pure; defined here, fully specified in Task 9 (Task 8 ships it with `order="current"` and auto columns; Task 9 adds `connected`/`name`).
  - `layout.only_geometry(before: list[dict], after: list[dict]) -> None` — raises `NRError("internal: layout change touched non-geometry fields: ...")` if any node was added/removed or any key other than `x, y, w, h` differs.
  - `layout.tidy_layout(client, store, settings, *, flow: str, group: str | None = None, confirm: bool = False) -> dict`.
  - Tool `nr_tidy_layout(flow: str, group: str | None = None, confirm: bool = False) -> str`, docstring: `"Re-lay out nodes inside each group (or one group) left→right by wires, resize group boxes, move stray nodes out of foreign groups; repacks groups if that creates overlaps. Changes only x/y/w/h. Confirm-gated, backup-first."`

rebuild:
1. Groups in scope: all groups of the container, or `group` (id or unique name substring within the container). Skip groups that have a nested child group (report their ids in the result as `"skipped_nested_parents"`); tidy their children.
2. Per group: direct non-group members laid out with `columns()` (row order inside a column: by current `y`, then `id`); positions relative, then translated so that `member_box` keeps the group's current top-left (or the members' current min if the group has no box); snap to `GRID`.
3. `refit` all groups of the container.
4. Each stray node (lint `stray-in-group`, non-group node not a member) moves to `y = foreign_group.y + foreign_group.h + MARGIN + h/2`, same `x`, snapped.
5. If `new_findings(lint(flows), lint(result))` has `group-overlap`: `result = pack_groups(result, container_id, order="current")`.
6. `only_geometry(flows, result)`; return `result`.
`commit` is called normally (`gate=True`); refit there is a no-op.

- [ ] **Step 1: Failing tests:** `test_tidy_orders_members_by_wires`, `test_tidy_keeps_group_top_left`, `test_tidy_moves_stray_out`, `test_tidy_only_geometry_in_preview` (every `changed` field ∈ {x,y,w,h}), `test_tidy_growth_into_neighbour_repacks_not_refused` (two adjacent groups, tidy makes the first wider → deployed, no overlap), `test_tidy_cycle_terminates`, `test_only_geometry_raises_on_name_change`, `test_tidy_skips_nested_parent`.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Full suite → PASS (count 37).
- [ ] **Step 5:** Commit `feat(layout): nr_tidy_layout`.

---

### Task 9: `nr_arrange_groups`

**Files:**
- Modify: `src/nrha_mcp/layout.py`, `src/nrha_mcp/server.py`, `tests/test_server_smoke.py`, `scripts/smoke_e2e.py`
- Test: `tests/test_layout.py`

**Interfaces:**
- Produces: full `pack_groups(..., order in {"connected","current","name"})`; `layout.arrange_groups(client, store, settings, *, flow: str, order: str = "connected", columns: int | None = None, confirm: bool = False) -> dict`; tool `nr_arrange_groups(flow: str, order: str = "connected", columns: int | None = None, confirm: bool = False) -> str`, docstring: `"Repack a tab's top-level groups into columns near a 16:10 shape. order: connected (groups joined by wires end up adjacent), current (reading order), name. Ungrouped nodes never move. Changes only x/y/w/h. Confirm-gated, backup-first."`

`pack_groups`:
- Top-level groups = groups of the container without `g`; rect = stored rect, else `member_box`. Fewer than 2 → unchanged.
- Order: `current` by `(y, x)`; `name` by `(name.lower(), id)`; `connected`: weight(A,B) = wires between any descendant nodes of A and of B (both directions); start with the group of max total weight (tie: `current` order), then repeatedly the unplaced group with max weight to placed groups (tie: `current` order).
- For `c` in `1..n` (or only `columns`): place in order into the currently shortest column (tie: leftmost); column x = sum of previous column widths + `GUTTER` each; rows separated by `GUTTER`; pick `c` minimising `abs(W/H - TARGET_RATIO)` (tie: fewer columns).
- Origin = top-left of the union of the top-level group rects; if the packed block (inflated by `MARGIN`) hits an ungrouped node rect, origin `y` = max `y2` of those nodes + `MARGIN`.
- Moving a group by `(dx, dy)` (snapped to `GRID`) moves its `x, y` and the `x, y` of every descendant (nested groups and nodes).
- `arrange_groups` rebuild = `pack_groups` then `only_geometry`.

- [ ] **Step 1: Failing tests:** `test_pack_no_overlap_and_ratio` (6 groups in one column → result has ≥2 columns, no `group-overlap`, ratio closer to 1.6 than before), `test_pack_connected_adjacent` (A–C wired, B unrelated, current order A,B,C → A and C consecutive), `test_pack_moves_descendants`, `test_pack_respects_ungrouped_nodes`, `test_pack_columns_param`, `test_arrange_only_geometry`.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Full suite → PASS (count 38).
- [ ] **Step 5:** Commit `feat(layout): nr_arrange_groups`.

---

### Task 10: `nr_decouple_groups`

**Files:**
- Modify: `src/nrha_mcp/layout.py`, `src/nrha_mcp/server.py`, `tests/test_server_smoke.py`, `scripts/smoke_e2e.py`
- Test: `tests/test_layout.py`

**Interfaces:**
- Produces: `layout.decouple_groups(client, store, settings, *, flow: str, group: str | None = None, confirm: bool = False) -> dict`; tool `nr_decouple_groups(flow: str, group: str | None = None, confirm: bool = False) -> str`, docstring: `"Optional: replace wires that run between two different groups with link out/link in pairs, so groups can move independently. Use when such a wire is long and crosses other groups. Confirm-gated, backup-first."`

rebuild (spec §3):
- Crossing wire: `S.wires[p]` contains `T`; `S.g` and `T.g` set, different, neither an ancestor of the other; with `group`, only crossings where `S.g` or `T.g` is that group. None → `NRError("no wires between groups to decouple")`.
- One `link out` per `(S, p)`: `{"type": "link out", "mode": "link", "z", "g": S.g, "links": [...], "wires": [], "name": "→ " + ", ".join(target labels)}`; `S.wires[p]`: crossing targets replaced by the link out id (once).
- One `link in` per `T`: `{"type": "link in", "z", "g": T.g, "links": [...], "wires": [[T]], "name": ", ".join(source labels) + " →"}`. Both `links` lists reciprocal. Label = `name` or `type`.
- Add each new node to its group's `nodes`. New ids: 16 lowercase hex, unique.
- Position: link out `x = max(direct member x of S.g) + COL_W`, `y = S.y`; link in `x = min(direct member x of T.g) - COL_W`, `y = T.y`; snapped.
- Then `refit` the touched groups; if new `group-overlap` → `pack_groups(..., order="current")`.

- [ ] **Step 1: Failing tests:** `test_decouple_one_link_out_per_port` (S port 0 → T1, T2 in group B → one link out with 2 links, two link ins), `test_decouple_refs_reciprocal_and_valid` (`validate_flows` has no link findings), `test_decouple_skips_ungrouped_and_nested`, `test_decouple_group_filter`, `test_decouple_nothing_to_do_errors`, `test_decouple_growth_repacks_not_refused`.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Full suite → PASS (count 39).
- [ ] **Step 5:** Commit `feat(layout): nr_decouple_groups`.

---

### Task 11: Guidance, attribution, docs, end-to-end smoke

**Files:**
- Modify: `src/nrha_mcp/server.py` (`HA_AUTHORING_GUIDANCE` "Layout:" paragraph), `THIRD-PARTY-NOTICES.txt`, `NOTICE`, `README.md`, `scripts/smoke_e2e.py`
- Test: `scripts/smoke_e2e.py` (run by the controller), full unit suite

- [ ] **Step 1:** Replace the guidance paragraph that starts `"Layout: left→right by data flow; ..."` and ends `"... bounding the members.\n\n"` with exactly:

```
"Layout: omit x/y on new nodes — the server places them left→right in free space and sizes "
"group boxes; never compute group x/y/w/h. Group related nodes (one automation, or all "
"nodes for one entity) in a type:'group' node with a descriptive name, style:{label:true}, "
"member ids in 'nodes' and g=<groupId> on each member. Every write is checked: a change "
"that creates a new group overlap, an uncovered member or a validation error is refused — "
"read 'checks' and 'hint'. To clean a tab: nr_layout_check, then nr_tidy_layout, then "
"nr_arrange_groups. Use nr_decouple_groups only when a wire between two groups is long and "
"crosses other groups.\n\n"
```
- [ ] **Step 2:** `THIRD-PARTY-NOTICES.txt`: add a section for Node-RED (Copyright OpenJS Foundation and other contributors, Apache License 2.0, https://github.com/node-red/node-red): node and group geometry formulas in `src/nrha_mcp/geometry.py` are ported from `packages/node_modules/@node-red/editor-client/src/js/ui/view.js` and `ui/group.js`; reference the Apache-2.0 text URL. `NOTICE`: add "The layout, group and structural-edit operations are inspired by ljmerza/nodered-mcp (MIT) by Leonardo Merza; no code is copied. Node geometry follows the Node-RED editor (Apache-2.0), see THIRD-PARTY-NOTICES.txt." README: add the four tools to the tool list, a short "Layout" section (automatic placement, the gate, the tidy sequence), the deploy-type note, and the credits.
- [ ] **Step 3:** `scripts/smoke_e2e.py` — add, after existing steps (the controller runs it):
  - (a) Seed via Admin API a tab with an `inject` (`once: true`, `onceDelay: 0.1`) → `function` whose `initialize` is `global.set('fn_starts', (global.get('fn_starts')||0)+1);` and that has a field `"cfg": "<tls-config id>"`, plus a `tls-config` config node. Wait 1 s. Read `fn_starts` via `nr_get_global_context` (= S0).
  - (b) `nr_tidy_layout` on that tab with `confirm=true` (move the function 200 px first so there is a change) → `fn_starts == S0` (no restart).
  - (c) `nr_safe_deploy` renaming the `tls-config` with `confirm=true` → `fn_starts == S0 + 1` (dependant restarted).
  - (d) After (b): the `rev` in the tool result equals `GET /flows` `rev`.
  - (e) Happy path: `nr_layout_check`, `nr_create_nodes` without coords (preview has `x`), `nr_arrange_groups` and `nr_decouple_groups` previews return no `error`/`refused`.
- [ ] **Step 4:** Full unit suite → PASS. Controller: `docker compose up -d nodered && NR_URL=http://localhost:1880 .venv/bin/python scripts/smoke_e2e.py` → exit 0; `docker compose down -v`.
- [ ] **Step 5:** Commit `docs: layout guidance, attribution and e2e coverage for the layout engine`.
