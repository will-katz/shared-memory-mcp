import asyncio
import json
import os
import sqlite3
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Event
from unittest.mock import patch

from codex_return import ask, generate
from handoffs import make_server
from memory import Store
from peer import bind, refresh
from replies import publish, result


class Returns(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.journal = self.folder / "journal.db"
        with closing(sqlite3.connect(self.journal)) as c, c:
            c.executescript("""CREATE TABLE tasks(id INTEGER PRIMARY KEY,title,context);
                CREATE TABLE updates(id INTEGER PRIMARY KEY,task_id,author,created_at DEFAULT CURRENT_TIMESTAMP,body);
                INSERT INTO tasks VALUES(4,'handoff','Backend project'),(5,'other','Other project');""")
        self.state = self.folder / "a"
        self.store = Store(self.state)
        bind(self.store, self.journal, 4)

    def test_exact_latest_and_retry(self):
        self.assertEqual(result(self.state)["status"], "not_found")
        receipt = publish(self.state, "turn-1", "Finished the backend work.")
        self.assertEqual(publish(self.state, "turn-1", "Finished the backend work."), receipt)
        with self.assertRaises(ValueError):
            publish(self.state, "turn-1", "Changed answer.")
        newest = publish(self.state, "turn-2", "Second final reply.")
        self.assertEqual(result(self.state), newest)
        self.assertEqual(result(self.state, "turn-1"), receipt)
        self.assertEqual(refresh(self.store)["new_chunks"], 2)
        self.assertIn(receipt["source"], [r["source"] for r in self.store.recall("Finished backend work")])

    def test_other_project_cannot_read_and_readonly_doesnt_create(self):
        publish(self.state, "common-id", "Project A only")
        other = self.folder / "b"
        bind(Store(other), self.journal, 5)
        self.assertEqual(result(other, "common-id")["status"], "not_found")
        self.assertEqual(result(self.folder)["status"], "unbound")
        self.assertEqual(result(other)["status"], "not_found")
        with self.assertRaises(ValueError):
            publish(other, "../../escape", "t")

    def test_only_selected_context_and_no_second_turn(self):
        keep = self.store.save("Use local storage", "chat:decision", "user", "2026-12-10")
        self.store.save("Do not send this", "chat:private", "user", "2026-12-10")
        with patch("codex_return.generate", return_value="First reply") as gen:
            first = ask(self.state, "roundtrip", "How is it stored?", [keep])
            self.assertEqual(first["status"], "completed")
            self.assertEqual(ask(self.state, "roundtrip", "How is it stored?", [keep]), first)
            self.assertEqual(gen.call_count, 1)
            self.assertEqual([x["source"] for x in gen.call_args.args[1]], ["chat:decision"])
            with self.assertRaises(ValueError):
                ask(self.state, "roundtrip", "Changed question", [keep])

    def test_concurrent_handoff_one_invocation(self):
        entered, release = Event(), Event()
        def generate(*_args):
            entered.set()
            release.wait(5)
            return "Simultaneous reply"
        with patch("codex_return.generate", side_effect=generate) as g, ThreadPoolExecutor() as pool:
            future = pool.submit(ask, self.state, "same", "q", [])
            try:
                self.assertTrue(entered.wait(5))
                self.assertEqual(ask(self.state, "same", "q", [])["status"], "running")
            finally:
                release.set()
            self.assertEqual(future.result()["answer"], "Simultaneous reply")
            self.assertEqual(g.call_count, 1)

    def test_ambiguous_generation_and_recovery(self):
        with patch("codex_return.generate", side_effect=TimeoutError("timeout")) as g:
            self.assertEqual(ask(self.state, "lost", "q", [])["status"], "unconfirmed")
            self.assertEqual(ask(self.state, "lost", "q", [])["status"], "unconfirmed")
            self.assertEqual(g.call_count, 1)
        with patch("codex_return.generate", return_value="Durable text") as g:
            with patch("codex_return.publish", side_effect=sqlite3.OperationalError("locked")), self.assertRaises(sqlite3.OperationalError):
                ask(self.state, "recover", "q", [])
            self.assertEqual(ask(self.state, "recover", "q", [])["answer"], "Durable text")
            self.assertEqual(g.call_count, 1)

    def test_capture_is_atomic_with_peer_update(self):
        with closing(sqlite3.connect(self.journal)) as db, db:
            db.execute("CREATE TRIGGER reject_update BEFORE INSERT ON updates BEGIN SELECT RAISE(FAIL,'blocked'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            publish(self.state, "retry", "body")
        self.assertEqual(result(self.state, "retry")["status"], "not_found")
        with closing(sqlite3.connect(self.journal)) as db, db:
            db.execute("DROP TRIGGER reject_update")
        self.assertEqual(publish(self.state, "retry", "body")["answer"], "body")

    def test_api_key_login_never_launches_turn(self):
        auth = subprocess.CompletedProcess([], 0, stdout=b"Logged in using an API key", stderr=b"")
        with patch("codex_return.binary", return_value="codex"), patch("codex_return.subprocess.run", return_value=auth) as run:
            with self.assertRaisesRegex(ValueError, "no API-key fallback"):
                generate("q", [])
            self.assertEqual(run.call_count, 1)

    def test_fresh_turn_does_not_inherit_alternate_provider_or_conversations(self):
        def fake(args, **kw):
            self.assertNotIn("OPENAI_API_KEY", kw["env"])
            self.assertNotIn("OPENAI_BASE_URL", kw["env"])
            if args[1] == "login":
                return subprocess.CompletedProcess(args, 0, b"", b"Logged in using ChatGPT")
            for value in ("--ignore-user-config", "--ephemeral", "read-only", 'forced_login_method="chatgpt"'):
                self.assertIn(value, args)
            self.assertNotIn("resume", args)
            self.assertNotIn("q-secret-marker", " ".join(args))
            self.assertIn(b"q-secret-marker", kw["input"])
            final_file = Path(args[args.index("--output-last-message") + 1])
            self.assertTrue(final_file.parent.is_relative_to(Path(tempfile.gettempdir())))
            final_file.write_text("answer\n")
            return subprocess.CompletedProcess(args, 0, b"", b"")
        with patch.dict(os.environ, {"OPENAI_API_KEY":"test", "OPENAI_BASE_URL":"test"}), \
             patch("codex_return.binary", return_value="codex"), patch("codex_return.subprocess.run", side_effect=fake):
            self.assertEqual(generate("q-secret-marker", []), "answer")

    def test_tools_separate_free_reads_from_explicit_generation(self):
        async def verify():
            for readonly,enabled,visible in [(True,True,False),(False,False,False),(False,True,True)]:
                server = make_server(self.state, readonly=readonly, codex_handoffs=enabled)
                self.assertEqual("ask_codex" in {t.name for t in await server.list_tools()}, visible)
                if visible:
                    with patch("codex_return.generate", return_value="MCP result"):
                        await server.call_tool("ask_codex", {"request_id":"mcp", "question":"q", "excerpt_ids":[]})
                    reply = await server.call_tool("handoff_result", {"request_id":"mcp"})
                    data = json.loads(reply[0][0].text if isinstance(reply, tuple) else reply[0].text)
                    self.assertEqual(data["answer"], "MCP result")
        asyncio.run(verify())
