# Unused-node warnings in validate_flows — design (short)

## Intent

Find nodes that a flow does not use, so the user can delete them with the existing `nr_delete_nodes`.
Born from a manual check of 'Esposizione Solare' (2026-11-16) that found an orphan `link in` and two
HA trigger nodes writing flow-context keys that nothing reads. The tool reports; the user decides.

- Goal: report candidates with a reason and an explicit certainty, `certain` or `verify`.
- Non-goal: deleting anything. Deletion stays with `nr_delete_nodes` (deploy gate, backup first).
- Anti-goal: flagging a node that is in use as `certain`. A missed candidate is acceptable; a wrong
  `certain` is not.

## Approaches

- **Warnings in `validate.validate_flows` (chosen).** New `unused_*` warning codes next to
  `group_no_description`. `nr_validate_flow` shows them, and `deploy.commit` already diffs warnings
  before/after each write, so a write that leaves a node orphaned says so in its preview. No new tool;
  the count stays 39. Limit: no per-tab filter. Measured on the user's instance (778 nodes, 18 tabs):
  5 warnings in total, so the limit costs little.
- New read-only tool `nr_find_unused(flow)`: cleaner per-tab report, but a 40th tool (three places),
  a second check path, and writes would not report new orphans.

## Rules

Disabled nodes (`d: true`) are never candidates. Wires include the subflow definition's port wires
(`in[].wires` feed a member; `out[].wires` / `status.wires` with a `port` mean the member has an output).

| Code | A node is a candidate when | Certainty |
|---|---|---|
| `unused_link_in` | `link in` that no `link out` / `link call` lists in `links` | `certain`; `verify` if any `link call` has `linkType: "dynamic"` (targets by name) |
| `unused_config` | config node (no `x`, not tab/subflow/group) whose id appears in no other node's values | `certain`. Types the editor never flags are skipped: `ui_base`, `global-config` |
| `unused_context_write` | no output wire, and every key it writes (`outputProperties` / change `rules` `set` with `flow`/`global`) appears as a whole word in no other node | `certain` if the key's scope has no dynamic read; else `verify`, naming those nodes. Scope: same `z` for `flow`, every node for `global`. Dynamic read: `flow.`/`global.` `get(` with a non-literal first argument, or `keys(` |
| `unused_isolated` | no input wire, no output wire, no `links`, has a `wires` field, not a comment | always `verify` ("check the type does not act on its own"). Skipped: nodes with `entityConfig` (HA entity nodes), function nodes with `initialize` code, dashboard widgets (`ui_*`, `ui-*`) |

The certainty goes in the message (`certain:` / `verify:` prefix), so the finding shape
`{code, node_id, message}` does not change.

## Decided with the user

Report only (no prune tool); explicit certainty; isolated nodes included as `verify`; subflow port
wires count as wires (three false positives on the real instance came from missing them).

## Left to the builder

Exact message wording; computing references once per call (one pass over node values), not per pair.
Docstring of `nr_validate_flow` names the new codes and says deletion goes through `nr_delete_nodes`.
