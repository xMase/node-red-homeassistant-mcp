"""Layout engine: read-only layout report (placement/tidy/arrange are added in later tasks)."""

from . import geometry
from .client import NRClient
from .flows import _resolve_container

_TARGET_RATIO = 1.6


async def layout_check(client: NRClient, flow: str | None = None) -> dict:
    """Per tab/subflow layout report, worst first. Read-only."""
    all_flows, _ = await client.get_flows()
    if flow is None:
        containers = [f for f in all_flows if f.get("type") in ("tab", "subflow")]
    else:
        containers = [_resolve_container(all_flows, flow)]
    out = []
    for c in containers:
        members = [n for n in all_flows if n.get("z") == c["id"]]
        rects = [(n, geometry.node_rect(n)) for n in members]
        rects = [(n, r) for n, r in rects if r]
        bbox = ratio = None
        if rects:
            bbox = [min(r[0] for _, r in rects), min(r[1] for _, r in rects),
                    max(r[2] for _, r in rects), max(r[3] for _, r in rects)]
            h = bbox[3] - bbox[1]
            ratio = round((bbox[2] - bbox[0]) / h, 2) if h else None
        out.append({
            "id": c["id"], "type": c["type"], "label": c.get("label") or c.get("name", ""),
            "findings": geometry.lint(all_flows, c["id"]), "bbox": bbox, "ratio": ratio,
            "ungrouped": sum(1 for n, _ in rects if n.get("type") != "group" and not n.get("g")),
        })

    def worst(c):
        sev = [f["severity"] for f in c["findings"]]
        dev = abs(c["ratio"] - _TARGET_RATIO) if c["ratio"] is not None else 0
        return (-sev.count("error"), -sev.count("warning"), -dev)

    out.sort(key=worst)
    return {"containers": out}
