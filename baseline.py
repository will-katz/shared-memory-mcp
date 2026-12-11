"""Reproduce the reference connector baseline, entirely in temporary storage."""
import asyncio
import json
import shutil
import tempfile
import time
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parent


async def run():
    pilot = json.loads((ROOT / "pilot.json").read_text())
    with tempfile.TemporaryDirectory() as tmp:
        params = StdioServerParameters(
            command=shutil.which("node") or "node",
            args=[str(ROOT / ".baseline/node_modules/@modelcontextprotocol/server-memory/dist/index.js")],
            env={"MEMORY_FILE_PATH": str(Path(tmp) / "memory.jsonl")},
        )
        async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as s:
            await s.initialize()
            result = await s.call_tool("create_entities", {"entities": [
                {"name": r["id"], "entityType": "passage",
                 "observations": [r["text"], r["source"], r["date"], r["speaker"]] +
                                 (["Supersedes " + r["supersedes"]] if "supersedes" in r else [])}
                for r in pilot["records"]
            ]})
            assert not result.isError, result
            for case in pilot["cases"]:
                start = time.monotonic()
                # The reference connector documents keyword/substring search; give
                # it a hand-picked keyword instead of an entire natural-language query.
                r = await s.call_tool("search_nodes", {"query": case["keyword"]})
                assert not r.isError, r
                ids = [e["name"] for e in r.structuredContent["entities"]]
                passed = (case["expect"] in ids if case["expect"] else not ids) and case.get("reject") not in ids
                print(json.dumps({"query": case["query"], "matches": ids, "pass": passed,
                                  "ms": round((time.monotonic() - start) * 1000, 1)}))


if __name__ == "__main__":
    asyncio.run(run())
