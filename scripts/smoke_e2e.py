#!/usr/bin/env python3
"""End-to-end stdio smoke test for smarthome-builder-mcp.

Requires a running Node-RED instance (e.g. `docker compose up -d nodered`).
Set NR_URL to point at it (default: http://localhost:1880).

Usage:
    NR_URL=http://localhost:1880 .venv/bin/python scripts/smoke_e2e.py

Exit code 0 = all assertions passed.
"""

import asyncio
import json
import os
import sys
import uuid
from pathlib import Path

import httpx
from mcp import ClientSession
from mcp.client.stdio import stdio_client, StdioServerParameters

from nrha_mcp import geometry

NR_URL = os.environ.get("NR_URL", "http://localhost:1880")
BACKUP_DIR = os.environ.get("BACKUP_DIR", "./backups")

EXPECTED_TOOLS = {
    "nr_get_flow_summary",
    "nr_get_flow",
    "nr_export_flow",
    "nr_get_subflow",
    "nr_search_nodes",
    "nr_get_function_code",
    "nr_get_node_config",
    "nr_get_flow_context",
    "nr_get_global_context",
    "nr_capture_debug",
    "nr_get_runtime_events",
    "nr_validate_flow",
    "nr_layout_check",
    "nr_tidy_layout",
    "nr_arrange_groups",
    "nr_decouple_groups",
    "nr_safe_deploy",
    "nr_safe_deploy_many",
    "nr_add_wire",
    "nr_create_nodes",
    "nr_delete_nodes",
    "nr_backup_flow",
    "nr_list_backups",
    "nr_restore_backup",
    "nr_diff",
    "nr_get_installed_modules",
    "nr_install_module",
    "nr_inject",
    "nr_diagnostics",
    "nr_list_ha_nodes",
    "nr_get_ha_servers",
    "esphome_logs",
    "esphome_list_backups",
    "esphome_restore_backup",
    "nr_instantiate_subflow",
    "nr_add_subflow_port",
    "nr_remove_subflow_port",
    "nr_delete_subflow",
    "nr_create_subflow",
}


def _parse(result) -> dict:
    """Extract and parse JSON from a tool CallToolResult."""
    content = result.content
    if content and hasattr(content[0], "text"):
        return json.loads(content[0].text)
    raise ValueError(f"Unexpected result structure: {result}")


async def seed_flow_if_empty(nr_url: str) -> tuple[str, str]:
    """If Node-RED has no tabs, POST a tab + inject node via Admin API.

    Returns (tab_id, inject_node_id).
    """
    async with httpx.AsyncClient(timeout=10.0) as http:
        r = await http.get(f"{nr_url}/flows", headers={"Node-RED-API-Version": "v2"})
        r.raise_for_status()
        data = r.json()
        existing_flows = data.get("flows", [])
        rev = data.get("rev", "")
        tabs = [f for f in existing_flows if f.get("type") == "tab"]

        if tabs:
            tab = tabs[0]
            tab_id = tab["id"]
            nodes_in_tab = [f for f in existing_flows if f.get("z") == tab_id and f.get("type") == "inject"]
            if nodes_in_tab:
                print(f"  [seed] Existing tab '{tab.get('label', tab_id)}' with inject node {nodes_in_tab[0]['id']} found.")
                return tab_id, nodes_in_tab[0]["id"]

        # Need to seed
        print("  [seed] No suitable flow found; creating tab + inject node via Admin API.")
        tab_id = str(uuid.uuid4())[:8]
        inject_id = str(uuid.uuid4())[:8]
        new_flows = existing_flows + [
            {"id": tab_id, "type": "tab", "label": "smoke-test"},
            {"id": inject_id, "type": "inject", "z": tab_id, "name": "smoke-inject",
             "repeat": "", "crontab": "", "once": False, "topic": "", "payload": "",
             "payloadType": "date", "wires": [[]]},
        ]
        post_r = await http.post(
            f"{nr_url}/flows",
            json={"rev": rev, "flows": new_flows},
            headers={
                "Node-RED-API-Version": "v2",
                "Node-RED-Deployment-Type": "full",
                "Content-Type": "application/json",
            },
        )
        post_r.raise_for_status()
        print(f"  [seed] Created tab {tab_id}, inject node {inject_id}.")
        return tab_id, inject_id


async def seed_layout_flow(nr_url: str) -> dict:
    """Seed a tab with a grouped inject -> function pair (function out of wire order) and a
    tls-config the function depends on. Ids are unique per run, so re-runs are safe."""
    sfx = uuid.uuid4().hex[:6]
    ids = {k: f"{k}{sfx}" for k in ("tab", "grp", "inj", "fn", "tls")}
    headers = {"Node-RED-API-Version": "v2", "Content-Type": "application/json"}
    async with httpx.AsyncClient(timeout=10.0) as http:
        r = await http.get(f"{nr_url}/flows", headers=headers)
        r.raise_for_status()
        data = r.json()
        new_flows = data["flows"] + [
            {"id": ids["tab"], "type": "tab", "label": f"smoke-layout-{sfx}"},
            {"id": ids["tls"], "type": "tls-config", "name": "smoke-tls"},
            {"id": ids["grp"], "type": "group", "z": ids["tab"], "name": "smoke-group",
             "style": {"label": True}, "nodes": [ids["inj"], ids["fn"]],
             "x": 40, "y": 40, "w": 440, "h": 420},
            {"id": ids["inj"], "type": "inject", "z": ids["tab"], "g": ids["grp"], "name": "smoke-start",
             "once": True, "onceDelay": 0.1, "repeat": "", "crontab": "", "topic": "",
             "payload": "", "payloadType": "date", "x": 340, "y": 80, "wires": [[ids["fn"]]]},
            {"id": ids["fn"], "type": "function", "z": ids["tab"], "g": ids["grp"], "name": "smoke-fn",
             "func": "return msg;", "outputs": 1, "timeout": 0, "noerr": 0,
             "initialize": "global.set('fn_starts', (global.get('fn_starts')||0)+1);",
             "finalize": "", "libs": [], "cfg": ids["tls"],
             "x": 100, "y": 400, "wires": [[]]},
        ]
        post_r = await http.post(
            f"{nr_url}/flows",
            json={"rev": data.get("rev", ""), "flows": new_flows},
            headers={**headers, "Node-RED-Deployment-Type": "full"},
        )
        post_r.raise_for_status()
    return ids


async def flows_rev(nr_url: str) -> str:
    async with httpx.AsyncClient(timeout=10.0) as http:
        r = await http.get(f"{nr_url}/flows", headers={"Node-RED-API-Version": "v2"})
        r.raise_for_status()
        return r.json().get("rev", "")


async def run_smoke():
    print(f"\n=== smoke_e2e.py — NR_URL={NR_URL} ===\n")

    # Seed a flow if Node-RED is empty
    print("Step 0: Seed flow if needed")
    tab_id, inject_id = await seed_flow_if_empty(NR_URL)

    server_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "nrha_mcp.server"],
        env={
            **os.environ,
            "NR_URL": NR_URL,
            "MCP_TRANSPORT": "stdio",  # a local .env may say http; this script drives stdio
            "DEPLOY_MODE": "propose",
            "BACKUP_DIR": BACKUP_DIR,
        },
    )

    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            # Step 1: List tools — assert all expected present
            print("\nStep 1: list_tools()")
            tools_result = await session.list_tools()
            tool_names = {t.name for t in tools_result.tools}
            missing = EXPECTED_TOOLS - tool_names
            assert not missing, f"Missing tools: {missing}"
            print(f"  OK: {len(tool_names)} tools registered, all {len(EXPECTED_TOOLS)} expected present.")

            # Step 2: nr_get_flow_summary
            print("\nStep 2: nr_get_flow_summary()")
            summary_result = _parse(await session.call_tool("nr_get_flow_summary", {}))
            assert "total_tabs" in summary_result, f"Unexpected response: {summary_result}"
            print(f"  OK: total_tabs={summary_result['total_tabs']}, total_nodes={summary_result['total_nodes']}")

            # Step 3: nr_safe_deploy in propose mode (confirm=false)
            print(f"\nStep 3: nr_safe_deploy(node_id={inject_id}, fields={{name:'renamed'}}, confirm=false)")
            propose_result = _parse(await session.call_tool("nr_safe_deploy", {
                "node_id": inject_id,
                "fields": {"name": "renamed"},
                "confirm": False,
            }))
            assert propose_result.get("deployed") is False, f"Expected deployed:false, got: {propose_result}"
            assert "preview" in propose_result, f"Missing preview in: {propose_result}"
            assert inject_id in propose_result["preview"].get("changed", {}), (
                f"Expected {inject_id} in changed, got preview: {propose_result['preview']}"
            )
            print(f"  OK: deployed=false, preview shows changed node {inject_id}")
            print(f"       preview.changed keys: {list(propose_result['preview']['changed'].keys())}")

            # Step 4: nr_safe_deploy with confirm=true
            print(f"\nStep 4: nr_safe_deploy(node_id={inject_id}, fields={{name:'renamed'}}, confirm=true)")
            confirm_result = _parse(await session.call_tool("nr_safe_deploy", {
                "node_id": inject_id,
                "fields": {"name": "renamed"},
                "confirm": True,
            }))
            assert confirm_result.get("deployed") is True, f"Expected deployed:true, got: {confirm_result}"
            backup_path = confirm_result.get("backup", "")
            assert backup_path, f"No backup path in result: {confirm_result}"
            assert Path(backup_path).exists(), f"Backup file not on disk: {backup_path}"
            print(f"  OK: deployed=true")
            print(f"       backup: {backup_path}")
            print(f"       rev: {confirm_result.get('rev', '?')}")

            # Step 5: layout engine + deploy type "nodes" (only modified nodes restart)
            print("\nStep 5: layout engine")
            ids = await seed_layout_flow(NR_URL)
            await asyncio.sleep(1)

            async def fn_starts() -> int:
                res = _parse(await session.call_tool("nr_get_global_context", {"key": "fn_starts"}))
                assert "error" not in res, f"fn_starts unreadable: {res}"
                try:
                    return int(res["value"])  # Node-RED returns numbers as strings
                except (TypeError, ValueError):
                    raise AssertionError(f"fn_starts is not numeric: {res}")

            s0 = await fn_starts()
            assert s0 >= 1, f"initialize did not run after seeding: fn_starts={s0}"
            print(f"  (a) seeded tab {ids['tab']}, fn_starts S0={s0}")

            # (b) tidy moves the out-of-order function; layout-only deploy restarts nothing
            tidy = _parse(await session.call_tool("nr_tidy_layout", {"flow": ids["tab"], "confirm": True}))
            assert tidy.get("deployed") is True, f"tidy not deployed: {tidy}"
            await asyncio.sleep(1)
            assert await fn_starts() == s0, "layout-only deploy restarted a node"
            print("  (b) OK: tidy deployed, no restart")

            # (d) the rev in the tool result is the live rev
            assert tidy.get("rev") == await flows_rev(NR_URL), "tool rev != GET /flows rev"
            print("  (d) OK: rev matches GET /flows")

            # (c) renaming the config node restarts its dependant exactly once
            ren = _parse(await session.call_tool("nr_safe_deploy", {
                "node_id": ids["tls"], "fields": {"name": "smoke-tls-renamed"}, "confirm": True}))
            assert ren.get("deployed") is True, f"rename not deployed: {ren}"
            await asyncio.sleep(1)
            assert await fn_starts() == s0 + 1, "config-node change did not restart its dependant once"
            print("  (c) OK: dependant restarted")

            # (e) happy path: previews return no error/refused
            # second group built with the tools: no x/y/w/h, the server places and sizes it
            sfx = ids["tab"][3:]
            dbg_id, grp2_id = f"dbg{sfx}", f"sink{sfx}"
            create = _parse(await session.call_tool("nr_create_nodes", {"confirm": True, "nodes": [
                {"id": grp2_id, "type": "group", "z": ids["tab"], "name": "smoke sink",
                 "style": {"label": True}, "nodes": [dbg_id]},
                {"id": dbg_id, "type": "debug", "z": ids["tab"], "g": grp2_id, "name": "smoke-dbg", "wires": []}]}))
            assert create.get("deployed") is True, f"create_nodes: {create}"
            async with httpx.AsyncClient(timeout=10.0) as http:
                r = await http.get(f"{NR_URL}/flows", headers={"Node-RED-API-Version": "v2"})
                r.raise_for_status()
            by_id = {n["id"]: n for n in r.json()["flows"]}
            # columns are left-aligned: the left edge (not the centre) sits on the grid
            dbg = by_id[dbg_id]
            for axis, v in (("x", dbg.get("x", 0) - geometry.node_size(dbg, {})[0] / 2), ("y", dbg.get("y"))):
                assert isinstance(v, (int, float)) and v % 20 == 0, f"{axis} not placed on the grid: {dbg}"
            for key in ("x", "y", "w", "h"):
                assert isinstance(by_id[grp2_id].get(key), (int, float)), f"group {key} not set: {by_id[grp2_id]}"
            wire = _parse(await session.call_tool("nr_add_wire", {
                "from_id": ids["fn"], "output_index": 0, "to_id": dbg_id, "confirm": True}))
            assert wire.get("deployed") is True, f"add_wire: {wire}"
            chk = _parse(await session.call_tool("nr_layout_check", {"flow": ids["tab"]}))
            assert "error" not in chk, f"layout_check: {chk}"
            for tool in ("nr_arrange_groups", "nr_decouple_groups"):
                res = _parse(await session.call_tool(tool, {"flow": ids["tab"]}))
                assert "error" not in res and "refused" not in res, f"{tool}: {res}"
            assert res["preview"]["added"], f"decouple preview adds no link nodes: {res}"
            print("  (e) OK: placement, cross-group wire, layout_check, arrange/decouple previews")

    print("\n=== ALL ASSERTIONS PASSED ===\n")


if __name__ == "__main__":
    asyncio.run(run_smoke())
