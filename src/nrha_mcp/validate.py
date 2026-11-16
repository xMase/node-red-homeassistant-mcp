"""Structural, catalog-free validation of Node-RED flow node lists.

Pure functions (no I/O): given a node list, report errors (high-precision,
unambiguous breakages) and warnings (heuristic). See
docs/superpowers/specs/2026-05-26-validate-flow-design.md.
"""

import json
import re

_CONTAINER_TYPES = {"tab", "subflow"}        # valid targets for a node's `z`
_STRUCTURAL_TYPES = {"tab", "subflow", "group"}  # not real node "sets" -> skip type check


def _finding(code, node_id, message, focus_ids):
    f = {"code": code, "node_id": node_id, "message": message}
    if focus_ids and node_id in focus_ids:
        f["focus"] = True
    return f


def _ids(v) -> bool:
    return isinstance(v, list) and all(isinstance(t, str) for t in v)


def _str_id(n):
    """The node's id when it is a non-empty string, else None."""
    nid = n.get("id") if isinstance(n, dict) else None
    return nid if isinstance(nid, str) and nid else None


def _port_ok(p) -> bool:
    if not isinstance(p, dict):
        return False
    w = p.get("wires")
    return w is None or (isinstance(w, list) and all(isinstance(x, dict) and isinstance(x.get("id"), str) for x in w))


def _bad_fields(n) -> list[tuple[str, str]]:
    """(code, message) for each required or typed field that code downstream reads as typed."""
    if not isinstance(n, dict):
        return [("bad_field_type", f"Node {n!r} must be an object")]
    nid = n.get("id")  # as given, so the caller can find the node even when it is malformed
    bad = []
    if not n.get("id"):
        bad.append(("missing_id", f"Node missing 'id' (type {n.get('type', '?')})"))
    if not n.get("type"):
        bad.append(("missing_type", f"Node '{nid}' missing 'type'"))
    bad += [("bad_field_type", f"Node '{nid}': '{k}' must be a string")
            for k in ("id", "type", "z", "g", "name", "label") if n.get(k) is not None and not isinstance(n[k], str)]
    wires = n.get("wires")
    if wires is not None and not (isinstance(wires, list) and all(_ids(o) for o in wires)):
        bad.append(("bad_field_type", f"Node '{nid}': 'wires' must be a list of lists of node ids"))
    for k, types in (("links", ("link out", "link in", "link call")), ("nodes", ("group",))):
        if n.get("type") in types and n.get(k) is not None and not _ids(n[k]):
            bad.append(("bad_field_type", f"Node '{nid}': '{k}' must be a list of node ids"))
    bad += [("bad_field_type", f"Node '{nid}': '{k}' must be a list")
            for k in ("rules", "outputProperties") if n.get(k) is not None and not isinstance(n[k], list)]
    if n.get("type") == "subflow":
        for k in ("in", "out", "status"):
            v = n.get(k)
            ports = [v] if k == "status" else v
            if v is not None and not (isinstance(ports, list) and all(_port_ok(p) for p in ports)):
                what = "a port object" if k == "status" else "a list of port objects"
                bad.append(("bad_field_type", f"Node '{nid}': '{k}' must be {what} whose wires list node ids"))
    return bad


def malformed(flows, focus_ids=None) -> list[dict]:
    """Missing id/type and wrongly typed fields. Lint, layout and the checks below assume these types."""
    return [_finding(code, _str_id(n), msg, focus_ids) for n in flows for code, msg in _bad_fields(n)]


def _check_links(flows, ids, errors, warnings, focus_ids):
    by_id = {n["id"]: n for n in flows}
    for n in flows:
        ntype, nid = n.get("type"), n.get("id")
        if ntype not in ("link out", "link in", "link call") or not nid:
            continue
        if ntype == "link out" and n.get("mode") == "return":
            continue  # return-mode link out has no static targets
        for target in n.get("links", []) or []:
            if target not in ids:
                errors.append(_finding("link_ref_missing", nid,
                                       f"Node '{nid}' links to missing node '{target}'", focus_ids))
            elif ntype != "link call":
                t = by_id.get(target)  # None: a malformed node, reported by malformed()
                if t and t.get("type") in ("link out", "link in") and nid not in (t.get("links") or []):
                    warnings.append(_finding("link_one_way", target,
                                             f"Node '{nid}' links to '{target}' but '{target}' does not link back",
                                             focus_ids))


# shortcut: editor's hasUsers:false types, add one when a new palette type is wrongly flagged
_NO_USERS_TYPES = {"tab", "subflow", "group", "ui_base", "global-config"}
_LITERAL_GET = re.compile(r"""\b(?:flow|global)\.get\(\s*(?:'[^'\\`]*'|"[^"\\`]*")\s*(?=[,)])""")
_CTX_SET = re.compile(r"\b(?:flow|global)\.set\(")
_JSONATA_LITERAL = re.compile(r"""\$(?:flow|global)Context\(\s*(?:'[^'\\`]*'|"[^"\\`]*")\s*(?=[,)])""")
_STORE_PREFIX = re.compile(r"^#:\([^)]*\)::")
_IDENT = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")
_WORD = re.compile(r"[A-Za-z0-9_$]+")


def _strings(v):
    if isinstance(v, str):
        yield v
    elif isinstance(v, dict):
        for x in v.values():
            yield from _strings(x)
    elif isinstance(v, list):
        for x in v:
            yield from _strings(x)


def _written_keys(n):
    """(scope, key) pairs a node writes to flow/global context."""
    out = []
    for p in n.get("outputProperties") or []:
        if isinstance(p, dict) and p.get("propertyType") in ("flow", "global") and isinstance(p.get("property"), str):
            out.append((p["propertyType"], p["property"]))
    for r in n.get("rules") or []:
        if (isinstance(r, dict) and r.get("t") == "set" and r.get("pt") in ("flow", "global")
                and isinstance(r.get("p"), str)):
            out.append((r["pt"], r["p"]))
    return [k for k in out if k[1]]


def _base_name(key):
    """The context variable a key writes into, or None when the key format is not recognized."""
    base = re.split(r"[.\[]", _STORE_PREFIX.sub("", key), maxsplit=1)[0]
    return base if _IDENT.match(base) else None


def _dynamic_scopes(n):
    """Context scopes ('flow' / 'global') this node may read in a way a key search cannot see."""
    scopes = set()
    if n["type"] == "function":
        for f in ("func", "initialize", "finalize"):
            code = n.get(f)
            if isinstance(code, str):
                rest = _CTX_SET.sub("", _LITERAL_GET.sub("", code))
                scopes.update(sc for sc in ("flow", "global") if re.search(rf"\b{sc}\b", rest))
    for t in _strings(n):
        rest = _JSONATA_LITERAL.sub("", t)
        scopes.update(sc for sc in ("flow", "global") if f"${sc}Context" in rest)
    return scopes


def _port_ids(ports):
    return {w["id"] for p in ports for w in (p.get("wires") or [])}


def _check_unused(ok, warnings, focus_ids):
    """Heuristic unused-node warnings; message prefix `certain:` / `verify:` carries the certainty."""
    inputs, fed_out, link_targets, dyn_call = set(), set(), set(), False
    for n in ok:
        for out in n.get("wires") or []:
            inputs.update(out)
        if n["type"] == "subflow":
            inputs |= _port_ids(n.get("in") or [])
            fed_out |= _port_ids((n.get("out") or []) + ([n["status"]] if n.get("status") else []))
        if n["type"] in ("link out", "link call"):
            link_targets.update(n.get("links") or [])
        if n["type"] == "link call" and n.get("linkType") == "dynamic":
            dyn_call = True
    holders = {}  # word / string value -> ids of nodes holding it
    dyn = []  # (id, z, scopes) of nodes that may read context dynamically
    for n in ok:
        for t in _strings(n):
            for w in {t, *_WORD.findall(t)}:
                holders.setdefault(w, set()).add(n["id"])
        if (sc := _dynamic_scopes(n)):
            dyn.append((n["id"], n.get("z"), sc))

    def has_output(n):
        return n["id"] in fed_out or any(n.get("wires") or [])

    for n in ok:
        nid, ntype = n["id"], n["type"]
        if n.get("d"):
            continue
        if ntype == "link in" and nid not in link_targets:
            warnings.append(_finding("unused_link_in", nid, (
                "verify: no link out lists it, but a dynamic link call may target it by name" if dyn_call
                else "certain: no link out or link call points to this link in"), focus_ids))
        if "x" not in n and ntype not in _NO_USERS_TYPES and not (holders.get(nid, set()) - {nid}):
            warnings.append(_finding("unused_config", nid,
                                     "certain: no other node references this config node", focus_ids))
        keys = _written_keys(n)
        if keys and not has_output(n):
            bases = [(sc, k, _base_name(k)) for sc, k in keys]
            known = [b for _, _, b in bases if b]
            if not any(holders.get(b, set()) - {nid} for b in known):
                readers = sorted({i for sc, _, _ in bases for i, z, scopes in dyn
                                  if i != nid and sc in scopes and (sc == "global" or z == n.get("z"))})
                names = ", ".join(sorted({k for _, k in keys}))
                if len(known) < len(bases):
                    msg = f"verify: writes context key(s) {names}; context key format not recognized"
                elif readers:
                    msg = (f"verify: writes context key(s) {names} that no literal read uses; dynamic reader(s) "
                           f"{', '.join(readers)} may read them")
                else:
                    msg = f"certain: writes context key(s) {names} that no other node reads, and has no output"
                warnings.append(_finding("unused_context_write", nid, msg, focus_ids))
        # context writers are judged only by unused_context_write
        if (not keys and "wires" in n and ntype not in ("comment", "link in")
                and nid not in inputs and not has_output(n) and not n.get("links")
                and not n.get("entityConfig") and not ntype.startswith(("ui_", "ui-"))
                and not (ntype == "function" and str(n.get("initialize") or "").strip())):
            warnings.append(_finding("unused_isolated", nid,
                                     "verify: no wire in or out; check the type does not act on its own", focus_ids))


def validate_flows(flows, *, focus_ids=None, registered_types=None):
    errors = malformed(flows, focus_ids)
    warnings = []
    ids = set()
    container_ids = set()

    # first pass: identity + container ids
    for n in flows:
        nid = _str_id(n)
        if not nid:
            continue
        if nid in ids:
            errors.append(_finding("duplicate_id", nid, f"Duplicate node id '{nid}'", focus_ids))
        ids.add(nid)
        if isinstance(n.get("type"), str) and n["type"] in _CONTAINER_TYPES:
            container_ids.add(nid)

    # second pass: per-node checks, on well-formed nodes only (the rest is in `errors` already)
    ok = [n for n in flows if not _bad_fields(n)]
    group_z = {n["id"]: n.get("z") for n in ok if n["type"] == "group"}
    named_comments = {n["id"] for n in ok if n["type"] == "comment" and (n.get("name") or "").strip()}
    for n in ok:
        nid, ntype = n["id"], n["type"]
        z = n.get("z")
        if z and z not in container_ids:
            errors.append(_finding("bad_z", nid,
                                   f"Node '{nid}' has z='{z}', not an existing tab/subflow", focus_ids))
        g = n.get("g")
        if g and (g not in group_z or group_z[g] != z):
            errors.append(_finding("bad_g", nid,
                                   f"Node '{nid}' has g='{g}', not a group on its tab/subflow '{z}'", focus_ids))
        for out in n.get("wires", []) or []:
            for target in out:
                if target not in ids:
                    errors.append(_finding("wire_to_missing", nid,
                                           f"Node '{nid}' wires to missing node '{target}'", focus_ids))
        if ntype == "group":
            for member in n.get("nodes", []) or []:
                if member not in ids:
                    errors.append(_finding("group_member_missing", nid,
                                           f"Group '{nid}' lists missing member '{member}'", focus_ids))
            if not named_comments.intersection(n.get("nodes") or []):
                # id only in the message: the gate keys on it, so a rename must not make it new
                warnings.append(_finding("group_no_description", nid,
                                         f"Group '{nid}' has no named comment node describing it", focus_ids))
        # warnings (heuristic)
        if (registered_types is not None and ntype
                and ntype not in _STRUCTURAL_TYPES and not ntype.startswith("subflow:")
                and ntype not in registered_types):
            warnings.append(_finding("unregistered_type", nid,
                                     f"Node '{nid}' has unregistered type '{ntype}'", focus_ids))
        server = n.get("server")
        if isinstance(server, str) and server and server not in ids:
            warnings.append(_finding("server_ref_missing", nid,
                                     f"Node '{nid}' references missing server config '{server}'", focus_ids))

    _check_links(ok, ids, errors, warnings, focus_ids)
    _check_unused(ok, warnings, focus_ids)

    return {"valid": not errors, "errors": errors, "warnings": warnings, "checked": len(flows)}


def _registered_types(nodes_payload) -> set:
    """Best-effort: union of node 'types' from the /nodes payload."""
    types = set()
    if isinstance(nodes_payload, list):
        for entry in nodes_payload:
            if isinstance(entry, dict):
                for t in entry.get("types", []) or []:
                    types.add(t)
    return types


async def validate_flow(client, *, nodes=None) -> dict:
    """Validate the current flows, or (current + `nodes`) when nodes are given."""
    flows, _ = await client.get_flows()
    if nodes:
        candidate = flows + nodes
        focus = {n["id"] for n in nodes if isinstance(n, dict) and isinstance(n.get("id"), str)}
    else:
        candidate, focus = flows, None
    registered = _registered_types(await client.get_nodes())
    return validate_flows(candidate, focus_ids=focus, registered_types=registered or None)
