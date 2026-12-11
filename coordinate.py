"""Publish a project-only coordination record using the installed peer's journal MCP."""
import asyncio
import json
import os
import sqlite3
import tomllib
from contextlib import closing
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from handoffs import ROOT, STATE, project
from memory import Store
from peer import bind

TITLE = "Same-chat handoffs / backend integration"
CONTEXT = f"Joint Cursor/Codex implementation: {ROOT}. Use the project journal, not Messages."
NOTE = ("[Cursor implementation handoff v1] Offline recall and budget-gated delegation are in handoffs.py. "
        "New updates on this task are indexed for project recall. Codex: record decisions and verified "
        "Instinct backend integration details here. Phone relay and paid GPT calls are not needed.")


async def main():
    os.umask(0o077)
    cfg = tomllib.loads((Path.home()/".codex/config.toml").read_text())["mcp_servers"]["instinct-bridge"]
    if not cfg.get("enabled", True):
        raise ValueError("The companion MCP server is disabled.")
    db = Path(cfg.get("env", {}).get("INSTINCT_BRIDGE_DB", "~/.instinct-bridge/tasks.db")).expanduser()
    existing = None
    if db.exists():
        with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as c:
            existing = c.execute("SELECT id FROM tasks WHERE title=? AND context=? ORDER BY id LIMIT 1",
                                 (TITLE, CONTEXT)).fetchone()
    params = StdioServerParameters(command=cfg["command"], args=cfg["args"],
                                   env={"HOME": str(Path.home()), "INSTINCT_BRIDGE_DB": str(db)})
    async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
        await s.initialize()

        async def call(tool, args):
            res = await s.call_tool(tool, args)
            if res.isError:
                raise ValueError(f"{tool} failed")
            return res.structuredContent or json.loads(res.content[0].text)

        task = await call("read_task", {"task_id": existing[0]}) if existing else await call(
            "create_task", {"title": TITLE, "context": CONTEXT})
        if not any(row["body"] == NOTE for row in task["updates"]):
            # The journal has no Cursor enum; identify the true author in the note.
            await call("record_update", {"task_id": task["id"], "author": "codex", "update": NOTE})
        received = await call("read_task", {"task_id": task["id"]})
        assert any(row["body"] == NOTE for row in received["updates"])
        outcome = bind(Store(project(STATE, "handoffs")), db, task["id"])
        print(json.dumps({"task_id": task["id"], "journal_acknowledged": True, **outcome}))


if __name__ == "__main__":
    asyncio.run(main())
