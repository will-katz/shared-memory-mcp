import json
import os
import re
import shlex
import sqlite3
import stat
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

import replies
import reply_hook as hook


class ReplyHooks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.state = self.home / ".local/share/same-chat-handoffs/handoffs"
        self.root = self.home / "Documents/Codex/2026-12-10/new-chat"
        self.peer = self.home / ".instinct-bridge/tasks.db"
        for directory in (self.state, self.root, self.peer.parent):
            directory.mkdir(parents=True)
        with closing(sqlite3.connect(self.peer)) as db:
            db.executescript("""
                CREATE TABLE tasks(id INTEGER PRIMARY KEY);
                INSERT INTO tasks VALUES(4), (5);
                CREATE TABLE updates(id INTEGER PRIMARY KEY, task_id INTEGER, author TEXT,
                                     body TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
            """)
        self.binding = self.state / "peer-task.json"
        self.binding.write_text(json.dumps({"db": str(self.peer), "task": 4}))
        self.common = {"cwd": str(self.root), "session_id": "session-canary", "turn_id": "turn-canary"}
        self.body = {"status": "no_evidence", "peer": {"status": "synced"}, "excerpts": []}
        self.post = dict(self.common, hook_event_name="PostToolUse", tool_name=hook.RECALL,
                         tool_input={"query": "input-canary"}, tool_use_id="call-1",
                         tool_response={"content": [{"type": "text", "text": json.dumps(self.body)}]})
        self.stop = dict(self.common, hook_event_name="Stop", last_assistant_message="  Final **text** 🦊\n")
        self.marker = self.state / hook.MARKERS

    def send(self, event, **options):
        scope = {"state": self.state, "root": self.root, "peer": self.peer, "task": 4}
        hook.handle(event, **(scope | options))

    def updates(self):
        with closing(sqlite3.connect(self.peer)) as db:
            return db.execute("SELECT task_id,author,body FROM updates ORDER BY id").fetchall()

    def test_only_confirmed_mcp_child_can_arm(self):
        for name in ("recall", "exec", "mcp__other__recall", "mcp__same-chat-handoffs__recall",
                     "mcp__same_chat_handoffs__get_reply", "mcp__same_chat_handoffs__recall_more"):
            self.send(dict(self.post, tool_name=name, tool_input={"code": hook.RECALL}))
        for result in (None, {}, "success", {"isError": True, **self.post["tool_response"]},
                       {"isError": "false", **self.post["tool_response"]},
                       {"content": [{"type": "text", "text": "Failed " + hook.RECALL}]},
                       {"structuredContent": {"status": "found"}},
                       {"structuredContent": dict(self.body, peer={"status": "unbound"})},
                       {"structuredContent": dict(self.body, status="error")}):
            self.send(dict(self.post, tool_response=result))
        for changes in ({"turn_id": ""}, {"session_id": None}, {"cwd": "."}, {"agent_id": "subagent"},
                        {"tool_target_is_remote": True}, {"workspace_cwd": str(self.home)},
                        {"cwd": str(self.root) + "-other"}, {"hook_event_name": "PreToolUse"}):
            self.send(self.post | changes)
        self.send(self.stop)
        self.assertFalse(self.marker.exists())
        self.assertEqual(self.updates(), [])

    def test_turn_session_root_state_and_event_isolation(self):
        self.send(self.post)
        other = self.home / "elsewhere"
        other.mkdir()
        other_state = self.home / "state2"
        other_state.mkdir()
        (other_state / "peer-task.json").write_bytes(self.binding.read_bytes())
        escape = self.root / "escape"
        escape.symlink_to(other, target_is_directory=True)
        for changes in ({"turn_id": "different"}, {"session_id": "different"},
                        {"hook_event_name": "SubagentStop"}, {"cwd": str(escape)}):
            self.send(self.stop | changes)
        self.send(dict(self.stop, cwd=str(other)), root=other)
        self.send(self.stop, state=other_state)
        self.assertEqual(self.updates(), [])
        self.assertFalse((other_state / hook.MARKERS).exists())
        subdir = self.root / "work"
        subdir.mkdir()
        self.send(dict(self.stop, cwd=str(subdir)))
        self.assertEqual(self.updates(), [(4, "codex", self.stop["last_assistant_message"])])

    def test_private_markers_no_inputs_or_output(self):
        self.send(self.post | {"parent_tool_use_id": "code-mode-cell", "workspace_cwd": str(self.root),
                               "tool_response": {"structuredContent": self.body | {
            "status": "found", "excerpts": [{"text": "excerpt-canary"}]}}})
        self.send(self.stop)
        self.assertEqual(stat.S_IMODE(self.marker.stat().st_mode), 0o600)
        for canary in ("session-canary", "turn-canary", "input-canary", "excerpt-canary",
                       self.stop["last_assistant_message"]):
            self.assertNotIn(canary.encode(), self.marker.read_bytes())

    def test_missing_or_changed_binding_never_delivers(self):
        self.binding.unlink()
        self.send(self.post)
        self.assertFalse(self.marker.exists())
        self.binding.write_text(json.dumps({"db": str(self.peer), "task": 4}))
        self.send(self.post)
        for cfg in ({"db": str(self.peer), "task": 5}, {"db": "/elsewhere", "task": 4},
                    {"db": str(self.peer), "task": 4.0}, None):
            self.binding.write_text(json.dumps(cfg))
            self.send(self.stop)
        self.assertEqual(self.updates(), [])

    def test_no_message_and_transient_failure_leave_marker_retryable(self):
        self.send(self.post)
        self.send(dict(self.stop, last_assistant_message=None))
        self.send(dict(self.stop, last_assistant_message=" \n"))
        with self.assertRaises(sqlite3.OperationalError):
            self.send(self.stop, publish=Mock(side_effect=sqlite3.OperationalError("locked")))
        self.assertEqual(self.updates(), [])
        self.send(self.stop)
        self.assertEqual(len(self.updates()), 1)

    def test_retry_after_commit_and_concurrent_replays(self):
        self.send(self.post)

        def interrupted(*args, **kwargs):
            replies.publish(*args, **kwargs)
            raise RuntimeError("after journal commit, before marker commit")

        with self.assertRaises(RuntimeError):
            self.send(self.stop, publish=interrupted)
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(self.send, [self.stop] * 4))
        self.send(self.post)
        self.send(dict(self.stop, last_assistant_message="different"))
        self.assertEqual(self.updates(), [(4, "codex", self.stop["last_assistant_message"])])

    def test_expiry_duplicate_recall_does_not_extend_window(self):
        self.send(self.post, now=10)
        self.send(self.post, now=9 + hook.TTL)
        self.send(self.stop, now=10 + hook.TTL)
        self.assertEqual(self.updates(), [])

    def test_unrelated_stop_never_selects_message_or_transcript(self):
        class NoContent(dict):
            def get(self, key, *default):
                if key in {"prompt", "messages", "transcript_path", "last_assistant_message"}:
                    raise AssertionError(f"unrelated Stop read {key}")
                return super().get(key, *default)

        self.send(self.post)
        self.send(NoContent(self.stop, turn_id="next"))
        self.assertEqual(self.updates(), [])

    def test_installed_config_and_two_separate_hook_processes(self):
        # Execute installed command lines, but with a fresh HOME, a synthetic
        # peer DB and fixtures on stdin. No MCP/client/account traffic.
        for project, root in hook.ROOTS.items():
            path = root / ".codex/hooks.json"
            if project == "companion" and not root.exists():
                continue  # Companion config is outside a portable backend checkout.
            events = json.loads(path.read_text())["hooks"]
            self.assertEqual(set(events), {"PostToolUse", "Stop"})
            matcher = events["PostToolUse"][0]["matcher"]
            self.assertTrue(re.search(matcher, hook.RECALL))
            self.assertFalse(re.search(matcher, hook.RECALL + "_other"))
            for name, event in (("PostToolUse", self.post), ("Stop", self.stop)):
                command = shlex.split(events[name][0]["hooks"][0]["command"])
                self.assertEqual(command[-1], project)
                self.assertEqual(Path(command[-2]), hook.ROOT / "reply_hook.py")
                if project == "backend":  # Backend root does not match the event.
                    self.assertNotEqual(root, self.root)
                proc = subprocess.run(command, input=json.dumps(event), text=True, capture_output=True,
                                      env={**os.environ, "HOME": str(self.home),
                                           "SAME_CHAT_HANDOFFS_DISABLE_REPLY_HOOK": "0"}, check=True)
                self.assertEqual(json.loads(proc.stdout), {})
                self.assertEqual(proc.stderr, "")
            self.assertEqual(len(self.updates()), int(project == "companion"))


if __name__ == "__main__":
    unittest.main()
