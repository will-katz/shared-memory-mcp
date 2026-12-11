import asyncio
import json
import sqlite3
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from handoffs import authenticated, make_server, project
from importer import ingest, rows_for
from memory import Store
from peer import bind, refresh
from register import install


def conversation(tid):
    def node(parent, text, role="user"):
        return {"parent": parent, "message": {"author": {"role": role}, "create_time": 1720000000,
                "content": {"content_type": "text", "parts": [text]}}}
    return {"id": tid, "current_node": "b", "title": tid, "mapping": {
        "root": node(None, "hidden-instruction", "system"),
        "a": node("root", "Should the database work without Internet?"),
        "b": node("a", "SQLite runs offline; we chose it for disconnected site visits.", "assistant"),
        "c": node("a", "abandoned branch: use something else")}}


class MemoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / "project-A")

    def test_selective_export_branch_attribution_and_reimport(self):
        path = self.root / "export.zip"
        def write(chat):
            with zipfile.ZipFile(path, "w") as z:
                z.writestr("conversations-000.json", json.dumps([chat]))
                z.writestr("conversations-001.json", json.dumps([conversation("private")]))
        chat = conversation("public")
        write(chat)
        self.assertEqual(ingest(self.store, path, {"public"})["updated_threads"], 1)
        self.assertEqual(ingest(self.store, path, {"public"})["updated_threads"], 0)
        row = self.store.recall("SQLite offline site visits", 1)[0]
        self.assertEqual((row["source"], row["speaker"]), ("https://chatgpt.com/c/public#b", "assistant"))
        with self.store.db() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM passage").fetchone()[0], 2)
        chat["current_node"] = "c"
        write(chat)
        ingest(self.store, path, {"public"})
        with self.assertRaises(ValueError):
            self.store.selected([row["id"]])
        with self.store.db() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM terms WHERE terms MATCH 'SQLite'").fetchone()[0], 0)
        path.unlink()  # A later recall still works without touching the export.
        self.assertTrue(self.store.recall("abandoned branch"))

    def test_malformed_parent_chain_and_old_unbranched_exports(self):
        chat = conversation("a")
        del chat["current_node"]
        with self.assertRaises(ValueError):
            list(rows_for(chat))
        del chat["mapping"]["c"]
        self.assertEqual(len(list(rows_for(chat))), 2)
        chat["current_node"] = "b"
        chat["mapping"]["a"]["parent"] = "b"
        with self.assertRaises(ValueError):
            list(rows_for(chat))

    def test_atomic_reimport_and_chunking(self):
        chat = conversation("x")
        chat["mapping"]["b"]["message"]["content"]["parts"] = ["x" * 1900]
        rows = list(rows_for(chat))
        self.assertTrue(max(len(r["text"]) for r in rows) <= 640 and len(rows) >= 4)
        self.store.replace_thread("gpt:x", rows, "old")
        with patch.object(self.store, "insert", side_effect=ValueError("inference failed")), self.assertRaises(ValueError):
            self.store.replace_thread("gpt:x", [], "new")
        self.assertEqual(self.store.selected([rows[-1]["id"]])[0]["text"], rows[-1]["text"])

    def test_project_boundary_correction_and_retry(self):
        old = self.store.save("The release is January", "meeting:1", "user", "2026-01-02")
        new = self.store.save("The release moved to June", "meeting:2", "user", "2026-01-03", old)
        self.assertEqual(new, self.store.save("The release moved to June", "meeting:2", "user", "2026-01-03", old))
        with self.assertRaises(ValueError):
            self.store.save("The release is January", "meeting:1", "user", "2026-01-02", new)
        self.assertEqual([x["id"] for x in self.store.recall("release")], [new])
        other = Store(self.root / "B")
        self.assertEqual(other.recall("release"), [])
        with self.assertRaises(ValueError):
            other.selected([new])
        with self.assertRaises(ValueError):
            project(self.root, "../project-A")

    def test_incremental_peer_is_scoped_and_offline(self):
        db = self.root / "tasks.db"
        with closing(sqlite3.connect(db)) as c, c:
            c.executescript("""CREATE TABLE tasks(id INTEGER PRIMARY KEY,title,context);
                CREATE TABLE updates(id INTEGER PRIMARY KEY,task_id,author,created_at,body);
                INSERT INTO tasks VALUES(7,'Offline','Shared coordination'),(8,'Unrelated','Private');
                INSERT INTO updates VALUES(1,8,'user','yesterday','Unrelated private passage'),
                (2,7,'instinct','yesterday','Confirmed Thursday ferry');""")
        self.assertEqual(bind(self.store, db, 7)["new_chunks"], 2)
        self.assertEqual(refresh(self.store)["new_chunks"], 0)
        with closing(sqlite3.connect(db)) as c, c:
            c.execute("INSERT INTO updates VALUES(3,7,'codex','today','Bring the revised invoice')")
        self.assertEqual(refresh(self.store)["new_chunks"], 1)
        with self.store.db() as c:
            self.assertFalse(c.execute("SELECT 1 FROM passage WHERE text LIKE '%private passage%'").fetchone())
        db.unlink()
        self.assertEqual(refresh(self.store)["status"], "unavailable")
        self.assertEqual(self.store.recall("revised invoice", 1)[0]["source"], "bridge:task/7/update/3")

    def test_client_registration_preserves_existing_entries(self):
        for kind, raw in [("cursor", '{"mcpServers":{"other":{"command":"other"}}}'),
                          ("codex", '[mcp_servers.other]\ncommand = "other"\n')]:
            p = self.root / kind
            p.write_text(raw)
            self.assertEqual(install(kind, p, "test"), "registered")
            self.assertIn("other", p.read_text())
            prev = p.read_bytes()
            self.assertEqual(install(kind, p, "test"), "already registered")
            with self.assertRaises(ValueError):
                install(kind, p, "another")
            self.assertEqual(prev, p.read_bytes())

    def test_server_host_binding_and_handoff_schema(self):
        state = self.root / "host"
        host = make_server(state, host_id="current-host")
        (state / "routing.json").write_text(json.dumps({"host":"different-host", "routes":[]}))
        async def test():
            args = {"task":"code_review", "constraints":"Check arithmetic", "code":"return a + b",
                    "request_id":"case-1", "excerpt_ids":[]}
            result = await host.call_tool("delegate", args)
            content = result[0] if isinstance(result, tuple) else result
            data = json.loads(content[0].text)
            self.assertEqual(data["reason"], "host_not_evaluated")
        asyncio.run(test())

    def test_http_auth_and_readonly_capabilities(self):
        async def test():
            import httpx
            app = make_server(self.root / "http", readonly=True)
            self.assertEqual({t.name for t in await app.list_tools()}, {"recall", "handoff_result"})
            key = "a" * 48
            guarded = authenticated(app.streamable_http_app(), key)
            async with app.session_manager.run(), httpx.AsyncClient(
                transport=httpx.ASGITransport(app=guarded), base_url="http://127.0.0.1:8765") as client:
                call = {"jsonrpc":"2.0", "id":1, "method":"tools/call",
                        "params":{"name":"recall","arguments":{"query":"absent"}}}
                headers = {"Accept":"application/json, text/event-stream"}
                self.assertEqual((await client.post("/mcp", headers=headers, json=call)).status_code, 401)
                res = await client.post("/mcp", headers=dict(headers, Authorization="Bearer " + key), json=call)
                self.assertEqual(res.status_code, 200)
                result = res.json()["result"]
                self.assertFalse(result.get("isError"), result)
                data = result.get("structuredContent") or json.loads(result["content"][0]["text"])
                self.assertEqual(data["status"], "no_evidence")
        asyncio.run(test())


if __name__ == "__main__":
    unittest.main()
