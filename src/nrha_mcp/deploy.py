"""Deploy safety gate: diff preview + propose/confirm + backup-first post."""

from datetime import datetime, timezone

from . import geometry, validate
from .client import NRConflictError, NRError


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def diff_flows(before: list[dict], after: list[dict]) -> dict:
    """Human-readable diff of two flow lists, keyed by node id (nodes with a malformed id are skipped)."""
    keyed = lambda fl: {n["id"]: n for n in fl if isinstance(n, dict) and isinstance(n.get("id"), str)}
    bmap, amap = keyed(before), keyed(after)
    added = [i for i in amap if i not in bmap]
    removed = [i for i in bmap if i not in amap]
    changed: dict[str, dict] = {}
    for i in bmap.keys() & amap.keys():
        b, a = bmap[i], amap[i]
        fields = {
            k: {"before": b.get(k), "after": a.get(k)}
            for k in (b.keys() | a.keys())
            if b.get(k) != a.get(k)
        }
        if fields:
            changed[i] = fields
    return {"added": added, "removed": removed, "changed": changed}


_HINTS = (
    ("group-overlap", "A group box would overlap another: run nr_arrange_groups on that tab, then retry."),
    ("group-escape", "A group box would not cover its members: drop x/y/w/h from the group change and let the server size it."),
)


def _vkey(f: dict) -> tuple:
    return (f["code"], f.get("node_id"), f["message"])


def _malformed_refusal(proposed, bad, existing):
    checks = {"layout": [], "validation": bad}
    if existing:
        return proposed, checks, {
            "refused": f"{len(bad)} malformed field(s) already in Node-RED",
            "hint": "Fix the nodes listed in checks.validation in the Node-RED editor, then retry.",
        }
    return proposed, checks, {
        "refused": f"{len(bad)} malformed field(s) in the change",
        "hint": "Fix the fields listed in checks.validation and retry.",
    }


def _prepare(flows, rebuild, gate):
    """Rebuild, refit stale group boxes, run the gate. Returns (proposed, checks, refusal|None)."""
    # wrong field types crash rebuild, refit and lint: refuse them before any of those runs
    if gate and (bad := validate.malformed(flows)):
        return _malformed_refusal(flows, bad, existing=True)
    proposed = rebuild(flows)
    if not gate:
        return proposed, None, None
    if bad := validate.malformed(proposed):
        return _malformed_refusal(proposed, bad, existing=False)
    proposed = geometry.refit(proposed, geometry.groups_to_refit(flows, proposed))
    layout = geometry.new_findings(flows, proposed)
    old = validate.validate_flows(flows)
    seen = {_vkey(f) for f in old["errors"] + old["warnings"]}
    new = validate.validate_flows(proposed)
    new_errors = [f for f in new["errors"] if _vkey(f) not in seen]
    new_warnings = [f for f in new["warnings"] if _vkey(f) not in seen]
    checks = {"layout": layout, "validation": new_errors + new_warnings}
    layout_errors = [f for f in layout if f["severity"] == "error"]
    if not (layout_errors or new_errors):
        return proposed, checks, None
    codes = {f["code"] for f in layout_errors}
    hints = [h for c, h in _HINTS if c in codes]
    if new_errors:
        hints.append("Fix the validation errors listed in checks.validation.")
    refusal = {
        "refused": f"{len(layout_errors) + len(new_errors)} new layout/validation error(s)",
        "hint": " ".join(hints),
    }
    return proposed, checks, refusal


def _unchanged(summary, extra):
    return {"deployed": False, "changed": False, "summary": summary,
            "message": "No changes: the flows already match.", **extra}


def _refused(refusal, summary, preview, checks):
    return {"deployed": False, **refusal, "summary": summary, "preview": preview, "checks": checks}


async def current_flows(client) -> list[dict]:
    """Current flows for a tool's lookups before commit; refuses malformed data as the gate does,
    because those lookups read the same fields."""
    flows, _ = await client.get_flows()
    if bad := validate.malformed(flows):
        raise NRError(f"{len(bad)} malformed field(s) already in Node-RED: "
                      + "; ".join(f["message"] for f in bad)
                      + ". Fix these nodes in the Node-RED editor, then retry.")
    return flows


async def commit(client, store, settings, *, rebuild, summary, confirm=False, gate=True):
    """Run the safety gate.

    rebuild(flows) -> proposed_flows : pure, must NOT mutate `flows`.
    gate=True also refits stale group boxes and refuses new layout/validation errors.
    A backup is snapshotted before every POST attempt and kept even when that attempt fails
    or the post-409 retry is refused, so a backup does not imply a deploy.
    A write whose proposed flows equal the current flows (exact list equality) deploys nothing: no
    backup, no POST, result {"deployed": False, "changed": False, ...} with no "next" hint.
    Returns a dict describing either the preview (no write) or the deploy result.
    """
    flows, rev = await client.get_flows()
    proposed, checks, refusal = _prepare(flows, rebuild, gate)
    preview = diff_flows(flows, proposed)
    extra = {"checks": checks} if gate else {}
    if refusal:
        return _refused(refusal, summary, preview, checks)
    if proposed == flows:  # list equality, not an empty diff: a reorder of tabs is a real change
        return _unchanged(summary, extra)

    if settings.deploy_mode == "propose" and not confirm:
        return {
            "deployed": False,
            "mode": "propose",
            "summary": summary,
            "preview": preview,
            **extra,
            "next": "Re-call this tool with confirm=true to apply.",
        }

    backup_path = store.snapshot(flows, summary)
    try:
        new_rev = await client.post_flows(proposed, rev)
    except NRConflictError:
        flows, rev = await client.get_flows()
        proposed, checks, refusal = _prepare(flows, rebuild, gate)
        preview = diff_flows(flows, proposed)
        extra = {"checks": checks} if gate else {}
        if refusal:
            return _refused(refusal, summary, preview, checks)
        if proposed == flows:  # the other client already made this change
            return _unchanged(summary, extra)
        backup_path = store.snapshot(flows, summary)
        new_rev = await client.post_flows(proposed, rev)

    return {
        "deployed": True,
        "rev": new_rev,
        "backup": str(backup_path),
        "deployed_at": _now_iso(),
        "summary": summary,
        "changes": preview,
        **extra,
    }


def _summary_node(node: dict) -> dict:
    return {"id": node.get("id"), "type": node.get("type"), "name": node.get("name", "")}


def _load_backup(store, path: str) -> list[dict]:
    try:
        return store.restore(path)
    except ValueError as e:
        raise NRError(str(e))


def _enrich(raw: dict, before: list[dict], after: list[dict], *, before_label: str, after_label: str) -> dict:
    bmap = {n["id"]: n for n in before if "id" in n}
    amap = {n["id"]: n for n in after if "id" in n}
    added = [_summary_node(amap[i]) for i in raw["added"] if i in amap]
    removed = [_summary_node(bmap[i]) for i in raw["removed"] if i in bmap]
    return {
        "before": before_label,
        "after": after_label,
        "summary": {"added": len(added), "removed": len(removed), "changed": len(raw["changed"])},
        "added": added,
        "removed": removed,
        "changed": raw["changed"],
    }


async def diff_backup(client, store, *, path: str, path_b: str | None = None) -> dict:
    """Diff a backup against the current flows (path_b=None) or against another backup."""
    before = _load_backup(store, path)
    if path_b is None:
        after, _ = await client.get_flows()
        after_label = "current"
    else:
        after = _load_backup(store, path_b)
        after_label = path_b
    raw = diff_flows(before, after)
    return _enrich(raw, before, after, before_label=path, after_label=after_label)
