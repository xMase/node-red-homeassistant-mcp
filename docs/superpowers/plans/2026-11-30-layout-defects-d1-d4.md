# Layout defects D1–D4 (2026-11-30)

Source: user decisions on 2026-11-30 after unbiased analyses (`.tmp/analysis/d1..d4/report.md`, local only).
Branch `fix/layout-defects`. Tool count stays 39. No production writes. Order: T1 (independent), then T2 → T3 → T4
(T3 needs T2's label rule; T4 touches the same layout code).

## T1 — D4: a no-op write deploys nothing

Born at `deploy.commit`: the diff is computed but never asked whether proposed differs from flows; it always
snapshots, POSTs and returns `deployed: true` (also on the 409 retry path).

- In `commit`, after each `if refusal:` (first pass and 409 retry), `if proposed == flows:` return
  `{"deployed": False, "changed": False, "summary": summary, "message": "No changes: the flows already match.", **extra}`.
  Exact list equality, not an empty `diff_flows` (the diff ignores order; a tab reorder is a real change).
  The check comes before the propose branch, so a no-op preview does not say "re-call with confirm=true".
- Callers that read `rev`/`backup`/`deployed_at` from the result must not break on the no-op dict.
- Tests: the two placeholder tests in `tests/test_deploy.py` that use an identity rebuild get a real change;
  new tests: no-op in propose mode, no-op with confirm (no POST, no backup), tab reorder still deploys,
  no-op on the 409 retry, second tidy run writes no backup.
- Docs: README "How the safety model works", CLAUDE.md deploy-gate section, `commit` docstring.

## T2 — D1: an unnamed subflow instance is sized from its definition

Born at `geometry.node_size`: `label = name or type`. The editor draws `this.name || <subflow definition>.name`
and gives the instance `inputs = len(definition.in)` (Node-RED 5.0.10 `red.js:5818-5821`). The definition
(`type: "subflow"`, same id) is in the same flows array, but `node_size(node)` cannot see it.

- One label rule in geometry, used by `node_size` and by `layout._label`: for `type == "subflow:<id>"`,
  label = name or `by_id[<id>]["name"]`, has-inputs = `len(def["in"]) > 0`; without a definition, today's behaviour.
- `node_size` / `node_rect` take `by_id` as a required parameter; every call site passes it.
- Tests in `tests/test_geometry.py`: unnamed instance width = width of its definition name; inputs from `def.in`;
  missing definition falls back; lint gives no group-escape for an instance that fits with its real label.

## T3 — D3: tidy leaves out groups it cannot measure

Born at the same line: an unnamed node with a computed editor label (HA entity, MQTT topic, `set flow.x`) gets a
width guessed from its type and returned as a sure number. Reopens the 2026-11-11 decision "unnamed widths =
docstring note only" (user agreed 2026-11-30).

- `geometry.width_known(node, by_id)`: true for a node with a name, a hidden label (the `l: false` / link branch of
  `node_size`), a junction, and an unnamed subflow instance whose definition is in `by_id`.
- `tidy_layout`: a group in scope with a direct non-group member whose width is not known is not re-laid out and
  not refitted by the tidy; its relative layout stays as it is. Result key `skipped_unmeasured: [group ids]`, next to
  `skipped_nested_parents` (same skip path).
- `layout_check`: result lists `estimated_width: [node ids]` (placed flow nodes whose width is not known).
- Docs: replace the "unnamed node" note in the `nr_tidy_layout` docstring; `nr_layout_check` docstring; README.
- Tests: a group with an unnamed `server-state-changed` member is skipped and unchanged; a fully named group is
  tidied; layout_check lists the estimated ids. Existing tidy tests with unnamed nodes get names in the fixture.

## T4 — D2: one band per wire-connected component; ungrouped components move as one

Cause 1, born in `layout._relative_positions`: wires decide only the column; y comes from one cursor per column, so
parallel chains in one group interleave (UTA Thermostats: 28 wire crossings after tidy, 0 before).
Cause 2: stray-out and `_push_level` move each ungrouped node by its own dy, so an ungrouped chain splits.

- `_relative_positions`: columns and x as today (computed over all nodes); nodes split into wire-connected
  components (order: first member in input order — tidy passes members sorted by current y, so the user's order of
  rows stays); per component the column cursors restart below the previous component. The gap uses the tallest node
  of the band above and the first-row height of the next band.
- Stray-out in `tidy_layout` and `_push_level` (top level): an ungrouped wire-connected component moves as one item,
  with one dy and its union rect.
- Spec lines to update: `2026-11-10-layout-editing-readonly-design.md` ("rows stacked 80 px apart within a column,
  stable order") and `2026-05-30-node-layout-grouping-design.md` ("Within a column, stack nodes top→bottom").
- Tests: two parallel chains with fan-out in one group keep one band each (no y interleave); an ungrouped chain
  partly covered by a growing group moves as a whole (same dy for every node).

## T5 — D5: a sink overhangs its column when its rows are free

Born in `layout._relative_positions`: a column's width is the max over all its members, sinks included (nodes with
no output wire), so the widest sink of any band sets the gap for every band (columns are shared). UTA Thermostats:
a 360 px sink of another band left a 300 px empty wire Termostat -> set flow (hand layout: 40 px).

- Rows first (y does not depend on column widths), then widths. A node with no output wire at all does not widen
  its column when no node of its band in a later column, and no wire of its band that crosses its column's right
  edge, overlaps its rows (+- one grid cell; margin removed in T7). Otherwise it widens the column as today.
- Spec line to update: `2026-11-10-layout-editing-readonly-design.md` (still says `x = col * 180`).
- Tests: a wide sink with free rows to its right does not widen its column (next column 180 px after its
  neighbour); with a later-column node on its rows it does; a back edge of its band that crosses its column on its
  rows makes it widen too.

## T6 — D6: a node sits at the height of its wired source ports

Born in the row loop of `layout._relative_positions` (spec 2026-11-10 "rows stacked 80 px apart within a column,
stable order"): each column is stacked from the band top in input order, so a node's y ignores the ports that feed
it. UTA Manage Heater: 7 inputs over rows 0-480 feed 3 seasonSwitch packed at 0/140/280 (steep fans, 2 hidden
wires). A wire that skips a column then runs under that column's node (Thermostats: 6 hidden wires); reserving a
whole row for it (D5b prototype) left empty rows and added 6 crossings. User chose this fix after the editor
screenshots (2026-11-30).

- Column by column, left to right: a node wants the y of its wired source ports (port p of k at
  (p - (k-1)/2) * 13 px, as the editor draws it); the wire from the farthest column wins, so a column-skipping wire
  stays straight; among equals, the mean. The column is ordered by that y (stable); nodes that want the same y (a
  fan-out from one port) are centred on it, ROW_H apart. Each node takes the free grid y nearest to its aim, at
  least one row step below the node above and h/2 + GRID clear of every wire that skips the column (a lane at the
  wire's source-port y); ties go to the lower y. Each band is then shifted to sit ROW_H - NODE_H below the band above.
- Spec lines to update: `2026-11-10-layout-editing-readonly-design.md` ("inside a band rows are stacked 80 px
  apart within a column, stable order") and `2026-05-30-node-layout-grouping-design.md` ("Within a column, stack
  nodes top→bottom").
- Tests: a skipping wire stays straight and the node it skips sits one lane step off it (not a whole row); the node
  fed from the upper port goes above the lane; a fan-out is centred on its port; a fan-in target sits at its
  sources' mean. The three T5 tests keep their assertions with fixtures that fit the new rows.

## T7 — D7: a sink one lane step off a skipping wire still overhangs

Born when T6 met the T5 test: T6 puts a skipping wire's target on the lane and the next node one lane step away
(10 px between edges, as in the hand layout); the T5 overhang test (`overhangs` in `layout._relative_positions`)
counted +- one grid cell as shared rows, so the zigbee sinks of UTA Thermostats widened their column (1722 -> 1922).
User chose margin 0 (2026-11-30).

- `hit` in `overhangs`: rows are shared only when the spans overlap. A wire cannot hide under the sink: its y range
  stays between its end nodes' spans.
- Spec line to update: `2026-11-10-layout-editing-readonly-design.md` (sink rule, "within one grid cell").
- Test: a sink one lane step below a skipping wire's target does not widen its column.

## T8 — tidy on groups without findings: guidance only

The user judged "skip groups without findings" from the editor result (2026-11-30) and chose not to skip: the
layout check sees only boxes (group-overlap, group-escape, stray-in-group, node-overlap), not wire order, so a
clean group can still need tidy (e.g. a node placed by `_join_group` in the first free slot). Skipping failed 9
tests of such fixtures. Instead the server instructions, the `nr_tidy_layout` docstring and the README say that
tidy re-lays out clean groups too, that after a clean check it runs only when the user asks, and that `group`
keeps hand-laid groups as they are.

## T9 — D9: a stray chain stays just below the group that covered it

Cause: the stray-out in `layout.tidy_layout` called `_settle_below` against `taken`, which held every group of the
tab, so a covered chain slid through all of them. The UTA climate chain of 10 nodes walked from y 1860 to 4220-4360,
below the last group. Two more faults: the T4 rewrite of `_push_level` swept by (x, y) of the current rect, not by
(y, x, id) as the spec says; and the top-level push ran only after a new group-overlap, so a stray landing on
content below was not resolved. User chose the recommended fix (2026-11-30).

- `tidy_layout` stray-out: `taken = []`; a moved component settles only against components moved before it.
- `_repack_overlaps`: the top-level `_push_level` always runs (it moves only pairs that newly collide or got deeper).
- `_push_level`: sweep by (y, x, id) of the item's rect in `before` (current rect for items with none).
- Test: an ungrouped chain covered by a group stays just below it, the groups below are pushed down, the chain keeps
  its order. The asserts of `test_tidy_strays_do_not_overlap_each_other` and
  `test_tidy_strays_settle_against_settled_strays_only` could never fail (`_codes` drops findings that include the
  group id); they now check stray-in-group findings that touch the strays.

## T10 — F4: a member's size change refits its group

Observed: renaming only a subflow definition left the group box of its unnamed instances stale. A longer name made
the gate refuse with a misleading "drop x/y/w/h" hint; a shorter name left the box too wide. Born in T2: an unnamed
instance's size now depends on its definition (name, `in`), but `groups_to_refit` watched only the member's own
fields. User choice 2026-11-30: refit also when `node_size` of a member changes.

- `geometry.groups_to_refit`: `_sig(o) != _sig(n) or node_size(o, old) != node_size(n, new)`.
- Spec: refit triggers sentence (2026-11-10 layout editing design, step 2).
- Tests: `test_groups_to_refit_member_size_change_without_member_edit` (geometry) and
  `test_renaming_a_subflow_definition_refits_groups_of_its_unnamed_instances` (edit, longer and shorter name).

## T11 — F1 + F6: a group moved as a whole keeps its box

Observed: tidy moves a skipped (unmeasured) group as a whole (align/push); the gate then refitted it from the
estimated width (522 -> 402), breaking the T3 promise "not refitted". Born in `groups_to_refit`: any changed member
x/y marks the group stale, even when box and members moved together. The editor keeps the box of a group moved as
a whole (red.js:30210-30212). User choice 2026-11-30.

- `geometry.groups_to_refit`: a group whose box changed only x/y (same w/h) is not stale when every member moved
  with it by the same (dx, dy) and its size is unchanged (a rigid move does not hide a size
  change; numeric x/y guarded). Nested child groups move with the parent through the same shift map.
- F6: `test_tidy_skips_group_with_unmeasured_member` and `test_unmeasured_group_moves_whole_with_alignment` could
  not catch this (fixture box equalled the estimate; the second checked x only). U's stored w is now 120 px wider
  than the estimate and both tests assert w/h; only the align test fails on the old code (in the skip test U does
  not move).
- Tests: `test_groups_to_refit_rigid_move_is_not_stale`, `..._rigid_move_with_size_change_is_stale`,
  `..._partial_move_is_stale` (geometry: box and one member moved, another stayed);
  the hardened align test fails on the old code.

## T12 — F2: tidy of one group leaves the other groups unchanged

Observed: `nr_tidy_layout(group="A")` refitted every group of the tab, so an out-of-scope group with an estimated
width grew and the always-on push (T9) moved its neighbour. Born in `layout.tidy_layout`: `all_ids` listed every
group of the tab. User choice 2026-11-30.

- `tidy_layout` rebuild: `all_ids = scope - set(unmeasured)` (refit adds the ancestors).
- Spec: the tidy paragraph now says refit covers only the groups in scope and their ancestors.
- Test: `test_tidy_one_group_leaves_other_groups_unchanged` (B with an estimated width, C 50 px right of B).

## T13 — F3: the push leaves a side neighbour that does not overlap

Observed: a grown group made its side neighbour jump below it although nothing overlapped (a gap under 40 px
only). Born in `layout._push_level`: the gutter test (`worse(gap)`) ran for every pair, but the push can only move
down, so a side pair within the gutter was "cleared" by jumping under the grown group. Exposed by T9's always-on
push; the gutter rule dates from 270bc1b. User choice 2026-11-30.

- `_push_level`: `worse(gap)` counts only when the x spans overlap (one item above the other); otherwise only
  `worse(0)` (a real overlap) moves the item.
- Spec: sweep sentence now says the gap applies to an item above or below. The `nr_tidy_layout` and
  `nr_decouple_groups` docstrings do not state the gap: unchanged.
- Tests: `test_tidy_growth_leaves_a_side_neighbour_it_does_not_overlap` (fails before) and
  `test_tidy_growth_pushes_a_neighbour_below_within_gutter` (guards the stacked case).

## T14 — F5: a node whose group is missing moves as ungrouped

Observed: a grown group stayed over a node whose `g` names a group that does not exist (node-overlap with the
group's members). Born in T4: `_ungrouped_components` took `not n.get("g")` as "ungrouped", so the top-level push and
the stray-out skipped such a node. The editor deletes a dangling `g` on import (red.js:7343-7346). User choice
2026-11-30. The spec does not define "ungrouped": no spec change.

- `layout._ungrouped_components`: `by_id.get(n.get("g")) is None` instead of `not n.get("g")`.
- Test: `test_tidy_node_with_missing_group_moves_as_ungrouped` (group G grows over d with g="GONE"; after tidy d is
  clear of G and no finding names d). Reproduction: `.tmp/review/probe4.py`.

## T15 — D10: one row step of 60 px

Observed: after tidy, rows of a column read 140/180/260 in UTA "Thermostats" where the hand layout is 140/180/240
(uneven vertical spacing). Born in T6 (a1ce186): it introduced free y with a 40 px lane step but kept `ROW_H = 80`,
the slot pitch of the old grid model, as the row step between column neighbours. References: dagre nodesep 50 = 80
centre to centre, ELK spacing.nodeNode 20 = 60 on the grid. User choice 2026-12-01: 60 plus `BAND_GAP` 50.

- `layout.ROW_H = 60` (30 px nodes, 30 px gap, room for the status line drawn at h+3, red.js:28909).
- New `layout.BAND_GAP = 50`, used in the band shift instead of `gap`; `gap = ROW_H - NODE_H` stays for the row step.
- Tests: `test_fan_in_target_sits_at_the_mean_of_its_sources` uses `layout.ROW_H`; the premise assert of
  `test_sink_widens_its_column_when_a_back_edge_wire_covers_its_rows` is `> geometry.NODE_H`. New:
  `test_column_neighbours_sit_one_row_step_apart`, `test_bands_are_stacked_with_the_band_gap`.
- Known limit: a free 2-way fan-out stays 80 apart (aims of +-30 snap to +-40 on the 20 px grid).

## T16 — D11: columns shared only by bands of one shape

Observed: after tidy, UTA "Windows action" is 2352 px wide (hand layout 1922) with empty wires of 240 and 280 px:
`windowsReducer` (180 px) sits in a column 340 px wide because of `current_state matrimoniale` of another band.
Born in T4, which kept "columns and x as today (computed over all nodes)": the column index is a depth inside one
wire-connected component, but `width`/`left` were keyed by that index alone, so unrelated bands widened each other
(T5 fixed only the sink case). References: ELK Layered lays out each connected component on its own
(`separateConnectedComponents`, default true); dagre shares ranks across components. User choice 2026-12-01: bands of
one shape share column edges, other bands do not.

- `_relative_positions`: shape of a band = the set of (column, node type) of its nodes (a set: 2 or 3 sources of one
  type are one shape); `width` and `left` keyed by (shape, column); `left` restarts at 0 per shape.
- Tests: `test_a_band_of_another_shape_does_not_widen_the_columns`, `test_bands_of_one_shape_share_column_edges`,
  `test_bands_with_more_nodes_of_one_kind_in_a_column_share_column_edges`.
- Result on UTA: Windows action 2152 px, its two row families each aligned; every other group equal to D10.

## T17 — node gap of 40 px between columns

Observed: after T16, UTA groups stay 150-200 px wider than the hand layout (Windows action 2152 vs 1922). Born in the
column step `width + COL_W - NODE_W` = 80 px: `COL_W = 180` is the slot pitch of the old grid model (as `ROW_H 80` in
T15). The hand layout leaves about 40 px. References: ELK `spacing.nodeNodeBetweenLayers` 20, dagre `ranksep` 50,
Graphviz dot `ranksep` 0.5 in (~36 px). User choice 2026-12-01: 40 px.

- New `layout.COL_GAP = 40`, used only in the column step of `_relative_positions`; `COL_W` stays for link nodes and
  the join-group fallback.
- Tests: column-step expectations use `NODE_W + COL_GAP`; `test_place_new_prefers_ratio_not_tall_column` centres
  490/630/770; `test_tidy_growth_leaves_a_side_neighbour_it_does_not_overlap` puts C 20 px nearer so A still ends
  within `GUTTER` of it.

## After T4

Visual check (user request): production flows read once (read-only) into the disposable Node-RED with the HA
palette; unnamed nodes in UTA get their editor label as name in that copy; tidy; editor screenshots before/after.
The user then decides whether tidy should also skip groups that have no findings. Then: suite, smoke e2e,
whole-branch review, report. No push without go-ahead.
