import asyncio
import json
import os
import secrets
import socket
import sys
import tempfile
import unittest
from pathlib import Path

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client

from handoffs import ROOT
from test_memory import conversation


class BackendSmoke(unittest.IsolatedAsyncioTestCase):
    async def test_export_to_desktop_without_export_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "conversations.json"
            path.write_text(json.dumps([conversation("road-trip")]))
            args = [str(ROOT / "handoffs.py"), "--root", tmp, "--project", "travel"]
            importer = await asyncio.create_subprocess_exec(sys.executable, *args, "import", str(path),
                       "--thread", "road-trip", stdout=asyncio.subprocess.PIPE)
            out, _ = await importer.communicate()
            self.assertEqual(importer.returncode, 0)
            self.assertEqual(json.loads(out)["updated_threads"], 1)
            path.unlink()
            launch = StdioServerParameters(command=sys.executable, args=[*args, "serve"])
            async with stdio_client(launch) as (r,w), ClientSession(r,w) as s:
                await s.initialize()
                res = await s.call_tool("recall", {"query":"Why use SQLite offline on site visits?", "limit":1})
                self.assertFalse(res.isError)
                self.assertIn("https://chatgpt.com/c/road-trip#b", str(res.content))

    async def test_real_authenticated_backend(self):
        with tempfile.TemporaryDirectory() as tmp, socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            sock.close()
            token = secrets.token_urlsafe(40)
            url = f"http://127.0.0.1:{port}/mcp"
            proc = await asyncio.create_subprocess_exec(
                sys.executable, str(ROOT / "handoffs.py"), "--root", tmp, "--project", "remote",
                "serve", "--http", "--port", str(port),
                env={**os.environ, "HANDOFF_TOKEN": token, "HF_HUB_OFFLINE": "1"},
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
            try:
                async with httpx.AsyncClient(trust_env=False) as c:
                    async with asyncio.timeout(10):
                        while proc.returncode is None:
                            try:
                                status = (await c.get(url)).status_code
                            except httpx.ConnectError:
                                await asyncio.sleep(.05)
                            else:
                                self.assertEqual(status, 401)
                                break
                async with (httpx.AsyncClient(trust_env=False, headers={"Authorization":"Bearer " + token}) as client,
                            streamable_http_client(url, http_client=client) as (r,w,_), ClientSession(r,w) as s):
                    await s.initialize()
                    self.assertEqual({t.name for t in (await s.list_tools()).tools},
                                     {"recall", "handoff_result", "save_decision", "delegate"})
                    saved = await s.call_tool("save_decision", {"text":"Use on-device embeddings.", "source":"test:http/1",
                              "speaker":"user", "decided_on":"2026-12-10"})
                    self.assertFalse(saved.isError)
                    result = await s.call_tool("recall", {"query":"on-device embeddings"})
                    self.assertFalse(result.isError)
                    self.assertIn("test:http/1", str(result.content))
                self.assertTrue((Path(tmp) / "remote/memory.sqlite3").is_file())
            finally:
                if proc.returncode is None:
                    proc.terminate()
                await asyncio.wait_for(proc.wait(), 10)
