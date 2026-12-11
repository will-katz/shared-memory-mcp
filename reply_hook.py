"""Local Codex PostToolUse/Stop handlers. No transcripts, tool calls or prompts."""
import hashlib
import json
import os
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path


ROOT = Path(__file__).resolve().parent
ROOTS = {"backend": ROOT, "companion": Path.home() / "Documents/Codex/2026-12-10/new-chat"}
STATE = Path.home() / ".local/share/same-chat-handoffs/handoffs"
PEER = Path.home() / ".instinct-bridge/tasks.db"
TASK = 4
RECALL = "mcp__same_chat_handoffs__recall"
TTL = 24 * 60 * 60
MARKERS = "codex-reply-turns.sqlite3"


def successful_recall(event):
    if event.get("tool_name") != RECALL:
        return False
    result = event.get("tool_response")
    if not isinstance(result, dict) or result.get("isError", False) is not False:
        return False
    if "structuredContent" in result:
        body = result["structuredContent"]
    else:
        # FastMCP's bare `-> dict` currently serializes one JSON text block.
        blocks = result.get("content")
        if not isinstance(blocks, list) or len(blocks) != 1:
            return False
        block = blocks[0]
        if not isinstance(block, dict) or block.get("type") != "text" or not isinstance(block.get("text"), str):
            return False
        try:
            body = json.loads(block["text"])
        except ValueError:
            return False
    return (isinstance(body, dict) and body.get("status") in ("found", "no_evidence")
            and isinstance(body.get("excerpts"), list) and isinstance(body.get("peer"), dict)
            and body["peer"].get("status") in ("synced", "unavailable"))


def bound(state, peer, task):
    path = state / "peer-task.json"
    if path.is_symlink() or not path.is_file() or peer.is_symlink() or not peer.is_file():
        return False
    try:
        cfg = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return False
    return cfg == {"db": str(peer), "task": task} and type(cfg["task"]) is int


def handle(event, *, state, root, peer, task, publish=None, now=None):
    # Subagent PostToolUse can carry the parent's session_id; it cannot arm
    # the enclosing agent's answer. A Code Mode child is not a subagent.
    if event.get("agent_id") is not None or event.get("tool_target_is_remote") is True:
        return
    kind = event.get("hook_event_name")
    if kind == "PostToolUse":
        if not successful_recall(event):
            return
    elif kind != "Stop":
        return
    root = root.resolve()
    for cwd in (event.get("cwd"), event.get("workspace_cwd") or event.get("cwd")):
        if not isinstance(cwd, str) or not Path(cwd).is_absolute() or not Path(cwd).resolve().is_relative_to(root):
            return
    ids = [event.get("session_id"), event.get("turn_id")]
    if not all(isinstance(s, str) and 0 < len(s) <= 256 and s.strip() for s in ids):
        return
    # Keep the plain IDs out of both the marker file and the task journal.
    key = "codex-turn-" + hashlib.sha256(json.dumps([str(state), str(root), *ids]).encode()).hexdigest()
    path = state / MARKERS
    if kind == "Stop" and not path.is_file():
        return
    if not bound(state, peer, task):
        return
    # Never create the project state/binding. New SQLite files usually inherit a
    # process umask; explicitly create this one privately, including under tests.
    flags = os.O_RDWR | os.O_NOFOLLOW
    os.close(os.open(path, flags | (os.O_CREAT if kind == "PostToolUse" else 0), 0o600))
    with closing(sqlite3.connect(path, timeout=5)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS turns (id TEXT PRIMARY KEY, expires INTEGER NOT NULL, done INTEGER NOT NULL)")
        now = int(time.time()) if now is None else now
        db.execute("DELETE FROM turns WHERE expires <= ?", (now,))
        if kind == "PostToolUse":
            # Repeated recall doesn't extend the TTL or reset a consumed marker.
            db.execute("INSERT OR IGNORE INTO turns VALUES (?, ?, 0)", (key, now + TTL))
            return
        if not db.execute("SELECT 1 FROM turns WHERE id=? AND done=0", (key,)).fetchone():
            return
        answer = event.get("last_assistant_message")
        if not isinstance(answer, str) or not answer.strip():
            return
        if publish is None:
            from replies import publish
        # Keep duplicate Stops serialized. publish uses a separate DB with a
        # durable unique receipt, including if this process dies before commit.
        publish(state, key, answer, author="codex")
        db.execute("UPDATE turns SET done=1 WHERE id=?", (key,))


def main(argv):
    os.umask(0o077)
    if os.environ.get("SAME_CHAT_HANDOFFS_DISABLE_REPLY_HOOK") == "1":
        print("{}")
        return 0
    try:
        (project,) = argv
        root = ROOTS[project]
        event = json.load(sys.stdin)
        try:
            handle(event, state=STATE, root=root, peer=PEER, task=TASK)
        except sqlite3.OperationalError as exc:
            if getattr(exc, "sqlite_errorcode", None) not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise
            # One bounded retry in this same invocation; no retry job retains
            # text, and we never ask Codex to start/continue a turn.
            handle(event, state=STATE, root=root, peer=PEER, task=TASK)
    except Exception:
        print("Same-chat reply hook failed; no completion was confirmed.", file=sys.stderr)
        return 1
    print("{}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
