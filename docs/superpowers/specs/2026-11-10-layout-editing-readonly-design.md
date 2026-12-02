# Layout engine, structural edits, undo and read-only mode — Design

- **Date:** 2026-11-10
- **Status:** Draft, awaiting user approval
- **Base:** `main` at `74dd580` (0.6.0)
- **Supersedes:** Part B of `2026-05-30-node-layout-grouping-design.md` (never built)
- **Inspiration:** ljmerza/nodered-mcp v2.0.1 (MIT) for the set of operations and the layout gate;
  ziv-daniel/node-red-mcp for `MCP_READ_ONLY`. Geometry comes from the Node-RED editor itself
  (Apache-2.0). No code is copied from ljmerza; see "Attribution".

## Intent

The AI that drives this server authors most flows. Today it guesses every `x`/`y`, sizes every group
box by hand, and keeps the `group.nodes` ↔ `node.g` pair in sync by hand. The result, on a real tab
(screenshot in the brainstorm, 2026-11-10): group boxes overlap, boxes no longer cover their members,
nodes sit inside a foreign group, long wires cross the whole tab, and the tab grows as one tall
column because each new flow lands below the last one.

The goal is to take geometry away from the AI: the server places new nodes, keeps group boxes
correct, refuses writes that create new layout or consistency problems, and can tidy an existing tab
without touching its logic. Around that, add the structural edits that today need several error-prone
calls (splice, bypass, replace, group membership), a one-step undo, and a read-only mode.

The main user of every tool is the AI; the human reads the JSON preview in chat and confirms.

## Non-goals

- A visual preview (image/HTML of the canvas). The preview stays JSON (user decision).
- A batch tool that takes a list of heterogeneous operations. `nr_create_nodes` already builds a whole
  flow (nodes, wires, group, even a new tab) in one deploy; the new structural tools cover the
  multi-call cases (user agreed).
- ljmerza's in-memory session, `save`, file mode (`flows.json` on disk), Docker deploy route.
- JavaScript syntax checking of `function` nodes (needs a JS parser dependency; `nr_inject` +
  `nr_capture_debug` already catch runtime errors).
- Tools whose job `nr_safe_deploy` already does with one field: rename node/group/tab (`name`/`label`),
  enable/disable node or tab (`d` / `disabled`), tab info (`info`), group style (`style`).
- `duplicate` as its own tool: it is `nr_export_flow(node_ids=…)` + `nr_import_nodes`.
- A free-region tool (`free_region`/`occupied`): automatic placement makes it unnecessary for the AI.

## Anti-goals (would be a failure even if it works)

- A second write path. Every flow write goes through `deploy.commit` with a pure `rebuild` closure.
- A layout tool that changes anything except geometry. "Tidy the UI" must never change logic.
- A deploy that restarts unchanged nodes (inject-once firing again, delay/trigger timers lost, HA nodes
  reconnecting) just because coordinates moved.
- `decouple` applied automatically or required by any other tool.

## Decisions (do not reopen)

From the user, earlier sessions: HA is served by ha-mcp (no proxy); ESPHome stays proxied; every write
goes through `deploy.commit`; tool set lives in three places; ported third-party material is attributed.

From this brainstorm (user):
- Source approach: formulas from the Node-RED editor source, operations as ideas from ljmerza, code
  written here, ljmerza credited.
- `decouple` is an optional tool; the AI decides per flow when to use it.
- Preview stays JSON; layout findings appear in it as text.
- Deploy type `nodes` for every deploy; add `nr_restart_flows` (Node-RED `reload`) for a deliberate
  restart of everything.
- No list/batch tool.

Calls made by the designer (Claude), listed so the user can check them: one tool per action (existing
`nr_*` style, no `op` multiplexing); the gate also runs flow validation; group boxes are refit inside
`commit`; restore and undo bypass the gate; multi-step undo through backup metadata; read-only uses
MCP tool annotations; config nodes allowed without `z`.

## Architecture

```
server.py        new @mcp.tool wrappers; read-only filtering in _Server.list_tools/call_tool
geometry.py NEW  pure: node/group sizes and boxes (editor formulas), lint findings, refit
layout.py   NEW  pure placement: auto-place new nodes, tidy inside groups, arrange groups,
                 decouple; plus the async tool functions that call commit
structure.py NEW node/group/tab structural edits (insert, bypass, replace, unwire, group
                 membership, import, reorder tabs) — async functions that call commit
deploy.py        commit(): refit + gate + `gate=` kwarg; undo()
backup.py        snapshot metadata (rev_before, rev_after, undoes)
validate.py      new rules (link consistency, unwired node, unused config)
flows.py         trace(); export_flow(node_ids=…)
client.py        Deployment-Type `nodes`; reload()
edit.py          create_nodes: auto-place, config nodes without z
config.py        mcp_read_only
```

Module names are a recommendation; the builder may merge `layout.py` and `structure.py` if one stays
small. `geometry.py` stays separate: it has no I/O and `deploy.py` imports it.

### 1. Geometry (`geometry.py`, pure)

Ported from the Node-RED editor, `packages/node_modules/@node-red/editor-client/src/js/ui/view.js`
(node size, around line 1000) and `ui/group.js` (group box from members, `addToGroup`/`markDirty`):

- `x`, `y` are the node **centre**. Grid 20 px. `node_width = 100`, `node_height = 30`.
- Label hidden (`l === false`, or `l` absent and type is `link in`/`link out`/`junction`):
  `w = 30`, `h = max(30, outputs*15)`. Junction: no size.
- Otherwise `w = max(100, 20*ceil((text_width + 50 + (has_inputs ? 7 : 0))/20))`,
  `h = max(6 + 24*label_lines, outputs*15, 30)`.
  The label is the name plus the suffix of the core label functions (Node-RED 5.0.9): inject " ¹" (once) or " ↻"
  (repeat/crontab), debug " ⇲" (console), join " <count>"[+] (custom mode), batch " <count>" / " <interval>s";
  a tab is drawn as one space, a trailing space has no width (2026-12-01).
- A group's `x`, `y` is its **top-left** corner; `w`, `h` its size. Group box from members with 25 px
  padding on every side; a member with an editor button extends the box by 20 px on the button's side
  only (left for `inject`, right for `debug`, whose button is `align: right`). Members may be nested
  groups (their box, no extra allowance).
- Nodes without numeric `x` and `y` (config nodes, malformed input) are skipped by lint and refit.
- Label text width: the editor measures it in the browser at 14 px. Here: a per-character width table
  for Helvetica at 14 px (Adobe Core14 AFM metrics are freely redistributable). The 20 px quantisation
  absorbs most of the error. Consequence: node-level findings are warnings, never errors; group-level
  findings use stored `x/y/w/h` and are exact.
- Label text (`geometry.editor_label`): `name`, else an unnamed subflow instance's definition name, else the
  en-US label of an unnamed core `change`/`trigger`/`switch` (a pure function of the node JSON); otherwise
  unknown: the width is estimated from the type and the node is reported as `estimated_width`. A wrong guess
  only moves a warning.
- `has_inputs` / `outputs`: `outputs` field when present, else `len(wires)`; inputs: false for known
  source types (`inject`, `link in`, `server-state-changed`, `trigger-state`, `poll-state`, `ha-*`
  entity sources, `http in`, `mqtt in`, `catch`, `status`, `complete`, `comment`), true otherwise.
  Good enough: inputs only change width by 7 px before quantisation.

`lint(flows, container_id=None) -> list[finding]`, each finding
`{code, severity, container, ids, message}`:

| code | severity | meaning |
|---|---|---|
| `group-overlap` | error | two group boxes in the same container intersect, and neither contains the other as a nested group |
| `group-escape` | error | a group box does not cover one of its members |
| `stray-in-group` | warning | a node's box lies inside a group box it is not a member of |
| `node-overlap` | warning | two node boxes intersect |

`new_findings(before, after)`: findings in `after` not in `before`, keyed on `(code, sorted ids)`.

`refit(flows, group_ids) -> flows`: pure; sets `x/y/w/h` of each listed group (innermost first, then
parents) to the editor box of its members. A group with no members keeps its box.

### 2. The gate and automatic refit (`deploy.commit`)

`commit(client, store, settings, *, rebuild, summary, confirm=False, gate=True, undoes=None)`
(`undoes` is passed through to the backup snapshot, see §6):

1. `flows, rev = get_flows()`; `proposed = rebuild(flows)`.
2. **Refit.** Groups to refit = groups whose member list changed, plus groups containing a member
   whose `x`, `y`, `name`, `l`, `outputs` or `wires` count changed, or whose size changes (e.g. an
   unnamed subflow instance whose definition name/in changed) (2026-11-30), plus the parents of those. A group whose box only moved (same
   w/h) is not refitted when every member moved with it by the same (dx, dy) and kept its size: a group moved as a whole keeps its box, as in the editor (2026-11-30).
   `proposed = geometry.refit(proposed, those)`. This mirrors the editor, which resizes a group when
   a member moves. Skipped when `gate=False`.
3. **Gate** (when `gate=True`): `layout_new = new_findings(lint(flows), lint(proposed))`;
   `valid_new` = validation errors on `proposed` not present on `flows` (same keying, using
   `validate.validate_flows`). The preview gains
   `"checks": {"layout": [...new findings, all severities], "validation": [...new errors and warnings]}`.
   If any new finding has severity `error`, the call **refuses even with `confirm=true`**: it returns
   `{"deployed": false, "refused": "...", "hint": "...", "checks": ...}`. The hint names the fix:
   for `group-overlap`, run `nr_arrange_groups` on that tab and retry; for `group-escape`, the group
   box was set by hand — drop `x/y/w/h` from the group change and let refit size it. There is no
   override parameter (deliberate overlap is rare; nested groups are not overlaps). Existing problems
   never block. Accepted consequence: on an already crowded tab, a change that grows a group into its
   neighbour is refused until the AI arranges the tab — this is the intended pressure toward a clean
   canvas. The gate applies to every `commit` caller (all existing write tools), except `gate=False`.
4. Unchanged otherwise: propose/confirm, backup, POST with `rev`, one retry on 409 that re-runs
   `rebuild` **and** steps 2–3.

`gate=False` is used only by `restore_backup` and `undo`: they return to a state that already existed.

The deploy-type change (`client.post_flows`: `Node-RED-Deployment-Type: nodes`) belongs here too.
Verified in Node-RED source (`runtime/lib/flows/util.js`, `diffNodes`): the diff ignores `x`, `y`,
`wires`, and for groups also `w`, `h`, `nodes`, `style`. So a layout-only deploy restarts nothing; a
config-node change restarts its dependants. `smoke_e2e.py` must prove both (see Testing).

### 3. Placement and tidy (`layout.py`)

**Automatic placement in `nr_create_nodes`.** Nodes in the call without `x`/`y` are placed by the
server; nodes with `x`/`y` keep them (existing behaviour, backward compatible). Group nodes created in
the same call without `x/y/w/h` get them from refit. A node without `x`/`y` is a config node, and is left unplaced, when it has no `wires` key, no `g`
and is not a `comment` (2026-11-30): x/y would make the runtime treat a tab-scoped config node as a flow node. Algorithm for the unplaced nodes of one container:

- Column = longest-path depth over the wires among the new nodes (back edges of cycles ignored; the DFS that finds them starts from sources, 2026-12-01);
  column left edges follow the column widths (on the 20 px grid, node gap `COL_GAP` = 40 px after the widest node, 80 px before 2026-12-01; a column is as wide as
  its widest node), not `col * 180`; bands of one shape (the same node types in each column, in any number) share
  column edges, a band of another shape has its own and never widens them (2026-12-01); a sink (no output wire) whose rows are free right of its column does not widen it
  (2026-11-30): no node of its band in a later column, and no wire of its band crossing the column's right edge, overlapping
  its rows (no margin, 2026-11-30: a lane step apart is free). One band per wire-connected component, bands stacked in input order (2026-11-30); inside a band, column by column, a node sits at the y of its wired source ports (port p of k at (p-(k-1)/2)*13 px; the farthest source column wins, mean among equals), at least one row step (60 px centre to centre for 30 px nodes, a 30 px gap that holds the status line, 2026-12-01) below the node above (fan-out siblings sit one row step apart), bands 50 px apart (2026-12-01), clear of wires that skip its column; nodes fed by one port are centred on it (2026-11-30); column order follows that y, stable (input order). Tidy and stray-out move an ungrouped wire-connected component as one item. Nodes in a
  column are left-aligned (2026-11-11): the column's left edge is on the 20 px grid and each node's
  centre is that edge plus half its own width, so nodes of different widths share one left edge.
  Nodes of the same new group stay contiguous; each new group is laid out as its own block.
- Each block is put in free space of the container: candidate origins at the corners of existing
  content (bottom-left packing, 40 px margin), preferring the candidate that keeps the container's
  bounding box closest to a 1.6 width/height ratio. Never inside an existing group box. This is the
  fix for the "tall column" symptom: ljmerza's default drops every block below everything.
- Everything snapped to the 20 px grid.
- Nodes that join an **existing** group (`g` set to an existing group) go to the first free slot
  inside the group's current box (grid scan, no node overlap); only if none fits, to the right of its
  last column, and refit grows the box.

**`nr_tidy_layout(flow, group=None, confirm=False)`** — for existing content. For each group in scope
(all groups of the tab/subflow, or one): lay its direct member nodes out with the column algorithm
above, keeping the group's top-left anchor; refit (only the groups in scope and their ancestors; a group
out of scope keeps its box, 2026-11-30). Then align by proximity (2026-11-11): the top-level
groups in scope are sorted by left edge and clustered (a cluster grows while a group's `x` is within
40 px of the cluster's first `x`); each cluster takes its most frequent `x` (ties: the smallest), and a
group that moves shifts all its descendants by the same `dx` (only `x` changes). A top-level group in scope whose box top is less than 40 px from the top canvas edge moves down by whole grid cells, with its descendants (2026-12-01). A call limited to one
group aligns nothing. Then move stray nodes (nodes inside a foreign group
box) just outside it; a stray (or an ungrouped chain) settles only against the strays moved before it, so it
stays just below its group and the push below makes room (2026-11-30). Ungrouped nodes are otherwise not moved.

**`nr_arrange_groups(flow, order="connected", columns=None, confirm=False)`** — repack the top-level
groups of a tab/subflow into columns (each group into the currently shortest column; column count chosen
so the bounding box is nearest the 1.6 ratio unless `columns` is given; gutter 40 px). Moving a group
moves all its members by the same delta. `order`: `connected` (default; groups joined by wires are
placed in adjacent slots, so direct wires get short — greedy: start from the most connected group,
then repeatedly take the unplaced group with most wires to already-placed ones), `current` (keep
reading order: by `y`, then `x`), `name`. Ungrouped nodes never move; if the packed block would land on
one, the block moves below them.

**`nr_decouple_groups(flow, group=None, confirm=False)`** — replaces each wire that runs from a node
in group A to a node in group B (A ≠ B, neither nested in the other; wires touching ungrouped nodes are
skipped) with a `link out` in A and a `link in` in B. One `link out` per source port (it may target
several `link in`); one `link in` per target node. Names: `→ <target name>` / `<source name> →`.
`link out` mode `link`, both `links` arrays set so the pair references each other. Placed one column
right of the source group's members / left of the target group's members; refit. Optional: the AI
uses it when a cross-group wire is long and crosses other groups (guidance text, see below).

**No dead-lock with the gate.** `nr_tidy_layout` and `nr_decouple_groups` grow group boxes. If their
result has a new `group-overlap`, they resolve it inside the same `rebuild` by pushing content down
(2026-11-11; this replaces the earlier repack with the `nr_arrange_groups` algorithm, which moved
every group of the tab). Nested siblings go first (innermost parent first, then the parent is refitted),
then the top level; the top-level push always runs, since it moves only pairs that newly collide or got
deeper (2026-11-30). Items of a level are its groups plus its ungrouped nodes; they are swept by
(y, x, id) of their rect before the change, the current rect for new items (2026-11-30). An item that collides with an already placed item (gap 40 px between two groups, 20 px
otherwise) moves, with all its descendants, by the smallest multiple of 20 px that clears it: down when it
overlaps or sits above or below within the gap; right when it sits beside the placed item, on its right, within
the gap (2026-12-01; before, a side pair collided only on a real overlap, 2026-11-30). A side neighbour never
jumps below. An item at a corner collides only when they overlap. A pair that already overlapped in the input is left alone unless it got deeper by a grid cell or more (less is refit jitter; every tidy move is a whole cell). The gate
therefore never refuses them for an overlap they caused, and the rest of the arrangement stays put. `nr_tidy_layout` skips groups that contain a nested group (it tidies the children) and
lists them in its result.

**"Only geometry" guarantee.** The `rebuild` of `nr_tidy_layout` and `nr_arrange_groups` asserts that,
for every node, only `x`, `y`, `w`, `h` differ from the input (no node added/removed); otherwise it
raises `NRError` (a bug guard). `nr_decouple_groups` is a structural edit and has no such guard.

**`nr_layout_check(flow=None)`** — read-only. Lint findings per tab/subflow (one container or all),
plus per tab: bounding box, width/height ratio, ungrouped node count; tabs ordered worst first
(errors, then warnings, then ratio distance from 1.6). This is ljmerza's `check` + `audit`.

All `flow` parameters accept a tab or a subflow, by name or id (extend `flows._resolve_tab` or add a
resolver next to it).

### 4. Structural edits (`structure.py`)

Each is one tool, one `commit`, pure `rebuild`, refit/gate as above.

| tool | behaviour |
|---|---|
| `nr_insert_node(from_id, to_id, node, output=None)` | `node` is a node dict without `x`/`y`/`z`/`wires` (or with them); it is created in `from_id`'s container and group, the wire `from → to` (all ports, or `output`) becomes `from → node → to`. Placement: at the old wire's midpoint column; if that overlaps, nodes downstream of `to` in the same group (reachable by wires) shift right by one column (180 px). |
| `nr_bypass_node(node_id, output=None, delete=False)` | inbound wires are rerouted to the node's downstream targets. If the node has more than one output, `output` is required (only that port's targets are used) — refusing instead of merging branches is the fix to ljmerza's silent merge. `delete=true` removes the node afterwards. |
| `nr_replace_node(node_id, type, fields=None)` | same `id`, `z`, `x`, `y`, `g`, inbound wires; new `type`; `fields` merged; outbound `wires` kept for ports below the new `outputs` (from `fields.outputs`, else the old count), dropped ports listed in the result. |
| `nr_remove_wire(from_id, to_id, output=None)` | counterpart of `nr_add_wire`. Errors if no such wire. |
| `nr_group_nodes(node_ids, name, style=None)` | new group around existing nodes of one container that are in no group or all in the same group (then the new group is nested in it, like the editor). Sets `g`, `nodes`; box from refit; `style` default `{"label": true}`. |
| `nr_set_group(node_ids, group_id=None)` | move nodes into a group, between groups, or out (`None`). Updates both refs; refit both groups. Container must match. |
| `nr_ungroup(group_id, delete_nodes=False)` | remove the group node; members keep their position, `g` becomes the parent group or is removed; with `delete_nodes=true` members are deleted too (wires to them cleaned as in `delete_nodes`). |
| `nr_import_nodes(nodes, flow, group=None)` | an array as produced by the Node-RED Export dialog or `nr_export_flow`. New ids for every node (internal wires, `g`, group `nodes`, link `links` remapped; references to ids outside the array kept as is). Placed as one block with the automatic placement, keeping the relative layout of the array. Tab nodes in the array are dropped; nodes go to `flow`. |
| `nr_reorder_tabs(tab_ids)` | full or partial ordering; listed tabs move to the front in that order, others keep their relative order. Only the position of tab entries in the array changes. |

`nr_export_flow` gains `node_ids: list[str] | None` (a group id expands to the group and all members,
recursively); output stays an import-ready array. That plus `nr_import_nodes` is "duplicate".

`nr_create_nodes`: a node without `z` and without `x`, `y`, `wires` is accepted as a config node. A node
without `z` but with any of those is still an error (catches a flow node missing its tab).

### 5. Read helpers

- `nr_trace(node_id, direction="downstream", max_depth=20)` — breadth-first along wires, following
  `link out` → `link in` (and `link call` → its `link in`, `link out` mode `return` back to the caller
  is not followed). Returns ordered steps `{depth, id, type, name, container, group, via}` where `via`
  is `wire` or `link`. Cycles stop at the first repeat.
- Validation rules added to `validate.validate_flows` (so they also run in the gate):
  - error `link_ref_missing`: a `links` entry points to a missing node;
  - warning `link_one_way`: A lists B but B does not list A;
  - warning `unwired_node`: a flow node (not comment/tab/group/junction/config, not `link in`/`out`)
    with no inbound and no outbound wire;
  - warning `unused_config`: a config node (no `z`, or `z` = subflow and no `x`) that no node
    references by id in any string field.
  The gate blocks only new **errors**, so the two warnings never block.

### 6. Undo and restart

**Backup metadata.** `BackupStore.snapshot(flows, label, *, rev_before, undoes=None)` writes
`rev_before`; after a successful POST, `commit` records `rev_after` in the same file
(`store.mark(path, rev_after=...)`). Old backups without these keys stay readable and are ignored by
undo.

**`nr_undo(confirm=False)`** — restores the state before the most recent change made through this
server, refusing if someone else changed the flows since:

1. `current_rev` from `get_flows()`.
2. Find the newest backup `X` with `rev_after == current_rev`. None → error "the current flows were
   not produced by this server's last change (edited in the editor, or no change yet); use
   nr_list_backups / nr_restore_backup".
3. Skip undo entries: while `X.undoes` is set (it names backup `Y` whose flows `X`'s undo restored),
   the current state is "before `Y`", so the change to revert is the one that produced it:
   `X` = newest backup **without** `undoes` whose `rev_after == Y.rev_before`. None → error "nothing
   older to undo". (Excluding undo entries matters: Node-RED's `rev` is the sha256 of the flows JSON —
   verified in `runtime/lib/storage/index.js` — so the undo's own snapshot has the same `rev_after` as
   the change it returned to, and would otherwise be picked again in a loop.)

   Because `rev` is a content hash, a manual revert in the editor to a state this server produced is
   indistinguishable from that state; undo then treats it as ours. Accepted: the content is identical.
4. Restore `X.flows` through `commit(..., gate=False)`; the snapshot this commit writes gets
   `undoes = X.path`.

Repeated `nr_undo` thus walks back one change per call. Preview/confirm as every write.

**`nr_restart_flows(confirm=False)`** — `POST /flows` with `Node-RED-Deployment-Type: reload` (Node-RED
reloads the flows from storage and restarts every node; body content is ignored by the runtime but send
the current flows+rev to be safe). Not a flow change: no backup, no gate. Without `confirm=true` it only
returns what it would do. Confirm is required in both `propose` and `auto` deploy modes.

### 7. Read-only mode

`MCP_READ_ONLY=true` (`Settings.mcp_read_only: bool = False`):

- Every static tool declares `annotations=ToolAnnotations(readOnlyHint=...)` in its `@mcp.tool(...)`.
  A unit test asserts every registered tool sets it explicitly (no default), so a new tool cannot
  silently skip the decision.
- `_Server.list_tools` drops static tools whose `readOnlyHint` is not `True`; `_Server.call_tool`
  refuses them by name with a structured error.
- Proxied ESPHome tools: only names in `esphome_proxy.NO_CONFIRM` minus `{"compile", "cancel_job"}`
  remain; the rest are dropped and refused. Static ESPHome: `esphome_logs`, `esphome_list_backups` stay.
- Read-only tools: all `nr_get_*`, `nr_export_flow`, `nr_search_nodes`, `nr_capture_debug`,
  `nr_get_runtime_events`, `nr_validate_flow`, `nr_list_backups`, `nr_diff`, `nr_backup_flow`
  (writes a local file only — read-only for Node-RED; keep it), `nr_get_installed_modules`,
  `nr_list_ha_nodes`, `nr_get_ha_servers`, `nr_diagnostics`, `nr_layout_check`, `nr_trace`.
  `nr_capture_debug` refuses a non-null `inject_node_id` in read-only mode.
- `nr_diagnostics` reports `read_only`.

### 8. Guidance text

`HA_AUTHORING_GUIDANCE` layout paragraph is rewritten: omit `x`/`y` on new nodes and the server
places them; use groups for related nodes (one automation, or all nodes of one entity) via
`nr_create_nodes` group nodes or `nr_group_nodes`; do not compute group boxes; run `nr_layout_check`
before tidying; `nr_tidy_layout` then `nr_arrange_groups` to clean a tab; use `nr_decouple_groups` only
when a wire between two groups is long and crosses other groups. Writes may be refused by the gate:
read `checks` and fix the cause. `nr_create_nodes` docstring updated to match.

## Tools — summary

New (16): `nr_layout_check`, `nr_tidy_layout`, `nr_arrange_groups`, `nr_decouple_groups`,
`nr_insert_node`, `nr_bypass_node`, `nr_replace_node`, `nr_remove_wire`, `nr_group_nodes`,
`nr_set_group`, `nr_ungroup`, `nr_import_nodes`, `nr_reorder_tabs`, `nr_trace`, `nr_undo`,
`nr_restart_flows`. Changed: `nr_create_nodes`, `nr_export_flow`, `nr_capture_debug`,
`nr_diagnostics`. Static count 35 → 51. Each phase updates the three tool-set places.

## Phases (one plan each)

1. **Layout** — deploy type `nodes`; `geometry.py`; refit + gate in `commit` (`gate=False` for
   restore); validation rules for links; automatic placement in `nr_create_nodes`; `nr_layout_check`,
   `nr_tidy_layout`, `nr_arrange_groups`, `nr_decouple_groups`; guidance text; attribution.
2. **Structure and reading** — `structure.py` tools, `nr_export_flow(node_ids)`, config nodes without
   `z`, `nr_trace`, `unwired_node`/`unused_config` rules.
3. **Undo, restart, read-only** — backup metadata, the `undoes` kwarg on `commit`, `nr_undo`,
   `nr_restart_flows`, annotations, `MCP_READ_ONLY`.

Phase 1 adds only `gate=` to `commit`; `undoes=` arrives with Phase 3. Plans are written one phase at a
time, starting with Phase 1.

Phase 1 is the user's priority. Each phase is releasable on its own.

## Testing

- Geometry fixture: a Phase 1 task, done by the planning session (not the implementer), opens the
  throwaway Node-RED editor with Playwright, builds a handful of nodes (short/long names, inject, debug,
  link, multi-output switch, a nested group), groups them in the editor, deploys, and saves the
  resulting flows as `tests/fixtures/editor_geometry.json`. Tests compare refit output with the
  editor's group `x/y/w/h` within the 20 px quantisation. No production flows go into the repo.
- Unit (`FakeNRClient`): geometry against that fixture;
  lint/new_findings; refit; gate refuses new error, passes existing error, passes `gate=False`;
  conflict retry re-runs refit+gate; placement never overlaps existing groups and keeps ratio;
  tidy/arrange "only geometry" guard; decouple pairs and refs; each structural tool incl. bypass refusal
  on multi-output; import id remap; undo chain (change, change, undo, undo, undo-with-nothing-left,
  undo refused after foreign change); read-only list/refusal for static and proxied tools; annotation
  completeness test.
- `smoke_e2e.py` against the throwaway Node-RED: (a) an `inject` with "once" + a `debug`; deploy a
  coordinate-only change with `nr_tidy_layout`; assert via `nr_capture_debug` that the inject did not
  fire again. (b) change a config node and assert its dependant restarted (status event). (c) one
  happy path per new tool. (d) the `rev` returned by `POST /flows` equals the `rev` of the next
  `GET /flows` (undo depends on it). (e) server started with `MCP_READ_ONLY=true` lists no write tool.
- `FakeNRClient` gains `reload` and records the deployment type.

## Attribution

- `THIRD-PARTY-NOTICES.txt`: add Node-RED (Apache-2.0, OpenJS Foundation) for the geometry formulas
  ported from `editor-client/src/js/ui/view.js` and `ui/group.js`, with the Apache-2.0 license text
  reference and NOTICE requirement.
- `NOTICE` and README: "The layout, group and structural-edit operations are inspired by
  ljmerza/nodered-mcp (MIT) by Leonardo Merza; read-only mode is inspired by ziv-daniel/node-red-mcp."
  No ljmerza code is copied, so its license text is not required; if the builder ends up porting any
  function body, add ljmerza's MIT notice to `THIRD-PARTY-NOTICES.txt` in the same commit.

## Left to the builder

- Exact Helvetica width table source and the per-type default label coverage.
- Internal helper names and whether `layout.py` and `structure.py` merge.
- Tie-breaking in placement and arrange, as long as results are deterministic.
- Preview payload compaction for large tidy/arrange diffs, if the JSON gets unwieldy.
