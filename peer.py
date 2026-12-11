"""Incremental, read-only adapter for ONE explicitly bound Instinct Bridge task."""
import json
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from memory import digest, split_text


def atomic_write(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    try:
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def binding(store):
    return store.path.parent / "peer-task.json"


def bind(store, db, task):
    db = db.expanduser().resolve(strict=True)
    if task < 1:
        raise ValueError("Select one positive task ID.")
    config = {"db": str(db), "task": task}
    path = binding(store)
    if path.exists() and json.loads(path.read_text()) != config:
        raise ValueError("This project already has a bound peer task; use a different project.")
    # Validate the task and schema before persisting a binding.
    result = sync(store, config)
    atomic_write(path, json.dumps(config).encode())
    return result


def sync(store, config=None):
    if config is None:
        path = binding(store)
        if not path.exists():
            return {"status": "unbound"}
        config = json.loads(path.read_text())
    task, db = config["task"], Path(config["db"])
    uri = db.resolve().as_uri() + "?mode=ro"
    thread = f"bridge:{digest(str(db))}:{task}"
    with closing(sqlite3.connect(uri, uri=True, timeout=1)) as peer, store.db() as local:
        peer.row_factory = sqlite3.Row
        peer.execute("BEGIN")
        # A cursor lookup does not read chat messages or even any prior task updates.
        local.execute("BEGIN IMMEDIATE")
        cursor = local.execute("SELECT value FROM meta WHERE key=?", (thread,)).fetchone()
        since = int(cursor[0]) if cursor else 0
        rows = []

        def append(key, speaker, date, text):
            source = f"bridge:task/{task}/{key}"
            for i, chunk in enumerate(split_text(text)):
                rows.append(dict(id="peer-" + digest(f"{thread}/{key}/{i}/{chunk}"), source=source,
                                 date=date, speaker=speaker, text=chunk))

        if not cursor:
            info = peer.execute("SELECT title,context FROM tasks WHERE id=?", (task,)).fetchone()
            if not info:
                raise ValueError("Unknown bridge task.")
            append("context", "bridge", "unknown", info["title"] + "\n" + info["context"])
        for r in peer.execute("""SELECT id,author,created_at,body FROM updates
                           WHERE task_id=? AND id>? ORDER BY id LIMIT 100""", (task, since)):
            append(f"update/{r['id']}", r["author"], r["created_at"] or "unknown", r["body"])
            since = r["id"]
        if rows:
            store.insert(local, thread, rows)
        local.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (thread, str(since)))
    return {"status": "synced", "new_chunks": len(rows), "revision": since}


def refresh(store):
    try:
        return sync(store)
    except (OSError, sqlite3.Error, ValueError, KeyError):
        return {"status": "unavailable", "detail": "Showing previously indexed context only."}
